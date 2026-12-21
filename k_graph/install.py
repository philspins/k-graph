"""Set up k-graph for Claude Code in a repository, take it out again, and check that it works.

    k-graph-mcp install [--global] [--dry-run] [--yes]
    k-graph-mcp uninstall [--global] [--dry-run] [--yes]
    k-graph-mcp doctor

`install` merges, and never replaces, these: the `k-graph` entry in `.mcp.json`, the SessionStart
and UserPromptSubmit hooks in `.claude/settings.local.json`, the skills in `.claude/skills/`, and a
marked block in `CLAUDE.md`. With `--global` the hooks, skills and CLAUDE.md go to `~/.claude/`
instead (the MCP server is then registered with `claude mcp add --scope user`). It shows what will
change and asks first. Everything it writes is recognisable, so `uninstall` removes only that.
"""

import argparse
import difflib
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .memory import MemoryBank, MemoryBankError

SKILLS = ("kgraph-doc-sync", "kgraph-memory", "kgraph-ontology")
BLOCK_START, BLOCK_END = "<!-- k-graph:start -->", "<!-- k-graph:end -->"
EVENTS = ("SessionStart", "UserPromptSubmit")
INSTRUCTIONS = f"""{BLOCK_START}
## k-graph memory bank

This repository has a k-graph memory bank (the `k-graph` MCP server): a knowledge graph that links
documents to the code and data they name, plus notes saved by earlier sessions.

- Start a task with `overview` and `recall`. Before changing a file, call `related` on it.
- Save lasting lessons with `remember`, anchored to the files they are about. Never save secrets.
- A note flagged "changed" is about code edited since it was saved: check it, then `reaffirm` or
  `forget` it. Before finishing, follow the `kgraph-doc-sync` skill so documents match the code.
{BLOCK_END}
"""


class InstallError(Exception):
    """Something that stops setup or removal, with what to do about it."""


@dataclass
class Change:
    path: Path
    old: str | None  # None if the file does not exist
    new: str | None  # None to delete it

    @property
    def action(self):
        if self.old == self.new:
            return "unchanged"
        return "create" if self.old is None else "delete" if self.new is None else "update"


def is_ours(command):
    return "k-graph-mcp" in command or "k_graph.mcp_server" in command


def read_json(path):
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None, None
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as error:
        raise InstallError(f"{path} is not valid JSON ({error}); fix it or move it aside, then run this again") from None
    if not isinstance(data, dict):
        raise InstallError(f"{path} does not hold a JSON object")
    return text, data


