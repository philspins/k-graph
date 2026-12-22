"""Propose a `.kgraph-ontology` rules file with a model's help (opt-in: `k-graph-ontology --suggest`).

k-graph itself never calls a model. This command only drafts the rules file: the model sees folder,
type and entity names (never source code or the text of sections), proposes concept names at the
depth the repository needs, and the answer is checked here before anything is written. The result
is a plain file you read, edit and commit, so the tree stays the same for the same graph and rules.

Without an API key, `--prompt-only` prints the prompt for any model or agent, and `--rules-from FILE`
checks the answer.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request

from pathlib import Path

from .ontology import (OTHER_SUBJECT, RULES_FILE, SUBJECT_MIN, SUGGESTED_FILE, Ontology, Rule, SubjectRule, brief,
                       parse_rules)

DEFAULT_MODEL = "claude-sonnet-5-5"
API_URL = "https://api.anthropic.com/v1/messages"
MAX_PROMPT_TOKENS = 30000
MAX_LISTED = 40  # a type with more subjects than this is summarised, not listed
BIG_SUBJECT = 12  # a subject with more entities than this is worth splitting again
SYNTAX = f"""The rules file has two kinds of line. Blank lines and lines starting with # are ignored.

1. Where files belong: `Domain > Sub-domain: regex` or `Domain: regex`. The regex is searched for in
   repository-relative file paths and the first matching line places the file. Domains and
   sub-domains are concepts a newcomer would use (for example "Rules engine > Combat"), not folder names.
