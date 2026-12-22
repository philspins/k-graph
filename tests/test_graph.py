import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from llama_index.core.graph_stores import SimplePropertyGraphStore

from k_graph.__main__ import main
from k_graph.graph import build_graph, generate, load_receipt, save, scanned_fingerprints, verify_graph, verify_receipt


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
        # A data file's keys are not nodes: a document naming one links to the file, citing the key.
        self.assertFalse(any(node_id.startswith("symbol:data/") for node_id in nodes))
        self.assertEqual(nodes["file:data/combat.json"].properties["facts"], "combat_damage=2")
        mentions = [edge for _, edge, _ in triplets if edge.label == "mentions"]
        self.assertTrue(any(edge.target_id == "symbol:src/combat.py:1:roll_dice" for edge in mentions))
        to_data = next(edge for edge in mentions if edge.target_id == "file:data/combat.json")
        self.assertEqual((to_data.properties["key"], to_data.properties["key_line"], to_data.properties["target_line"]),
                         ("combat_damage", 2, 1))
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
            if target.label == "symbol":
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
        try:
            (self.root / "linked.md").symlink_to(self.root / "docs" / "rules.md")
        except OSError as error:  # Windows without Developer Mode cannot create symlinks
            self.skipTest(f"symlinks unavailable: {error}")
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
                            and target.id == "file:data/rules.yaml"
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

    @unittest.skipIf(sys.platform == "win32", 'Windows file names cannot contain "')
    def test_quoted_filenames_and_empty_files_have_valid_nodes(self):
        (self.root / "src" / 'quoted"file.py').write_text("def quoted_function():\n    pass\n", encoding="utf-8")
        (self.root / "docs" / "empty.md").write_text("", encoding="utf-8")
        graph = build_graph(self.root)
        self.assertIn("file:src/quoted%22file.py", graph.graph.nodes)
        self.assertIn("symbol:src/quoted%22file.py:1:quoted_function", graph.graph.nodes)
        self.assertTrue(all(node.properties.get("path") for node in graph.graph.nodes.values()))
        empty = graph.graph.nodes["file:docs/empty.md"].properties
        self.assertEqual((empty["start_line"], empty["end_line"]), (0, 0))

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def mentions(self, graph):
        return {(edge.source_id, edge.target_id): edge.properties
                for _, edge, _ in graph.graph.get_triplets() if edge.label == "mentions"}

    def test_empty_files_have_valid_nodes(self):
        self.write("docs/empty.md", "")
        graph = build_graph(self.root)
        empty = graph.graph.nodes["file:docs/empty.md"].properties
        self.assertEqual((empty["start_line"], empty["end_line"]), (0, 0))
        self.assertEqual(verify_graph(graph, self.root), [])

    def test_match_strength_is_recorded_and_lone_prose_words_are_not_linked(self):
        self.write("src/Rules.cs",
                   "class LineOfSight { void First() {} }\nenum Ability { LongRest, Shield }\n"
                   "class Helpers { int ValueOf() => 1; void Plan() {} }\n")
        self.write("docs/design.md",
                   "# Rules\nFirst, check line of sight.\nA long rest uses `Shield`.\n"
                   "The value of a card.\nSee LineOfSight for details. Run `plan`.\n")
        found = {(target.split(":")[-1], props["match"], props["line"])
                 for (_, target), props in self.mentions(build_graph(self.root)).items()}
        self.assertIn(("Shield", "code", 3), found)
        self.assertIn(("LongRest", "phrase", 3), found)
        self.assertIn(("LineOfSight", "identifier", 5), found)  # strongest occurrence wins
        names = {name for name, _, _ in found}
        self.assertNotIn("First", names)  # lone prose word
        self.assertNotIn("ValueOf", names)  # phrase containing a stopword
        self.assertNotIn("Plan", names)  # one-word code match must match case exactly
        weak = self.mentions(build_graph(self.root, include_weak=True))
        self.assertIn("weak", {props["match"] for props in weak.values()})
        self.assertTrue(any(target.endswith(":First") for _, target in weak))

    def test_terms_defined_in_many_files_are_reported_not_linked(self):
        for number in range(7):
            self.write(f"data/monster{number}.json", '{"initiative": 1,\n "initiative": 2}\n')
        self.write("data/one.json", '{"elite_health": 3, "other": {"elite_health": 4}}\n')
        self.write("docs/rules.md", "# Monsters\nRoll `initiative`, then apply `elite_health`.\n")
        graph, report = generate(self.root, max_target_files=5)
        targets = {target for _, target in self.mentions(graph)}
        self.assertFalse(any(target.startswith("file:data/monster") for target in targets))
        self.assertEqual(report.ambiguous_terms["initiative"], {"data_key": 7})
        # Only the first definition per file is cited.
        found = [props for (_, target), props in self.mentions(graph).items() if target == "file:data/one.json"]
        self.assertEqual([(props["key"], props["key_line"]) for props in found], [("elite_health", 1)])
        graph, report = generate(self.root, max_target_files=10)
        self.assertEqual(len([t for _, t in self.mentions(graph) if t.startswith("file:data/monster")]), 7)

    def test_link_destinations_and_urls_are_not_mentions(self):
        self.write("src/ScenarioSetup.cs", "class ScenarioSetup {}\n")
        self.write("docs/setup.md", "# Setup\n")
        self.write("docs/index.md",
                   '# Contents\n[Start here](setup.md#scenario-setup "Read first")\n'
                   "<https://example.com/scenario-setup>\n[Nowhere](#scenario-setup)\n")
        graph = build_graph(self.root)
        self.assertFalse([key for key in self.mentions(graph) if key[0].startswith("section:docs/index.md")])
        links = [(edge.target_id, edge.properties["line"]) for _, edge, _ in graph.graph.get_triplets()
                 if edge.label == "links_to" and edge.source_id == "section:docs/index.md:1"]
        self.assertEqual(links, [("file:docs/setup.md", 2)])

    def test_headings_inside_code_fences_do_not_split_sections(self):
        self.write("docs/guide.md", "# Guide\n```python\n# not a heading\nroll_dice()\n```\n## Next\n")
        nodes = build_graph(self.root).graph.nodes
        self.assertIn("section:docs/guide.md:1", nodes)
        self.assertNotIn("section:docs/guide.md:3", nodes)
        self.assertEqual(nodes["section:docs/guide.md:1"].properties["end_line"], 5)
        props = self.mentions(build_graph(self.root))[
            ("section:docs/guide.md:1", "symbol:src/combat.py:1:roll_dice")]
        self.assertEqual((props["match"], props["line"]), ("code", 4))

    def test_csharp_enums_structs_and_records_are_symbols(self):
        self.write("src/Types.cs", "enum Condition { Poison, Wound }\nstruct HexCoord {}\n"
                                   "record MoveFigure(int Id);\ndelegate void OnDamage();\n")
        nodes = build_graph(self.root).graph.nodes
        for line, name in [(1, "Condition"), (2, "HexCoord"), (3, "MoveFigure"), (4, "OnDamage")]:
            self.assertIn(f"symbol:src/Types.cs:{line}:{name}", nodes)
        # An enum member no document refers to is one of the enum's members, not a node.
        self.assertNotIn("symbol:src/Types.cs:1:Poison", nodes)
        self.assertEqual(nodes["symbol:src/Types.cs:1:Condition"].properties["members"], "Poison; Wound")

    def test_section_titles_drop_outline_numbering_and_keep_ids(self):
        self.write("docs/numbered.md", "# 4. Scenario Setup\n## 4.1 Setup procedure\n## Step 2 — Determining initiative\n"
                                       "## Appendix E: treasure index\n## D-112: A minimal item ledger\n## 3 ways to win\n## 12.\n")
        graph = build_graph(self.root)
        sections = [graph.graph.nodes[f"section:docs/numbered.md:{line}"].properties for line in range(1, 8)]
        self.assertEqual([(props["title"], props.get("number")) for props in sections], [
            ("Scenario Setup", "4"), ("Setup procedure", "4.1"), ("Determining initiative", "Step 2"),
            ("Treasure index", "Appendix E"),
            ("D-112 — A minimal item ledger", None),  # an ID the text is known by is not numbering; no colons
            ("3 ways to win", None), ("Section 12", "12")])
        self.assertTrue(sections[1]["text"].startswith("## 4.1 Setup procedure"))  # the heading itself is kept
        self.assertEqual(verify_graph(graph, self.root), [])

    def test_a_value_that_data_shares_is_a_concept_documents_link_to(self):
        for number in (1, 2, 3):
            self.write(f"data/scenarios/solo{number}.json", json.dumps(
                {"index": str(number), "name": f"Crypt {number}", "group": "solo", "level": 2, "initial": True,
                 "region": "north" if number < 3 else "south"}, indent=2))
        self.write("data/deck.json", json.dumps({"cards": [
            {"name": "Stab", "type": "inox-archer"}, {"name": "Jab", "type": "inox-archer"},
            {"name": "Slash", "type": "Inox-Archer"}]}, indent=2))
        self.write("docs/variants.md", "# Game Variant: Solo Play\nPlay alone.\n"
                                       "## Passing\nA solo game is mentioned once.\n"
                                       "## Often\nSolo here, solo there, solo everywhere.\n"
                                       "## Archers\nThe inox archer shoots.\n")
        graph = build_graph(self.root)
        nodes = graph.graph.nodes
        concepts = {node.properties["name"]: node for node in nodes.values() if node.label == "concept"}
        # Shared by three files or records; not a number, a flag, a name, or a value only two share.
        self.assertEqual(set(concepts), {"Solo", "Inox archer"})
        solo = concepts["Solo"]
        self.assertEqual((solo.id, solo.properties["path"], solo.properties["start_line"], solo.properties["keys"],
                          solo.properties["shared_by"]), ("concept:solo", "data/scenarios/solo1.json", 4, "group", 3))
        edges = list(graph.graph.relations.values())
        holders = {edge.source_id: edge.properties for edge in edges
                   if edge.label == "has_value" and edge.target_id == "concept:solo"}
        self.assertEqual(set(holders), {f"file:data/scenarios/solo{number}.json" for number in (1, 2, 3)})
        self.assertEqual(holders["file:data/scenarios/solo2.json"],
                         {"path": "data/scenarios/solo2.json", "line": 4, "text": "solo", "key": "group"})
        # Records hold a value too, however it is capitalised.
        self.assertEqual(sum(edge.label == "has_value" and edge.target_id == "concept:inox-archer" for edge in edges), 3)
        # A section whose heading has the word, or that uses it several times, refers to the concept;
        # one passing use does not. A phrase links as any other name does.
        mentions = {(edge.source_id, edge.target_id): edge.properties["match"] for edge in edges if edge.label == "mentions"}
        self.assertEqual({source.rsplit(":", 1)[1]: match for (source, target), match in mentions.items()
                          if target == "concept:solo"}, {"1": "word", "5": "word"})
        self.assertEqual(mentions["section:docs/variants.md:7", "concept:inox-archer"], "phrase")
        self.assertEqual(verify_graph(graph, self.root), [])

    def test_files_named_by_a_number_get_a_title(self):
        self.write("data/scenarios/44.json", json.dumps({"index": "44", "name": "Tribal Assault", "rooms": [1, 2]}))
        self.write("data/scenarios/45.json", json.dumps({"index": "45"}))
        self.write("data/scenarios/solo.yml", "name: 'Plagued Crypt:'\ngroup: solo\n")
        self.write("docs/notes/12.md", "# Scenario 47:\nText\n")
        nodes = build_graph(self.root).graph.nodes
        titles = {path: nodes[f"file:{path}"].properties.get("title") for path in
                  ("data/scenarios/44.json", "data/scenarios/45.json", "data/scenarios/solo.yml", "docs/notes/12.md")}
        self.assertEqual(titles, {"data/scenarios/44.json": "Tribal Assault", "data/scenarios/45.json": "Scenario 45",
                                  "data/scenarios/solo.yml": "Plagued Crypt", "docs/notes/12.md": "Note 12"})
        self.assertEqual(nodes["section:docs/notes/12.md:1"].properties["title"], "Scenario 47")
        self.assertNotIn("title", nodes["file:src/combat.py"].properties)  # a name that says what it is

    def test_sections_are_contained_in_the_heading_they_are_under(self):
        self.write("docs/faq.md", "Preface\n# FAQ\n## Player rules\n### Can I rest?\n### Can I loot?\n"
                                  "## Monsters\n### Do monsters loot?\n# Errata\n")
        graph = build_graph(self.root).graph
        holder = {edge.target_id: edge.source_id for edge in graph.relations.values()
                  if edge.label == "contains" and edge.target_id.startswith("section:docs/faq.md:")}
        self.assertEqual({int(target.rsplit(":", 1)[1]): source.rsplit(":", 1)[-1] for target, source in holder.items()},
                         {1: "docs/faq.md", 2: "docs/faq.md", 3: "2", 4: "3", 5: "3", 6: "2", 7: "6", 8: "docs/faq.md"})

    def test_array_elements_of_data_files_are_records_with_their_values(self):
        self.write("data/deck.json", json.dumps({"name": "mindthief", "abilities": [
            {"name": "Frost Fang", "cardId": 7, "level": 1,
             "actions": [{"type": "attack", "value": 2, "subActions": [{"type": "range", "value": 3}]}]},
            {"name": "Mend", "cardId": 8, "actions": [{"type": "heal", "value": "x" * 50}]},
            {"level": 2, "health": 9}, {"name": "12", "level": 3}]}, indent=2))
        graph = build_graph(self.root)
        nodes = graph.graph.nodes
        records = {node.properties["name"]: node for node in nodes.values() if node.label == "data_record"}
        # Only an element the data names is a record; an unnamed one is part of the file.
        self.assertEqual(set(records), {"Frost Fang", "Mend"})
        card = records["Frost Fang"]
        self.assertEqual((card.id, card.properties["collection"]), ("record:data/deck.json:4", "abilities"))
        self.assertEqual(card.properties["facts"],
                         "name=Frost Fang; cardId=7; level=1; type=attack; type=range; value=2; value=3")
        self.assertEqual(records["Mend"].properties["facts"], "name=Mend; cardId=8; type=heal")  # a long value is prose
        # Keys are not nodes; the values outside the records are the file's own facts.
        self.assertFalse(any(node.label == "data_key" or node.id.startswith("symbol:data/") for node in nodes.values()))
        self.assertEqual(nodes["file:data/deck.json"].properties["facts"], "name=mindthief; name=12; level=2; level=3; health=9")
        contained = {edge.target_id for _, edge, _ in graph.graph.get_triplets()
                     if edge.label == "contains" and edge.source_id == "file:data/deck.json"}
        self.assertIn(card.id, contained)
        self.assertEqual(verify_graph(graph, self.root), [])

    def test_records_on_one_line_and_in_yaml(self):
        self.write("data/rows.json", '[{"name": "One"}, {"title": "Two"}, {"id": 3}, [4]]\n')
        self.write("flow.yml", "steps:\n  - name: Checkout\n    uses: actions/checkout@v4\n  - run: echo\n")
        graph = build_graph(self.root)
        nodes = graph.graph.nodes
        self.assertEqual(nodes["record:data/rows.json:1"].properties["name"], "One")
        self.assertEqual(nodes["record:data/rows.json:1:2"].properties["name"], "Two")
        self.assertNotIn("record:data/rows.json:1:3", nodes)
        self.assertEqual(nodes["file:data/rows.json"].properties["facts"], "id=3")
        self.assertEqual(nodes["record:flow.yml:2"].properties["facts"], "name=Checkout; uses=actions/checkout@v4")
        self.assertNotIn("record:flow.yml:4", nodes)
        self.assertEqual(nodes["file:flow.yml"].properties["facts"], "run=echo")
        self.assertEqual(verify_graph(graph, self.root), [])

    def test_yaml_blocks_at_end_of_file_stay_inside_the_file(self):
        self.write("ci.yml", "jobs:\n  build:\n    steps:\n      - name: Test\n        run: echo\n")
        graph = build_graph(self.root)
        self.assertEqual(graph.graph.nodes["record:ci.yml:4"].properties["end_line"], 5)
        self.assertEqual(verify_graph(graph, self.root), [])

    def test_exclude_patterns_skip_paths(self):
        graph = build_graph(self.root, exclude=[r"^data/"])
        self.assertNotIn("file:data/combat.json", graph.graph.nodes)
        self.assertIn("file:src/combat.py", graph.graph.nodes)

    def test_include_patterns_limit_paths_and_exclude_wins(self):
        graph = build_graph(self.root, include=[r"^(docs|src)/"], exclude=[r"\.py$"])
        paths = {node.properties["path"] for node in graph.graph.nodes.values()}
        self.assertTrue(paths)
        self.assertTrue(all(path.startswith("docs/") for path in paths), paths)
        self.assertEqual(verify_graph(graph, self.root), [])

    def test_kgraphignore_skips_paths_with_gitignore_syntax(self):
        self.write(".kgraphignore", "# generated data\n/data/\n*.py\n!src/keep.py\n")
        self.write("src/keep.py", "def kept():\n    pass\n")
        self.write("lib/data/inner.json", '{"inner": 1}\n')
        paths = {node.properties["path"] for node in build_graph(self.root).graph.nodes.values()}
        self.assertNotIn("data/combat.json", paths)
        self.assertNotIn("src/combat.py", paths)
        self.assertIn("src/keep.py", paths)
        self.assertIn("lib/data/inner.json", paths)  # a leading / anchors at the root
        self.assertIn("docs/rules.md", paths)

    def test_ignore_file_option_replaces_kgraphignore(self):
        self.write(".kgraphignore", "*.md\n")
        other = Path(self.root.parent) / "custom-ignore"
        other.write_text("data/\n", encoding="utf-8")
        paths = {node.properties["path"] for node in
                 build_graph(self.root, ignore_file=other).graph.nodes.values()}
        self.assertIn("docs/rules.md", paths)
        self.assertNotIn("data/combat.json", paths)

    def test_cli_rejects_invalid_regex(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            main([str(self.root), "--exclude", "("])

    def test_verify_detects_stale_evidence(self):
        graph = build_graph(self.root)
        self.assertEqual(verify_graph(graph, self.root), [])
        self.write("docs/rules.md", "# Battle\nInserted line.\nResolve combat damage with roll_dice.\n")
        self.assertTrue(any("not at docs/rules.md:2" in p for p in verify_graph(graph, self.root)))
        (self.root / "src" / "combat.py").unlink()
        self.assertTrue(any("src/combat.py is missing" in p for p in verify_graph(graph, self.root)))

    def test_verify_rejects_edges_whose_text_does_not_name_the_target(self):
        graph = build_graph(self.root)
        edge = next(edge for _, edge, _ in graph.graph.get_triplets() if edge.label == "mentions")
        edge.properties["text"] = "Battle"
        self.assertTrue(any("does not name the target" in p for p in verify_graph(graph, self.root)))

    def test_cli_verify_exit_status(self):
        output = self.root / "graph.json"
        with redirect_stdout(io.StringIO()):
            main([str(self.root), "--output", str(output)])
            main([str(self.root), "--output", str(output), "--verify"])
        self.write("src/combat.py", "\n\ndef roll_dice():\n    return 2\n")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main([str(self.root), "--output", str(output), "--verify"])
        self.assertEqual(raised.exception.code, 1)

    def test_many_sections_and_targets_scale_linearly(self):
        keys = ",\n".join(f'"rule_key_{n}": {n}' for n in range(3000))
        self.write("data/big.json", "{\n" + keys + "\n}\n")
        self.write("docs/big.md", "".join(f"# Section {n}\nApply rule_key_{n} now.\n" for n in range(1500)))
        started = time.perf_counter()
        graph = build_graph(self.root)
        self.assertLess(time.perf_counter() - started, 30)
        self.assertEqual(len([1 for props in self.mentions(graph).values()
                              if props.get("key", "").startswith("rule_key_")]), 1500)

    def test_qualified_names_link_members_even_when_the_member_name_is_ambiguous(self):
        for number in range(7):
            self.write(f"src/Rules{number}.cs", f"class Rules{number} {{ void Apply() {{}} }}\n")
        self.write("src/DamageRules.cs", "static class DamageRules {\n  static void Apply() {}\n}\n")
        self.write("data/scenario.json", '{"monster": {\n  "startingHexes": [1]\n}}\n')
        self.write("docs/plan.md", "# Plan\nCall `DamageRules.Apply` and read monster.startingHexes.\n"
                                   "See [x](DamageRules.Apply) and Other.Apply.\n")
        graph = build_graph(self.root)
        found = {target: props for (source, target), props in self.mentions(graph).items()
                 if source == "section:docs/plan.md:1"}
        self.assertEqual(found["symbol:src/DamageRules.cs:2:Apply"]["match"], "qualified")
        self.assertEqual(found["symbol:src/DamageRules.cs:2:Apply"]["text"], "DamageRules.Apply")
        self.assertEqual(found["file:data/scenario.json"]["text"], "monster.startingHexes")
        self.assertEqual(found["file:data/scenario.json"]["key"], "startingHexes")
        self.assertFalse(any(target.startswith("symbol:src/Rules") for target in found))
        self.assertEqual(verify_graph(graph, self.root), [])
        edge = next(edge for _, edge, _ in graph.graph.get_triplets()
                    if edge.properties.get("text") == "DamageRules.Apply")
        edge.properties["text"] = "Rules1.Apply"
        self.write("docs/plan.md", "# Plan\nCall `Rules1.Apply` and read monster.startingHexes.\n"
                                   "See [x](DamageRules.Apply) and Other.Apply.\n")
        self.assertTrue(any("does not name the target" in p for p in verify_graph(graph, self.root)))

    def test_assets_and_documents_have_their_own_node_types_and_categories(self):
        (self.root / "art").mkdir()
        (self.root / "art" / "Flame Demon.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0")
        self.write("docs/monsters.md", "# Monsters\n![Flame](../art/Flame%20Demon.png)\n")
        graph = build_graph(self.root)
        nodes = graph.graph.nodes
        asset = nodes["file:art/Flame%20Demon.png"]
        self.assertEqual((asset.label, asset.properties["category"], asset.properties["bytes"]), ("asset", "asset", 10))
        self.assertEqual(nodes["file:docs/monsters.md"].label, "document")
        self.assertEqual({nodes[i].properties["category"] for i in [
            "file:docs/monsters.md", "section:docs/monsters.md:1", "file:src/combat.py",
            "symbol:src/combat.py:1:roll_dice", "file:data/combat.json"]}, {"doc", "code", "data"})
        self.assertTrue(any(edge.label == "links_to" and edge.target_id == "file:art/Flame%20Demon.png"
                            for _, edge, _ in graph.graph.get_triplets()))
        self.assertEqual(verify_graph(graph, self.root), [])
        (self.root / "art" / "Flame Demon.png").unlink()
        self.assertTrue(any("art/Flame Demon.png is missing" in p for p in verify_graph(graph, self.root)))


    def build(self, **options):
        output = self.root / "out" / "graph.json"
        graph, report = generate(self.root, output, **options)
        save(graph, output, report.receipt)
        return output, report.receipt

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       check=True, capture_output=True)

    def test_receipt_records_options_and_gives_identical_bytes_for_the_same_files(self):
        self.write(".kgraphignore", "data/\n")
        output, receipt = self.build(exclude=["x$"], max_target_files=3)
        self.assertEqual((receipt["version"], receipt["files"]), (1, 2))
        self.assertEqual(receipt["options"], {
            "include": [], "exclude": ["x$"], "ignore_file": None, "ignore_sha": receipt["options"]["ignore_sha"],
            "max_target_files": 3, "include_weak": False})
        self.assertIsNotNone(receipt["options"]["ignore_sha"])
        self.assertIsNone(receipt["git"])  # not a Git repository
        first = output.read_bytes()
        self.build(exclude=["x$"], max_target_files=3)
        self.assertEqual(output.read_bytes(), first)
        self.assertEqual(load_receipt(output), receipt)
        # The graph file still loads as a LlamaIndex store, and the file it sits in is not scanned.
        self.assertIn("symbol:src/combat.py:1:roll_dice", SimplePropertyGraphStore.from_persist_path(str(output)).graph.nodes)
        paths = lambda found: [path for path, _ in found]  # noqa: E731
        self.assertNotIn("out/graph.json", paths(scanned_fingerprints(self.root, receipt["options"], output)))
        self.assertIn("out/graph.json", paths(scanned_fingerprints(self.root, receipt["options"])))

    def test_verify_receipt_notices_added_removed_and_edited_files(self):
        output, receipt = self.build()
        self.assertEqual(verify_receipt(receipt, self.root, output), [])
        self.assertEqual(verify_receipt({}, self.root), [])  # an older graph has nothing to compare
        self.write("docs/new.md", "# New\n")
        self.assertIn("rebuild it", verify_receipt(receipt, self.root, output)[0])
        (self.root / "docs" / "new.md").unlink()
        self.assertEqual(verify_receipt(receipt, self.root, output), [])
        self.write("src/combat.py", "def roll_dice():\n    return 3\n")
        self.assertEqual(len(verify_receipt(receipt, self.root, output)), 1)

    def test_verify_command_reports_files_changed_since_the_build(self):
        output, _ = self.build()
        with redirect_stdout(io.StringIO()):
            main([str(self.root), "--output", str(output), "--verify"])
        self.write("docs/new.md", "# New\n")
        with redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as raised:
            main([str(self.root), "--output", str(output), "--verify"])
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("files changed since the graph was built", errors.getvalue())

    def test_receipt_records_git_commit_and_whether_scanned_files_are_dirty(self):
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        head = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        self.assertEqual(self.build()[1]["git"], {"commit": head, "dirty": False})
        # The graph file and other unscanned files do not make the build dirty ...
        self.write("notes.bin", "x")
        self.assertEqual(self.build()[1]["git"]["dirty"], False)
        # ... an edited source file does.
        self.write("src/combat.py", "def roll_dice():\n    return 3\n")
        self.assertEqual(self.build()[1]["git"], {"commit": head, "dirty": True})

    def test_terms_defined_in_too_many_files_are_kept_in_the_receipt(self):
        for number in range(4):
            self.write(f"src/Rules{number}.cs", f"class Rules{number} {{ void Apply() {{}} }}\n")
            self.write(f"src/Other{number}.cs", f"class Other{number} {{ void Apply() {{}} }}\n")
        output, receipt = self.build(max_target_files=3)
        self.assertEqual(receipt["ambiguous"]["terms"]["apply"], {"symbol": 8})
        self.assertEqual(receipt["ambiguous"]["total"], len(receipt["ambiguous"]["terms"]))
        out = io.StringIO()
        with redirect_stdout(out):
            main([str(self.root), "--output", str(output), "--unresolved"])
        self.assertIn("apply: 8 symbol files", out.getvalue())
        with redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit):
            older = self.root / "older.json"
            older.write_text(json.dumps({"nodes": {}, "relations": {}, "triplets": []}), encoding="utf-8")
            main([str(self.root), "--output", str(older), "--unresolved"])
        self.assertIn("no build receipt", errors.getvalue())

    def test_unlinked_terms_can_be_saved_to_a_file(self):
        for number in range(4):
            self.write(f"src/Rules{number}.cs", f"class Rules{number} {{ void Apply() {{}} }}\n")
            self.write(f"src/Other{number}.cs", f"class Other{number} {{ void Apply() {{}} }}\n")
        output = self.root / "out" / "graph.json"
        named = self.root / "out" / "terms.txt"
        with redirect_stdout(io.StringIO()) as out:
            main([str(self.root), "--output", str(output), "--max-target-files", "3", "--unresolved-file", str(named)])
        self.assertIn("unlinked terms", out.getvalue())
        lines = named.read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines[0].startswith("#"))
        self.assertIn("apply  # 8 symbol files", lines)
        # With no path the file is unresolved-terms.txt in the current folder; --unresolved writes it too.
        self.assertEqual(main.__globals__["UNRESOLVED_FILE"], "unresolved-terms.txt")
        named.unlink()
        with redirect_stdout(io.StringIO()):
            main([str(self.root), "--output", str(output), "--unresolved", "--unresolved-file", str(named)])
        self.assertIn("apply  # 8 symbol files", named.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
