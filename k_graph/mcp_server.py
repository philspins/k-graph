"""k-graph as a memory bank for coding agents: an MCP server, and hooks for Claude Code.

The server speaks the Model Context Protocol over stdio (newline-delimited JSON-RPC 2.0) with
only the standard library. Claude Code starts it in the project folder:

    claude mcp add k-graph -- k-graph-mcp

`k-graph-mcp install` sets this up (server, hooks, skills) and `k-graph-mcp doctor` checks it.
`k-graph-mcp --hook` is a Claude Code hook command: on SessionStart it prints a short orientation,
on UserPromptSubmit the graph nodes and saved notes that match names in the prompt. Claude Code
adds what a hook prints to the conversation. `k-graph-mcp --print-config` prints both settings.
"""

import argparse
import json
import shutil
import sys
import time
import traceback
from contextlib import redirect_stdout
from pathlib import Path

from . import usage
from .memory import MemoryBank, MemoryBankError

VERSION = "0.1.0"
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = """\
k-graph is this repository's memory bank: an evidence-backed knowledge graph that links design,
rules and planning documents to the code symbols, data keys and files they name (every link cites
a path and line), grouped into domains, sub-domains and types, plus notes that agents saved.

- Start a task with overview (or ontology) to get the map, and recall to see saved notes.
- Before changing a file, call related on it: it lists the documents that describe that file or
  its symbols, and notes anchored to it. Keep those documents and the code consistent.
- Use search to find where something is defined or described, and node for one node's source,
  links and evidence.
- When you learn something a later session would want (a decision, a gotcha, a convention, where
  something lives), save it with remember, anchored to the files or symbols it is about. Keep each
  note short and factual; do not save secrets.
- Links are candidates found by name matching, not proof that code implements a rule. A link or
  note marked stale no longer matches the files: check it before relying on it. A note flagged
  "changed" is about code that was edited after the note was saved: read the code, and if the note
  still holds, call reaffirm; if not, forget it and remember the corrected version.
- If the graph is older than recent changes, call rebuild.
- Domains, sub-domains and subjects are named by concept in the repository's
  .k-graph/.kgraph-ontology file (lines like "Rules engine > Combat: ^src/combat/" and
  "subject Resting: long rest|short rest").
  When asked to improve the grouping, or when the groups are only folder or file-kind names, edit
  that file; the memory bank regroups at once. Name a group after what it is about, never after a
  kind of file or code (no "Classes", "Sections" or "Data files")."""

