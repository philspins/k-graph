import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from k_graph.__main__ import main as generate_main
from k_graph.mcp_server import TOOLS, handle, hook, main as mcp_main, serve
from k_graph.memory import MemoryBank, MemoryBankError, candidate_terms


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        (self.root / "docs").mkdir(parents=True)
        (self.root / "src").mkdir()
        (self.root / "docs" / "rules.md").write_text(
            "# Battle\nResolve damage with `DamageRules`.\n\n# Healing\nSee [code](../src/DamageRules.cs).\n"
            "\n# Hurting\nCall `Hurt`.\n",
            encoding="utf-8")
        (self.root / "src" / "DamageRules.cs").write_text(
            "static class DamageRules {\n  static void Hurt() {}\n}\n", encoding="utf-8")
        self.graph = self.root / "docs" / "k-graph" / "knowledge-graph.json"
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.root), "--output", str(self.graph)])
        self.bank = MemoryBank(self.root)

    def test_finds_the_graph_and_resolves_references(self):
        self.assertEqual(self.bank.graph_path, self.graph.resolve())
        symbol = "symbol:src/DamageRules.cs:1:DamageRules"
        self.assertEqual(self.bank.resolve(symbol), symbol)
        self.assertEqual(self.bank.resolve("src/DamageRules.cs"), "file:src/DamageRules.cs")
        self.assertEqual(self.bank.resolve("src\\DamageRules.cs"), "file:src/DamageRules.cs")
        self.assertEqual(self.bank.resolve(str(self.root / "src" / "DamageRules.cs")), "file:src/DamageRules.cs")
        self.assertEqual(self.bank.resolve("src/DamageRules.cs:2"), "symbol:src/DamageRules.cs:2:Hurt")
        self.assertEqual(self.bank.resolve("damage_rules"), symbol)
        self.assertIsNone(self.bank.resolve("Nothing"))
        self.assertIsNone(self.bank.resolve(str(self.root.parent / "elsewhere.cs")))

    def test_missing_graph_says_how_to_build_one(self):
        bank = MemoryBank(self.root, graph=self.root / "none.json")
        with self.assertRaises(MemoryBankError) as raised:
            bank.overview()
        self.assertIn("rebuild", str(raised.exception))

    def test_overview_search_node_related_and_ontology(self):
        overview = self.bank.overview()
        self.assertIn("Knowledge graph of repo", overview)
        self.assertIn("docs (", overview)
        found = self.bank.search("damage rules")
        self.assertIn("DamageRules [class] src/DamageRules.cs:1-3", found.splitlines()[1])
        self.assertIn("Healing", self.bank.search("code", type="section"))
        self.assertIn("0 nodes", self.bank.search("damage", domain="nope"))
        node = self.bank.node("DamageRules")
        self.assertIn("Ontology: Source code › src\n", node)  # concepts only: no level for what the node is
        self.assertIn("static class DamageRules {", node)
        self.assertIn("“DamageRules” at docs/rules.md:2, code ✓", node)
        related = self.bank.related("src/DamageRules.cs")
        self.assertIn("- docs/rules.md", related)
        self.assertIn("Battle:1 — DamageRules", related)
        self.assertIn("Healing:4", related)
        self.assertIn("Refers to", self.bank.related("docs/rules.md"))
        self.assertIn("docs/", self.bank.related("docs").splitlines()[0])
        self.assertIn("id: domain:", self.bank.ontology())
        self.assertIn("[domain]", self.bank.ontology("Documentation"))
        docs = self.bank.ontology("docs")
        self.assertIn("[subdomain]", docs)
        self.assertIn("Most-referenced nodes in docs:", docs)  # a small sub-domain lists its entities
        self.assertRegex(self.bank.ontology("Documentation"), r"- docs \(\d+: \d+ section")  # and says what it holds
        with self.assertRaises(MemoryBankError):
            self.bank.ontology("nope")

    def test_ontology_follows_the_rules_file(self):
        self.assertIn("[domain]", self.bank.ontology("Documentation"))
        rules = self.root / ".k-graph" / ".kgraph-ontology"
        rules.parent.mkdir(exist_ok=True)
        rules.write_text("Combat rules: ^(docs|src)/\n", encoding="utf-8")
        self.assertIn("Combat rules (", self.bank.overview())
        rules.write_text("not a rule\n", encoding="utf-8")
        with self.assertRaises(MemoryBankError):
            self.bank.overview()

    def test_ontology_still_reads_a_rules_file_at_the_repository_root(self):
        (self.root / ".kgraph-ontology").write_text("Old place: ^(docs|src)/\n", encoding="utf-8")
        self.assertIn("Old place (", self.bank.overview())
        rules = self.root / ".k-graph" / ".kgraph-ontology"
        rules.parent.mkdir(exist_ok=True)
        rules.write_text("New place: ^(docs|src)/\n", encoding="utf-8")
        overview = self.bank.overview()  # the one in .k-graph wins, as soon as it is there
        self.assertIn("New place (", overview)
        self.assertNotIn("Old place (", overview)

    def test_notes_are_anchored_recalled_flagged_when_stale_and_forgotten(self):
        saved = self.bank.remember("Hurt never kills; death is checked by the caller.",
                                   about=["src/DamageRules.cs:2", "docs/rules.md"], tags=["Rules", " "])
        self.assertIn("Hurt at src/DamageRules.cs:2", saved)
        note_id = saved.split("[", 1)[1].split(",", 1)[0]
        stored = json.loads((self.root / ".k-graph" / "memory.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(stored["tags"], ["rules"])
        self.assertEqual(stored["about"][0], {"path": "src/DamageRules.cs", "label": "symbol", "line": 2, "name": "Hurt",
                                              "hash": self.bank.code_hash("src/DamageRules.cs", 2, 2)})
        self.assertNotIn("hash", stored["about"][1])  # a whole-file anchor only records that it exists
        self.assertIn(note_id, self.bank.recall("death caller"))
        self.assertIn(note_id, self.bank.recall(about="src/DamageRules.cs"))
        self.assertIn(note_id, self.bank.recall(about="src"))
        self.assertIn("No saved notes", self.bank.recall("unrelated words"))
        self.assertIn(note_id, self.bank.node("Hurt"))
        self.assertIn(note_id, self.bank.related("src/DamageRules.cs"))
        # The method moves down a line and the graph is rebuilt: the anchor follows by name.
        (self.root / "src" / "DamageRules.cs").write_text(
            "static class DamageRules {\n\n  static void Hurt() {}\n}\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.root), "--output", str(self.graph)])
        self.assertIn("Hurt at src/DamageRules.cs:3", self.bank.recall())
        self.assertNotIn("stale", self.bank.recall())
        self.assertNotIn("changed", self.bank.recall())
        # Renamed: the note is flagged.
        (self.root / "src" / "DamageRules.cs").write_text(
            "static class DamageRules {\n  static void Harm() {}\n}\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.root), "--output", str(self.graph)])
        self.assertIn("stale: no symbol by that name", self.bank.recall())
        self.assertIn("Forgot", self.bank.forget(note_id))
        self.assertIn("No saved notes", self.bank.recall())
        with self.assertRaises(MemoryBankError):
            self.bank.forget(note_id)

    def write_hurt(self, body):
        (self.root / "src" / "DamageRules.cs").write_text(
            f"static class DamageRules {{\n  static void Hurt() {{{body}}}\n}}\n", encoding="utf-8")
        self.bank.rebuild()

    def note_id(self, saved):
        return saved.split("[", 1)[1].split(",", 1)[0]

    def test_a_note_is_flagged_changed_when_its_code_is_edited_and_reaffirmed_once_checked(self):
        note_id = self.note_id(self.bank.remember("Hurt never kills.", about=["Hurt"]))
        self.assertEqual(self.bank.check_notes()[0], {"current": 1})
        # Re-indenting and moving the code do not change its hash.
        self.write_hurt("")
        self.assertEqual(self.bank.check_notes()[0], {"current": 1})
        self.write_hurt(" Die(); ")
        recalled = self.bank.recall()
        self.assertIn("changed since this note was saved", recalled)
        self.assertIn("call reaffirm", recalled)
        self.assertEqual(self.bank.check_notes(), ({"changed": 1}, [note_id]))
        self.assertIn(note_id, self.bank.drift_line())
        self.assertIn("1 notes need a look (1 changed)", self.bank.overview())
        self.assertIn("1 notes need a look (1 changed)", self.bank.session_context())
        before = (self.root / ".k-graph" / "memory.jsonl").read_text(encoding="utf-8")
        self.assertIn("re-stamped 1 anchor", self.bank.reaffirm(note_id))
        stored = json.loads((self.root / ".k-graph" / "memory.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(stored["text"], json.loads(before)["text"])
        self.assertIn("reaffirmed", stored)
        self.assertEqual(self.bank.check_notes()[0], {"current": 1})
        self.assertEqual(self.bank.drift_line(), "")
        self.assertNotIn("need a look", self.bank.session_context())
        self.assertIn("needed no re-stamping", self.bank.reaffirm(note_id))
        with self.assertRaises(MemoryBankError):
            self.bank.reaffirm("note-missing")

    def test_a_note_about_code_that_is_gone_cannot_be_reaffirmed(self):
        note_id = self.note_id(self.bank.remember("Hurt never kills.", about=["Hurt"]))
        (self.root / "src" / "DamageRules.cs").write_text("static class DamageRules {\n  static void Harm() {}\n}\n",
                                                          encoding="utf-8")
        self.bank.rebuild()
        self.assertEqual(self.bank.check_notes(), ({"gone": 1}, [note_id]))
        self.assertIn("Forget the note", self.bank.reaffirm(note_id))
        self.assertEqual(self.bank.check_notes()[0], {"gone": 1})

    def test_notes_saved_without_a_hash_are_unstamped_until_stamped(self):
        note_id = self.note_id(self.bank.remember("Hurt never kills.", about=["Hurt"]))
        notes = self.root / ".k-graph" / "memory.jsonl"
        legacy = json.loads(notes.read_text(encoding="utf-8"))
        del legacy["about"][0]["hash"]
        notes.write_text(json.dumps(legacy) + "\n" + '{"id": "hand-edited", "text": "broken"\n', encoding="utf-8")
        self.assertEqual(self.bank.check_notes(), ({"unstamped": 1}, []))
        self.assertNotIn("check before relying", self.bank.recall())
        self.assertEqual(self.bank.stamp(), "Stamped 1 notes.")
        self.assertEqual(self.bank.check_notes()[0], {"current": 1})
        self.assertEqual(self.bank.stamp(), "Stamped 0 notes.")
        self.assertIn("broken", notes.read_text(encoding="utf-8"))  # other lines are kept as they were
        # A note whose code changed after it was stamped is not stamped again by --stamp.
        self.write_hurt(" Die(); ")
        self.bank.stamp()
        self.assertEqual(self.bank.check_notes(), ({"changed": 1}, [note_id]))

    def test_reaffirm_tool_and_stamp_command(self):
        note_id = self.note_id(self.bank.remember("Hurt never kills.", about=["Hurt"]))
        self.write_hurt(" Die(); ")
        reply = handle(self.bank, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "reaffirm", "arguments": {"id": note_id}}})
        self.assertFalse(reply["result"]["isError"])
        self.assertIn("Reaffirmed", reply["result"]["content"][0]["text"])
        out = io.StringIO()
        with redirect_stdout(out):
            mcp_main(["--repository", str(self.root), "--stamp"])
        self.assertEqual(out.getvalue().strip(), "Stamped 0 notes.")

    def test_the_receipt_shows_where_the_graph_came_from_and_which_terms_were_not_linked(self):
        self.assertNotIn("receipt", self.bank.freshness_line())  # generated by this version: it has one
        older = json.loads(self.graph.read_text(encoding="utf-8"))
        del older["receipt"]
        self.graph.write_text(json.dumps(older), encoding="utf-8")
        self.assertIn("no build receipt: rebuild to add one", self.bank.freshness_line())
        for number in range(7):
            (self.root / "src" / f"Rules{number}.cs").write_text(
                f"class Rules{number} {{ void Apply() {{}} }}\n", encoding="utf-8")
        self.bank.rebuild()
        self.assertEqual(self.bank.unresolved("Apply"), {"symbol": 7})
        self.assertIn("1 terms are defined in too many files", self.bank.overview())
        # A method no document links to is not a node: its name finds the class that holds it.
        self.assertIn(self.bank.resolve("Apply"), {f"symbol:src/Rules{n}.cs:1:Rules{n}" for n in range(7)})
        self.assertIn("Not linked from documents", self.bank.search("apply"))
        self.assertNotIn("Not linked from documents", self.bank.search("hurt"))

    def test_the_receipt_commit_is_shown_and_compared_with_the_repository_head(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                           check=True, capture_output=True)

        git("init", "-q")
        git("add", "-A")
        git("commit", "-q", "-m", "first")
        self.bank.rebuild()
        line = self.bank.receipt_line()
        self.assertRegex(line, r"^built from commit [0-9a-f]{7}$")
        (self.root / "docs" / "extra.md").write_text("# Extra\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "second")
        self.assertRegex(self.bank.receipt_line(), r"^built from commit [0-9a-f]{7}; the repository is now at [0-9a-f]{7}$")

    def test_type_filter_ignores_case(self):
        (self.root / "art").mkdir()
        (self.root / "art" / "cover.pdf").write_bytes(b"%PDF")
        self.bank.rebuild()
        self.assertIn("cover.pdf [PDF]", self.bank.search("cover", type="pdf"))
        self.assertIn("cover.pdf [PDF]", self.bank.search("cover", type="PDF"))

    def test_strings_for_lists_paths_outside_and_notes_without_a_graph(self):
        saved = self.bank.remember("One anchor.", about="src/DamageRules.cs", tags="dice")
        self.assertIn("about: src/DamageRules.cs", saved)
        self.assertIn("tags: dice", saved)
        (self.root.parent / "outside.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(MemoryBankError):
            self.bank.remember("Escapes.", about=["../outside.txt"])
        self.assertIsNone(self.bank.relative("../outside.txt"))
        self.bank.remember("Named anchor.", about=["Hurt"])
        self.graph.unlink()
        self.assertIn("unverified: no graph", self.bank.recall())
        self.assertIn("Saved", self.bank.remember("Path only.", about=["src/DamageRules.cs"]))

    def test_forget_keeps_lines_it_cannot_parse(self):
        saved = self.bank.remember("Temporary.")
        note_id = saved.split("[", 1)[1].split(",", 1)[0]
        with (self.root / ".k-graph" / "memory.jsonl").open("a", encoding="utf-8") as file:
            file.write('{"id": "hand-edited", "text": "missing brace"\n')
        self.bank.forget(note_id)
        self.assertIn("missing brace", (self.root / ".k-graph" / "memory.jsonl").read_text(encoding="utf-8"))

    def test_remember_rejects_unknown_anchors_and_empty_text(self):
        with self.assertRaises(MemoryBankError):
            self.bank.remember("x", about=["NoSuchThing"])
        with self.assertRaises(MemoryBankError):
            self.bank.remember("   ")
        self.assertFalse((self.root / ".k-graph" / "memory.jsonl").exists())

    def test_freshness_reports_changed_files(self):
        self.assertNotIn("changed", self.bank.freshness_line())
        import os
        future = self.graph.stat().st_mtime + 60
        os.utime(self.root / "src" / "DamageRules.cs", (future, future))
        self.assertIn("1 files changed since (e.g. src/DamageRules.cs)", self.bank.freshness_line())

    def test_rebuild_regenerates_the_graph(self):
        (self.root / "src" / "Extra.cs").write_text("class Extra {}\n", encoding="utf-8")
        self.assertIn("Rebuilt", self.bank.rebuild())
        self.assertEqual(self.bank.resolve("src/Extra.cs"), "file:src/Extra.cs")

    def test_prompt_context_and_hooks(self):
        self.bank.remember("DamageRules is static on purpose.", about=["DamageRules"])
        self.assertEqual(candidate_terms("Fix `damage rules` in src/DamageRules.cs, and roll_dice. Then"),
                         ["damage rules", "src/DamageRules.cs", "roll_dice"])
        text = hook(self.bank, {"hook_event_name": "UserPromptSubmit", "prompt": "Why is `DamageRules` static?"})
        self.assertIn("DamageRules [class]", text)
        self.assertIn("described in docs/rules.md", text)
        self.assertIn("static on purpose", text)
        self.assertEqual(hook(self.bank, {"hook_event_name": "UserPromptSubmit", "prompt": "hello there"}), "")
        self.assertIn("1 saved notes", hook(self.bank, {"hook_event_name": "SessionStart"}))
        self.assertEqual(hook(self.bank, {"hook_event_name": "Stop"}), "")

    def test_hook_command_reads_the_event_and_never_fails(self):
        payload = json.dumps({"hook_event_name": "SessionStart", "cwd": str(self.root)}).encode()
        out = io.BytesIO()
        with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(payload))), \
                mock.patch("sys.stdout", io.TextIOWrapper(out)):
            mcp_main(["--hook"])
            self.assertIn(b"k-graph memory for repo", out.getvalue())
        bad = json.dumps({"hook_event_name": "SessionStart", "cwd": str(self.root / "missing")}).encode()
        out = io.BytesIO()
        with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(bad))), \
                mock.patch("sys.stdout", io.TextIOWrapper(out)), mock.patch("sys.stderr", io.StringIO()):
            mcp_main(["--hook"])
            self.assertEqual(out.getvalue(), b"")
        for odd in (b"[1]", b"not json"):
            out = io.BytesIO()
            with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(odd))), \
                    mock.patch("sys.stdout", io.TextIOWrapper(out)), mock.patch("sys.stderr", io.StringIO()):
                mcp_main(["--hook"])  # returns normally (exit 0) instead of raising
                self.assertEqual(out.getvalue(), b"")


