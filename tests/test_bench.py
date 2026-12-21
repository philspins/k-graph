import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from k_graph import usage
from k_graph.__main__ import main as generate_main
from k_graph.bench import Bench, drift, main as bench_main
from k_graph.mcp_server import handle, main as mcp_main
from k_graph.memory import MemoryBank


class UsageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        (self.root / "docs").mkdir(parents=True)
        (self.root / "src").mkdir()
        (self.root / "docs" / "rules.md").write_text("# Battle\nResolve damage with `DamageRules`.\n", encoding="utf-8")
        (self.root / "src" / "DamageRules.cs").write_text("static class DamageRules {\n  static void Hurt() {}\n}\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.root), "--output", str(self.root / ".k-graph" / "knowledge-graph.json")])
        self.bank = MemoryBank(self.root)

    def call(self, name, **arguments):
        return handle(self.bank, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": name, "arguments": arguments}})

    def test_nothing_is_logged_unless_asked(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(usage.ENV, None)
            self.call("overview")
        self.assertFalse(usage.log_path(self.root).exists())

    def test_tool_calls_and_hook_runs_are_logged_without_their_content(self):
        with mock.patch.dict(os.environ, {usage.ENV: "1"}):
            self.call("overview")
            self.call("related", path="src/DamageRules.cs")
            self.call("node", ref="NoSuchThing")
            payload = json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": str(self.root),
                                  "prompt": "Why is `DamageRules` static? secret-token-123"}).encode()
            with mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(payload))), \
                    mock.patch("sys.stdout", mock.Mock(buffer=io.BytesIO())):
                mcp_main(["--hook"])
        records = usage.read(usage.log_path(self.root))
        self.assertEqual([(r["kind"], r["name"], r["ok"]) for r in records],
                         [("tool", "overview", True), ("tool", "related", True), ("tool", "node", False),
                          ("hook", "UserPromptSubmit", True)])
        self.assertTrue(all(r["chars"] > 0 and r["ms"] >= 0 for r in records))
        self.assertNotIn("secret-token-123", usage.log_path(self.root).read_text(encoding="utf-8"))
        summary = usage.summarize(records)
        self.assertIn("related", summary)
        self.assertIn("4 records; about", summary)
        out = io.StringIO()
        with redirect_stdout(out):
            mcp_main(["--repository", str(self.root), "--usage"])
        self.assertIn("UserPromptSubmit", out.getvalue())

    def test_an_unreadable_log_is_ignored_and_an_empty_one_explained(self):
        self.assertIn("No usage recorded", usage.summarize([]))
        log = usage.log_path(self.root)
        log.parent.mkdir(exist_ok=True)
        log.write_text('not json\n{"kind": "tool"}\n{"kind":"tool","name":"x","chars":8,"ms":1.0}\n', encoding="utf-8")
        self.assertEqual(len(usage.read(log)), 1)
        with mock.patch.dict(os.environ, {usage.ENV: "1"}), mock.patch.object(Path, "mkdir", side_effect=OSError):
            usage.record(self.root, "tool", "x", 1, 1.0)  # must not raise


class BenchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        (self.root / "docs").mkdir(parents=True)
        (self.root / "src").mkdir()
        (self.root / "docs" / "rules.md").write_text(
            "# Battle\nResolve damage with `DamageRules`.\n\n# Healing\nThe Healer restores health.\n", encoding="utf-8")
        (self.root / "src" / "DamageRules.cs").write_text("static class DamageRules {\n  static void Hurt() {}\n}\n", encoding="utf-8")
        (self.root / "src" / "Healer.cs").write_text("class Healer {\n}\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.root), "--output", str(self.root / ".k-graph" / "knowledge-graph.json")])

    def test_related_agrees_with_grep_on_a_small_repository(self):
        result = Bench(self.root, count=10).related_quality()
        self.assertEqual(result["files sampled"], 2)
        # DamageRules is written as code and linked. "Healer" is a lone word in prose, which is not
        # linked by default (--include-weak), so grep finds it and the graph does not.
        self.assertEqual((result["documents both find"], result["found only by the graph"],
                          result["found only by grep"]), (1, 0, 1))
        self.assertEqual(result["precision against grep"], 1.0)
        self.assertEqual(result["recall against grep"], 0.5)

    def test_hook_hits_by_how_the_name_is_written(self):
        prompts = self.root.parent / "prompts.txt"
        prompts.write_text("Why is `Healer` special?\nhello there\n", encoding="utf-8")
        result = Bench(self.root, count=10).hook_hits(prompts)
        self.assertEqual(result["names sampled"], 2)
        self.assertEqual(result["hook names the class in backticks"], 1.0)
        self.assertEqual(result["hook names the class as a path"], 1.0)
        self.assertEqual(result["hook names the class in plain words"], 0.0)
        self.assertEqual(result["your prompts that got any context"], "1 of 2")

    def test_latency_reports_payload_and_time_per_call(self):
        result = Bench(self.root, count=3).latency()
        self.assertEqual(sorted(result["by call"]), ["hook SessionStart", "hook UserPromptSubmit", "node", "overview",
                                                     "related", "search"])
        self.assertGreater(result["by call"]["overview"]["median tokens"], 0)
        self.assertGreaterEqual(result["graph load ms (cold, in this process)"], 0)

    def test_notes_notice_edits_and_deletions_but_not_moves(self):
        result = drift(20)
        self.assertEqual((result["edited"], result["edited and flagged changed"]), (5, 5))
        self.assertEqual((result["deleted"], result["deleted and flagged gone"]), (5, 5))
        self.assertEqual(result["moved and wrongly flagged"], 0)
        self.assertEqual(result["untouched and wrongly flagged"], 0)

    def test_command_line_prints_markdown_or_json(self):
        out = io.StringIO()
        with redirect_stdout(out):
            bench_main(["related", "--repository", str(self.root), "--samples", "5"])
        self.assertIn("### Does related find the documents grep finds?", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            bench_main(["latency", "--repository", str(self.root), "--samples", "2", "--format", "json"])
        self.assertIn("Payload and latency", json.loads(out.getvalue()))
        with self.assertRaises(SystemExit):
            bench_main(["related"])


if __name__ == "__main__":
    unittest.main()
