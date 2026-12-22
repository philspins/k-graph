import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from k_graph import install
from k_graph.__main__ import main as generate_main
from k_graph.install import BLOCK_END, BLOCK_START, SKILLS, InstallError, doctor, plan_install, run
from k_graph.mcp_server import main as mcp_main


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo, self.home = self.base / "repo", self.base / "home"
        (self.repo / "docs").mkdir(parents=True)
        self.home.mkdir()
        (self.repo / "docs" / "rules.md").write_text("# Battle\nSee `Hurt`.\n", encoding="utf-8")
        (self.repo / "Hurt.cs").write_text("class Hurt {}\n", encoding="utf-8")
        self.lines = []

    def go(self, command="install", scope="project", **options):
        options = {"yes": True, "dry_run": False, **options}
        return run(command, self.repo, self.home, scope, out=self.lines.append, confirm=lambda question: False, **options)

    def read(self, relative):
        return (self.repo / relative).read_text(encoding="utf-8")

    def test_install_writes_the_server_hooks_skills_and_instructions(self):
        self.assertEqual(self.go(), 0)
        server = json.loads(self.read(".mcp.json"))["mcpServers"]["k-graph"]
        # Windows spells the extension as PATHEXT does (.EXE) when the command is found on PATH.
        self.assertTrue(server["command"].lower().endswith(("k-graph-mcp", "k-graph-mcp.exe")))
        hooks = json.loads(self.read(".claude/settings.local.json"))["hooks"]
        self.assertEqual(sorted(hooks), ["SessionStart", "UserPromptSubmit"])
        self.assertIn("--hook", hooks["SessionStart"][0]["hooks"][0]["command"])
        for name in SKILLS:
            self.assertIn(f"name: {name}", self.read(f".claude/skills/{name}/SKILL.md"))
        self.assertIn(BLOCK_START, self.read("CLAUDE.md"))
        self.assertTrue(any("create" in line and ".mcp.json" in line for line in self.lines))

    def test_install_merges_with_existing_files_and_is_idempotent(self):
        (self.repo / ".claude").mkdir()
        (self.repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        (self.repo / ".claude" / "settings.local.json").write_text(json.dumps({
            "permissions": {"allow": ["Bash(ls)"]},
            "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}), encoding="utf-8")
        (self.repo / "CLAUDE.md").write_text("# Project\n\nBe careful.\n", encoding="utf-8")
        self.go()
        self.assertEqual(list(json.loads(self.read(".mcp.json"))["mcpServers"]), ["other", "k-graph"])
        settings = json.loads(self.read(".claude/settings.local.json"))
        self.assertEqual(settings["permissions"], {"allow": ["Bash(ls)"]})
        self.assertEqual([h["hooks"][0]["command"] for h in settings["hooks"]["SessionStart"]][0], "echo hi")
        self.assertEqual(len(settings["hooks"]["SessionStart"]), 2)
        self.assertTrue(self.read("CLAUDE.md").startswith("# Project\n\nBe careful.\n\n" + BLOCK_START))
        before = {path: path.read_text(encoding="utf-8") for path in self.repo.rglob("*") if path.is_file()}
        self.lines.clear()
        self.go()
        self.assertEqual(self.lines, ["Nothing to change: already set up."])
        self.assertEqual({path: path.read_text(encoding="utf-8") for path in self.repo.rglob("*") if path.is_file()}, before)

    def test_dry_run_and_declining_write_nothing(self):
        self.assertEqual(self.go(dry_run=True), 0)
        self.assertIn("Dry run: nothing was written.", self.lines)
        self.assertEqual(self.go(yes=False), 1)  # confirm() says no
        self.assertFalse((self.repo / ".mcp.json").exists())
        self.assertFalse((self.repo / ".claude").exists())

    def test_uninstall_removes_only_what_install_added(self):
        (self.repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        (self.repo / "CLAUDE.md").write_text("# Project\n\nBe careful.\n", encoding="utf-8")
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.local.json").write_text(json.dumps({
            "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}), encoding="utf-8")
        self.go()
        self.go("uninstall")
        self.assertEqual(json.loads(self.read(".mcp.json")), {"mcpServers": {"other": {"command": "x"}}})
        self.assertEqual(json.loads(self.read(".claude/settings.local.json")),
                         {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}})
        self.assertEqual(self.read("CLAUDE.md"), "# Project\n\nBe careful.\n")
        self.assertFalse((self.repo / ".claude" / "skills").exists())
        # Where install created everything, uninstall leaves no files behind.
        other = self.base / "fresh"
        other.mkdir()
        run("install", other, self.home, "project", True, False, self.lines.append, None)
        run("uninstall", other, self.home, "project", True, False, self.lines.append, None)
        self.assertEqual([p for p in other.rglob("*") if p.is_file()], [])

    def test_global_install_uses_the_home_folder_and_leaves_the_repository_alone(self):
        self.go(scope="global")
        self.assertTrue((self.home / ".claude" / "settings.json").is_file())
        self.assertTrue((self.home / ".claude" / "skills" / "kgraph-memory" / "SKILL.md").is_file())
        self.assertIn(BLOCK_START, (self.home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertEqual(list(self.repo.glob(".*")), [])
        self.assertTrue(any("claude mcp add --scope user" in line for line in self.lines))

    def test_invalid_settings_are_not_touched(self):
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.local.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(InstallError):
            plan_install(self.repo, self.home, "project")
        self.assertEqual(self.read(".claude/settings.local.json"), "{not json")

    def test_command_line_dispatch_and_the_need_for_confirmation(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), mock.patch.object(install.Path, "home", return_value=self.home), \
                mock.patch.object(sys, "stdin", io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                mcp_main(["install", "--repository", str(self.repo)])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("pass --yes", err.getvalue())
        with redirect_stdout(io.StringIO()), mock.patch.object(install.Path, "home", return_value=self.home):
            with self.assertRaises(SystemExit) as raised:
                mcp_main(["install", "--repository", str(self.repo), "--yes"])
        self.assertEqual(raised.exception.code, 0)
        self.assertTrue((self.repo / ".mcp.json").is_file())

    def test_doctor_reports_each_part_and_runs_the_hook(self):
        results = doctor(self.repo, self.home)
        self.assertEqual(results[0][0], "FAIL")  # no graph yet
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.repo), "--output", str(self.repo / "knowledge-graph.json")])
        command = f'"{sys.executable}" -m k_graph.mcp_server --hook'
        (self.repo / ".claude").mkdir()
        hook = [{"hooks": [{"type": "command", "command": command}]}]
        (self.repo / ".claude" / "settings.local.json").write_text(
            json.dumps({"hooks": {"SessionStart": hook, "UserPromptSubmit": hook}}), encoding="utf-8")
        results = doctor(self.repo, self.home)
        messages = " | ".join(f"{s}: {m}" for s, m in results)
        self.assertNotIn("FAIL", [s for s, _ in results], messages)
        self.assertIn("ok: the SessionStart hook runs and prints: k-graph memory for repo", messages)
        self.assertIn("warn: the k-graph server is not in .mcp.json", messages)
        self.assertIn("warn: skills not installed", messages)
        self.go()  # now everything is in place
        warnings = [m for s, m in doctor(self.repo, self.home) if s != "ok"]
        self.assertEqual([m for m in warnings if "hook" in m or ".mcp.json" in m or "skills" in m], [])
        # A broken hook command fails.
        (self.repo / ".claude" / "settings.local.json").write_text(json.dumps({"hooks": {"SessionStart": [
            {"hooks": [{"type": "command", "command": f'"{sys.executable}" -c "import sys; sys.exit(3)" k-graph-mcp'}]}]}}),
            encoding="utf-8")
        self.assertIn("FAIL", [s for s, m in doctor(self.repo, self.home) if "SessionStart hook exited 3" in m])

    def test_doctor_reports_drift_and_unreadable_notes(self):
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.repo), "--output", str(self.repo / "knowledge-graph.json")])
        from k_graph.memory import MemoryBank

        bank = MemoryBank(self.repo)
        bank.remember("Hurt is cheap.", about=["Hurt"])
        (self.repo / "Hurt.cs").write_text("class Hurt { int x; }\n", encoding="utf-8")
        bank.rebuild()
        with (self.repo / ".k-graph" / "memory.jsonl").open("a", encoding="utf-8") as file:
            file.write("not a note\n")
        text = " | ".join(f"{s}: {m}" for s, m in doctor(self.repo, self.home))
        self.assertIn("warn: 1 of 1 notes need a look", text)
        self.assertIn("warn: 1 lines of memory.jsonl cannot be read", text)


if __name__ == "__main__":
    unittest.main()
