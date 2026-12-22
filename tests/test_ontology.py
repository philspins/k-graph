import io
import json
from collections import Counter, defaultdict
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

    def test_a_large_group_of_sections_is_split_by_the_headings_they_are_under(self):
        # A FAQ: a title, two chapters of questions, and a heading with nothing under it.
        nodes = {"section:faq:1": node("section", "docs/faq.md", title="FAQ")}
        edges = []
        for chapter, line, count in (("Player rules:", 10, 12), ("Monster turns", 100, 5)):
            nodes[f"section:faq:{line}"] = node("section", "docs/faq.md", title=chapter)
            edges.append({"label": "contains", "source_id": "section:faq:1", "target_id": f"section:faq:{line}"})
            for index in range(1, count + 1):
                nodes[f"section:faq:{line + index}"] = node("section", "docs/faq.md", title=f"Can I do {index}?")
                edges.append({"label": "contains", "source_id": f"section:faq:{line}",
                              "target_id": f"section:faq:{line + index}"})
        nodes["section:faq:200"] = node("section", "docs/faq.md", title="Errata")
        edges.append({"label": "contains", "source_id": "section:faq:1", "target_id": "section:faq:200"})
        rules = parse_rules("Rules > Rulebook: docs/\n")
        ontology = Ontology(nodes, rules=rules, edges=edges)
        named = lambda node_id: [ontology.items[item]["name"] for item in ontology.place(node_id)]  # noqa: E731
        self.assertEqual(named("section:faq:10"), ["Rules", "Rulebook", "Player rules"])  # with what is under it
        self.assertEqual(named("section:faq:15"), ["Rules", "Rulebook", "Player rules"])
        self.assertEqual(named("section:faq:103"), ["Rules", "Rulebook", "Monster turns"])
        self.assertEqual(named("section:faq:200"), ["Rules", "Rulebook", "Other"])  # too small for a group
        self.assertEqual(named("section:faq:1"), ["Rules", "Rulebook", "Other"])
        # Without the nesting (an older graph) the sections stay together; a rule still comes first.
        self.assertEqual(len(Ontology(nodes, rules=rules).place("section:faq:15")), 2)
        ruled = Ontology(nodes, rules=parse_rules("Rules > Rulebook: docs/\nsubject Doing @ Rules > Rulebook: ^can i do\n"),
                         edges=edges)
        self.assertEqual([ruled.items[item]["name"] for item in ruled.place("section:faq:15")[2:]],
                         ["Doing", "Player rules"])  # then a large one is split by headings

    def test_a_shared_concept_goes_where_most_of_its_holders_go(self):
        nodes, edges = {}, []
        for number in range(12):
            path = f"data/{'solo' if number < 9 else 'campaign'}/{number}.json"
            nodes[f"file:{path}"] = node("file", path, category="data", title=f"Crypt {number}")
            nodes[f"record:{path}:2"] = node("data_record", path, category="data", name=f"Room {number}")
        for name, holders in (("Solo", range(9)), ("Boss", range(12))):
            concept = f"concept:{name.lower()}"
            nodes[concept] = node("concept", "data/solo/0.json", category="data", name=name, kind="concept")
            edges += [{"label": "has_value", "source_id": f"file:data/{'solo' if n < 9 else 'campaign'}/{n}.json",
                       "target_id": concept} for n in holders]
        rules = parse_rules("Scenarios > Data: ^data/\nsubject Solo play @ Scenarios > Data: ^data/solo/|^Crypt [0-8]$|^Room [0-8]$\n"
                            "subject Campaign @ Scenarios > Data: ^Crypt|^Room\n")
        ontology = Ontology(nodes, rules=rules, edges=edges)
        named = lambda node_id: [ontology.items[item]["name"] for item in ontology.place(node_id)]  # noqa: E731
        self.assertEqual(named("concept:solo"), ["Scenarios", "Data", "Solo play"])
        self.assertEqual(named("concept:boss"), ["Scenarios", "Data", "Solo play"])  # 9 of its 12 holders
        self.assertEqual(node_type(nodes["concept:solo"]), "concept")
        # A rule that names the concept itself decides.
        ruled = Ontology(nodes, rules=parse_rules("Scenarios > Data: ^data/\nsubject Kinds @ Scenarios > Data: ^(Solo|Boss)$\n"
                                                  "subject Rest @ Scenarios > Data: .\n"), edges=edges)
        self.assertEqual(ruled.items[ruled.place("concept:solo")[-1]]["name"], "Kinds")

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
        # The first matching rule wins: tests sit with the code of their concept.
        self.assertEqual(place["file:src/combat/Attack.cs"], ("Engine", "Combat"))
        self.assertEqual(place["file:tests/combat/AttackTests.cs"], ("Engine", "Combat"))
        # What a node is, is not a level of the tree: it is counted to describe a sub-domain.
        combat = ontology.placement["file:src/combat/Attack.cs"][1]
        self.assertEqual(dict(ontology.kinds[combat]), {"code file": 1, "test file": 1})
        self.assertNotIn("type", {item["level"] for item in ontology.items.values()})
        # A rule without a sub-domain splits its files by folder, beside the named sub-domains.
        self.assertEqual(place["file:src/map/Hex.cs"], ("Engine", "src/map"))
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
        (root / ".kgraph-ontology").write_text("Old place: ^src/dice\n", encoding="utf-8")  # still read
        self.assertEqual({n["title"] for n in GraphIndex(graph, root).ontology_view("domain")["nodes"]}, {"Old place"})
        (root / ".k-graph").mkdir()
        (root / ".k-graph/.kgraph-ontology").write_text("Randomness > Dice: ^src/dice\n", encoding="utf-8")
        index = GraphIndex(graph, root)  # the one in .k-graph wins
        self.assertEqual({n["title"] for n in index.ontology_view("domain")["nodes"]}, {"Randomness"})
        self.assertTrue(index.stats()["rules"].replace("\\", "/").endswith(".k-graph/.kgraph-ontology"))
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
        index.nodes, index.edges, index.weights = nodes, [], Counter()
        index.categories = {node_id: n["properties"]["category"] for node_id, n in nodes.items()}
        index.types = {node_id: node_type(n) for node_id, n in nodes.items()}
        index.outgoing = defaultdict(list)
        index._ontology = Ontology(nodes, subdomains=3)
        view = index.ontology_view("entity")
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
        (self.root / "docs/planning/plan.md").write_text("# Plan\nBuild the `HealthBar`; `roll` with `helper`.\n",
                                                         encoding="utf-8")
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
        # Code no document refers to is not a node: it is a member of the type around it, or of its file.
        self.assertNotIn("inner", kinds)
        self.assertEqual(self.index.nodes["symbol:src/core/dice.py:2:roll"]["properties"]["members"], "inner")
        self.assertEqual(self.index.nodes["file:tests/test_dice.py"]["properties"]["members"], "test_roll")
        # A file implements its types; a type contains the code it holds that is a node.
        structure = {(e["source_id"], e["target_id"]): e["label"] for e in self.index.edges if e["label"] != "mentions"}
        self.assertEqual(structure["file:src/core/dice.py", "symbol:src/core/dice.py:1:Dice"], "implements")
        self.assertEqual(structure["symbol:src/core/dice.py:1:Dice", "symbol:src/core/dice.py:2:roll"], "contains")
        self.assertEqual(structure["file:src/core/dice.py", "symbol:src/core/dice.py:6:helper"], "contains")

    def test_view_levels_scopes_and_aggregated_edges(self):
        domains = self.index.ontology_view("domain")
        names = {n["title"]: n for n in domains["nodes"]}
        self.assertEqual(set(names), {"Documentation", "Source code", "Tests"})
        self.assertEqual(sum(n["count"] for n in domains["nodes"]),
                         len(self.index.nodes) - len(self.index.ontology.attached))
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
        # What its nodes are is described on the sub-domain, not made a level below it.
        self.assertEqual(dict(core["types"])["class"], 2)
        self.assertFalse(core["has_subjects"])
        self.assertEqual(self.index.ontology_view("subject", core["id"])["level"], "subdomain")
        entities = self.index.ontology_view("entity", core["id"])
        self.assertIn("symbol:src/core/DamageRules.cs:1:DamageRules", {n["id"] for n in entities["nodes"]})
        # Entities of a small sub-domain sit in its group, inside their domain.
        self.assertTrue(all(n["group"] == core["id"] and n["outer"] == names["Source code"]["id"]
                            for n in entities["nodes"]))
        # A code file that a type stands for is not shown: the type is.
        self.assertEqual({n["type"] for n in entities["nodes"]}, {"class", "method", "function"})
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
        self.assertEqual([i["name"] for i in node["ontology"]], ["Source code", "core"])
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
        self.assertEqual(tree["levels"], ["domain", "subdomain", "subject", "entity"])
        entities = [e for d in tree["domains"] for s in d["children"] for e in s["entities"]]
        # Code files that a type stands for are not entities of the tree.
        self.assertEqual(sorted(entities), sorted(set(self.index.nodes) - self.index.ontology.attached))
        self.assertIn("file:src/core/DamageRules.cs", self.index.ontology.attached)