def dump(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def targets(repository, home, scope):
    claude = (home if scope == "global" else repository) / ".claude"
    return {
        "mcp": None if scope == "global" else repository / ".mcp.json",
        "settings": claude / ("settings.json" if scope == "global" else "settings.local.json"),
        "skills": claude / "skills",
        "instructions": claude / "CLAUDE.md" if scope == "global" else repository / "CLAUDE.md",
    }


def skill_text(name):
    return resources.files("k_graph").joinpath("skills", name, "SKILL.md").read_text(encoding="utf-8")


def without_ours(entries):
    """A hook event's entries without those that run k-graph."""
    return [entry for entry in entries
            if not any(is_ours(hook.get("command", "")) for hook in entry.get("hooks", []))]


def merge_block(text, block):
    """text with the k-graph block added, or replaced if it is already there."""
    if text and BLOCK_START in text and BLOCK_END in text:
        before, _, rest = text.partition(BLOCK_START)
        _, _, after = rest.partition(BLOCK_END)
        return before + block.rstrip("\n") + after
    return (text.rstrip("\n") + "\n\n" if text else "") + block


def remove_block(text):
    """text without the k-graph block ('' if nothing else is left)."""
    if BLOCK_START not in text or BLOCK_END not in text:
        return text
    before, _, rest = text.partition(BLOCK_START)
    _, _, after = rest.partition(BLOCK_END)
    joined = "\n\n".join(part.strip("\n") for part in (before, after) if part.strip())
    return joined + "\n" if joined else ""


def plan_install(repository, home, scope):
    from .mcp_server import config

    where = targets(repository, home, scope)
    settings = config(repository)[".claude/settings.local.json"]
    changes = []
    if where["mcp"]:
        text, data = read_json(where["mcp"])
        data = data or {}
        data.setdefault("mcpServers", {})["k-graph"] = config(repository)[".mcp.json"]["mcpServers"]["k-graph"]
        changes.append(Change(where["mcp"], text, dump(data)))
    text, data = read_json(where["settings"])
    data = data or {}
    hooks = data.setdefault("hooks", {})
    for event in EVENTS:
        hooks[event] = [*without_ours(hooks.get(event, [])), *settings["hooks"][event]]
    changes.append(Change(where["settings"], text, dump(data)))
    for name in SKILLS:
        path = where["skills"] / name / "SKILL.md"
        changes.append(Change(path, path.read_text(encoding="utf-8") if path.is_file() else None, skill_text(name)))
    path = where["instructions"]
    text = path.read_text(encoding="utf-8") if path.is_file() else None
    changes.append(Change(path, text, merge_block(text or "", INSTRUCTIONS)))
    return changes


def plan_uninstall(repository, home, scope):
    where = targets(repository, home, scope)
    changes = []
    if where["mcp"]:
        text, data = read_json(where["mcp"])
        if data is not None:
            servers = data.get("mcpServers", {})
            if is_ours(servers.get("k-graph", {}).get("command", "")):
                del servers["k-graph"]
            if not servers:
                data.pop("mcpServers", None)
            changes.append(Change(where["mcp"], text, dump(data) if data else None))
    text, data = read_json(where["settings"])
    if data is not None:
        hooks = data.get("hooks", {})
        for event in EVENTS:
            if event in hooks:
                hooks[event] = without_ours(hooks[event])
                if not hooks[event]:
                    del hooks[event]
        if not hooks:
            data.pop("hooks", None)
        changes.append(Change(where["settings"], text, dump(data) if data else None))
    for name in SKILLS:
        path = where["skills"] / name / "SKILL.md"
        if path.is_file():
            changes.append(Change(path, path.read_text(encoding="utf-8"), None))
    path = where["instructions"]
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        cleaned = remove_block(text)
        changes.append(Change(path, text, cleaned or None))
    return changes


def preview(changes, out):
    for change in changes:
        out(f"{change.action:>9}  {change.path}")
        if change.action in ("update", "delete") or (change.action == "create" and change.path.suffix == ".json"):
            diff = difflib.unified_diff((change.old or "").splitlines(), (change.new or "").splitlines(),
                                        lineterm="", n=1)
            for line in list(diff)[2:]:
                out(f"            {line}")


def apply(changes):
    for change in changes:
        if change.action == "unchanged":
            continue
        if change.new is None:
            change.path.unlink(missing_ok=True)
            for parent in (change.path.parent, change.path.parent.parent):
                try:
                    if parent.name in SKILLS or parent.name == "skills":
                        parent.rmdir()  # only when empty
                except OSError:
                    pass
            continue
        change.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = change.path.with_name(change.path.name + ".k-graph-tmp")
        temporary.write_text(change.new, encoding="utf-8", newline="\n")
        temporary.replace(change.path)


def run(command, repository, home, scope, yes, dry_run, out, confirm):
    changes = (plan_install if command == "install" else plan_uninstall)(repository, home, scope)
    if not any(change.action != "unchanged" for change in changes):
        out("Nothing to change: already " + ("set up." if command == "install" else "removed."))
        return 0
    preview(changes, out)
    if dry_run:
        out("Dry run: nothing was written.")
        return 0
    if not yes and not confirm("Apply these changes?"):
        out("Cancelled; nothing was written.")
        return 1
    apply(changes)
    out(("Installed. " if command == "install" else "Removed. ") + (
        "Restart Claude Code to load the server; run `k-graph-mcp doctor` to check it." if command == "install" else ""))
    if command == "install" and scope == "global":
        out("Register the server for every project with: claude mcp add --scope user k-graph -- k-graph-mcp")
    return 0


# ---------- doctor ----------

def hook_commands(settings_paths):
    """{event: command} for the k-graph hook found in the first of these settings files that has one."""
    found = {}
    for path in settings_paths:
        try:
            _, data = read_json(path)
        except InstallError:
            continue
        for event in EVENTS:
            for entry in (data or {}).get("hooks", {}).get(event, []):
                for hook in entry.get("hooks", []):
                    if is_ours(hook.get("command", "")):
                        found.setdefault(event, hook["command"])
    return found


def doctor(repository, home, graph=None, notes=None, timeout=60):
    """[(status, message)] with status 'ok', 'warn' or 'FAIL'."""
    results = []

    def add(status, message):
        results.append((status, message))

    bank = None
    try:
        bank = MemoryBank(repository, graph, notes)
        index = bank.index
        add("ok", f"graph {bank.graph_path} loads: {len(index.nodes):,} nodes, {len(index.edges):,} edges")
    except MemoryBankError as error:
        add("FAIL", str(error))
    if bank and bank._index is not None:
        if not bank.index.receipt:
            add("warn", "the graph has no build receipt: rebuild it to record how it was made")
        fresh = bank.freshness()
        stale = len(fresh["changed"]) + len(fresh["missing"])
        add("warn" if stale else "ok",
            f"{stale} files changed or gone since the graph was built: rebuild it" if stale else "the graph is up to date")
        counts, attention = bank.check_notes()
        total = len(bank.notes())
        add("warn" if attention else "ok",
            f"{len(attention)} of {total} notes need a look: {', '.join(attention[:5])}" if attention
            else f"{total} notes, none need a look")
        if counts["unstamped"]:
            add("warn", f"{counts['unstamped']} notes have no code hash: run k-graph-mcp --stamp")
    where = targets(repository, home, "project")
    _, mcp = read_json(where["mcp"]) if where["mcp"].is_file() else (None, None)
    entry = (mcp or {}).get("mcpServers", {}).get("k-graph")
    add("ok" if entry else "warn", ".mcp.json registers the k-graph server" if entry
        else "the k-graph server is not in .mcp.json: run k-graph-mcp install (or claude mcp add)")
    commands = hook_commands([where["settings"], repository / ".claude" / "settings.json",
                              targets(repository, home, "global")["settings"]])
    for event in EVENTS:
        if event not in commands:
            add("warn", f"no k-graph {event} hook: run k-graph-mcp install")
    if "SessionStart" in commands:
        payload = json.dumps({"hook_event_name": "SessionStart", "cwd": str(repository)}).encode()
        try:
            result = subprocess.run(commands["SessionStart"], shell=True, input=payload, capture_output=True,
                                    timeout=timeout, cwd=repository)
            output = result.stdout.decode("utf-8", errors="replace").strip()
            if result.returncode == 0 and output:
                add("ok", "the SessionStart hook runs and prints: " + output[:80].replace("\n", " ") + "...")
            else:
                add("FAIL", "the SessionStart hook ran but printed nothing" if result.returncode == 0
                    else f"the SessionStart hook exited {result.returncode}: "
                         + result.stderr.decode("utf-8", errors="replace").strip()[:200])
        except (OSError, subprocess.SubprocessError) as error:
            add("FAIL", f"the SessionStart hook could not run ({error})")
    missing = [name for name in SKILLS if not (where["skills"] / name / "SKILL.md").is_file()
               and not (targets(repository, home, "global")["skills"] / name / "SKILL.md").is_file()]
    add("warn" if missing else "ok", f"skills not installed: {', '.join(missing)}" if missing else "skills are installed")
    notes_path = bank.notes_path if bank else repository / ".k-graph" / "memory.jsonl"
    if notes_path.is_file():
        bad = 0
        for line in notes_path.read_text(encoding="utf-8").splitlines():
            try:
                note = json.loads(line)
            except ValueError:
                note = None
            bad += not (isinstance(note, dict) and note.get("id") and note.get("text"))
        add("warn" if bad else "ok", f"{bad} lines of {notes_path.name} cannot be read as notes" if bad
            else f"{notes_path.name} is readable")
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(prog="k-graph-mcp", description="Set up k-graph for Claude Code, remove it, or check it.")
    parser.add_argument("command", choices=("install", "uninstall", "doctor"))
    parser.add_argument("--repository", type=Path, default=Path.cwd(), help="The repository (default: the current folder)")
    parser.add_argument("--global", dest="scope", action="store_const", const="global", default="project",
                        help="Use ~/.claude for the hooks, skills and CLAUDE.md instead of this repository")
    parser.add_argument("--yes", "-y", action="store_true", help="Apply without asking")
    parser.add_argument("--dry-run", action="store_true", help="Show what would change and write nothing")
    parser.add_argument("--graph", type=Path, help="doctor: the graph file (default: found in the repository)")
    parser.add_argument("--notes", type=Path, help="doctor: the notes file")
    args = parser.parse_args(argv)
    repository = args.repository.resolve()

    def out(text):
        buffer = getattr(sys.stdout, "buffer", None)
        if buffer is None:
            print(text)
        else:
            buffer.write((text + "\n").encode("utf-8"))
            buffer.flush()

    def confirm(question):
        if not sys.stdin or not sys.stdin.isatty():
            raise InstallError("this needs confirmation but there is no terminal: pass --yes, or --dry-run to look")
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")

    try:
        if args.command == "doctor":
            results = doctor(repository, Path.home(), args.graph, args.notes)
            for status, message in results:
                out(f"{status:>4}  {message}")
            return 1 if any(status == "FAIL" for status, _ in results) else 0
        return run(args.command, repository, Path.home(), args.scope, args.yes, args.dry_run, out, confirm)
    except InstallError as error:
        print(f"k-graph-mcp: {error}", file=sys.stderr)
        return 2
