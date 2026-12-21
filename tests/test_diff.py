import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from k_graph.__main__ import main as generate_main
from k_graph.diff import DiffError, compare, load_graph, load_graph_at, main, node_keys


class DiffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        for folder in ("docs", "src"):
            (self.root / folder).mkdir(parents=True)
        self.write("docs/rules.md", "# Battle\nResolve damage with `DamageRules`.\n\n# Healing\nThe `Healer` restores health.\n")
        self.write("src/DamageRules.cs", "static class DamageRules {\n  static void Hurt() {}\n}\n")
        self.write("src/Healer.cs", "class Healer {\n}\n")
        self.old = self.root.parent / "old.json"  # outside the repository, so it is not scanned
        self.new = self.root.parent / "new.json"
        self.generate(self.old)

    def write(self, relative, text):
        (self.root / relative).write_text(text, encoding="utf-8")

    def generate(self, output, *options):
        with redirect_stdout(io.StringIO()):
            generate_main([str(self.root), "--output", str(output), *options])

    def run_diff(self, *args):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with redirect_stdout(out), redirect_stderr(err):
            try:
                main([*map(str, args)])
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def change(self):
        """Delete Healer, stop documenting DamageRules, add an undocumented type, and push code down a line."""
        (self.root / "src" / "Healer.cs").unlink()
        self.write("docs/rules.md", "# Battle\nResolve damage in the engine.\n\n# Healing\nThe `Healer` restores health.\n")
        self.write("src/DamageRules.cs", "\nstatic class DamageRules {\n  static void Hurt() {}\n}\n")
        self.write("src/Newcomer.cs", "class Newcomer {\n}\n")
        self.generate(self.new)

    def test_identical_graphs_have_no_findings(self):
        self.generate(self.new)
        result = compare(load_graph(self.old), load_graph(self.new))
        self.assertEqual(result["nodes"], {"added": {}, "removed": {}})
        self.assertEqual(result["links"], {"added": 0, "removed": 0})
        self.assertEqual([result[k] for k in ("orphaned-links", "lost-documentation", "undocumented-new")], [[], [], []])
        code, out, _ = self.run_diff(self.old, self.new, "--fail-on", "orphaned-links")
        self.assertEqual(code, 0)
        self.assertIn("No orphaned links", out)

    def test_moving_code_down_a_line_is_not_a_change(self):
        self.write("src/DamageRules.cs", "\n\nstatic class DamageRules {\n  static void Hurt() {}\n}\n")
        self.generate(self.new)
        result = compare(load_graph(self.old), load_graph(self.new))
        self.assertEqual(result["nodes"], {"added": {}, "removed": {}})
        self.assertEqual(result["links"], {"added": 0, "removed": 0})

    def test_reports_orphaned_links_lost_documentation_and_undocumented_types(self):
        self.change()
        result = compare(load_graph(self.old), load_graph(self.new))
        self.assertEqual(result["nodes"]["added"], {"code file": 1, "class": 1})
        self.assertEqual(result["nodes"]["removed"], {"code file": 1, "class": 1})
        self.assertEqual([(f["document"], f["text"], f["removed"]) for f in result["orphaned-links"]],
                         [("docs/rules.md", "Healer", ["Healer.cs [code file] src/Healer.cs", "Healer [class] src/Healer.cs"])])
        self.assertEqual(result["lost-documentation"], [
            {"targets": ["DamageRules.cs [code file] src/DamageRules.cs", "DamageRules [class] src/DamageRules.cs"],
             "documents": ["docs/rules.md"]}])
        self.assertEqual(result["undocumented-new"], ["Newcomer [class] src/Newcomer.cs"])
        code, out, _ = self.run_diff(self.old, self.new)
        self.assertEqual(code, 0)  # reports only, unless asked to fail
        self.assertIn("Orphaned links: documents that still name something that was removed (1)", out)
        self.assertIn("docs/rules.md:5 “Healer” → Healer.cs [code file] src/Healer.cs; Healer [class] src/Healer.cs", out)
        self.assertIn("New types no document names (1)", out)

    def test_fail_on_sets_the_exit_code_and_formats(self):
        self.change()
        code, _, err = self.run_diff(self.old, self.new, "--fail-on", "orphaned-links,undocumented-new")
        self.assertEqual(code, 1)
        self.assertIn("failing on orphaned-links, undocumented-new", err)
        self.assertEqual(self.run_diff(self.old, self.new, "--fail-on", "lost-documentation")[0], 1)
        self.assertEqual(self.run_diff(self.old, self.new, "--format", "json")[0], 0)
        code, out, _ = self.run_diff(self.old, self.new, "--format", "markdown")
        self.assertIn("### Lost documentation", out)
        self.assertEqual(json.loads(self.run_diff(self.old, self.new, "--format", "json")[1])["links"]["removed"], 4)
        self.assertEqual(self.run_diff(self.old, self.new, "--fail-on", "everything")[0], 2)
        code, out, _ = self.run_diff(self.old, self.new, "--limit", "0")
        self.assertIn("… and 1 more", out)

    def test_graphs_built_with_different_options_are_not_compared_unless_forced(self):
        self.generate(self.new, "--max-target-files", "2")
        code, _, err = self.run_diff(self.old, self.new)
        self.assertEqual(code, 2)
        self.assertIn("max_target_files: 5 then 2", err)
        self.assertEqual(self.run_diff(self.old, self.new, "--force")[0], 0)

    def test_unreadable_graphs_and_arguments_are_reported(self):
        code, _, err = self.run_diff(self.old, self.root / "missing.json")
        self.assertEqual(code, 2)
        self.assertIn("Cannot read graph", err)
        with self.assertRaises(DiffError):
            load_graph(self.root / "docs" / "rules.md")
        self.assertEqual(self.run_diff(self.new)[0], 2)  # neither OLD nor --base-ref
        self.assertEqual(self.run_diff(self.old, self.new, "--base-ref", "HEAD")[0], 2)

    def test_base_ref_reads_the_graph_committed_at_a_ref(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                           check=True, capture_output=True)

        graph = self.root / "docs" / "k-graph" / "knowledge-graph.json"
        graph.parent.mkdir()
        self.generate(graph)
        git("init", "-q")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        (self.root / "src" / "Healer.cs").unlink()
        self.generate(graph)
        self.assertIn("file:src/Healer.cs", load_graph_at("HEAD", graph)["nodes"])
        self.assertNotIn("file:src/Healer.cs", load_graph(graph)["nodes"])
        code, out, _ = self.run_diff("--base-ref", "HEAD", graph)
        self.assertEqual(code, 0)
        self.assertIn("Orphaned links", out)
        self.assertIn("Healer", out)
        with self.assertRaises(DiffError):
            load_graph_at("no-such-ref", graph)

    def test_nodes_with_the_same_name_in_one_file_keep_separate_identities(self):
        self.write("src/Twins.cs", "class Twin {\n}\nclass Twin {\n}\n")
        self.generate(self.new)
        keys = node_keys(load_graph(self.new))
        twins = [key for key in keys.values() if key[2] == "Twin"]
        self.assertEqual(sorted(key[3] for key in twins), [0, 1])


if __name__ == "__main__":
    unittest.main()
