import io
import json
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path

from k_graph.__main__ import main as generate_main
from k_graph.explore import GraphIndex, make_handler
from k_graph.ontology import (Ontology, brief, file_domain, is_test_path, main as ontology_main, node_type,
                              parse_rules, partition)


def node(label, path, **props):
    return {"label": label, "properties": {"path": path, "start_line": 1, "end_line": 1, **props}}


class OntologyUnitTests(unittest.TestCase):
    def test_types_come_from_labels_kinds_paths_and_extensions(self):
        self.assertEqual(node_type(node("symbol", "src/Rules.cs", kind="class")), "class")
        self.assertEqual(node_type(node("symbol", "src/Rules.cs", kind="method")), "method")
        self.assertEqual(node_type(node("symbol", "Gh.Core.Tests/RulesTests.cs", kind="method")), "test")
        self.assertEqual(node_type(node("symbol", "tests/test_rules.py", kind="class")), "test class")
        self.assertEqual(node_type(node("symbol", "src/old.py")), "symbol")  # graph without kinds
        self.assertEqual(node_type(node("file", "src/rules.py", category="code")), "code file")
        self.assertEqual(node_type(node("file", "data/a.json", category="data")), "data file")
        self.assertEqual(node_type(node("file", "src/rules_test.go", category="code")), "test file")
        self.assertEqual(node_type(node("file", ".github/workflows/ci.yml", category="data")), "workflow")
        self.assertEqual(node_type(node("data_key", "data/a.json")), "data key")
        self.assertEqual(node_type(node("section", "docs/a.md")), "section")
        self.assertEqual(node_type(node("asset", "art/Hero.PNG")), "image")
        self.assertEqual(node_type(node("asset", "art/rules.pdf")), "PDF")

    def test_domains_come_from_what_a_file_is_for(self):
        cases = {
            ("docs/rules.md", "doc"): "Documentation",
            ("tests/README.md", "doc"): "Documentation",
            ("src/Rules.cs", "code"): "Source code",
            ("Assets/Gh/Core.Tests/RulesTests.cs", "code"): "Tests",
            ("tests/fixtures/board.json", "data"): "Tests",
            ("data/scenarios/1.json", "data"): "Data",
            ("art/Hero.png", "asset"): "Assets",
            ("ProjectSettings/Tags.json", "data"): "Configuration",
            ("Packages/manifest.json", "data"): "Configuration",
            ("pyproject.toml", "data"): "Configuration",
            (".github/workflows/ci.yml", "data"): "Build, CI and tooling",
            ("tools/map/render.py", "code"): "Build, CI and tooling",
            ("Dockerfile", "code"): "Build, CI and tooling",
            ("tools/dev-setup/README.md", "doc"): "Documentation",
            ("vendor/lib/a.js", "code"): "Third-party",
            ("Assets/TextMesh Pro/Fonts/a.json", "data"): "Third-party",
        }
        for (path, category), domain in cases.items():
            self.assertEqual(file_domain(path, category), domain, path)

    def test_test_paths(self):
        for path in ("tests/a.py", "src/__tests__/a.ts", "Gh.Core.Tests/A.cs", "x/test_a.py", "a_test.go",
                     "web/a.spec.ts", "web/a.test.js", "src/RulesTests.cs"):
            self.assertTrue(is_test_path(path), path)
        for path in ("src/Contest.cs", "src/latest.py", "docs/testing-notes/x"[:-2] + ".md", "src/attest.py"):
            self.assertFalse(is_test_path(path), path)

    def test_partition_splits_the_largest_directory_and_skips_single_child_chains(self):
        files = {("src", "game", "core", f"f{i}.cs"): 1 for i in range(6)}
        files.update({("src", "game", "ui", f"f{i}.cs"): 1 for i in range(6)})
        files.update({("docs", "a.md"): 1, ("README.md",): 1})
        groups = {g.key: len(g.files) for g in partition(files, 4)}
        # src -> src/game (one child) -> core and ui
        self.assertEqual(groups, {"src/game/core": 6, "src/game/ui": 6, "docs": 1, "/*": 1})
        # A folder with fewer than twice the wanted number of files is not split.
        self.assertEqual({g.key for g in partition(files, 7)}, {"src/game", "docs", "/*"})

    def test_partition_folds_small_groups_into_other(self):
        files = {(f"d{i}", "a.txt"): 1 for i in range(12)}
        groups = partition(files, 4)
        self.assertEqual(len(groups), 4)
        self.assertEqual(sum(len(g.files) for g in groups), 12)
        self.assertEqual(len(partition({("a", "b", f"{i}"): 1 for i in range(3)}, 4)), 1)
        self.assertIn("other", [g.name for g in groups])

    def test_partition_splits_a_folder_that_holds_most_of_the_files(self):
        files = {("docs", part, f"f{i}.md"): 1 for part in ("design", "planning") for i in range(10)}
        files.update({(f"d{i}", "a.md"): 1 for i in range(4)})
        groups = {g.key for g in partition(files, 4)}
        self.assertIn("docs/design", groups)
        self.assertIn("docs/planning", groups)

    def test_every_node_is_placed_once_and_ids_are_unique_per_domain(self):
        nodes = {}
        for index in range(12):
            nodes[f"file:d{index}/x.md"] = node("document", f"d{index}/x.md", category="doc")
            nodes[f"file:d{index}/x.py"] = node("file", f"d{index}/x.py", category="code")
        ontology = Ontology(nodes, subdomains=3)
        self.assertEqual(set(ontology.placement), set(nodes))
        domains = [ontology.items[d] for d in ontology.roots]
        self.assertEqual(sorted(d["name"] for d in domains), ["Documentation", "Source code"])
        # Both domains fold their small folders into an "other" of their own.
        others = [i for i in ontology.items.values() if i["level"] == "subdomain" and i["name"] == "other"]
        self.assertEqual(len(others), 2)
        self.assertEqual(sum(ontology.items[d]["count"] for d in ontology.roots), len(nodes))
        for item in ontology.items.values():
            if item["children"]:
                self.assertEqual(item["count"], sum(ontology.items[c]["count"] for c in item["children"]))


