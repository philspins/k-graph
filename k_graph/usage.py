"""An opt-in, local log of what the memory bank returned, to measure whether it is worth its tokens.

Set K_GRAPH_LOG=1 where the server and hooks run and each tool call and hook run appends one line
to `.k-graph/usage.jsonl`: when, which tool or hook, characters returned, milliseconds, and whether
it failed. Prompts, note text and graph content are never stored. Add the file to .gitignore.
`k-graph-mcp --usage` summarizes it.
"""

import json
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path

ENV = "K_GRAPH_LOG"
LOG = ".k-graph/usage.jsonl"
CHARS_PER_TOKEN = 4  # the same rough estimate for every figure


def enabled():
    return os.environ.get(ENV, "").strip().lower() in ("1", "true", "yes", "on")


def log_path(repository):
    return Path(repository) / LOG


def record(repository, kind, name, chars, milliseconds, ok=True):
    """Append one record if logging is on. Never raises: a log must not break a tool call or a hook."""
    if not enabled():
        return
    entry = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, "name": name,
             "chars": chars, "ms": round(milliseconds, 1), "ok": ok}
    try:
        path = log_path(repository)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def read(path):
    records = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return records
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and {"kind", "name", "chars", "ms"} <= entry.keys():
            records.append(entry)
    return records


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))] if ordered else 0


def summarize(records):
    """A table of calls per tool or hook: payload, latency and how often nothing was returned."""
    if not records:
        return "No usage recorded. Set K_GRAPH_LOG=1 where the server and hooks run, then use them."
    groups = {}
    for entry in records:
        groups.setdefault((entry["kind"], entry["name"]), []).append(entry)
    lines = [f"{'':<6}{'name':<18}{'calls':>6}{'median tokens':>15}{'median ms':>11}{'p95 ms':>9}{'empty':>7}{'failed':>8}"]
    for (kind, name), entries in sorted(groups.items(), key=lambda item: (item[0][0], -len(item[1]))):
        chars = [e["chars"] for e in entries]
        times = [e["ms"] for e in entries]
        lines.append(f"{kind:<6}{name:<18}{len(entries):>6}{statistics.median(chars) / CHARS_PER_TOKEN:>15.0f}"
                     f"{statistics.median(times):>11.0f}{percentile(times, 0.95):>9.0f}"
                     f"{sum(1 for c in chars if c == 0):>7}{sum(1 for e in entries if not e.get('ok', True)):>8}")
    total = sum(e["chars"] for e in records) / CHARS_PER_TOKEN
    lines.append(f"{len(records)} records; about {total:,.0f} tokens put into context "
                 f"(characters / {CHARS_PER_TOKEN}).")
    return "\n".join(lines)