class McpProtocolTests(MemoryTests.__base__):
    def setUp(self):
        MemoryTests.setUp(self)

    def call(self, ident, method, params=None):
        message = {"jsonrpc": "2.0", "id": ident, "method": method}
        if params is not None:
            message["params"] = params
        return handle(self.bank, message)

    def test_initialize_list_and_call(self):
        init = self.call(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("related", init["result"]["instructions"])
        self.assertEqual(self.call(1, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"],
                         "2025-11-25")
        self.assertIsNone(handle(self.bank, {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        tools = self.call(2, "tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], [t["name"] for t in TOOLS])
        self.assertTrue(next(t for t in tools if t["name"] == "search")["annotations"]["readOnlyHint"])
        self.assertTrue(next(t for t in tools if t["name"] == "forget")["annotations"]["destructiveHint"])
        found = self.call(3, "tools/call", {"name": "search", "arguments": {"query": "DamageRules"}})["result"]
        self.assertFalse(found["isError"])
        self.assertIn("DamageRules [class]", found["content"][0]["text"])
        failed = self.call(4, "tools/call", {"name": "node", "arguments": {"ref": "Nothing"}})["result"]
        self.assertTrue(failed["isError"])
        self.assertIn("search", failed["content"][0]["text"])
        missing_argument = self.call(5, "tools/call", {"name": "node", "arguments": {}})["result"]
        self.assertTrue(missing_argument["isError"])
        self.assertEqual(self.call(6, "tools/call", {"name": "nope"})["error"]["code"], -32602)
        self.assertEqual(self.call(7, "nope")["error"]["code"], -32601)
        self.assertEqual(self.call(8, "ping")["result"], {})
        self.assertEqual(handle(self.bank, {"id": 9})["error"]["code"], -32600)
        self.assertEqual(self.call(10, "tools/call", "abc")["error"]["code"], -32602)
        self.assertEqual(self.call(11, "tools/call", {"name": ["x"]})["error"]["code"], -32602)
        self.assertEqual(self.call(12, "tools/call", {"name": "node", "arguments": [1]})["error"]["code"], -32602)

    def test_serve_reads_and_writes_one_message_per_line(self):
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "",
            "not json",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": "remember", "arguments": {"text": "Ünïcode note ✓", "about": ["DamageRules"]}}}),
        ]
        out = io.BytesIO()
        with mock.patch("k_graph.mcp_server.handle", side_effect=[*map(lambda m: handle(self.bank, m), [
                json.loads(lines[0]), json.loads(lines[1])]), RuntimeError("boom"), handle(self.bank, json.loads(lines[4]))]), \
                mock.patch("sys.stderr", io.StringIO()):
            serve(self.bank, io.BytesIO("\n".join(lines[:4] + [lines[0].replace('"id": 1', '"id": 3'), lines[4]]).encode("utf-8") + b"\n"), out)
        responses = [json.loads(line) for line in out.getvalue().decode("utf-8").splitlines()]
        # An exception inside one request is an error response; the server keeps going.
        self.assertEqual([r.get("id") for r in responses], [1, None, 3, 2])
        self.assertEqual(responses[2]["error"]["code"], -32603)
        self.assertEqual(responses[1]["error"]["code"], -32700)
        self.assertIn("Ünïcode note ✓", responses[3]["result"]["content"][0]["text"])
        self.assertNotIn(b"\r\n", out.getvalue())


if __name__ == "__main__":
    unittest.main()