class OntologyRulesTests(unittest.TestCase):
    def test_parse_rules(self):
        rules = parse_rules("# concepts\n\nRules engine > Combat: ^src/(combat|dice)/\nDesign: ^docs/ \n")
        self.assertEqual([(r.domain, r.subdomain, r.line) for r in rules],
                         [("Rules engine", "Combat", 3), ("Design", None, 4)])
        self.assertTrue(rules[0].pattern.search("src/dice/roll.py"))
        for bad in ("no colon here", ": ^src/", "Engine >: ^src/", "Engine:", "Engine: ([unclosed"):
            with self.assertRaises(ValueError, msg=bad) as raised:
                parse_rules("# ok\n" + bad)
            self.assertIn(":2:", str(raised.exception))

    def test_rules_name_domains_and_sub_domains_by_concept(self):
        nodes = {
            "file:src/combat/Attack.cs": node("file", "src/combat/Attack.cs", category="code"),
            "file:src/map/Hex.cs": node("file", "src/map/Hex.cs", category="code"),
            "file:tests/combat/AttackTests.cs": node("file", "tests/combat/AttackTests.cs", category="code"),
            "file:docs/rules/a.md": node("document", "docs/rules/a.md", category="doc"),
            "file:docs/rules/b.md": node("document", "docs/rules/b.md", category="doc"),
            "file:docs/plan.md": node("document", "docs/plan.md", category="doc"),
            "file:tools/x.py": node("file", "tools/x.py", category="code"),
        }
        rules = parse_rules("Engine > Combat: ^(src|tests)/combat/\nEngine: ^src/\nDesign: ^docs/rules/\n"
                            "Design > Plans: ^docs/plan")
        ontology = Ontology(nodes, rules=rules)
        place = {node_id: tuple(ontology.items[i]["name"] for i in p) for node_id, p in ontology.placement.items()}
        # The first matching rule wins: tests sit with the code of their concept, typed as tests.
        self.assertEqual(place["file:src/combat/Attack.cs"], ("Engine", "Combat", "code file"))
        self.assertEqual(place["file:tests/combat/AttackTests.cs"], ("Engine", "Combat", "test file"))
        # A rule without a sub-domain splits its files by folder, beside the named sub-domains.
        self.assertEqual(place["file:src/map/Hex.cs"], ("Engine", "src/map", "code file"))
        self.assertEqual(place["file:docs/rules/a.md"][:2], ("Design", "docs/rules"))
        self.assertEqual(place["file:docs/plan.md"][:2], ("Design", "Plans"))
        # Files no rule matches fall back to the automatic domains.
        self.assertEqual(place["file:tools/x.py"][0], "Build, CI and tooling")
        self.assertEqual(len(ontology.items), len({i["id"] for i in ontology.items.values()}))

    def test_index_reads_the_repositorys_rules_file(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "src").mkdir()
        (root / "src/dice.py").write_text("def roll():\n    pass\n", encoding="utf-8")
        graph = root / "graph.json"
        with redirect_stdout(io.StringIO()):
            generate_main([str(root), "--output", str(graph)])
        self.assertEqual(GraphIndex(graph, root).ontology_view("domain")["nodes"][0]["title"], "Source code")
        (root / ".kgraph-ontology").write_text("Randomness > Dice: ^src/dice\n", encoding="utf-8")
        index = GraphIndex(graph, root)
        self.assertEqual({n["title"] for n in index.ontology_view("domain")["nodes"]}, {"Randomness"})
        self.assertTrue(index.stats()["rules"].endswith(".kgraph-ontology"))
        other = root / "other-rules"
        other.write_text("Chance: ^src/\n", encoding="utf-8")
        self.assertEqual(GraphIndex(graph, root, other).ontology_view("domain")["nodes"][0]["title"], "Chance")
        other.write_text("broken line\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            GraphIndex(graph, root, other)

    def test_brief_lists_folders_with_types_and_names(self):
        nodes = {"symbol:src/core/a.cs:1:Dice": node("symbol", "src/core/a.cs", kind="class", name="Dice"),
                 "file:src/core/a.cs": node("file", "src/core/a.cs", category="code")}
        text = brief(nodes)
        self.assertIn("src/core/ (2): 1 class, 1 code file; Dice", text)


class OntologyCollisionTests(unittest.TestCase):
    def test_a_folder_named_other_is_not_merged_with_the_folded_group(self):
        nodes = {f"file:d{i}/f{j}.md": node("document", f"d{i}/f{j}.md") for i in range(15) for j in range(3)}
        nodes.update({f"file:other/f{j}.md": node("document", f"other/f{j}.md") for j in range(40)})
        ontology = Ontology(nodes)
        self.assertEqual(len(ontology.roots), 1)
        subs = ontology.items[ontology.roots[0]]["children"]
        self.assertEqual(len(subs), len(set(subs)))
        self.assertEqual(sum(ontology.items[s]["count"] for s in subs), len(nodes))
        self.assertEqual([ontology.items[s]["name"] for s in subs].count("other"), 2)

    def test_items_are_grouped_by_parent_id_not_name(self):
        nodes = {f"file:x{i}/f{j}.{ext}": node(label, f"x{i}/f{j}.{ext}", category=cat)
                 for ext, label, cat in (("md", "document", "doc"), ("py", "file", "code"))
                 for i in range(3) for j in range(10)}
        index = GraphIndex.__new__(GraphIndex)
        index.nodes, index.edges = nodes, []
        index.categories = {node_id: n["properties"]["category"] for node_id, n in nodes.items()}
        index.types = {node_id: node_type(n) for node_id, n in nodes.items()}
        index._ontology = Ontology(nodes, subdomains=3)
        view = index.ontology_view("type")
        groups = {(n["group"], n["group_title"]) for n in view["nodes"]}
        self.assertEqual(len(groups), 6)  # x0..x2 in each domain, kept apart
        self.assertEqual({title for _, title in groups}, {"x0", "x1", "x2"})
        self.assertEqual({n["outer_title"] for n in view["nodes"]}, {"Documentation", "Source code"})


class OntologyGraphTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        for folder in ("docs/design", "docs/planning", "src/core", "src/ui", "tests"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "docs/design/rules.md").write_text(
            "# Damage\nResolve damage with `DamageRules.Hurt`.\n", encoding="utf-8")
        (self.root / "docs/planning/plan.md").write_text("# Plan\nBuild the `HealthBar`.\n", encoding="utf-8")
        (self.root / "src/core/DamageRules.cs").write_text(
            "static class DamageRules {\n  static void Hurt() {}\n}\n", encoding="utf-8")
        (self.root / "src/core/dice.py").write_text(
            "class Dice:\n    def roll(self):\n        def inner():\n            pass\n\ndef helper():\n    pass\n",
            encoding="utf-8")
        (self.root / "src/ui/HealthBar.cs").write_text("class HealthBar {}\n", encoding="utf-8")
        (self.root / "tests/test_dice.py").write_text("def test_roll():\n    pass\n", encoding="utf-8")
        self.graph = Path(temp.name) / "graph.json"
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.root), "--output", str(self.graph)])
        self.index = GraphIndex(self.graph, self.root)

    def test_symbols_record_their_declaration_kind(self):
        kinds = {n["properties"]["name"]: n["properties"]["kind"]
                 for n in self.index.nodes.values() if n["label"] == "symbol"}
        self.assertEqual(kinds["DamageRules"], "class")
        self.assertEqual(kinds["Hurt"], "method")
        self.assertEqual(kinds["Dice"], "class")
        self.assertEqual(kinds["roll"], "method")  # a Python function inside a class
        self.assertEqual(kinds["helper"], "function")
        self.assertEqual(kinds["inner"], "function")  # inside a method, not directly in a class
        self.assertEqual(self.index.types["symbol:tests/test_dice.py:1:test_roll"], "test")

    def test_view_levels_scopes_and_aggregated_edges(self):
        domains = self.index.ontology_view("domain")
        names = {n["title"]: n for n in domains["nodes"]}
        self.assertEqual(set(names), {"Documentation", "Source code", "Tests"})
        self.assertEqual(sum(n["count"] for n in domains["nodes"]), len(self.index.nodes))
        self.assertTrue(all(n["aggregate"] for n in domains["nodes"]))
        # docs mention src: one aggregated edge, counted
        link = next(l for l in domains["links"] if l["source"] == names["Documentation"]["id"])
        self.assertEqual(link["target"], names["Source code"]["id"])
        self.assertGreaterEqual(link["weight"], 2)
        subs = self.index.ontology_view("subdomain", names["Source code"]["id"])
        self.assertEqual({n["title"] for n in subs["nodes"]}, {"core", "ui"})
        self.assertEqual([c["name"] for c in subs["crumbs"]], ["Source code"])
        self.assertEqual({n["group_title"] for n in subs["nodes"]}, {"Source code"})
        core = next(n for n in subs["nodes"] if n["title"] == "core")
        types = self.index.ontology_view("type", core["id"])
        self.assertIn("class", {n["title"] for n in types["nodes"]})
        entities = self.index.ontology_view("entity", core["id"])
        self.assertIn("symbol:src/core/DamageRules.cs:1:DamageRules", {n["id"] for n in entities["nodes"]})
        # Entities sit in their type's group, inside their sub-domain.
        self.assertTrue(all(n["group_title"] == n["type"] and n["outer"] == core["id"] for n in entities["nodes"]))
        # A scope at or below the level shown widens to its ancestor.
        widened = self.index.ontology_view("subdomain", core["id"])
        self.assertEqual(widened["scope"], names["Source code"]["id"])
        self.assertEqual(self.index.ontology_view("domain", core["id"])["scope"], None)
        with self.assertRaises(KeyError):
            self.index.ontology_view("entity", "domain:nope")
        with self.assertRaises(ValueError):
            self.index.ontology_view("planet")

    def test_category_filter_and_node_placement(self):
        docs_only = self.index.ontology_view("domain", categories={"doc"})
        self.assertEqual({n["title"] for n in docs_only["nodes"]}, {"Documentation"})
        node = self.index.node("symbol:src/core/DamageRules.cs:1:DamageRules")
        self.assertEqual([i["name"] for i in node["ontology"]], ["Source code", "core", "class"])
        self.assertEqual(node["type"], "class")

    def test_http_endpoint(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.index))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        data = json.load(urllib.request.urlopen(base + "/api/ontology?level=domain"))
        self.assertEqual(data["level"], "domain")
        scope = urllib.parse.quote(data["nodes"][0]["id"])
        data = json.load(urllib.request.urlopen(f"{base}/api/ontology?level=entity&scope={scope}&limit=2"))
        self.assertLessEqual(len(data["nodes"]), 2)
        for bad, status in (("level=entity&scope=domain:nope", 404), ("level=planet", 400)):
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(f"{base}/api/ontology?{bad}")
            self.assertEqual(raised.exception.code, status)
            raised.exception.close()

    def test_cli_prints_an_outline_and_writes_the_tree(self):
        output = self.graph.with_name("ontology.json")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            ontology_main([str(self.graph), "--output", str(output)])
        self.assertIn("Source code (", out.getvalue())
        tree = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(tree["levels"], ["domain", "subdomain", "type", "entity"])
        entities = [e for d in tree["domains"] for s in d["children"] for t in s["children"] for e in t["entities"]]
        self.assertEqual(sorted(entities), sorted(self.index.nodes))


if __name__ == "__main__":
    unittest.main()
