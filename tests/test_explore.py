import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path

from k_graph.__main__ import main as generate_main
from k_graph.explore import GraphIndex, make_handler


class ExplorerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        (self.root / "docs").mkdir(parents=True)
        (self.root / "src").mkdir()
        (self.root / "docs" / "rules.md").write_text(
            "# Battle\nResolve damage with `DamageRules`.\n", encoding="utf-8")
        (self.root / "src" / "DamageRules.cs").write_text(
            "static class DamageRules {\n  static void Hurt() {}\n}\n", encoding="utf-8")
        (Path(temp.name) / "secret.txt").write_text("secret\n", encoding="utf-8")
        (self.root / "art").mkdir()
        (self.root / "art" / "Hero.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (self.root / "art" / "Icon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
        (self.root / "docs" / "art.md").write_text("# Art\n![Hero](../art/Hero.png)\n", encoding="utf-8")
        self.graph = Path(temp.name) / "graph.json"
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.root), "--output", str(self.graph)])
        self.index = GraphIndex(self.graph, self.root)

    def test_reports_files_missing_from_the_repository(self):
        self.assertEqual(self.index.stats()["missing_files"], 0)
        other = self.root.parent / "other"
        other.mkdir()
        wrong = GraphIndex(self.graph, other)
        self.assertEqual(wrong.stats()["missing_files"], wrong.stats()["files"])
        self.assertGreater(wrong.stats()["files"], 0)

    def test_main_rejects_a_repository_that_is_not_a_directory(self):
        from contextlib import redirect_stderr
        from k_graph.explore import main as explore_main
        stderr = io.StringIO()
        with self.assertRaises(SystemExit) as raised, redirect_stderr(stderr):
            explore_main([str(self.graph), "--repository", str(self.root) + '"', "--no-browser"])
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("Remove the trailing backslash", stderr.getvalue())

    def test_search_ranks_exact_names_first_and_filters_by_label(self):
        results = self.index.search("damagerules")["results"]
        self.assertEqual(results[0]["id"], "symbol:src/DamageRules.cs:1:DamageRules")
        files = self.index.search("damage", label="file")["results"]
        self.assertEqual([r["id"] for r in files], ["file:src/DamageRules.cs"])

    def test_node_lists_edges_with_checked_evidence(self):
        node = self.index.node("symbol:src/DamageRules.cs:1:DamageRules")
        mention = next(e for e in node["incoming"] if e["label"] == "mentions")
        self.assertEqual(mention["node"]["id"], "section:docs/rules.md:1")
        self.assertEqual(mention["evidence"]["match"], "code")
        self.assertTrue(mention["evidence"]["verified"])
        (self.root / "docs" / "rules.md").write_text("# Battle\nChanged.\n", encoding="utf-8")
        stale = GraphIndex(self.graph, self.root).node("symbol:src/DamageRules.cs:1:DamageRules")
        self.assertFalse(next(e for e in stale["incoming"] if e["label"] == "mentions")["evidence"]["verified"])

    def test_source_is_limited_to_files_in_the_graph(self):
        source = self.index.source("src/DamageRules.cs", 2, 2, context=1)
        self.assertEqual((source["first"], source["lines"]),
                         (1, ["static class DamageRules {", "  static void Hurt() {}", "}"]))
        self.assertIsNone(self.index.source("../secret.txt", 1, 1))
        self.assertIsNone(GraphIndex(self.graph).source("src/DamageRules.cs", 1, 1))

    def test_overview_ranks_by_references_and_filters_by_category(self):
        overview = self.index.overview(limit=10)
        ids = [node["id"] for node in overview["nodes"]]
        self.assertEqual(ids[0], "section:docs/rules.md:1")  # two references
        self.assertNotIn("file:art/Icon.svg", ids)  # nothing references it
        # Images are not nodes of the graph view: they are shown with what links to them, on its details.
        self.assertNotIn("file:art/Hero.png", ids)
        assets = self.index.overview(categories={"asset"}, contains=True)
        self.assertEqual((assets["nodes"], assets["total"], assets["links"]), ([], 0, []))
        shown = [edge["node"] for edge in self.index.node("section:docs/art.md:1")["outgoing"]
                 if edge["label"] == "links_to"]
        self.assertEqual([(n["id"], n["attached"]) for n in shown], [("file:art/Hero.png", True)])
        # A neighbour says what it holds: a document and its sections.
        holder = next(edge["node"] for edge in self.index.node("section:docs/art.md:1")["incoming"]
                      if edge["label"] == "contains")
        self.assertGreaterEqual(holder["child_count"], 1)
        self.assertTrue(holder["children"])
        code = self.index.search("", categories={"code"})["results"]
        self.assertEqual({n["category"] for n in code}, {"code"})

    def test_raw_serves_only_image_assets_in_the_graph(self):
        self.assertEqual(self.index.raw("art/Hero.png"), (b"\x89PNG\r\n\x1a\nfake", "image/png"))
        self.assertIsNone(self.index.raw("src/DamageRules.cs"))
        self.assertIsNone(self.index.raw("../secret.txt"))
        self.assertIsNone(GraphIndex(self.graph).raw("art/Hero.png"))

    def test_http_endpoints(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.index))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with urllib.request.urlopen(base + "/") as response:
            self.assertIn(b"k-graph explorer", response.read())
            self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
        with urllib.request.urlopen(base + "/api/stats") as response:
            stats = json.load(response)
        self.assertEqual(stats["edge_labels"]["mentions"], 2)  # the file (by stem) and the class
        with urllib.request.urlopen(base + "/api/node?id=file%3Asrc%2FDamageRules.cs") as response:
            self.assertEqual(json.load(response)["title"], "DamageRules.cs")
        with urllib.request.urlopen(base + "/static/force-graph.min.js") as response:
            self.assertIn(b"force-graph", response.read(200))
        with urllib.request.urlopen(base + "/api/overview?categories=doc,code&limit=5") as response:
            self.assertEqual({n["category"] for n in json.load(response)["nodes"]}, {"doc", "code"})
        with urllib.request.urlopen(base + "/api/raw?path=art/Icon.svg") as response:
            self.assertEqual(response.headers["Content-Type"], "image/svg+xml")
            self.assertTrue(response.headers["Content-Security-Policy"].startswith("sandbox"))
        for path in ["/api/node?id=missing", "/api/source?path=../secret.txt&start=1", "/nope",
                     "/static/../explore.py", "/api/raw?path=src/DamageRules.cs"]:
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(base + path)
            self.assertEqual(raised.exception.code, 404)
            raised.exception.close()
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(base + "/api/source?path=src/DamageRules.cs&start=x")
        self.assertEqual(raised.exception.code, 400)
        raised.exception.close()


if __name__ == "__main__":
    unittest.main()
