"""Measure whether the memory bank finds what it should, quickly and in few tokens.

    k-graph-bench related --repository R [--graph G]    does `related` find the documents grep finds?
    k-graph-bench hook    --repository R                does the prompt hook recognise code names?
    k-graph-bench latency --repository R                tokens and milliseconds per tool and hook
    k-graph-bench drift                                 does a note notice that its code changed?
    k-graph-bench all     --repository R

Everything but `drift` samples files and names from the graph with a fixed seed, so a run can be
repeated. The baselines are deliberately plain: a word-boundary search of the documents for the
names a file declares. They show where the graph agrees with grep, finds more, and finds less.
Token figures are characters / 4, the same estimate for every number.
"""

import argparse
import io
import json
import random
import re
import statistics
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

from .mcp_server import hook
from .memory import MemoryBank, compact
from .usage import CHARS_PER_TOKEN, percentile


def sample(items, count, seed):
    items = sorted(items)
    return random.Random(seed).sample(items, min(count, len(items)))


def ratio(part, whole):
    return round(part / whole, 3) if whole else None


class Bench:
    def __init__(self, repository, graph=None, count=30, seed=1):
        self.bank = MemoryBank(repository, graph)
        self.count, self.seed = count, seed
        self.index = self.bank.index
        self.skipped = set(((self.index.receipt.get("ambiguous") or {}).get("terms") or {}))

    def documents(self):
        """{path: lowercase text of the document's sections}"""
        texts = {}
        for node in self.index.nodes.values():
            if node["label"] == "section":
                texts[node["properties"]["path"]] = texts.get(node["properties"]["path"], "") + "\n" + \
                    node["properties"].get("text", "")
        return texts

    def code_files(self):
        return [node_id for node_id, node in self.index.nodes.items()
                if node["label"] == "file" and node["properties"]["category"] == "code"]

    def names(self, path):
        """What a file declares: its stem and symbol names that documents could name by themselves."""
        names = {Path(path).stem}
        for node_id in self.bank._by_path[path]:
            node = self.index.nodes[node_id]
            if node["label"] == "symbol":
                names.add(node["properties"]["name"])
        return sorted(name for name in names if len(compact(name)) >= 4 and compact(name) not in self.skipped)

    # ---------- related versus grep ----------

    def related_documents(self, path):
        text = self.bank.related(path, limit=10_000)
        found, inside = set(), False
        for line in text.splitlines():
            if line.startswith("Described or referenced by"):
                inside = True
            elif not line.strip() or line.startswith("Refers to"):
                inside = False
            elif inside and line.startswith("- ") and not line.startswith("- ..."):
                found.add(line[2:])
        return found

    def related_quality(self):
        texts = self.documents()
        agree = graph_only = grep_only = files = empty = 0
        for node_id in sample(self.code_files(), self.count, self.seed):
            path = self.index.nodes[node_id]["properties"]["path"]
            names = self.names(path)
            if not names:
                empty += 1
                continue
            patterns = [re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", re.I) for name in names]
            grep = {doc for doc, text in texts.items() if any(p.search(text) for p in patterns)}
            graph = self.related_documents(path)
            agree += len(grep & graph)
            graph_only += len(graph - grep)
            grep_only += len(grep - graph)
            files += 1
        return {"files sampled": files, "files with no searchable name": empty,
                "documents both find": agree, "found only by the graph": graph_only, "found only by grep": grep_only,
                "precision against grep": ratio(agree, agree + graph_only),
                "recall against grep": ratio(agree, agree + grep_only),
                "note": "grep matches a declared name with word boundaries, ignoring case and not splitting "
                        "identifiers, and skips terms the graph deliberately does not link. It also counts "
                        "ordinary words that happen to be a name (a file called Level matches every 'level'), "
                        "so a low recall here means the graph links fewer, stricter matches, not that it "
                        "misses real references; read a sample of 'found only by grep' to judge"}

    # ---------- the prompt hook ----------

    def hook_hits(self, prompts=None):
        symbols = [(node["properties"]["name"], node["properties"]["path"]) for node in self.index.nodes.values()
                   if node["label"] == "symbol" and node["properties"].get("kind") in ("class", "struct", "interface")
                   and len(compact(node["properties"]["name"])) >= 4 and compact(node["properties"]["name"]) not in self.skipped]
        styles = {"in backticks": "Why does `{name}` work this way?", "in plain words": "Why does the {words} work this way?",
                  "as a path": "Look at {path} and tell me what it does"}
        result = {"names sampled": 0}
        chosen = sample(set(symbols), self.count, self.seed)
        result["names sampled"] = len(chosen)
        for style, template in styles.items():
            hits = 0
            for name, path in chosen:
                words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name).replace("_", " ").lower()
                prompt = template.format(name=name, words=words, path=path)
                hits += name in hook(self.bank, {"hook_event_name": "UserPromptSubmit", "prompt": prompt})
            result[f"hook names the class {style}"] = ratio(hits, len(chosen))
        if prompts:
            lines = [line.strip() for line in prompts.read_text(encoding="utf-8").splitlines() if line.strip()]
            filled = sum(bool(hook(self.bank, {"hook_event_name": "UserPromptSubmit", "prompt": line})) for line in lines)
            result["your prompts that got any context"] = f"{filled} of {len(lines)}"
        result["note"] = ("a hit means the class name appears in what the hook printed; a prompt that never "
                          "writes the name as code, or as a path, cannot be matched")
        return result

    # ---------- payload and latency ----------

    def latency(self):
        started = time.perf_counter()
        fresh = MemoryBank(self.bank.repository, self.bank.graph_path)
        fresh.index  # noqa: B018
        load = (time.perf_counter() - started) * 1000
        paths = [self.index.nodes[n]["properties"]["path"] for n in sample(self.code_files(), self.count, self.seed)]
        names = [self.index.nodes[n]["properties"]["name"] for n in sample(
            [i for i, n in self.index.nodes.items() if n["label"] == "symbol"], self.count, self.seed)]
        runs = {
            "overview": [lambda: self.bank.overview()],
            "related": [lambda p=p: self.bank.related(p) for p in paths],
            "search": [lambda n=n: self.bank.search(n) for n in names],
            "node": [lambda n=n: self.bank.node(n) for n in names],
            "hook SessionStart": [lambda: hook(self.bank, {"hook_event_name": "SessionStart"})],
            "hook UserPromptSubmit": [lambda n=n: hook(self.bank, {"hook_event_name": "UserPromptSubmit",
                                                                    "prompt": f"Explain `{n}`"}) for n in names],
        }
        rows = {}
        for name, calls in runs.items():
            times, sizes = [], []
            for call in calls:
                begun = time.perf_counter()
                text = call()
                times.append((time.perf_counter() - begun) * 1000)
                sizes.append(len(text))
            rows[name] = {"calls": len(calls), "median tokens": round(tokens_of(statistics.median(sizes))),
                          "max tokens": round(tokens_of(max(sizes))), "median ms": round(statistics.median(times), 1),
                          "p95 ms": round(percentile(times, 0.95), 1)}
        return {"graph load ms (cold, in this process)": round(load), "nodes": len(self.index.nodes), "by call": rows,
                "note": "times are inside one process with the graph already loaded; a hook is a new process "
                        "each time, so it also pays the load time above"}


