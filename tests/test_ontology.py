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
from k_graph.ontology import Ontology, is_test_path, main as ontology_main, node_type, partition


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

    def test_every_node_is_placed_once_and_ids_are_unique_per_domain(self):
        nodes = {}
        for top in ("a", "b"):
            for index in range(12):
                nodes[f"file:{top}/d{index}/x.md"] = node("document", f"{top}/d{index}/x.md")
        ontology = Ontology(nodes, domains=2, subdomains=3)
        self.assertEqual(set(ontology.placement), set(nodes))
        domains = [ontology.items[d] for d in ontology.roots]
        self.assertEqual(sorted(d["name"] for d in domains), ["a", "b"])
        # Both domains fold their small folders into an "other" of their own.
        others = [i for i in ontology.items.values() if i["level"] == "subdomain" and i["name"] == "other"]
        self.assertEqual(len(others), 2)
        self.assertEqual(sum(ontology.items[d]["count"] for d in ontology.roots), len(nodes))
        for item in ontology.items.values():
            if item["children"]:
                self.assertEqual(item["count"], sum(ontology.items[c]["count"] for c in item["children"]))


class OntologyCollisionTests(unittest.TestCase):
    def test_a_folder_named_other_is_not_merged_with_the_folded_group(self):
        nodes = {f"file:d{i}/f{j}.md": node("document", f"d{i}/f{j}.md") for i in range(15) for j in range(3)}
        nodes.update({f"file:other/f{j}.md": node("document", f"other/f{j}.md") for j in range(40)})
        ontology = Ontology(nodes)
        self.assertEqual(len(ontology.roots), len(set(ontology.roots)))
        self.assertEqual(sum(ontology.items[d]["count"] for d in ontology.roots), len(nodes))
        self.assertEqual(sorted(ontology.items[d]["name"] for d in ontology.roots).count("other"), 2)

    def test_items_are_grouped_by_parent_id_not_name(self):
        nodes = {f"file:{top}/x{i}/f{j}.md": node("document", f"{top}/x{i}/f{j}.md")
                 for top in ("a", "b") for i in range(3) for j in range(10)}
        index = GraphIndex.__new__(GraphIndex)
        index.nodes, index.edges = nodes, []
        index.categories = {node_id: "doc" for node_id in nodes}
        index.types = {node_id: "document" for node_id in nodes}
        index._ontology = Ontology(nodes, domains=2, subdomains=3)
        view = index.ontology_view("type")
        groups = {(n["group"], n["group_title"]) for n in view["nodes"]}
        self.assertEqual(len(groups), 6)  # x0..x2 in a and in b, kept apart
        self.assertEqual({title for _, title in groups}, {"x0", "x1", "x2"})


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
        self.assertEqual(set(names), {"docs", "src", "tests"})
        self.assertEqual(sum(n["count"] for n in domains["nodes"]), len(self.index.nodes))
        self.assertTrue(all(n["aggregate"] for n in domains["nodes"]))
        # docs mention src: one aggregated edge, counted
        link = next(l for l in domains["links"] if l["source"] == names["docs"]["id"])
        self.assertEqual(link["target"], names["src"]["id"])
        self.assertGreaterEqual(link["weight"], 2)
        subs = self.index.ontology_view("subdomain", names["src"]["id"])
        self.assertEqual({n["title"] for n in subs["nodes"]}, {"core", "ui"})
        self.assertEqual([c["name"] for c in subs["crumbs"]], ["src"])
        core = next(n for n in subs["nodes"] if n["title"] == "core")
        types = self.index.ontology_view("type", core["id"])
        self.assertIn("class", {n["title"] for n in types["nodes"]})
        entities = self.index.ontology_view("entity", core["id"])
        self.assertIn("symbol:src/core/DamageRules.cs:1:DamageRules", {n["id"] for n in entities["nodes"]})
        self.assertTrue(all(n["group"] == n["type"] for n in entities["nodes"]))
        # A scope at or below the level shown widens to its ancestor.
        widened = self.index.ontology_view("subdomain", core["id"])
        self.assertEqual(widened["scope"], names["src"]["id"])
        self.assertEqual(self.index.ontology_view("domain", core["id"])["scope"], None)
        with self.assertRaises(KeyError):
            self.index.ontology_view("entity", "domain:nope")
        with self.assertRaises(ValueError):
            self.index.ontology_view("planet")

    def test_category_filter_and_node_placement(self):
        docs_only = self.index.ontology_view("domain", categories={"doc"})
        self.assertEqual({n["title"] for n in docs_only["nodes"]}, {"docs"})
        node = self.index.node("symbol:src/core/DamageRules.cs:1:DamageRules")
        self.assertEqual([i["name"] for i in node["ontology"]], ["src", "core", "class"])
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
        self.assertIn("src (", out.getvalue())
        tree = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(tree["levels"], ["domain", "subdomain", "type", "entity"])
        entities = [e for d in tree["domains"] for s in d["children"] for t in s["children"] for e in t["entities"]]
        self.assertEqual(sorted(entities), sorted(self.index.nodes))


if __name__ == "__main__":
    unittest.main()