STRING = {"type": "string"}
TOOLS = [
    {"name": "overview", "readOnly": True,
     "description": "The repository map: graph size and freshness, domains and sub-domains with their commonest "
                    "node types, the most-referenced documents and code, and how many notes are saved. Call first.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "search", "readOnly": True,
     "description": "Find nodes (files, code symbols, data keys, document sections, assets) whose name, path or "
                    "section text contains all the words. Exact names rank first. Also lists matching notes.",
     "inputSchema": {"type": "object", "required": ["query"], "properties": {
         "query": {**STRING, "description": "Words, a name (ScenarioLoader, roll_dice) or a path fragment"},
         "type": {**STRING, "description": "Only this node type: class, method, function, test, section, "
                                           "document, code file, data file, data key, image, ..."},
         "domain": {**STRING, "description": "Only nodes in a domain whose name contains this (see overview)"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 15}}}},
    {"name": "node", "readOnly": True,
     "description": "One node: where it is in the ontology, its source lines, and every link with its evidence "
                    "(the cited text, path and line, and whether it still matches the file), plus notes about it.",
     "inputSchema": {"type": "object", "required": ["ref"], "properties": {
         "ref": {**STRING, "description": "A node ID from another tool, a path, path:line, or a unique name"},
         "source": {"type": "boolean", "default": True, "description": "Include source lines"}}}},
    {"name": "related", "readOnly": True,
     "description": "Before editing: the documents that describe or link to a file, folder, symbol or section "
                    "(grouped by document, with the matched names), what it refers to, and notes anchored to it.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {**STRING, "description": "A repository path (file or folder), path:line, node ID or name"}}}},
    {"name": "ontology", "readOnly": True,
     "description": "Browse the tree of concepts that groups the graph: domains › sub-domains › subjects › "
                    "entities. With no scope, lists domains; with a domain or sub-domain ID (or name), or a "
                    "subject ID, what it holds: its sub-groups, or its most-referenced nodes when it has none.",
     "inputSchema": {"type": "object", "properties": {
         "scope": {**STRING, "description": "An item ID or name from a previous ontology call"}}}},
    {"name": "recall", "readOnly": True,
     "description": "Saved notes, newest or best-matching first, each with its anchors checked against the "
                    "current files (stale anchors are flagged).",
     "inputSchema": {"type": "object", "properties": {
         "query": {**STRING, "description": "Words to match in note text, tags and anchors; empty for the newest"},
         "about": {**STRING, "description": "Only notes anchored to this path, folder, node ID or name"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10}}}},
    {"name": "remember", "readOnly": False,
     "description": "Save a lasting note for later sessions: a decision, gotcha, convention or where something "
                    "lives. Anchor it to the files, symbols or sections it is about, so it shows up when they "
                    "are looked at and is flagged if they change. Never save secrets.",
     "inputSchema": {"type": "object", "required": ["text"], "properties": {
         "text": {**STRING, "description": "The note: short, factual, self-contained"},
         "about": {"type": "array", "items": STRING,
                   "description": "Paths, path:line, node IDs or names the note is about"},
         "tags": {"type": "array", "items": STRING, "description": "A few lowercase topic words"}}}},
    {"name": "forget", "readOnly": False,
     "description": "Delete a saved note by its ID (from recall), for a note that is wrong or obsolete.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": STRING}}},
    {"name": "reaffirm", "readOnly": False,
     "description": "Record that a saved note still holds for the code it is about as it stands now, after you "
                    "have checked it against that code (recall flags notes whose code changed). Re-stamps the "
                    "note's anchors; never edits its text. Anchors whose code is gone cannot be reaffirmed.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": STRING}}},
    {"name": "rebuild", "readOnly": False,
     "description": "Regenerate the knowledge graph from the repository's current files (honouring its "
                    ".kgraphignore). Use when overview says files changed since the graph was built.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def call_tool(bank, name, arguments):
    """Run a tool; returns its text. Raises MemoryBankError for a request it cannot answer."""
    if name == "overview":
        return bank.overview()
    if name == "search":
        return bank.search(arguments["query"], arguments.get("type"), arguments.get("domain"),
                           int(arguments.get("limit", 15)))
    if name == "node":
        return bank.node(arguments["ref"], bool(arguments.get("source", True)))
    if name == "related":
        return bank.related(arguments["path"])
    if name == "ontology":
        return bank.ontology(arguments.get("scope") or None)
    if name == "recall":
        return bank.recall(arguments.get("query", ""), arguments.get("about") or None, int(arguments.get("limit", 10)))
    if name == "remember":
        return bank.remember(arguments["text"], arguments.get("about") or (), arguments.get("tags") or ())
    if name == "forget":
        return bank.forget(arguments["id"])
    if name == "reaffirm":
        return bank.reaffirm(arguments["id"])
    if name == "rebuild":
        with redirect_stdout(sys.stderr):  # stdout carries the protocol
            return bank.rebuild()
    raise MemoryBankError(f"Unknown tool {name!r}")


def handle(bank, message):
    """The response to one JSON-RPC message, or None for a notification."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or "method" not in message:
        return error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid request")
    method, params, ident = message["method"], message.get("params") or {}, message.get("id")
    if not isinstance(params, dict):
        return None if "id" not in message else error(ident, -32602, "params must be an object")
    if "id" not in message:
        return None  # notifications/initialized, notifications/cancelled, ...
    if method == "initialize":
        requested = params.get("protocolVersion")
        return result(ident, {
            "protocolVersion": requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "k-graph", "version": VERSION},
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return result(ident, {})
    if method == "tools/list":
        return result(ident, {"tools": [
            {"name": tool["name"], "description": tool["description"], "inputSchema": tool["inputSchema"],
             "annotations": {"readOnlyHint": tool["readOnly"], "openWorldHint": False,
                             "destructiveHint": tool["name"] == "forget"}}
            for tool in TOOLS]})
    if method == "tools/call":
        name, arguments = params.get("name"), params.get("arguments") or {}
        if not isinstance(name, str) or name not in {tool["name"] for tool in TOOLS}:
            return error(ident, -32602, f"Unknown tool: {name}")
        if not isinstance(arguments, dict):
            return error(ident, -32602, "arguments must be an object")
        started = time.perf_counter()
        try:
            text, failed = call_tool(bank, name, arguments), False
        except MemoryBankError as problem:
            text, failed = str(problem), True
        except (KeyError, TypeError, ValueError) as problem:
            text, failed = f"Bad arguments for {name}: {problem}", True
        except Exception:  # report, rather than drop the connection
            traceback.print_exc(file=sys.stderr)
            text, failed = f"{name} failed: {traceback.format_exc(limit=1).strip().splitlines()[-1]}", True
        usage.record(bank.repository, "tool", name, len(text), (time.perf_counter() - started) * 1000, not failed)
        return result(ident, {"content": [{"type": "text", "text": text}], "isError": failed})
    return error(ident, -32601, f"Method not found: {method}")


def safe_handle(bank, message):
    """handle(), but a message it cannot cope with gets an error response instead of ending the server."""
    try:
        return handle(bank, message)
    except Exception:
        traceback.print_exc(file=sys.stderr)
        ident = message.get("id") if isinstance(message, dict) else None
        return error(ident, -32603, "Internal error")


def result(ident, value):
    return {"jsonrpc": "2.0", "id": ident, "result": value}


def error(ident, code, text):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": text}}


def serve(bank, stdin=None, stdout=None):
    """Answer JSON-RPC messages, one per line, until stdin closes."""
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            responses = [error(None, -32700, "Parse error")]
        else:
            batch = message if isinstance(message, list) else [message]
            responses = [response for response in map(lambda item: safe_handle(bank, item), batch)
                         if response is not None]
        for response in responses:
            stdout.write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")
        stdout.flush()


def hook(bank, payload):
    """What to print for a Claude Code hook event, or an empty string."""
    event = payload.get("hook_event_name", "")
    if event == "SessionStart":
        return bank.session_context()
    if event == "UserPromptSubmit":
        return bank.context(payload.get("prompt", ""))
    return ""


def config(repository):
    """Claude Code settings that start the server and run the hooks, with this install's paths."""
    command = shutil.which("k-graph-mcp") or str(Path(sys.executable).with_name("k-graph-mcp"))
    command = command.replace("\\", "/")
    hook_entry = [{"hooks": [{"type": "command", "command": f'"{command}" --hook', "timeout": 15}]}]
    return {
        ".mcp.json": {"mcpServers": {"k-graph": {"command": command, "args": []}}},
        ".claude/settings.local.json": {"hooks": {"SessionStart": hook_entry, "UserPromptSubmit": hook_entry}},
    }


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in ("install", "uninstall", "doctor"):
        from .install import main as setup  # imported here: the server and hooks start without it

        raise SystemExit(setup(argv))
    parser = argparse.ArgumentParser(
        description="Serve a repository's k-graph knowledge graph and notes to coding agents over MCP (stdio).")
    parser.add_argument("--repository", type=Path,
                        help="Repository the graph describes (default: the hook's project folder, or the current folder)")
    parser.add_argument("--graph", type=Path,
                        help="Graph JSON (default: docs/k-graph/knowledge-graph.json, knowledge-graph.json or "
                             ".k-graph/knowledge-graph.json in the repository, whichever exists)")
    parser.add_argument("--notes", type=Path, help="Notes file (default: .k-graph/memory.jsonl in the repository)")
    parser.add_argument("--hook", action="store_true",
                        help="Run as a Claude Code SessionStart or UserPromptSubmit hook: read the event from "
                             "stdin and print context for it")
    parser.add_argument("--stamp", action="store_true",
                        help="Record a code hash on saved notes that lack one, trusting the code as it is now "
                             "(notes whose code has changed are left for reaffirm), then exit")
    parser.add_argument("--usage", action="store_true",
                        help="Summarize .k-graph/usage.jsonl (recorded when K_GRAPH_LOG=1) and exit")
    parser.add_argument("--print-config", action="store_true",
                        help="Print the .mcp.json and .claude/settings.local.json entries for Claude Code")
    args = parser.parse_args(argv)
    if args.print_config:
        for name, value in config(args.repository).items():
            print(f"# {name}\n{json.dumps(value, indent=2)}\n")
        return
    if args.usage:
        print(usage.summarize(usage.read(usage.log_path(args.repository or Path.cwd()))))
        return
    if args.stamp:
        try:
            print(MemoryBank(args.repository or Path.cwd(), args.graph, args.notes).stamp())
        except MemoryBankError as problem:
            parser.exit(1, f"k-graph-mcp: {problem}\n")
        return
    if args.hook:
        # A hook must never block the prompt: any problem is reported on stderr and ignored.
        try:
            payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
            if not isinstance(payload, dict):
                raise ValueError("the hook event is not a JSON object")
            repository = args.repository or Path(payload.get("cwd") or ".")
            started = time.perf_counter()
            text = hook(MemoryBank(repository, args.graph, args.notes), payload)
            usage.record(repository, "hook", payload.get("hook_event_name", ""), len(text),
                         (time.perf_counter() - started) * 1000)
        except Exception as problem:  # noqa: BLE001 - a hook must not fail the prompt
            print(f"k-graph hook: {problem}", file=sys.stderr)
            return
        if text:
            sys.stdout.buffer.write(text.encode("utf-8") + b"\n")
        return
    try:
        bank = MemoryBank(args.repository or Path.cwd(), args.graph, args.notes)
    except MemoryBankError as problem:
        parser.exit(1, f"k-graph-mcp: {problem}\n")
    try:
        serve(bank)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
