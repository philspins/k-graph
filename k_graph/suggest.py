"""Propose a `.kgraph-ontology` rules file with a model's help (opt-in: `k-graph-ontology --suggest`).

k-graph itself never calls a model. This command only drafts the rules file: the model sees folder,
type and entity names and the values that several data records share (never source code or the
text of sections), proposes concept names at the depth the repository needs, and the answer is
checked here before anything is written. The result
is a plain file you read, edit and commit, so the tree stays the same for the same graph and rules.

With `--rules FILE` the model is also sent that file and asked only for lines to add to it: its
domains and sub-domains stay, and the proposal is the file with the additions after it.

Without an API key, `--prompt-only` prints the prompt for any model or agent, and `--rules-from FILE`
checks the answer.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request

from collections import Counter, defaultdict
from pathlib import Path

from .ontology import (OTHER_SUBJECT, RULES_PATH, SUBJECT_MIN, SUBJECT_PREFIX, SUGGESTED_FILE, Ontology, Rule,
                       SubjectRule, brief, entity_name, names_a_kind, parse_rules, sample_names)

DEFAULT_MODEL = "claude-opus-5-5"
API_URL = "https://api.anthropic.com/v1/messages"
MAX_OUTPUT_TOKENS = 64000  # for the model's thinking and its answer together
EFFORT = "high"  # a one-off design task: worth the extra thinking
FALLBACK_BETA = "server-side-fallback-2026-07-01"
READ_TIMEOUT = 300  # seconds without a byte from the API before giving up
MAX_PROMPT_TOKENS = 30000
MAX_LISTED = 40  # a sub-domain with more subjects than this is summarised, not listed
BIG_SUBJECT = 10  # the most entities a group at the bottom of the tree should hold: a larger one is split again
UNNAMED_SHOWN = 40  # names shown to the model of the entities its subject rules left in Other
RECORDS_MIN = 10  # data records in a sub-domain before their values are described to the model
RECORD_KEYS = 8  # keys described for one sub-domain's records, the most widely shared first
DIVIDE_TOKENS = 3000  # about how many tokens of entity names one dividing request holds
DIVIDE_GROUPS = 8  # the most groups one dividing request is about: more and its answer can outrun MAX_OUTPUT_TOKENS
DIVIDE_REQUESTS = 25  # the most dividing requests in one round
UNSPELLABLE = re.compile(r"[>@:*]")  # a group with one of these in its name cannot be named in a subject line
PLAIN_LABELS = ("data_key", "asset", "file")  # entities whose names say little: their groups are divided last
NAME_SHOWN = 70  # characters of an entity's name shown in a dividing request
SYNTAX = f"""The rules file has two kinds of line. Blank lines and lines starting with # are ignored.

1. Where files belong: `Domain > Sub-domain: regex` or `Domain: regex`. The regex is searched for in
   repository-relative file paths and the first matching line places the file. Domains and
   sub-domains are concepts a newcomer would use (for example "Rules engine > Combat"), not folder names.
2. How a large group of entities is divided: `subject Name: regex`, and deeper groups with
   `subject Name > Sub-name: regex` (any depth). The regex is searched for, ignoring case, in an
   entity's name, the first 400 characters of its text and the names of its members (a type's
   methods), and the first matching line wins;
   entities no line matches go to "{OTHER_SUBJECT}". `subject Name @ Domain > Sub-domain: regex` limits a
   line to that part of the tree. A name in a `subject A > B` line must be a subject that exists:
   either one you named in a `subject A: regex` line, or one listed below under "Subjects now".
   `subject * > Name: regex` divides every subject of that level the same way.
   A data record (one element of an array in a data file, such as one card of a deck) is one
   entity, and a subject regex is also searched for in its values, written `key=value; key=value`:
   `type=range\\b` matches the records that hold that value. A value that several records share
   is also an entity of its own, a concept named after the value ("Poison").

Principles for the groups:

- Every group is a concept: what its contents are about, in the project's own vocabulary (for a
  game: "Combat", "Resting", "Scenario setup"). Never name a group after a kind of file or code
  ("Classes", "Methods", "Sections", "Documents", "Data files", "Images"): what a node is, is
  already recorded for every entity and is not a level of the tree. Keep tests, data and documents
  with the concept they are about.
- Cover the whole domain. Look at everything listed before naming anything: the entities (things
  with a name), the classes (kinds of thing: card types, monster families), the relationships
  between them, and the rules and axioms the project states. Every large part gets a concept.
- Make a network, not a tree with one centre. No group that everything hangs from ("Core", "Game",
  "General", "Misc"): where one group would hold most of the entities, it is a centre, so divide
  it. Prefer several groups of similar weight, and spread entities over them.
