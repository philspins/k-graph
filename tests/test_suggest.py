import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from k_graph.ontology import Ontology, main as ontology_main, parse_rules
from k_graph.suggest import (SuggestError, anthropic, build_prompt, dotenv_key, extract_rules, suggest, tokens,
                             validate)

SECRET = "SECRET-BODY-TEXT"


def section(path, title, number):
    return {"label": "section", "properties": {
        "path": path, "start_line": number, "end_line": number, "category": "doc", "title": title,
        "text": f"## {title}\n{SECRET} {number}"}}


def sample_nodes():
    nodes = {}
    for number in range(80):
        path = "docs/rulebook/faq.md" if number < 60 else "docs/rulebook/02-setup.md"
        title = ("How does a long rest work?" if number % 2 == 0 else "Can I attack an adjacent enemy?") + f" {number}"
        nodes[f"section:{path}:{number}"] = section(path, title, number)
    return nodes


GOOD = """```
# concepts
Design > Rulebook: ^docs/rulebook/
subject Faq > Resting: long rest
subject Faq > Combat: attack
```"""
BAD = "```\nDesign: ^docs/rulebook/\nsubject Faq > Resting: nothing-like-this\n```"


class SuggestTests(unittest.TestCase):
    def test_the_prompt_has_names_and_syntax_but_no_text(self):
        prompt = build_prompt(sample_nodes())
        self.assertIn("subject Name > Sub-name: regex", prompt)
        self.assertIn("Subjects now", prompt)
        self.assertIn("subject Faq (60)", prompt)
        self.assertIn("How does a long rest work?", prompt)  # names are sent
        self.assertNotIn(SECRET, prompt)  # section text is not

    def test_a_prompt_over_the_cap_shrinks_then_gives_up(self):
        full = tokens(build_prompt(sample_nodes()))
        smaller = build_prompt(sample_nodes(), max_tokens=full - 50)
        self.assertLess(tokens(smaller), full)
        with self.assertRaises(SuggestError):
            build_prompt(sample_nodes(), max_tokens=50)

    def test_extract_rules_takes_the_code_block(self):
        self.assertEqual(extract_rules("Here you go:\n```text\nA: ^a/\n```\nDone."), "A: ^a/\n")
        self.assertEqual(extract_rules("A: ^a/"), "A: ^a/\n")

    def test_validation_finds_unreadable_unmatched_and_lopsided_rules(self):
        nodes = sample_nodes()
        problems, report = validate(nodes, extract_rules(GOOD))
        self.assertEqual(problems, [])
        self.assertIn("files placed by a rule", report)
        problems, _ = validate(nodes, extract_rules(BAD))
        self.assertTrue(any("matches nothing" in p and "line 2" in p for p in problems), problems)
        problems, _ = validate(nodes, "this is prose, not rules")
        self.assertIn("expected", problems[0])
        self.assertEqual(validate(nodes, "# nothing\n")[0], ["the answer has no rules"])
        # Most entities left unmatched are reported so the model can cover them.
        lopsided, _ = validate(nodes, "Design: ^docs/\nsubject Faq > Resting: enemy\\? 1\\n")
        self.assertTrue(any("in Other" in p for p in lopsided), lopsided)

    def test_a_bad_answer_is_retried_once_with_the_problems(self):
        prompts, answers = [], [BAD, GOOD]
        text, report = suggest(sample_nodes(), lambda prompt: (prompts.append(prompt), answers.pop(0))[1],
                               log=lambda _: None)
        self.assertEqual(len(prompts), 2)
        self.assertIn("Problems with your previous answer", prompts[1])
        self.assertIn("matches nothing", prompts[1])
        ontology = Ontology(sample_nodes(), rules=parse_rules(text))
        self.assertTrue(any(i["name"] == "Resting" and i["depth"] == 4 for i in ontology.items.values()))
        with self.assertRaises(SuggestError) as raised:
            suggest(sample_nodes(), lambda prompt: BAD, log=lambda _: None)
        self.assertIn("nothing was written", str(raised.exception))

    def test_the_api_call_needs_a_key_and_reads_the_answer(self):
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaises(SuggestError):
            anthropic("hi")
        response = mock.MagicMock()
        response.__enter__.return_value = io.BytesIO(json.dumps({"content": [{"text": "A: ^a/"}]}).encode())
        with mock.patch("urllib.request.urlopen", return_value=response) as opened:
            self.assertEqual(anthropic("hi", key="k"), "A: ^a/")
        request = opened.call_args[0][0]
        self.assertEqual(request.get_header("X-api-key"), "k")
        self.assertEqual(json.loads(request.data)["messages"][0]["content"], "hi")


