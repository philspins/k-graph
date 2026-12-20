import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llama_index.core.graph_stores import SimplePropertyGraphStore

from k_graph.graph import build_graph


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "docs").mkdir()
        (self.root / "src").mkdir()
        (self.root / "data").mkdir()
        (self.root / "docs" / "rules.md").write_text(
            "# Battle\nResolve combat damage with roll_dice.\n"
            "See [data](../data/combat.json).\n", encoding="utf-8"
        )
        (self.root / "src" / "combat.py").write_text(
            "def roll_dice():\n    return 2\n", encoding="utf-8"
        )
        (self.root / "data" / "combat.json").write_text(
            '{\n  "combat_damage": 2\n}\n', encoding="utf-8"
        )

    def test_nodes_and_edges_have_real_repository_evidence(self):
        graph = build_graph(self.root)
        nodes = graph.graph.nodes
        triplets = graph.graph.get_triplets()
        self.assertIn("symbol:src/combat.py:1:roll_dice", nodes)
        self.assertIn("symbol:data/combat.json:2:combat_damage", nodes)
        mentions = [edge for _, edge, _ in triplets if edge.label == "mentions"]
        self.assertTrue(any(edge.target_id == "symbol:src/combat.py:1:roll_dice" for edge in mentions))
        self.assertTrue(any(edge.target_id == "symbol:data/combat.json:2:combat_damage" for edge in mentions))
        self.assertTrue(any(edge.label == "links_to" and edge.target_id == "file:data/combat.json"
                            for _, edge, _ in triplets))
        for node in nodes.values():
            path = self.root / node.properties["path"]
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertTrue(1 <= node.properties["start_line"] <= node.properties["end_line"] <= len(lines))
        for edge in mentions:
            evidence = edge.properties
            line = (self.root / evidence["path"]).read_text(encoding="utf-8").splitlines()[evidence["line"] - 1]
            self.assertIn(evidence["text"], line)
            self.assertTrue((self.root / evidence["target_path"]).is_file())
            target = nodes[edge.target_id]
            if target.label in {"symbol", "data_key"}:
                target_lines = (self.root / evidence["target_path"]).read_text(encoding="utf-8").splitlines()
                self.assertIn(target.properties["name"], "\n".join(
                    target_lines[target.properties["start_line"] - 1:target.properties["end_line"]]
                ))

    def test_rebuild_removes_deleted_and_changed_evidence(self):
        (self.root / "src" / "combat.py").unlink()
        (self.root / "docs" / "rules.md").write_text("# Battle\nNothing here.\n", encoding="utf-8")
        graph = build_graph(self.root)
        self.assertNotIn("file:src/combat.py", graph.graph.nodes)
        self.assertFalse(any(edge.label == "mentions" for _, edge, _ in graph.graph.get_triplets()))

    def test_cli_writes_reloadable_deterministic_graph_and_excludes_output(self):
        output = self.root / "graph.json"
        command = [sys.executable, "-m", "k_graph", str(self.root), "--output", str(output)]
        subprocess.run(command, check=True, capture_output=True, text=True)
        first = output.read_text(encoding="utf-8")
        subprocess.run(command, check=True, capture_output=True, text=True)
        self.assertEqual(first, output.read_text(encoding="utf-8"))
        self.assertNotIn("file:graph.json", json.loads(first)["nodes"])
        loaded = SimplePropertyGraphStore.from_persist_path(str(output))
        self.assertIn("file:docs/rules.md", loaded.graph.nodes)

    def test_git_ignored_files_and_symlinks_are_excluded(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / ".gitignore").write_text("private.md\n", encoding="utf-8")
        (self.root / "private.md").write_text("# Secret\n", encoding="utf-8")
        (self.root / "linked.md").symlink_to(self.root / "docs" / "rules.md")
        graph = build_graph(self.root)
        self.assertNotIn("file:private.md", graph.graph.nodes)
        self.assertNotIn("file:linked.md", graph.graph.nodes)

    def test_design_and_planning_documents_link_to_code_and_data(self):
        (self.root / "docs" / "design.md").write_text("# Design\nUse DamageResolver.\n", encoding="utf-8")
        (self.root / "docs" / "planning.md").write_text("# Plan\nAdd combat damage.\n", encoding="utf-8")
        (self.root / "src" / "DamageResolver.cs").write_text(
            "class DamageResolver { public void ApplyDamage() {} }\n", encoding="utf-8"
        )
        (self.root / "data" / "rules.yaml").write_text("combat_damage: 2\n", encoding="utf-8")
        triplets = build_graph(self.root).graph.get_triplets()
        self.assertTrue(any(source.id == "section:docs/design.md:1"
                            and target.id == "symbol:src/DamageResolver.cs:1:DamageResolver"
                            and edge.label == "mentions" for source, edge, target in triplets))
        self.assertTrue(any(source.id == "section:docs/planning.md:1"
                            and target.id == "symbol:data/rules.yaml:1:combat_damage"
                            and edge.label == "mentions" for source, edge, target in triplets))

    def test_walks_repository_without_git_executable(self):
        with patch("k_graph.graph.subprocess.run", side_effect=FileNotFoundError):
            self.assertIn("file:docs/rules.md", build_graph(self.root).graph.nodes)

    def test_generic_identifiers_do_not_create_noisy_mentions(self):
        (self.root / "docs" / "design.md").write_text("# Design\nThe name is useful.\n", encoding="utf-8")
        (self.root / "data" / "config.json").write_text('{"name": "game"}\n', encoding="utf-8")
        triplets = build_graph(self.root).graph.get_triplets()
        self.assertFalse(any(edge.label == "mentions" and target.id == "symbol:data/config.json:1:name"
                             for _, edge, target in triplets))

    def test_quoted_filenames_and_empty_files_have_valid_nodes(self):
        (self.root / "src" / 'quoted"file.py').write_text("def quoted_function():\n    pass\n", encoding="utf-8")
        (self.root / "docs" / "empty.md").write_text("", encoding="utf-8")
        graph = build_graph(self.root)
        self.assertIn("file:src/quoted%22file.py", graph.graph.nodes)
        self.assertIn("symbol:src/quoted%22file.py:1:quoted_function", graph.graph.nodes)
        self.assertTrue(all(node.properties.get("path") for node in graph.graph.nodes.values()))
        empty = graph.graph.nodes["file:docs/empty.md"].properties
        self.assertEqual((empty["start_line"], empty["end_line"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