2. How a large group of entities is divided: `subject Name: regex`, and deeper groups with
   `subject Name > Sub-name: regex` (any depth). The regex is searched for, ignoring case, in an
   entity's name and the first 400 characters of its text, and the first matching line wins;
   entities no line matches go to "{OTHER_SUBJECT}". `subject Name @ Domain > Sub-domain: regex` limits a
   line to that part of the tree. A name in a `subject A > B` line must be a subject that exists:
   either one you named in a `subject A: regex` line, or one listed below under "Subjects now"."""


class SuggestError(Exception):
    pass


def tokens(text):
    """A rough token count: characters divided by four."""
    return len(text) // 4


def subjects_now(ontology, nodes, big=BIG_SUBJECT, samples=20):
    """The automatic subjects of each large type, with entity names for the big ones."""
    lines = []
    for item in sorted(ontology.items.values(), key=lambda i: (-i["count"], i["id"])):
        if item["level"] != "type" or not item["children"]:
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
                names = sorted(nodes[n]["properties"].get("name") or nodes[n]["properties"].get("title") or ""
                               for n in ontology.members(child_id))
                step = max(1, len(names) // samples)
                line += ": " + "; ".join(name[:70] for name in names[::step][:samples])
            lines.append(line)
    return "\n".join(lines)


def build_prompt(nodes, subject_min=SUBJECT_MIN, max_tokens=MAX_PROMPT_TOKENS, feedback=""):
    """The prompt for a model, shrinking the name samples until it fits `max_tokens`."""
    ontology = Ontology(nodes, subject_min=subject_min)
    for samples in (25, 15, 8, 4):
        prompt = (
            "You are organising a repository's knowledge graph into an ontology: domains, sub-domains, "
            "types, then subjects of any depth. Write a rules file for it.\n\n" + SYNTAX + "\n\n"
            "Choose the depth the repository needs: a small one needs few groups, a large one more. Aim for "
            f"3 to 9 groups at each level, split any subject over {BIG_SUBJECT} entities again, and use names "
            "from the project's own vocabulary. Every regex must match something. Use plain "
            "regexes (matching already ignores case) and no lookbehind.\n\n"
            "Answer with the rules file only, in one code block, with `#` comments for the reasoning.\n\n"
            "## Folders and what they hold\n" + brief(nodes, names=8, subject_min=subject_min, samples=samples)
            + "\n\n## Subjects now (before your rules)\n" + subjects_now(ontology, nodes, samples=samples)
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


def validate(nodes, text, subject_min=SUBJECT_MIN):
    """Check a proposed rules file against the graph. Returns (problems, report): problems are what a
    retry should fix (unreadable lines, rules that match nothing); the report is for the reader."""
    try:
        rules = parse_rules(text, "suggestion")
    except ValueError as error:
        return [str(error)], str(error)
    if not rules:
        return ["the answer has no rules"], "no rules"
    ontology = Ontology(nodes, rules=rules, subject_min=subject_min)
    problems = []
    for rule in rules:
        if not ontology.rule_hits[rule]:
            kind = "subject rule" if isinstance(rule, SubjectRule) else "rule"
            problems.append(f"line {rule.line}: this {kind} matches nothing ({rule.pattern.pattern!r}); "
                            "fix its regex or leave it out")
    files = {node["properties"]["path"] for node in nodes.values()}
    placed = sum(count for rule, count in ontology.rule_hits.items() if isinstance(rule, Rule))
    report = [f"{len(rules)} rules; {placed:,} of {len(files):,} files placed by a rule, the rest automatically"]
    for item in sorted(ontology.items.values(), key=lambda i: (-i["count"], i["id"])):
        if item["level"] in ("type", "subject") and item["children"]:
            counts = {ontology.items[c]["name"]: ontology.items[c]["count"] for c in item["children"]}
            other = counts.get(OTHER_SUBJECT, 0)
            where = " › ".join(i["name"] for i in ontology.lineage(item["id"]))
            report.append(f"  {where}: {len(counts)} subjects, {other / item['count']:.0%} in {OTHER_SUBJECT}")
            if other / item["count"] > 0.4 and any(isinstance(r, SubjectRule) and ontology.rule_hits[r] for r in rules):
                problems.append(f"{where}: {other:,} of {item['count']:,} entities are in {OTHER_SUBJECT}; "
                                "add rules for them")
    depth = max((i["depth"] for i in ontology.items.values()), default=0)
    report.append(f"  deepest level: {depth + 1} below the root, entities included")
    return problems, "\n".join(report)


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


def anthropic(prompt, model=None, key=None, folders=()):
    """One call to the Anthropic Messages API, using only the standard library. The key is the
    ANTHROPIC_API_KEY environment variable, else one set in a `.env` file in `folders`."""
    key = key or os.environ.get("ANTHROPIC_API_KEY") or dotenv_key(*folders)
    if not key:
        raise SuggestError("set ANTHROPIC_API_KEY (in the environment or a .env file in the current folder or "
                           "next to the graph), or use --prompt-only and --rules-from")
    body = json.dumps({"model": model or DEFAULT_MODEL, "max_tokens": 8000,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    request = urllib.request.Request(API_URL, body, {
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        raise SuggestError(f"the API answered {error.code}: {error.read().decode(errors='replace')[:300]}") from None
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise SuggestError(f"could not reach the API: {error}") from None
    return "".join(block.get("text", "") for block in data.get("content", []))


def suggest(nodes, complete, subject_min=SUBJECT_MIN, max_tokens=MAX_PROMPT_TOKENS, log=print):
    """Ask `complete(prompt) -> text` for rules, check them, and retry once with the problems.
    Returns (rules_text, report); raises SuggestError if the second answer is still unacceptable."""
    feedback = ""
    for attempt in (1, 2):
        text = extract_rules(complete(build_prompt(nodes, subject_min, max_tokens, feedback)))
        problems, report = validate(nodes, text, subject_min)
        if not problems:
            return text, report
        feedback = "\n".join(f"- {problem}" for problem in problems[:20])
        log(f"Attempt {attempt}: {len(problems)} problems" + ("; asking once more." if attempt == 1 else "."))
    raise SuggestError("the second answer still has problems, so nothing was written:\n" + feedback)


def run(args, nodes):
    """The `k-graph-ontology --suggest` command. Returns the exit code."""
    out = lambda text: print(text, file=sys.stderr)  # noqa: E731
    try:
        if args.rules_from:
            text = extract_rules(args.rules_from.read_text(encoding="utf-8"))
            problems, report = validate(nodes, text, args.subject_min)
            out(report)
            if problems:
                out("Problems:\n" + "\n".join(f"- {problem}" for problem in problems))
                return 1
        else:
            prompt = build_prompt(nodes, args.subject_min)
            if args.prompt_only:
                buffer = getattr(sys.stdout, "buffer", None)
                (buffer.write((prompt + "\n").encode("utf-8")) if buffer else print(prompt))
                out(f"About {tokens(prompt):,} tokens. Save the model's answer to a file and check it with "
                    "--suggest --rules-from FILE.")
                return 0
            out(f"This sends about {tokens(prompt):,} tokens of folder, type and entity names (no source code or "
                f"text) to the Anthropic API, model {args.model or DEFAULT_MODEL}. Use --prompt-only to see exactly what.")
            if not args.yes:
                if not sys.stdin or not sys.stdin.isatty():
                    out("Not sending: there is no terminal to confirm on. Pass --yes, or use --prompt-only.")
                    return 2
                if input("Send it? [y/N] ").strip().lower() not in ("y", "yes"):
                    return 2
            text, report = suggest(nodes, lambda prompt: anthropic(prompt, args.model, folders=(Path.cwd(), args.graph.parent)), args.subject_min, log=out)
            out(report)
    except (SuggestError, OSError) as error:
        out(f"k-graph-ontology: {error}")
        return 1
    target = args.suggest_output or args.graph.parent / SUGGESTED_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"# Proposed by k-graph-ontology --suggest; review it, then save it as {RULES_FILE}.\n" + text,
                      encoding="utf-8", newline="\n")
    out(f"Wrote {target}. Review it, then copy it to {RULES_FILE} in the repository "
        f"(k-graph-ontology {args.graph.name} --rules {target} to look at the result first).")
    return 0