- Group by what entities hold and are about, never by the wording of their titles, their file
  names, their order, their numbering or their first letter. A name or a file name is a weak sign
  of what an entity is: where "Data records and what they hold" lists the values of a group's
  records, divide the group by what those values say each record is (for a game, one class's cards
  into attacks at range, attacks in melee, healing, movement). Questions and answers go with the
  others on the same topic.
- Balance description and function. Cover the descriptive concepts (what things are, what they are
  part of, their attributes, where they are) and the functional ones (rules, causes, dependencies,
  sequences, oppositions). A tree of only kinds of thing has missed half of the project.
- To find the concepts, ask of each part how its entities relate, by these relations: [isA] class
  membership, [partOf] component, [hasAttribute] property, [relatedTo] association, [dependentOn]
  dependency, [causes] cause and effect, [locatedIn] place, [occursAt] time and sequence,
  [derivedFrom] origin, [opposes] contrast or alternative. Entities joined by one of them belong
  together: the steps of a round, in order, are one group ([occursAt]); the two ways to rest are
  one ([opposes]); the cards that share a type are one ([isA]). The graph itself records four of
  these as edges (implements, contains, has_value, mentions and links_to).

Two sketches of the shape, from another project: do not copy their names or regexes.
Avoid (one centre, groups by kind and by order):
  Game > Classes: \\.cs$
  Game > Data files: \\.json$
  subject Questions 1 to 50: ^faq