class DotenvTests(unittest.TestCase):
    def test_the_key_comes_from_a_dotenv_file_but_the_environment_wins(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        self.assertIsNone(dotenv_key(folder))
        (folder / ".env").write_text("# keys\nOTHER=x\nexport ANTHROPIC_API_KEY = 'sk-test'\n", encoding="utf-8")
        self.assertEqual(dotenv_key(folder), "sk-test")
        (folder / ".env").write_text('ANTHROPIC_API_KEY="sk-two"\n', encoding="utf-8")
        self.assertEqual(dotenv_key(Path(temp.name) / "missing", folder), "sk-two")
        (folder / ".env").write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
        self.assertIsNone(dotenv_key(folder))
        (folder / ".env").write_text("ANTHROPIC_API_KEY=sk-file\n", encoding="utf-8")
        response = mock.MagicMock()
        response.__enter__.return_value = io.BytesIO(json.dumps({"content": [{"text": "ok"}]}).encode())
        with mock.patch("urllib.request.urlopen", return_value=response) as opened, \
                mock.patch.dict("os.environ", {}, clear=True):
            anthropic("hi", folders=(folder,))
        self.assertEqual(opened.call_args[0][0].get_header("X-api-key"), "sk-file")
        with mock.patch("urllib.request.urlopen", return_value=response) as opened, \
                mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-env"}):
            response.__enter__.return_value = io.BytesIO(json.dumps({"content": []}).encode())
            anthropic("hi", folders=(folder,))
        self.assertEqual(opened.call_args[0][0].get_header("X-api-key"), "sk-env")


class SuggestCommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.graph = self.root / "graph.json"
        nodes = {k: {"name": k, **v, "embedding": None} for k, v in sample_nodes().items()}
        self.graph.write_text(json.dumps({"nodes": nodes, "relations": {}, "triplets": []}), encoding="utf-8")

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                ontology_main([str(self.graph), "--suggest", *args])
                code = 0
            except SystemExit as exit_:
                code = exit_.code
        return code, out.getvalue(), err.getvalue()

    def test_prompt_only_prints_the_prompt_and_sends_nothing(self):
        with mock.patch("urllib.request.urlopen") as opened:
            code, out, err = self.run_main("--prompt-only")
        self.assertEqual(code, 0)
        self.assertIn("Subjects now", out)
        opened.assert_not_called()
        self.assertFalse((self.root / ".kgraph-ontology.suggested").exists())

    def test_rules_from_checks_an_answer_and_writes_a_proposal(self):
        answer = self.root / "answer.md"
        answer.write_text(GOOD, encoding="utf-8")
        code, _, err = self.run_main("--rules-from", str(answer))
        self.assertEqual(code, 0, err)
        written = (self.root / ".kgraph-ontology.suggested").read_text(encoding="utf-8")
        self.assertIn("subject Faq > Resting: long rest", written)
        self.assertEqual(len(parse_rules(written)), 3)
        answer.write_text(BAD, encoding="utf-8")
        target = self.root / "other.suggested"
        code, _, err = self.run_main("--rules-from", str(answer), "--suggest-output", str(target))
        self.assertEqual(code, 1)
        self.assertIn("matches nothing", err)
        self.assertFalse(target.exists())

    def test_nothing_is_sent_without_confirmation(self):
        with mock.patch("urllib.request.urlopen") as opened, mock.patch("sys.stdin", io.StringIO("")):
            code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("no terminal", err)
        opened.assert_not_called()

    def test_yes_sends_and_writes_the_answer(self):
        with mock.patch("k_graph.suggest.anthropic", return_value=GOOD) as call:
            code, _, err = self.run_main("--yes", "--model", "some-model")
        self.assertEqual(code, 0, err)
        self.assertEqual(call.call_args[0][1], "some-model")
        self.assertIn("sends about", err)
        self.assertTrue((self.root / ".kgraph-ontology.suggested").exists())


if __name__ == "__main__":
    unittest.main()