class OntologySubjectTests(unittest.TestCase):
    """Sub-domains with many entities are split into subjects; small ones are not."""

    def sections(self, count=70):
        nodes = {}
        for number in range(count):
            path = "docs/rulebook/faq.md" if number < 50 else "docs/rulebook/03-round-overview.md"
            title = ("How does a long rest work?" if number % 3 == 0 else
                     "Can I attack an adjacent enemy?" if number % 3 == 1 else "What happens at setup?")
            nodes[f"section:{path}:{number}"] = node("section", path, category="doc", title=f"{title} {number}",
                                                     text=f"## {title}\nAnswer {number}.")
        nodes["file:docs/rulebook/faq.md"] = node("document", "docs/rulebook/faq.md", category="doc", title="FAQ")
        return nodes

    def names(self, ontology, node_id):
        return tuple(ontology.items[item]["name"] for item in ontology.place(node_id) or ())

    def test_a_large_sub_domain_is_split_by_the_file_its_entities_are_in(self):
        ontology = Ontology(self.sections())
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:0"),
                         ("Documentation", "docs/rulebook", "Faq"))
        self.assertEqual(self.names(ontology, "section:docs/rulebook/03-round-overview.md:60")[-1], "Round overview")
        # A document sits with its own sections: subjects are about content, not about kinds of node.
        self.assertEqual(self.names(ontology, "file:docs/rulebook/faq.md")[-1], "Faq")
        sub = ontology.items[ontology.placement["section:docs/rulebook/faq.md:0"][1]]
        self.assertEqual([ontology.items[c]["count"] for c in sub["children"]], [51, 20])
        self.assertEqual(sub["count"], 71)
        self.assertEqual(dict(ontology.kinds[sub["id"]]), {"section": 70, "document": 1})
        self.assertEqual({i["level"] for i in ontology.items.values()}, {"domain", "subdomain", "subject"})

    def test_an_asset_sits_with_the_document_that_shows_it(self):
        nodes = self.sections()
        shown = "file:docs/rulebook/images/turn-order.png"
        twice = "file:docs/rulebook/images/hand.png"
        loose = "file:docs/rulebook/images/unused.png"
        for image in (shown, twice, loose):
            nodes[image] = node("asset", image.removeprefix("file:"), category="asset")
        nodes["file:src/Unrelated.cs"] = node("file", "src/Unrelated.cs", category="code")
        link = lambda source, target, label="links_to": {  # noqa: E731
            "label": label, "source_id": source, "target_id": target, "properties": {}}
        faq, overview = "section:docs/rulebook/faq.md:{}", "section:docs/rulebook/03-round-overview.md:{}"
        edges = [link(overview.format(60), shown),
                 # Linked from both documents: it goes with the one that links to it most.
                 link(faq.format(1), twice), link(overview.format(61), twice), link(overview.format(62), twice),
                 # A containing folder and a missing node place nothing; a link from anywhere does.
                 link("file:src/Unrelated.cs", loose), link(faq.format(2), loose, "contains"),
                 link("section:gone.md:1", loose)]
        # Path rules decide the sub-domain; the link only chooses a subject inside it.
        book = "Game design > Rulebook: ^docs/rulebook/\n"
        ontology = Ontology(nodes, rules=parse_rules(book), edges=edges)
        self.assertEqual(self.names(ontology, shown), ("Game design", "Rulebook", "Round overview"))
        self.assertEqual(self.names(ontology, twice)[-1], "Round overview")
        self.assertEqual(self.names(ontology, loose), self.names(ontology, "file:src/Unrelated.cs"))
        # An image is not an entity of the tree itself: it is found where what shows it is.
        self.assertFalse({shown, twice, loose} & set(ontology.placement))
        self.assertEqual({shown, twice, loose}, ontology.attached)
        self.assertNotIn("Assets", {item["name"] for item in ontology.items.values()})
        # Without edges nothing shows it, so it has no place.
        self.assertEqual(self.names(Ontology(nodes, rules=parse_rules(book)), shown), ())
        # Under subject rules, and however deep they go, the image goes where its section goes.
        rules = parse_rules(book + "subject Resting: long rest\nsubject Combat: attack\n"
                            r"subject Combat > Late questions: enemy\? 6\d")
        ruled = Ontology(nodes, rules=rules, edges=edges)
        self.assertEqual(self.names(ruled, overview.format(61))[2:], ("Combat", "Late questions"))
        self.assertEqual(self.names(ruled, twice)[2:], ("Combat", "Late questions"))
        self.assertEqual(self.names(ruled, shown)[2:], self.names(ruled, overview.format(60))[2:])
        self.assertEqual(sum(ruled.items[c]["count"] for c in ruled.roots), len(nodes) - 3)  # not the images

    def test_small_sub_domains_have_no_subject_level(self):
        ontology = Ontology(self.sections(), subject_min=100)
        self.assertTrue(all(len(place) == 2 for place in ontology.placement.values()))
        self.assertEqual({i["level"] for i in ontology.items.values()}, {"domain", "subdomain"})

    def test_subject_rules_name_subjects_by_concept(self):
        rules = parse_rules("subject Resting: long rest|short rest\nsubject Combat: attack\n"
                            "Design: ^docs/\n")
        ontology = Ontology(self.sections(), rules=rules)
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:0")[-1], "Resting")
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:1")[-1], "Combat")
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:2")[-1], "Other")
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:0")[0], "Design")
        # The match is on the name or the start of the text, ignoring case.
        text_only = {"section:a:%d" % n: node("section", "docs/a.md", category="doc", title=f"Q{n}",
                                              text="Is a SUMMON hit?" if n % 2 else "other") for n in range(70)}
        found = Ontology(text_only, rules=parse_rules("subject Summons: summon"))
        self.assertEqual(self.names(found, "section:a:1")[-1], "Summons")

    def test_bad_subject_rules_are_reported(self):
        for bad in ("subject : x", "subject Combat:", "subject Combat: (", "subject Combat @ : x",
                    "subject Combat @ Design > : x"):
            with self.assertRaises(ValueError, msg=bad):
                parse_rules(bad)

    def test_subject_rules_can_be_limited_to_a_domain_or_sub_domain(self):
        rules = parse_rules("Design > Rulebook: ^docs/rulebook/\n"
                            "subject Resting @ Design > Rulebook: long rest\n"
                            "subject Combat @ Elsewhere: attack\n"
                            "subject Setup @ Design: setup\n")
        ontology = Ontology(self.sections(), rules=rules)
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:0")[-1], "Resting")
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:1")[-1], "Other")  # wrong domain
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:2")[-1], "Setup")
        self.assertEqual(parse_rules("subject A @ B > C: x")[0].subdomain, "C")

    def test_subjects_nest_as_deep_as_the_rules_go(self):
        rules = parse_rules("subject Faq > Resting: long rest\nsubject Faq > Resting > Long: work\\? (0|3)\\n\n"
                            "subject Faq > Combat: attack\n")
        nodes = self.sections()
        ontology = Ontology(nodes, rules=rules)
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:3")[-3:], ("Faq", "Resting", "Long"))
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:6")[-3:], ("Faq", "Resting", "Other"))
        self.assertEqual(self.names(ontology, "section:docs/rulebook/faq.md:1")[-2:], ("Faq", "Combat"))
        self.assertEqual(self.names(ontology, "section:docs/rulebook/03-round-overview.md:51")[-1], "Round overview")
        faq = ontology.items[ontology.placement["section:docs/rulebook/faq.md:3"][2]]
        self.assertEqual(faq["depth"], 2)
        self.assertEqual({ontology.items[c]["depth"] for c in faq["children"]}, {3})
        self.assertEqual(sum(ontology.items[c]["count"] for c in faq["children"]), faq["count"])
        self.assertEqual(len(ontology.members(faq["id"])), 51)  # 50 sections and their document
        leaf = ontology.placement["section:docs/rulebook/faq.md:3"][-1]
        self.assertEqual(ontology.items[leaf]["depth"], 4)
        self.assertEqual(ontology.ruled, {faq["id"], ontology.items[leaf]["parent"]})  # split by rules, not by file
        # Rules for a subject nothing is in do nothing; entities are never lost.
        again = Ontology(nodes, rules=parse_rules("subject Nope > Deeper: x"))
        self.assertEqual(set(again.placement), set(nodes))
        self.assertEqual(again.ruled, set())

    def cards(self):
        """Two classes' decks: each card a record with its values, and a key inside each card."""
        nodes = {}
        for deck in ("brute", "mindthief"):
            path = f"data/deck/{deck}.json"
            nodes[f"file:{path}"] = node("file", path, category="data")
            for number in range(40):
                does = ("type=attack; type=range", "type=attack", "type=heal", "type=move")[number % 4]
                record = f"record:{path}:{number}"
                nodes[record] = node("data_record", path, category="data", name=f"Card {number}", kind="record",
                                     collection="abilities", facts=f"level=1; {does}")
                nodes[f"symbol:{path}:{number}:type"] = node("data_key", path, category="data", name="type",
                                                             kind="key", record=record)
        return nodes

    def test_a_record_is_one_entity_and_the_keys_inside_it_are_its_values(self):
        nodes = self.cards()
        ontology = Ontology(nodes)
        self.assertEqual(len(ontology.placement), 82)  # 80 cards and 2 files
        self.assertEqual(len(ontology.parts), 80)  # the key inside each card
        key, card = "symbol:data/deck/brute.json:3:type", "record:data/deck/brute.json:3"
        self.assertNotIn(key, ontology.placement)
        self.assertEqual(ontology.place(key), ontology.placement[card])  # a value is where its record is
        self.assertIsNone(ontology.place("missing"))
        self.assertEqual(sum(ontology.items[root]["count"] for root in ontology.roots), 82)
        self.assertEqual(node_type(nodes[card]), "data record")
        self.assertEqual(self.names(ontology, card)[-1], "Brute")
        # A key whose record is not in the graph is an entity as before.
        nodes[key]["properties"]["record"] = "record:gone"
        self.assertIn(key, Ontology(nodes).placement)

    def test_records_are_grouped_by_their_values_the_same_way_in_every_subject(self):
        rules = parse_rules("subject * > Ranged attacks: type=attack\\b.*type=range\\b\n"
                            "subject * > Melee attacks: type=attack\\b\nsubject * > Healing: type=heal\\b\n")
        ontology = Ontology(self.cards(), rules=rules)
        self.assertEqual(self.names(ontology, "record:data/deck/brute.json:0")[-2:], ("Brute", "Ranged attacks"))
        self.assertEqual(self.names(ontology, "record:data/deck/mindthief.json:1")[-2:], ("Mindthief", "Melee attacks"))
        self.assertEqual(self.names(ontology, "record:data/deck/mindthief.json:2")[-2:], ("Mindthief", "Healing"))
        self.assertEqual(self.names(ontology, "record:data/deck/brute.json:3")[-2:], ("Brute", "Other"))
        self.assertEqual(sum(ontology.rule_hits[rule] for rule in rules), 60)
        # A line for one subject and a line for all of them work together: the first that matches wins.
        mixed = Ontology(self.cards(), rules=parse_rules(
            "subject Brute > Recovery: type=heal\\b\nsubject * > Healing: type=heal\\b\n"))
        self.assertEqual(self.names(mixed, "record:data/deck/brute.json:2")[-2:], ("Brute", "Recovery"))
        self.assertEqual(self.names(mixed, "record:data/deck/mindthief.json:2")[-2:], ("Mindthief", "Healing"))
        with self.assertRaises(ValueError):
            parse_rules("subject Brute > *: x")

    def test_each_item_previews_the_level_below_it(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        nodes = self.sections()
        nodes["section:docs/small.md:1"] = node("section", "docs/small.md", category="doc", title="Lonely")
        path = Path(temp.name) / "graph.json"
        path.write_text(json.dumps({"nodes": {k: {"name": k, **v, "embedding": None} for k, v in nodes.items()},
                                    "relations": {}, "triplets": []}), encoding="utf-8")
        index = GraphIndex(path, None, None)
        domains = index.ontology_view("domain")["nodes"]
        self.assertEqual(domains[0]["children"][0]["level"], "subdomain")
        areas = index.ontology_view("subdomain")["nodes"]
        big = max(areas, key=lambda n: n["count"])
        subjects = big["children"]  # the large sub-domain previews its subjects, biggest first
        self.assertEqual([(c["level"], c["name"], c["count"]) for c in subjects],
                         [("subject", "Faq", 51), ("subject", "Round overview", 20)])
        self.assertEqual(subjects[0]["has_subjects"], False)
        self.assertEqual(big["more"], 0)
        small = min(areas, key=lambda n: n["count"])  # a sub-domain with no subjects previews its entities
        self.assertEqual([c["level"] for c in small["children"]], ["entity"])
        self.assertEqual(small["children"][0]["name"], "Lonely")
        subs = index.ontology_view("subject", big["id"])["nodes"]
        self.assertTrue(all(n["children"][0]["level"] == "entity" for n in subs))
        self.assertEqual(len(subs[0]["children"]), 6)
        self.assertEqual(subs[0]["more"], 45)

    def test_explorer_navigates_nested_subjects(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        nodes = self.sections()
        path = Path(temp.name) / "graph.json"
        path.write_text(json.dumps({"nodes": {k: {"name": k, **v, "embedding": None} for k, v in nodes.items()},
                                    "relations": {}, "triplets": []}), encoding="utf-8")
        rules = Path(temp.name) / "rules"
        rules.write_text("subject Faq > Resting: long rest\n", encoding="utf-8")
        index = GraphIndex(path, None, rules)
        sub_id = next(i["id"] for i in index.ontology.items.values() if i["level"] == "subdomain")
        top = index.ontology_view("subject", sub_id)
        faq = next(n for n in top["nodes"] if n["title"] == "Faq")
        self.assertTrue(faq["has_subjects"])
        inner = index.ontology_view("subject", faq["id"])
        self.assertEqual({n["title"] for n in inner["nodes"]}, {"Resting", "Other"})
        self.assertEqual([c["level"] for c in inner["crumbs"]], ["domain", "subdomain", "subject"])
        resting = next(n for n in inner["nodes"] if n["title"] == "Resting")
        self.assertFalse(resting["has_subjects"])
        entities = index.ontology_view("entity", resting["id"])
        self.assertEqual({n["group_title"] for n in entities["nodes"]}, {"Resting"})
        self.assertEqual({n["outer_title"] for n in entities["nodes"]}, {"Faq"})
        # Shown from a leaf's entities, the subject level shows the leaf and its siblings.
        siblings = index.ontology_view("subject", resting["id"])
        self.assertEqual({n["title"] for n in siblings["nodes"]}, {"Resting", "Other"})

    def test_one_subject_is_no_split(self):
        nodes = {f"section:a:{n}": node("section", "docs/a.md", category="doc", title=f"Q{n}") for n in range(70)}
        ontology = Ontology(nodes)
        self.assertTrue(all(len(place) == 2 for place in ontology.placement.values()))

    def test_members_tree_and_brief_know_about_subjects(self):
        nodes = self.sections()
        ontology = Ontology(nodes, rules=parse_rules("subject Resting: long rest"))
        subject_id = ontology.placement["section:docs/rulebook/faq.md:0"][2]
        self.assertEqual(len(ontology.members(subject_id)), 24)
        tree = ontology.tree(entities=True)
        sub_node = tree[0]["children"][0]
        self.assertEqual([c["name"] for c in sub_node["children"]], ["Resting", "Other"])
        self.assertEqual(sum(len(c["entities"]) for c in sub_node["children"]), 71)
        text = brief(nodes)
        self.assertIn("subject Name: regex", text)
        self.assertIn("How does a long rest work?", text)
        self.assertNotIn("subject Name", brief({k: v for k, v in list(nodes.items())[:10]}))

    def test_explorer_opens_subjects_and_skips_them_for_small_sub_domains(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        nodes = self.sections()
        nodes["section:docs/small.md:1"] = node("section", "docs/small.md", category="doc", title="Lonely")
        path = Path(temp.name) / "graph.json"
        path.write_text(json.dumps({"nodes": {k: {"name": k, **v, "embedding": None} for k, v in nodes.items()},
                                    "relations": {}, "triplets": []}), encoding="utf-8")
        index = GraphIndex(path, None, None)
        top = index.ontology_view("subdomain")
        self.assertEqual({n["label"] for n in top["nodes"]}, {"subdomain"})
        rulebook = next(n for n in top["nodes"] if n["count"] == 71)
        self.assertTrue(rulebook["has_subjects"])
        subjects = index.ontology_view("subject", rulebook["id"])
        self.assertEqual({n["title"] for n in subjects["nodes"]}, {"Faq", "Round overview"})
        self.assertEqual([c["level"] for c in subjects["crumbs"]], ["domain", "subdomain"])
        faq = next(n for n in subjects["nodes"] if n["title"] == "Faq")
        entities = index.ontology_view("entity", faq["id"])
        self.assertEqual(len(entities["nodes"]), 51)
        self.assertEqual({n["group_title"] for n in entities["nodes"]}, {"Faq"})
        self.assertEqual({n["outer_title"] for n in entities["nodes"]}, {rulebook["title"]})
        # A node's placement is its domain and sub-domain, then its subject.
        self.assertEqual([i["level"] for i in index.node("section:docs/rulebook/faq.md:0")["ontology"]],
                         ["domain", "subdomain", "subject"])
        # Zooming out from the entities of a sub-domain with no subjects shows the sub-domains, not
        # an empty level.
        lonely = next(n for n in top["nodes"] if n["count"] == 1)
        self.assertFalse(lonely["has_subjects"])
        self.assertEqual(index.ontology_view("subject", lonely["id"])["level"], "subdomain")



if __name__ == "__main__":
    unittest.main()