Prefer (several concepts of similar weight, divided by what entities hold):
  Rules engine > Combat: /Combat/|CombatTests
  Characters > Ability cards: data/character-ability-cards/|/Cards/
  subject * > Ranged attacks @ Characters > Ability cards: type=range\\b
  subject Faq > Looting @ Game rules > Rulebook: \\bloot"""


class SuggestError(Exception):
    pass


class Problem(str):
    """Something the checks found in a proposed rules file. `examples` are names of the entities
    it is about: a model asked to fix it needs to see them."""
    examples = ()


def tokens(text):
    """A rough token count: characters divided by four."""
    return len(text) // 4


def subjects_now(ontology, nodes, big=BIG_SUBJECT, samples=20):
    """The automatic subjects of each large sub-domain, with entity names for the big ones."""
    lines = []
    for item in sorted(ontology.items.values(), key=lambda i: (-i["count"], i["id"])):
        if item["level"] != "subdomain" or not item["children"]:
            continue
        where = " › ".join(i["name"] for i in ontology.lineage(item["id"]))
        lines.append(f"{where} ({item['count']:,}):")
        if len(item["children"]) > MAX_LISTED:
            lines.append(f"  {len(item['children']):,} subjects, one per file (too many to list)")
            continue
        for child_id in item["children"]:
            child = ontology.items[child_id]
            line = f"  subject {child['name']} ({child['count']:,})"
            if child["count"] > big:
                names = sample_names(nodes, ontology.members(child_id))
                step = max(1, len(names) // samples)
                line += ": " + "; ".join(name[:70] for name in names[::step][:samples])
            lines.append(line)
    return "\n".join(lines)


def record_values(records):
    """How many of the given data records hold each key=value: {key: Counter of values}."""
    held = defaultdict(Counter)
    for record in records:
        facts = {fact.partition("=")[::2] for fact in (record["properties"].get("facts") or "").split("; ") if "=" in fact}
        for key, value in facts:
            held[key][value] += 1
    return held


def records_now(ontology, nodes, values=12):
    """What the data records of each sub-domain hold, for dividing them by content: the values
    that several records share (a value only one record has is a name or an ID, not a category,
    and is not shown), most widely shared first."""
    lines = []
    for item in sorted(ontology.items.values(), key=lambda i: (-i["count"], i["id"])):
        if item["level"] != "subdomain":
            continue
        records = [nodes[node_id] for node_id in ontology.members(item["id"]) if nodes[node_id]["label"] == "data_record"]
        if len(records) < RECORDS_MIN:
            continue
        arrays = Counter(record["properties"].get("collection") or "(unnamed)" for record in records)
        where = " › ".join(i["name"] for i in ontology.lineage(item["id"]))
        lines.append(f"{where} ({len(records):,} records; in arrays: "
                     + ", ".join(f"{name} {count:,}" for name, count in arrays.most_common(6)) + "):")
        shared = {key: Counter({value: count for value, count in counts.items() if count > 1})
                  for key, counts in record_values(records).items()}
        ranked = sorted((key for key in shared if shared[key]), key=lambda key: (-sum(shared[key].values()), key))
        for key in ranked[:RECORD_KEYS]:
            top = sorted(shared[key].items(), key=lambda pair: (-pair[1], pair[0]))
            more = f", ... ({len(top):,} shared values)" if len(top) > values else ""
            lines.append(f"  {key}: " + ", ".join(f"{value} {count:,}" for value, count in top[:values]) + more)
    return "\n".join(lines)


def build_prompt(nodes, subject_min=SUBJECT_MIN, max_tokens=MAX_PROMPT_TOKENS, feedback="", edges=(), existing=""):
    """The prompt for a model, shrinking the name samples until it fits `max_tokens`. With
    `existing` (the text of a rules file in use) it asks for lines to add to that file."""
    rules = parse_rules(existing, "the rules in place") if existing.strip() else []
    ontology = Ontology(nodes, rules=rules, subject_min=subject_min, edges=edges)
    task, answer, in_place = "Write a rules file for it.", "the rules file only", ""
    if rules:
        task = ("The repository already has a rules file, shown under \"Rules in place\": its domains and "
                "sub-domains stay as they are. Write the lines to add to it.")
        answer = "the lines to add only"
        in_place = (
            "Do not repeat or change the lines in place. Add `subject` lines that divide the large sub-domains "
            "listed under \"Subjects now\" by concept, each limited to its part of the tree with `@ Domain > "
            "Sub-domain`, using the names shown there. Add a path line only for files the rules in place leave "
            "in an automatic group (Documentation, Source code, Tests, Data, Assets, Configuration, Build, CI "
            "and tooling, Third-party); a path line for a file they already place does nothing.\n\n"
            "## Rules in place\n" + existing.strip() + "\n\n")
    # A whole file is written top-down from path lines, the way a person writes one: they place
    # every file, where subject lines can only catch the entities whose names the model has seen.
    paths = "" if rules else (
        "Start with the path lines: they place whole files, so nothing is left out, and they carry the top of "
        "the tree. A domain is one concern of the project and holds everything about it, whatever kind of file "
        "that is: its code, the tests of that code, the data it reads and the documents that describe it. Put a "
        "specific line before a general one, and end a domain with a line that catches the files its other "
        "lines miss, so that few files are left to the automatic groups.\n\n")
    # Subject lines are the risky part of an answer: one that matches in a sub-domain takes that
    # sub-domain away from the division by file, which leaves almost nothing out, and a regex written
    # without the names in view matches little. So they are asked for only where they cover a group.
    scope = "" if rules else " (the names your path lines give it)"
    subjects = (
        f"A sub-domain with more than {subject_min} entities is divided into subjects automatically, one per "
        "file, with almost nothing left over. A subject line that matches anything in a sub-domain replaces that "
        "division: your subject lines then divide all of it, and every entity none of them matches goes to "
        f"\"{OTHER_SUBJECT}\". So subject lines are optional. Write them for a sub-domain only where the entity "
        "names listed below show concepts that cover nearly all of it, limit each one to that sub-domain with "
        f"`@ Domain > Sub-domain`{scope}, and leave every other sub-domain to the division by file. To go deeper "
        "inside one subject, automatic or yours, use `subject Name > Sub-name`. Go as deep as the contents call "
        "for: a small repository needs few levels, a large one more. Aim for 3 to 9 groups at each level, and "
        f"split a subject again while it holds more than {BIG_SUBJECT} entities and the names show how. Build "
        "each subject regex from words in the entity names listed below: a word that is in none of them matches "
        "nothing. Use names from the project's own vocabulary, plain regexes (matching already ignores case) "
        "and no lookbehind. Every regex must match something.\n\n")
    # Without rules the groups shown are the automatic ones, named after kinds of file and folders:
    # the model is told so, or it takes them for the tree it is asked to keep.
    now = "" if rules else (
        "# The domains and sub-domains named here are the automatic ones, by kind of file and by folder: your "
        "path lines replace them. The subjects are named after files, so they stay the same under your "
        "sub-domains.\n")
    for samples in (25, 15, 8, 4):
        held = records_now(ontology, nodes, values=max(4, samples // 2))
        prompt = (
            "You are organising a repository's knowledge graph into an ontology of concepts: domains, "
            f"sub-domains, then subjects of any depth. {task}\n\n" + SYNTAX + "\n\n" + paths + subjects
            + f"Answer with {answer}, in one code block, with `#` comments for the reasoning.\n\n" + in_place
            + "## Folders and what they hold\n"
            + brief(nodes, names=8, subject_min=subject_min, samples=samples, edges=edges, rules=rules)
            + "\n\n## Subjects now (before your rules)\n" + now + subjects_now(ontology, nodes, samples=samples)
            + (f"\n\n## Data records and what they hold\n# For each sub-domain: `key: value count, ...`, "
               "the number of its records that hold key=value. A regex for these looks like `type=range\\b`.\n"
               + held if held else "")
            + (f"\n\n## Problems with your previous answer\n{feedback}\nFix them and answer again."
               if feedback else ""))
        if tokens(prompt) <= max_tokens:
            return prompt
    raise SuggestError(f"the prompt is about {tokens(prompt):,} tokens, over the {max_tokens:,} cap: "
                       "narrow the graph with a .kgraphignore file")


def extract_rules(answer):
    """The rules text in a model's answer: the first code block if there is one, else all of it."""
    match = re.search(r"```[a-z]*\n(.*?)```", answer, re.DOTALL)
    return (match.group(1) if match else answer).strip() + "\n"


