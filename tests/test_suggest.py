import io
import json
import tempfile
import threading
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from k_graph.ontology import Ontology, main as ontology_main, parse_rules
from k_graph.suggest import (FALLBACK_BETA, MAX_OUTPUT_TOKENS, SuggestError, anthropic, build_prompt, dotenv_key,
                             deepen, divide_prompt, extract_rules, groups_to_divide, suggest, tokens, validate)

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


def events(*items):
    """A streamed Messages API answer, as the bytes the API sends."""
    return "".join(f"event: {item['type']}\ndata: {json.dumps(item)}\n\n" for item in items).encode()


def answer(*texts, stop="end_turn", details=None, thinking=True, tokens=42):
    """The events of an answer: a thinking block (its text is not sent), then the text in pieces."""
    items = [{"type": "message_start", "message": {"id": "msg_1", "content": []}}, {"type": "ping"}]
    if thinking:
        items += [{"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "s"}},
                  {"type": "content_block_stop", "index": 0}]
    if texts:
        items.append({"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}})
        items += [{"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": text}}
                  for text in texts]
        items.append({"type": "content_block_stop", "index": 1})
    delta = {"stop_reason": stop, **({"stop_details": details} if details else {})}
    return items + [{"type": "message_delta", "delta": delta, "usage": {"output_tokens": tokens}},
                    {"type": "message_stop"}]


def streamed(*items):
    """What urlopen returns for a streamed answer."""
    response = mock.MagicMock()
    response.__enter__.return_value = io.BytesIO(events(*items))
    return response


class SuggestTests(unittest.TestCase):
    def test_the_prompt_has_names_and_syntax_but_no_text(self):
        prompt = build_prompt(sample_nodes())
        self.assertIn("subject Name > Sub-name: regex", prompt)
        self.assertIn("Subjects now", prompt)
        self.assertIn("subject Faq (60)", prompt)
        self.assertIn("How does a long rest work?", prompt)  # names are sent
        self.assertNotIn(SECRET, prompt)  # section text is not

    def test_the_prompt_describes_the_values_data_records_share(self):
        nodes = {}
        for number in range(12):
            does = "type=range" if number % 2 else "type=heal"
            nodes[f"record:data/deck.json:{number}"] = {"label": "data_record", "properties": {
                "path": "data/deck.json", "start_line": number + 1, "end_line": number + 1, "category": "data",
                "name": f"Card {number}", "kind": "record", "collection": "abilities",
                "facts": f"cardId={number}; type=attack; {does}; secret=token-{number}"}}
        prompt = build_prompt(nodes)
        self.assertIn("## Data records and what they hold", prompt)
        self.assertIn("(12 records; in arrays: abilities 12):\n  type: attack 12, heal 6, range 6", prompt)
        # A value only one record holds is a name or an ID, not a category: it is not sent.
        self.assertNotIn("token-", prompt)
        self.assertNotIn("cardId", prompt)
        self.assertIn("`subject * > Name: regex` divides every subject of that level", prompt)
        self.assertNotIn("## Data records and what they hold", build_prompt(sample_nodes()))

    def test_large_groups_are_divided_with_every_name_in_view(self):
        nodes = sample_nodes()
        base = "Design > Rulebook: ^docs/rulebook/\n"
        ontology = Ontology(nodes, rules=parse_rules(base))
        groups = groups_to_divide(ontology, nodes)
        self.assertEqual([(line, count) for _, line, _, count in groups], [
            ("subject Faq > NAME @ Design > Rulebook: REGEX", 60), ("subject Setup > NAME @ Design > Rulebook: REGEX", 20)])
        prompt = divide_prompt(nodes, ontology, groups)
        self.assertIn("## Groups to divide\nsubject Faq > NAME @ Design > Rulebook: REGEX   (60 entities)\n", prompt)
        for number in range(80):  # every name, not a sample
            self.assertIn(f" {number}", prompt)
        self.assertNotIn(SECRET, prompt)
        self.assertNotIn("Folders and what they hold", prompt)
        long = {"section:docs/long.md:1": section("docs/rulebook/faq.md", "Why " + "so " * 30 + "long?", 1), **nodes}
        tree = Ontology(long, rules=parse_rules(base))
        self.assertIn("Why " + "so " * 22 + "…\n", divide_prompt(long, tree, groups_to_divide(tree, long)))  # cut short
        # Round 1 divides both groups; round 2 is shown the parts that are still large; round 3 has nothing left
        # to ask about that it has not asked before.
        answers = ["```\nsubject Faq > Resting @ Design > Rulebook: long rest\n"
                   "subject Faq > Combat @ Design > Rulebook: attack\n"
                   "subject Setup > Resting @ Design > Rulebook: long rest\n"
                   "subject Setup > Combat @ Design > Rulebook: attack\n```",
                   "```\nsubject Faq > Resting > Early @ Design > Rulebook: ^.* [0-9]$\n"
                   "subject Faq > Resting > Late @ Design > Rulebook: ^.* [0-9][0-9]$\n```",
                   "```\nsubject Faq > Combat > Nothing @ Design > Rulebook: matches-nothing\n```",
                   "```\nsubject Faq > Combat > Nothing @ Design > Rulebook: matches-nothing\n```"]
        prompts, logged = [], []
        added = deepen(nodes, lambda prompt: prompts.append(prompt) or answers[len(prompts) - 1], base, 5,
                       log=logged.append)
        self.assertEqual(len(prompts), 4)  # rounds 1 and 2, then round 3 and its second try
        self.assertIn("subject Faq > Resting > NAME @ Design > Rulebook: REGEX   (30 entities)", prompts[1])
        self.assertNotIn("subject Faq > NAME @", prompts[1])  # a group already divided is not asked about again
        self.assertIn("# Round 1: large groups divided further\nsubject Faq > Resting @", added)
        self.assertIn("# Round 2: large groups divided further\nsubject Faq > Resting > Early", added)
        self.assertNotIn("Round 3: large", added)
        self.assertIn("Round 1 of 5: 2 groups hold more than 10 entities; asking to divide 2 of them in 1 request(s).",
                      logged[0])
        self.assertTrue(any("Round 3 gave nothing that can be used" in line for line in logged))
        # With one group a request, a round asks about each group on its own; a request that fails is skipped
        # and the round keeps what the others gave.
        prompts, logged = [], []
        with mock.patch("k_graph.suggest.DIVIDE_GROUPS", 1):
            batched = deepen(nodes, lambda prompt: prompts.append(prompt) or (
                "no code block" if "subject Setup > NAME" in prompt else answers[0]), base, 1, log=logged.append)
        self.assertEqual(len(prompts), 3)  # Faq, then Setup and its second try
        self.assertIn("subject Faq > NAME @", prompts[0])
        self.assertNotIn("subject Setup > NAME @", prompts[0])
        self.assertIn("asking to divide 2 of them in 2 request(s).", logged[0])
        self.assertTrue(any("Request 2 gave nothing that can be used" in line for line in logged))
        self.assertIn("subject Faq > Resting @", batched)
        tree = Ontology(nodes, rules=parse_rules(base + added))
        names = tuple(tree.items[item]["name"] for item in tree.placement["section:docs/rulebook/faq.md:4"])
        self.assertEqual(names, ("Design", "Rulebook", "Faq", "Resting", "Early"))

    def test_both_prompts_carry_the_principles_for_groups(self):
        nodes = sample_nodes()
        base = "Design > Rulebook: ^docs/rulebook/\n"
        ontology = Ontology(nodes, rules=parse_rules(base))
        for prompt in (build_prompt(nodes), build_prompt(nodes, existing=base),
                       divide_prompt(nodes, ontology, groups_to_divide(ontology, nodes))):
            for said in ("Cover the whole domain", "a network, not a tree with one centre",
                         "Balance description and function", "[isA]", "[partOf]", "[hasAttribute]", "[relatedTo]",
                         "[dependentOn]", "[causes]", "[locatedIn]", "[occursAt]", "[derivedFrom]", "[opposes]",
                         "has_value", "do not copy their names or regexes"):
                self.assertIn(said, prompt)

    def test_only_the_groups_an_answer_divides_are_its_problem(self):
        nodes = sample_nodes()
        # The rules in place leave half of Faq in Other: an answer that adds lines elsewhere is not blamed for it.
        base = "Design > Rulebook: ^docs/rulebook/\nsubject Faq > Resting @ Design > Rulebook: long rest [0-9]$\n"
        problems, _ = validate(nodes, "subject Setup > Combat: attack\nsubject Setup > Resting: long rest\n", existing=base)
        self.assertEqual(problems, [])
        problems, _ = validate(nodes, base)
        self.assertEqual(len(problems), 1)

    def test_a_small_group_is_divided_by_lines_written_for_it(self):
        nodes = {key: value for key, value in list(sample_nodes().items())[:30]}
        base = "Design > Rulebook: ^docs/rulebook/\n"
        ontology = Ontology(nodes, rules=parse_rules(base))
        self.assertEqual([line for _, line, _, _ in groups_to_divide(ontology, nodes)],
                         ["subject NAME @ Design > Rulebook: REGEX"])
        lines = "subject Resting @ Design > Rulebook: long rest\nsubject Combat @ Design > Rulebook: ^Can I attack\n"
        tree = Ontology(nodes, rules=parse_rules(base + lines))
        self.assertEqual({tree.items[item]["name"] for place in tree.placement.values() for item in place[2:]},
                         {"Resting", "Combat"})
        # A line that is not written for this sub-domain leaves a small one alone, as before.
        loose = Ontology(nodes, rules=parse_rules(base + "subject Resting: long rest\n"))
        self.assertTrue(all(len(place) == 2 for place in loose.placement.values()))

    def test_a_whole_file_is_asked_for_as_path_lines_with_subject_lines_only_where_they_cover_a_group(self):
        nodes = sample_nodes()
        prompt = build_prompt(nodes)
        self.assertIn("Start with the path lines", prompt)
        self.assertIn("subject lines are optional", prompt)
        self.assertIn("leave every other sub-domain to the division by file", prompt)
        self.assertIn("(the names your path lines give it)", prompt)
        # The groups shown without rules are named after kinds of file: the model is told they go.
        self.assertIn("## Subjects now (before your rules)\n# The domains and sub-domains named here are the "
                      "automatic ones", prompt)
        added_to = build_prompt(nodes, existing="Design > Rulebook: ^docs/rulebook/\n")
        self.assertIn("subject lines are optional", added_to)
        self.assertNotIn("Start with the path lines", added_to)  # its domains stay
        self.assertNotIn("automatic ones", added_to)  # and the groups shown are its own
        self.assertNotIn("the names your path lines give it", added_to)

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
        self.assertTrue(any(i["name"] == "Resting" and i["depth"] == 3 for i in ontology.items.values()))

    def test_a_second_bad_answer_is_kept_without_the_lines_the_checks_reject(self):
        logged = []
        text, _ = suggest(sample_nodes(), lambda prompt: BAD, log=logged.append)
        # The rule that matches nothing is commented out with the reason; the rest is a usable file.
        self.assertIn("# (matches nothing) subject Faq > Resting: nothing-like-this", text)
        self.assertIn("# To review before using these rules:\n# - 1 line is commented out", text)
        self.assertEqual([rule.domain for rule in parse_rules(text)], ["Design"])
        self.assertEqual(validate(sample_nodes(), text)[0], [])
        # Each attempt's problems are shown, then what was kept.
        self.assertEqual(len(logged), 3)
        self.assertIn("Attempt 1: 1 problem; asking once more:\n- line 2", logged[0])
        self.assertIn("matches nothing", logged[1])
        self.assertIn("Keeping what can be used of the second answer", logged[2])
        # Unreadable lines and groups named after a kind of file or code go the same way.
        mixed = "Design: ^docs/rulebook/\nthis line is prose\nSections: ^docs/rulebook/faq\n"
        text, _ = suggest(sample_nodes(), lambda prompt: mixed, log=lambda _: None)
        self.assertIn("# (cannot be read) this line is prose", text)
        self.assertIn("# (named after a kind of file or code) Sections: ^docs/rulebook/faq", text)
        self.assertIn("# - 2 lines are commented out", text)
        self.assertEqual(len(parse_rules(text)), 1)
        # An answer with no usable rule at all is still an error.
        with self.assertRaises(SuggestError) as raised:
            suggest(sample_nodes(), lambda prompt: "this is prose, not rules", log=lambda _: None)
        self.assertIn("nothing was written", str(raised.exception))

    def test_the_retry_shows_the_model_what_its_rules_missed(self):
        lopsided = "Design: ^docs/\nsubject Faq > Resting: enemy\\? 1\\n"
        problems, _ = validate(sample_nodes(), lopsided)
        self.assertTrue(problems[-1].examples)
        prompts, answers, logged = [], [lopsided, lopsided], []
        text, _ = suggest(sample_nodes(), lambda prompt: (prompts.append(prompt), answers.pop(0))[1], log=logged.append)
        self.assertIn("entities are in Other; add rules for them Some of them: ", prompts[1])
        self.assertIn("How does a long rest work?", prompts[1])
        self.assertNotIn(SECRET, prompts[1])  # names only, as in the rest of the prompt
        # Still lopsided the second time: the rules are kept and the group is listed for review.
        self.assertIn("# - Design", text)
        self.assertIn("entities are in Other", text)
        self.assertNotIn("Some of them", logged[0])  # the names are for the model, not the log
        self.assertEqual(len(parse_rules(text)), 2)

    def test_rules_in_place_are_kept_and_only_added_to(self):
        nodes, in_place = sample_nodes(), "# mine\nDesign > Rulebook: ^docs/rulebook/\n"
        prompt = build_prompt(nodes, existing=in_place)
        self.assertIn("## Rules in place\n# mine\nDesign > Rulebook: ^docs/rulebook/", prompt)
        self.assertIn("Answer with the lines to add only", prompt)
        self.assertIn("Design › Rulebook (80):", prompt)  # groups are named as the rules in place name them
        self.assertNotIn("Rules in place", build_prompt(nodes))
        self.assertIn("Answer with the rules file only", build_prompt(nodes))
        added = "subject Faq > Resting @ Design > Rulebook: long rest\nsubject Faq > Combat @ Design: attack\n"
        problems, report = validate(nodes, added, existing=in_place)
        self.assertEqual(problems, [])
        self.assertIn("2 rules added to the 1 in place", report)
        # A path line for files the rules in place already put somewhere does nothing: say so.
        problems, _ = validate(nodes, "Docs > Book: ^docs/rulebook/\n" + added, existing=in_place)
        self.assertEqual(len(problems), 1)
        self.assertIn("line 1: this rule matches nothing", problems[0])
        prompts = []
        text, _ = suggest(nodes, lambda prompt: (prompts.append(prompt), f"```\n{added}```")[1],
                          log=lambda _: None, existing=in_place)
        self.assertEqual(text, added)
        self.assertIn("## Rules in place", prompts[0])

    def test_the_api_call_needs_a_key_and_reads_the_answer(self):
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaises(SuggestError):
            anthropic("hi")
        logged = []
        with mock.patch("urllib.request.urlopen", return_value=streamed(*answer("A: ", "^a/", tokens=1234))) as opened:
            self.assertEqual(anthropic("hi", key="k", log=logged.append), "A: ^a/")
        request = opened.call_args[0][0]
        self.assertEqual(request.get_header("X-api-key"), "k")
        body = json.loads(request.data)
        self.assertEqual(body["messages"][0]["content"], "hi")
        # Streamed, with room for the model's thinking as well as its answer.
        self.assertTrue(body["stream"])
        self.assertEqual(body["max_tokens"], MAX_OUTPUT_TOKENS)
        self.assertGreaterEqual(MAX_OUTPUT_TOKENS, 32000)
        self.assertEqual((body["fallbacks"], request.get_header("Anthropic-beta")), ("default", FALLBACK_BETA))
        self.assertIn("1,234 output tokens", logged[0])

    def call(self, *items):
        with mock.patch("urllib.request.urlopen", return_value=streamed(*items)):
            return anthropic("hi", key="k")

    def test_an_answer_with_no_text_says_why(self):
        # All of the output limit went on thinking: the answer has no text at all.
        with self.assertRaises(SuggestError) as raised:
            self.call(*answer(stop="max_tokens"))
        self.assertIn("cut off", str(raised.exception))
        self.assertIn("thinking", str(raised.exception))
        with self.assertRaises(SuggestError) as raised:  # cut off part of the way through the rules
            self.call(*answer("```\nA: ^a/\nB: ^", stop="max_tokens"))
        self.assertIn("cut off", str(raised.exception))
        with self.assertRaises(SuggestError) as raised:
            self.call(*answer(stop="refusal", details={"type": "refusal", "category": "cyber"}))
        self.assertIn("declined the request (category: cyber)", str(raised.exception))
        with self.assertRaises(SuggestError) as raised:
            self.call(*answer(stop="refusal"))
        self.assertIn("declined", str(raised.exception))
        with self.assertRaises(SuggestError) as raised:
            self.call(*answer("  \n"))
        self.assertIn("returned no text (stop reason: end_turn)", str(raised.exception))
        with self.assertRaises(SuggestError) as raised:  # the stream ended early
            self.call(*answer("A: ^a/")[:-2])
        self.assertIn("before the answer was complete", str(raised.exception))
        overloaded = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
        with self.assertRaises(SuggestError) as raised:
            self.call(*answer("A: ^a/")[:4], overloaded)
        self.assertIn("overloaded_error", str(raised.exception))

    def test_the_text_of_a_model_that_declined_part_way_is_dropped(self):
        first = answer("A: ^half", thinking=False)[:-2]
        taken_over = {"type": "content_block_start", "index": 2, "content_block": {"type": "fallback"}}
        self.assertEqual(self.call(*first, taken_over, *answer("B: ^b/", thinking=False)[2:]), "B: ^b/")

    def test_settings_the_api_rejects_are_left_out_of_a_second_try(self):
        def refused(code, message):
            body = io.BytesIO(json.dumps({"type": "error", "error": {"message": message}}).encode())
            return urllib.error.HTTPError("https://api", code, "no", {}, body)
        logged = []
        with mock.patch("urllib.request.urlopen",
                        side_effect=[refused(400, "Unexpected value(s) for the anthropic-beta header"),
                                     streamed(*answer("A: ^a/"))]) as opened:
            self.assertEqual(anthropic("hi", key="k", model="older-model", log=logged.append), "A: ^a/")
        first, second = (json.loads(call[0][0].data) for call in opened.call_args_list)
        self.assertEqual(set(first) - set(second), {"output_config", "fallbacks"})
        self.assertIsNone(opened.call_args_list[1][0][0].get_header("Anthropic-beta"))
        self.assertEqual((second["model"], second["stream"], second["max_tokens"]), ("older-model", True, MAX_OUTPUT_TOKENS))
        self.assertIn("anthropic-beta header", logged[0])
        # Twice rejected, or any other error, is reported with the API's own words and not retried.
        with mock.patch("urllib.request.urlopen",
                        side_effect=[refused(400, "first"), refused(400, "max_tokens: too large")]) as opened, \
                self.assertRaises(SuggestError) as raised:
            anthropic("hi", key="k")
        self.assertIn("the API answered 400: max_tokens: too large", str(raised.exception))
        with mock.patch("urllib.request.urlopen", side_effect=[refused(401, "invalid x-api-key")]) as opened, \
                self.assertRaises(SuggestError) as raised:
            anthropic("hi", key="k")
        self.assertEqual(opened.call_count, 1)
        self.assertIn("401: invalid x-api-key", str(raised.exception))

    def test_a_real_stream_is_read_as_it_arrives(self):
        seen = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["body"] = json.loads(self.rfile.read(int(self.headers["content-length"])))
                seen["key"] = self.headers["x-api-key"]
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for item in answer("A: ", "^a/\n", "B: ^b/"):
                    self.wfile.write(events(item))
                    self.wfile.flush()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with mock.patch("k_graph.suggest.API_URL", f"http://127.0.0.1:{server.server_address[1]}/v1/messages"):
            self.assertEqual(anthropic("hi", key="sk-local"), "A: ^a/\nB: ^b/")
        self.assertEqual((seen["key"], seen["body"]["stream"]), ("sk-local", True))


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
        with mock.patch("urllib.request.urlopen", return_value=streamed(*answer("ok"))) as opened, \
                mock.patch.dict("os.environ", {}, clear=True):
            anthropic("hi", folders=(folder,))
        self.assertEqual(opened.call_args[0][0].get_header("X-api-key"), "sk-file")
        with mock.patch("urllib.request.urlopen", return_value=streamed(*answer("ok"))) as opened, \
                mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-env"}):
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

    def test_with_rules_the_proposal_is_those_rules_and_the_added_lines(self):
        rules = self.root / ".kgraph-ontology"
        rules.write_bytes(b"# mine\r\nDesign > Rulebook: ^docs/rulebook/\r\n")
        with mock.patch("urllib.request.urlopen") as opened:
            code, out, err = self.run_main("--rules", str(rules), "--prompt-only")
        self.assertEqual(code, 0, err)
        self.assertIn("## Rules in place", out)
        self.assertIn("Starting from the 1 rules", err)
        opened.assert_not_called()
        answer = self.root / "answer.md"
        answer.write_text("```\nsubject Faq > Resting: long rest\nsubject Faq > Combat: attack\n```", encoding="utf-8")
        target = self.root / "proposal"
        code, _, err = self.run_main("--rules", str(rules), "--rules-from", str(answer), "--suggest-output", str(target))
        self.assertEqual(code, 0, err)
        written = target.read_text(encoding="utf-8")
        self.assertIn("# mine\nDesign > Rulebook: ^docs/rulebook/\n\n# Added by k-graph-ontology --suggest\n"
                      "subject Faq > Resting: long rest\n", written)
        ontology = Ontology(sample_nodes(), rules=parse_rules(written))
        self.assertEqual({i["name"] for i in ontology.items.values() if i["depth"] == 3}, {"Resting", "Combat"})
        self.assertEqual(rules.read_bytes(), b"# mine\r\nDesign > Rulebook: ^docs/rulebook/\r\n")  # never changed
        # A rules file that cannot be read stops the command before anything is sent.
        rules.write_text("no colon here\n", encoding="utf-8")
        with mock.patch("k_graph.suggest.anthropic") as call:
            code, _, err = self.run_main("--rules", str(rules), "--yes")
        self.assertEqual(code, 1)
        self.assertIn("expected", err)
        call.assert_not_called()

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
        self.assertNotIn("rules file", err)
        rules = self.root / "mine"
        rules.write_text("Design > Rulebook: ^docs/rulebook/\n", encoding="utf-8")
        added = "```\nsubject Faq > Resting: long rest\nsubject Faq > Combat: attack\n```"
        with mock.patch("k_graph.suggest.anthropic", return_value=added) as call:
            code, _, err = self.run_main("--yes", "--rules", str(rules))
        self.assertEqual(code, 0, err)
        self.assertIn("entity names, values shared by data records, and the rules file, (no source code or text)",
                      err)  # said before sending
        self.assertIn("## Rules in place\nDesign > Rulebook", call.call_args[0][0])
        self.assertIn("Waiting for the answer", err)

    def test_deepen_asks_again_to_divide_the_large_groups(self):
        divided = ("```\nsubject Faq > Resting @ Design > Rulebook: long rest\n"
                   "subject Faq > Combat @ Design > Rulebook: attack\n```")
        further = ("```\nsubject Faq > Resting > Early @ Design > Rulebook: ^.* [0-9]$\n"
                   "subject Faq > Resting > Late @ Design > Rulebook: ^.* [0-9][0-9]$\n```")
        # From nothing: the whole file first, then the rounds (the second gets no usable answer in two tries).
        with mock.patch("k_graph.suggest.anthropic", side_effect=[GOOD, further, "no rules here", "nor here"]) as call:
            code, _, err = self.run_main("--yes", "--deepen", "3")
        self.assertEqual(code, 0, err)
        self.assertEqual(call.call_count, 4)
        self.assertIn("Then, to divide the large groups, up to 3 more requests", err)
        self.assertIn("## Groups to divide", call.call_args_list[1][0][0])
        self.assertIn("groups at the bottom of the tree", err)
        written = (self.root / ".kgraph-ontology.suggested").read_text(encoding="utf-8")
        self.assertIn("subject Faq > Combat: attack\n\n# Round 1: large groups divided further\n"
                      "subject Faq > Resting > Early @ Design > Rulebook", written)
        # With rules in place only the dividing is asked, and the lines are added to those rules.
        rules = self.root / "mine"
        rules.write_text("Design > Rulebook: ^docs/rulebook/\n", encoding="utf-8")
        with mock.patch("k_graph.suggest.anthropic", side_effect=[divided]) as call:
            code, _, err = self.run_main("--yes", "--rules", str(rules), "--deepen", "1")
        self.assertEqual(code, 0, err)
        self.assertIn("## Groups to divide", call.call_args[0][0])
        self.assertNotIn("more request", err)
        written = (self.root / ".kgraph-ontology.suggested").read_text(encoding="utf-8")
        self.assertIn("Design > Rulebook: ^docs/rulebook/\n\n# Added by k-graph-ontology --suggest\n"
                      "# Round 1: large groups divided further\nsubject Faq > Resting @", written)
        code, out, _ = self.run_main("--prompt-only", "--rules", str(rules), "--deepen", "2")
        self.assertIn("## Groups to divide", out)
        self.assertTrue((self.root / ".kgraph-ontology.suggested").exists())


if __name__ == "__main__":
    unittest.main()