def tokens_of(characters):
    return characters / CHARS_PER_TOKEN


def drift(count=20):
    """Build a small repository, save a note about each class, edit some, move some, delete some, and
    count how many notes notice. A note about moved code must stay quiet; one about edited code must not."""
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "repo"
        (root / "src").mkdir(parents=True)
        (root / "docs").mkdir()
        classes = [f"Widget{i:02d}" for i in range(count)]
        doc = "\n".join(f"# {name}\nThe `{name}` does one job.\n" for name in classes)
        (root / "docs" / "widgets.md").write_text(doc, encoding="utf-8")

        def source(i, body=None):
            return f"static class Widget{i:02d} {{\n  static int Run() {{ return {body if body is not None else i}; }}\n}}\n"

        for i in range(count):
            (root / "src" / f"Widget{i:02d}.cs").write_text(source(i), encoding="utf-8")
        graph = root / ".k-graph" / "knowledge-graph.json"
        with redirect_stdout(io.StringIO()):
            from .__main__ import main as generate

            generate([str(root), "--output", str(graph)])
        bank = MemoryBank(root)
        ids = {name: bank.remember(f"{name} is fine.", about=[f"symbol:src/{name}.cs:1:{name}"]).split("[", 1)[1].split(",", 1)[0]
               for name in classes}
        quarter = count // 4
        edited, moved, deleted = classes[:quarter], classes[quarter:2 * quarter], classes[2 * quarter:3 * quarter]
        for name in edited:
            (root / "src" / f"{name}.cs").write_text(source(int(name[-2:]), body=999), encoding="utf-8")
        for name in moved:
            text = (root / "src" / f"{name}.cs").read_text(encoding="utf-8")
            (root / "src" / f"{name}.cs").write_text("// moved down\n\n" + text.replace("\n  ", "\n      "), encoding="utf-8")
        for name in deleted:
            (root / "src" / f"{name}.cs").unlink()
        bank.rebuild()
        states = {name: bank.note_state(next(n for n in bank.notes() if n["id"] == ids[name])) for name in classes}

    def count_state(names, *wanted):
        return sum(states[name] in wanted for name in names)

    untouched = classes[3 * quarter:]
    return {"notes": count, "edited": len(edited), "edited and flagged changed": count_state(edited, "changed"),
            "moved or re-indented": len(moved), "moved and wrongly flagged": count_state(moved, "changed", "gone"),
            "deleted": len(deleted), "deleted and flagged gone": count_state(deleted, "gone"),
            "untouched": len(untouched), "untouched and wrongly flagged": count_state(untouched, "changed", "gone")}