def validate(nodes, text, subject_min=SUBJECT_MIN, edges=(), existing=""):
    """Check a proposed rules file against the graph. Returns (problems, report): problems are what a
    retry should fix (unreadable lines, rules that match nothing, groups named after a kind of file
    or code, groups that leave most entities unnamed); the report is for the reader. With
    `existing` (the text of a rules file in use), `text` is checked as lines added after it."""
    try:
        rules = parse_rules(text, "suggestion")
    except ValueError as error:
        return [str(error)], str(error)
    if not rules:
        return ["the answer has no rules"], "no rules"
    kept = parse_rules(existing, "the rules in place") if existing.strip() else []
    ontology = Ontology(nodes, rules=kept + rules, subject_min=subject_min, edges=edges)
    # A group the rules in place already divide is not this answer's to fix.
    before = Ontology(nodes, rules=kept, subject_min=subject_min, edges=edges).ruled if kept else set()
    problems = []
    for rule in rules:
        if not ontology.rule_hits[rule]:
            kind = "subject rule" if isinstance(rule, SubjectRule) else "rule"
            problems.append(f"line {rule.line}: this {kind} matches nothing ({rule.pattern.pattern!r}); "
                            "fix its regex or leave it out")
        names = rule.path if isinstance(rule, SubjectRule) else (rule.domain, rule.subdomain)
        for name in names:
            if name and names_a_kind(name):
                problems.append(f"line {rule.line}: {name!r} is a kind of file or code, not a concept; name the "
                                "group after what its contents are about")
    files = {node["properties"]["path"] for node in nodes.values()}
    placed = sum(count for rule, count in ontology.rule_hits.items() if isinstance(rule, Rule))
    count = f"{len(rules)} rules added to the {len(kept)} in place" if kept else f"{len(rules)} rules"
    report = [f"{count}; {placed:,} of {len(files):,} files placed by a rule, the rest automatically"]
    for item in sorted(ontology.items.values(), key=lambda i: (-i["count"], i["id"])):
        if item["level"] in ("subdomain", "subject") and item["children"]:
            counts = {ontology.items[c]["name"]: ontology.items[c]["count"] for c in item["children"]}
            other = counts.get(OTHER_SUBJECT, 0)
            where = " › ".join(i["name"] for i in ontology.lineage(item["id"]))
            report.append(f"  {where}: {len(counts)} subjects, {other / item['count']:.0%} in {OTHER_SUBJECT}")
            if other / item["count"] > 0.4 and item["id"] in ontology.ruled and item["id"] not in before:
                problem = Problem(f"{where}: {other:,} of {item['count']:,} entities are in {OTHER_SUBJECT}; "
                                  "add rules for them")
                unnamed = next(c for c in item["children"] if ontology.items[c]["name"] == OTHER_SUBJECT)
                names = sample_names(nodes, ontology.members(unnamed))
                problem.examples = [name[:70] for name in names[::max(1, len(names) // UNNAMED_SHOWN)][:UNNAMED_SHOWN]]
                problems.append(problem)
    depth = max((i["depth"] for i in ontology.items.values()), default=0)
    report.append(f"  deepest level: {depth + 1} below the root, entities included")
    return problems, "\n".join(report)


def repair(nodes, text, subject_min=SUBJECT_MIN, edges=(), existing=""):
    """Comment out the lines of a proposed rules file that the checks reject (unreadable, matching
    nothing, or naming a group after a kind of file or code), so that the rest can be used.
    Returns (text, dropped): the text with those lines commented out, each with the reason, and
    how many there were."""
    lines = text.splitlines()

    def drop(number, why):
        lines[number - 1] = f"# ({why}) {lines[number - 1].strip()}"

    dropped = 0
    for number, line in enumerate(lines, 1):
        try:
            parse_rules(line)
        except ValueError:
            drop(number, "cannot be read")
            dropped += 1
    kept = parse_rules(existing, "the rules in place") if existing.strip() else []
    for _ in range(5):  # without a dropped rule, another can be left with nothing to match
        rules = parse_rules("\n".join(lines), "suggestion")
        if not rules:
            break
        ontology = Ontology(nodes, rules=kept + rules, subject_min=subject_min, edges=edges)
        rejected = {}
        for rule in rules:
            names = rule.path if isinstance(rule, SubjectRule) else (rule.domain, rule.subdomain)
            if any(name and names_a_kind(name) for name in names):
                rejected[rule.line] = "named after a kind of file or code"
            elif not ontology.rule_hits[rule]:
                rejected[rule.line] = "matches nothing"
        if not rejected:
            break
        for number, why in rejected.items():
            drop(number, why)
        dropped += len(rejected)
    return "\n".join(lines) + "\n", dropped


def dotenv_key(*folders, name="ANTHROPIC_API_KEY"):
    """`name` from the first `.env` file in `folders` that sets it (lines like NAME=value, with
    optional `export ` and quotes), or None. Only this one setting is read."""
    for folder in folders:
        try:
            lines = (Path(folder) / ".env").read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        for line in lines:
            key, _, value = line.strip().removeprefix("export ").partition("=")
            if key.strip() == name and value.strip():
                return value.strip().strip("\"'")
    return None


def read_stream(lines):
    """Read a streamed Messages API answer (server-sent events, one `data: {...}` line each).
    Returns (text, stop_reason, stop_details, usage); raises SuggestError for an error event."""
    text, stop, details, usage = [], None, None, {}
    for raw in lines:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[5:])
        except ValueError:
            continue
        kind, delta = event.get("type"), event.get("delta") or {}
        if kind == "content_block_start" and (event.get("content_block") or {}).get("type") == "fallback":
            text.clear()  # another model took over: what the first one wrote before declining is not the answer
        elif kind == "content_block_delta" and delta.get("type") == "text_delta":
            text.append(delta.get("text", ""))
        elif kind == "message_delta":
            stop = delta.get("stop_reason") or stop
            details = delta.get("stop_details") or details
            usage = event.get("usage") or usage
        elif kind == "error":
            error = event.get("error") or {}
            raise SuggestError(f"the API stopped with {error.get('type', 'an error')}: "
                               f"{str(error.get('message', ''))[:300]}")
    return "".join(text), stop, details, usage


def api_error(error):
    """A SuggestError for an HTTP error answer, with the API's own message when it has one."""
    raw = error.read().decode(errors="replace")
    error.close()
    try:
        message = json.loads(raw)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = raw
    return SuggestError(f"the API answered {error.code}: {str(message)[:300]}")


def anthropic(prompt, model=None, key=None, folders=(), log=None):
    """One streamed call to the Anthropic Messages API, using only the standard library. The key
    is the ANTHROPIC_API_KEY environment variable, else one set in a `.env` file in `folders`.
    Returns the answer's text; raises SuggestError when there is no complete answer, saying why
    (cut off at the output limit, declined, or an API error)."""
    log = log or (lambda text: None)
    key = key or os.environ.get("ANTHROPIC_API_KEY") or dotenv_key(*folders)
    if not key:
        raise SuggestError("set ANTHROPIC_API_KEY (in the environment or a .env file in the current folder or "
                           "next to the graph), or use --prompt-only and --rules-from")
    model = model or DEFAULT_MODEL
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    # Streamed, so a long answer does not time out. The limit covers the model's thinking as well
    # as its answer: one sized for the answer alone can be used up before any text is written.
    body = {"model": model, "max_tokens": MAX_OUTPUT_TOKENS, "stream": True,
            "messages": [{"role": "user", "content": prompt}]}
    # Optional settings: how hard to think, and another model taking over if a safety classifier
    # declines the request. A model or account that does not accept them answers 400.
    attempts = [({**body, "output_config": {"effort": EFFORT}, "fallbacks": "default"},
                 {**headers, "anthropic-beta": FALLBACK_BETA}), (body, headers)]
    for number, (payload, sent) in enumerate(attempts):
        request = urllib.request.Request(API_URL, json.dumps(payload).encode(), sent)
        try:
            with urllib.request.urlopen(request, timeout=READ_TIMEOUT) as response:
                text, stop, details, usage = read_stream(response)
            break
        except urllib.error.HTTPError as error:
            failure = api_error(error)
            if error.code != 400 or number == len(attempts) - 1:
                raise failure from None
            log(f"{str(failure)[:1].upper()}{str(failure)[1:]}. Asking again without the optional settings.")
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise SuggestError(f"could not reach the API: {error}") from None
    used = usage.get("output_tokens")
    if used is not None:
        log(f"The answer used {used:,} output tokens (thinking included).")
    if stop == "refusal":
        category = (details or {}).get("category")
        raise SuggestError(f"{model} declined the request" + (f" (category: {category})" if category else "")
                           + "; try another --model, or --prompt-only with a model of your choice")
    if stop == "max_tokens":
        raise SuggestError(f"the answer was cut off at the limit of {MAX_OUTPUT_TOKENS:,} output tokens, which "
                           "thinking counts toward; narrow the graph with a .kgraphignore file, or use "
                           "--prompt-only and --rules-from")
    if stop is None:
        raise SuggestError("the connection closed before the answer was complete; try again")
    if not text.strip():
        raise SuggestError(f"{model} returned no text (stop reason: {stop})")
    return text


def divide_line(ontology, item_id):
    """The start of the lines that divide a group, for a model to copy: `subject <its subjects> >
    NAME @ Domain > Sub-domain: REGEX`. None for a group no line can divide: a domain, a group of
    leftovers ("Other"), or one with a character in its name that a rules line gives a meaning."""
    names = [item["name"] for item in ontology.lineage(item_id)]
    if len(names) < 2 or OTHER_SUBJECT in names[2:] or any(UNSPELLABLE.search(name) for name in names):
        return None
    return f"{SUBJECT_PREFIX}{' > '.join(names[2:] + ['NAME'])} @ {names[0]} > {names[1]}: REGEX"


def shown(name):
    """A name as a dividing request shows it: a long one is cut short and marked with an ellipsis."""
    return name if len(name) <= NAME_SHOWN else name[:NAME_SHOWN] + "…"


def groups_to_divide(ontology, nodes, done=(), budget=None, most=None):
    """The groups one dividing request is about, as [(item ID, start of its lines, entity names,
    entity count)]: innermost groups with more than BIG_SUBJECT entities that a line can divide
    and that were not asked about before (`done`). Groups of things with telling names (sections,
    code, data records) come first, then the largest, until their names fill the budget."""
    found = []
    for item_id, members in ontology.leaves().items():
        line = divide_line(ontology, item_id) if len(members) > BIG_SUBJECT and item_id not in done else None
        names = sorted({shown(entity_name(nodes[node_id])) for node_id in members}) if line else []
        records = any(nodes[node_id]["label"] == "data_record" for node_id in members)
        if line and (len(names) > 1 or records):
            plain = 2 * sum(nodes[node_id]["label"] in PLAIN_LABELS for node_id in members) > len(members)
            found.append((plain, -len(members), line, item_id, names))
    budget = DIVIDE_TOKENS if budget is None else budget
    most = DIVIDE_GROUPS if most is None else most
    chosen, used = [], 0
    for _, size, line, item_id, names in sorted(found):
        cost = tokens("; ".join(names))
        if chosen and (used + cost > budget or len(chosen) >= most):
            break
        chosen.append((item_id, line, names, -size))
        used += cost
    return chosen


def divide_prompt(nodes, ontology, groups, feedback=""):
    """The prompt of a dividing request: each group with the start of its lines, the name of every
    entity in it and, for data records, the values they share."""
    listing = []
    for item_id, line, names, count in groups:
        listing.append(f"{line}   ({count:,} entities)\n  " + "; ".join(names))
        records = [nodes[node_id] for node_id in ontology.members(item_id) if nodes[node_id]["label"] == "data_record"]
        if len(records) >= RECORDS_MIN:
            shared = {key: [(value, count) for value, count in counts.most_common(8) if count > 1]
                      for key, counts in record_values(records).items()}
            ranked = sorted((key for key in shared if shared[key]), key=lambda key: (-sum(c for _, c in shared[key]), key))
            listing.append("  values its records share: " + " | ".join(
                f"{key}: " + ", ".join(f"{value} {count}" for value, count in shared[key]) for key in ranked[:4]))
    return (
        "A repository's knowledge graph is organised into an ontology of concepts by a rules file. Some of its "
        "groups still hold too many entities to take in at once. Write the lines to add to the rules file that "
        "divide each group listed under \"Groups to divide\" by concept.\n\n"
        + SYNTAX.replace('"Subjects now"', '"Groups to divide"') + "\n\n"
        "Each group is shown with the start of its lines, how many entities it holds and the name of every one of "
        "them, separated by `; `. Copy the start of the line, with the concept in place of NAME and, in place of "
        "REGEX, a regex that matches the entities of that concept. Make 3 to 9 groups from each one, named in the "
        f"project's own vocabulary, so that none holds more than {BIG_SUBJECT} entities where the names allow it: "
        "divide a part that is still too large again with a longer line (`... > Part > NAME`). Every name is "
        "listed, so cover them all: an entity no line matches goes to \"Other\". A regex can spell names out, "
        "`^(Long rest|Short rest)$`, where `^` and `$` are the ends of the name; a name that ends in … was cut "
        "short here, so match its start only. Where the values of a group's "
        "records are shown, divide it by those values, not by names. Group by what the entities are about, never "
        "by their order, their numbering or the first letter of their names. Use plain regexes (matching ignores "
        "case) and no lookbehind. Every regex must match something.\n\n"
        "Answer with the lines to add only, in one code block.\n\n## Groups to divide\n" + "\n".join(listing)
        + (f"\n\n## Problems with your previous answer\n{feedback}\nFix them and answer again." if feedback else ""))


def deepen(nodes, complete, rules_text, rounds, subject_min=SUBJECT_MIN, log=print, edges=(),
           requests=DIVIDE_REQUESTS):
    """Divide the groups that still hold more than BIG_SUBJECT entities, in up to `rounds` rounds:
    each round asks about every such group (at most `requests` requests of a few groups each, with
    all their names in view), and the next round divides the parts that are still too large.
    `rules_text` is the rules so far (a whole file); returns the lines the rounds add to it ("" if
    none). A request whose answer cannot be used is skipped."""
    added, done = "", set()
    for number in range(1, rounds + 1):
        so_far = rules_text.rstrip() + "\n" + added
        ontology = Ontology(nodes, rules=parse_rules(so_far, "the rules so far"), subject_min=subject_min, edges=edges)
        large = sum(len(members) > BIG_SUBJECT for members in ontology.leaves().values())
        batches, asked = [], set(done)
        while len(batches) < requests:
            groups = groups_to_divide(ontology, nodes, asked)
            if not groups:
                break
            batches.append(groups)
            asked.update(item_id for item_id, *_ in groups)
        if not batches:
            log(f"{large:,} groups hold more than {BIG_SUBJECT} entities, none that a line can divide and that was "
                "not asked about already.")
            break
        done |= asked
        log(f"Round {number} of {rounds}: {large:,} groups hold more than {BIG_SUBJECT} entities; asking to divide "
            f"{sum(len(groups) for groups in batches)} of them in {len(batches)} request(s).")
        found = ""
        for index, groups in enumerate(batches, 1):
            log(f"Request {index} of {len(batches)}: {len(groups)} group(s), "
                f"{sum(count for *_, count in groups):,} entities.")
            try:
                lines, _ = suggest(nodes, complete, subject_min, log=log, edges=edges, existing=so_far + found,
                                   prompt=lambda feedback, groups=groups: divide_prompt(nodes, ontology, groups, feedback))
            except SuggestError as error:
                log(f"Request {index} gave nothing that can be used ({error}); skipping its groups.")
                continue
            found += "\n" + lines
        if not found:
            log(f"Round {number} gave nothing that can be used; stopping here.")
            break
        added += f"\n# Round {number}: large groups divided further\n" + found.lstrip("\n")
    return added


def shape(nodes, rules_text, subject_min=SUBJECT_MIN, edges=()):
    """One line on the tree some rules give: its innermost groups and how many are still large."""
    ontology = Ontology(nodes, rules=parse_rules(rules_text, "the rules"), subject_min=subject_min, edges=edges)
    sizes = [len(members) for members in ontology.leaves().values()]
    depth = max((item["depth"] for item in ontology.items.values()), default=0)
    return (f"{len(sizes):,} groups at the bottom of the tree, {sum(size > BIG_SUBJECT for size in sizes):,} of them "
            f"with more than {BIG_SUBJECT} entities; deepest level: {depth + 1} below the root, entities included")


def suggest(nodes, complete, subject_min=SUBJECT_MIN, max_tokens=MAX_PROMPT_TOKENS, log=print, edges=(), existing="",
            prompt=None):
    """Ask `complete(prompt) -> text` for rules (lines to add to `existing`, if given), check them,
    and ask once more with the problems. If the second answer has problems too, it is still used:
    the lines the checks reject are commented out and what is left to review is listed at its
    top, so an answer with usable rules is never thrown away. Returns (rules_text, report);
    raises SuggestError if no rule can be used. `prompt(feedback) -> text` replaces the usual
    prompt (see divide_prompt)."""
    prompt = prompt or (lambda feedback: build_prompt(nodes, subject_min, max_tokens, feedback, edges, existing))
    feedback = ""
    for attempt in (1, 2):
        text = extract_rules(complete(prompt(feedback)))
        problems, report = validate(nodes, text, subject_min, edges, existing)
        if not problems:
            return text, report
        # The model cannot name what it has not seen: show it some of the entities a problem is about.
        feedback = "\n".join(f"- {problem}" + (f" Some of them: {'; '.join(problem.examples)}"
                                               if getattr(problem, "examples", ()) else "")
                             for problem in problems[:20])
        more = f"\n- ... and {len(problems) - 8} more" if len(problems) > 8 else ""
        log(f"Attempt {attempt}: {len(problems)} problem{'' if len(problems) == 1 else 's'}"
            + ("; asking once more:\n" if attempt == 1 else ":\n")
            + "\n".join(f"- {problem}" for problem in problems[:8]) + more)
    text, dropped = repair(nodes, text, subject_min, edges, existing)
    if not parse_rules(text, "suggestion"):
        raise SuggestError("the second answer has no rule that can be used, so nothing was written")
    problems, report = validate(nodes, text, subject_min, edges, existing)
    notes = ([f"{dropped} line{' is' if dropped == 1 else 's are'} commented out, each with the reason"]
             if dropped else []) + problems
    if not notes:
        return text, report
    log("Keeping what can be used of the second answer. To review:\n" + "\n".join(f"- {note}" for note in notes))
    return "# To review before using these rules:\n" + "".join(f"# - {note}\n" for note in notes) + text, report


def run(args, nodes, edges=()):
    """The `k-graph-ontology --suggest` command. Returns the exit code."""
    out = lambda text: print(text, file=sys.stderr)  # noqa: E731
    existing = ""
    try:
        if args.rules:
            existing = args.rules.read_text(encoding="utf-8")
            in_place = len(parse_rules(existing, args.rules.name))
            out(f"Starting from the {in_place} rules in {args.rules}: the answer is lines to add to them.")
        if args.rules_from:
            text = extract_rules(args.rules_from.read_text(encoding="utf-8"))
            problems, report = validate(nodes, text, args.subject_min, edges, existing)
            out(report)
            if problems:
                out("Problems:\n" + "\n".join(f"- {problem}" for problem in problems))
                return 1
        else:
            # With rules in place, --deepen asks only for its large groups to be divided.
            dividing = args.deepen > 0 and bool(existing.strip())
            if dividing:
                ontology = Ontology(nodes, rules=parse_rules(existing, args.rules.name), subject_min=args.subject_min,
                                    edges=edges)
                groups = groups_to_divide(ontology, nodes)
                if not groups:
                    out(f"No group with more than {BIG_SUBJECT} entities that a line can divide: nothing to ask.")
                    return 0
                prompt = divide_prompt(nodes, ontology, groups)
            else:
                prompt = build_prompt(nodes, args.subject_min, edges=edges, existing=existing)
            if args.prompt_only:
                buffer = getattr(sys.stdout, "buffer", None)
                (buffer.write((prompt + "\n").encode("utf-8")) if buffer else print(prompt))
                out(f"About {tokens(prompt):,} tokens. Save the model's answer to a file and check it with "
                    "--suggest --rules-from FILE.")
                return 0
            what = ("entity names and values shared by data records" if dividing else
                    "folder, type and entity names, values shared by data records"
                    + (", and the rules file," if existing.strip() else ""))
            again = args.deepen - 1 if dividing else args.deepen
            out(f"This sends about {tokens(prompt):,} tokens of {what} (no source code or text) to the Anthropic "
                f"API, model {args.model or DEFAULT_MODEL}. Use --prompt-only to see exactly what."
                + (f" Then, to divide the large groups, up to {again} more request{'' if again == 1 else 's'} of "
                   f"about {DIVIDE_TOKENS + 1500:,} tokens of entity names each. A request whose answer has problems "
                   "is sent once more." if again > 0 else ""))
            if not args.yes:
                if not sys.stdin or not sys.stdin.isatty():
                    out("Not sending: there is no terminal to confirm on. Pass --yes, or use --prompt-only.")
                    return 2
                if input("Send it? [y/N] ").strip().lower() not in ("y", "yes"):
                    return 2
            ask = lambda prompt: anthropic(prompt, args.model, folders=(Path.cwd(), args.graph.parent), log=out)  # noqa: E731
            out("Waiting for the answer; this can take a few minutes.")
            if dividing:
                text = deepen(nodes, ask, existing, args.deepen, args.subject_min, out, edges).lstrip("\n")
                if not text:
                    raise SuggestError("no group was divided, so nothing was written")
            else:
                text, report = suggest(nodes, ask, args.subject_min, log=out, edges=edges, existing=existing)
                out(report)
                if args.deepen > 0:
                    text += deepen(nodes, ask, text, args.deepen, args.subject_min, out, edges)
            if args.deepen > 0:
                out(shape(nodes, existing + "\n" + text, args.subject_min, edges))
    except (SuggestError, OSError, ValueError) as error:
        out(f"k-graph-ontology: {error}")
        return 1
    if existing.strip():
        text = existing.replace("\r\n", "\n").rstrip() + "\n\n# Added by k-graph-ontology --suggest\n" + text
    target = args.suggest_output or args.graph.parent / SUGGESTED_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"# Proposed by k-graph-ontology --suggest; review it, then save it as {RULES_PATH} "
                      "in the repository.\n" + text, encoding="utf-8", newline="\n")
    out(f"Wrote {target}. Review it, then copy it to {RULES_PATH} in the repository "
        f"(k-graph-ontology {args.graph.name} --rules {target} to look at the result first).")
    return 0
