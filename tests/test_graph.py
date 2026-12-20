import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