def render(title, data):
    lines = [f"### {title}"]
    for key, value in data.items():
        if key == "by call":
            lines += ["", "| call | calls | median tokens | max tokens | median ms | p95 ms |", "|---|---|---|---|---|---|"]
            lines += [f"| {name} | {r['calls']} | {r['median tokens']} | {r['max tokens']} | {r['median ms']} | {r['p95 ms']} |"
                      for name, r in value.items()]
        elif key == "note":
            lines += ["", f"_{value}_"]
        else:
            lines.append(f"- {key}: {value}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="k-graph-bench", description=__doc__.split("\n\n")[0])
    parser.add_argument("what", choices=("related", "hook", "latency", "drift", "all"))
    parser.add_argument("--repository", type=Path, help="Repository the graph describes")
    parser.add_argument("--graph", type=Path, help="Graph JSON (default: found in the repository)")
    parser.add_argument("--samples", type=int, default=30, help="Files or names to sample (default 30)")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--prompts", type=Path, help="hook: a file of your real prompts, one per line")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)
    results = {}
    if args.what in ("drift", "all"):
        results["Do notes notice changed code?"] = drift()
    if args.what != "drift":
        if not args.repository:
            parser.error("--repository is required")
        bench = Bench(args.repository, args.graph, args.samples, args.seed)
        if args.what in ("related", "all"):
            results["Does related find the documents grep finds?"] = bench.related_quality()
        if args.what in ("hook", "all"):
            results["Does the prompt hook recognise code names?"] = bench.hook_hits(args.prompts)
        if args.what in ("latency", "all"):
            results["Payload and latency"] = bench.latency()
    text = json.dumps(results, indent=2, ensure_ascii=False) if args.format == "json" else \
        "\n\n".join(render(title, data) for title, data in results.items())
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:
        print(text)
    else:
        buffer.write((text + "\n").encode("utf-8"))
        buffer.flush()


if __name__ == "__main__":
    main()
