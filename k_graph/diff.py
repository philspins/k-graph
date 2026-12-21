"""Compare two knowledge graphs of the same repository, to see what a change did to the links
between documents and code.

A node's identity is its label, path and name (or section title), not its ID, because an ID
carries a line number that moves whenever lines are added above it. Only `mentions` and
`links_to` edges are compared; `contains` edges follow from the nodes.

The findings that matter when a document describes code:

- **orphaned links**: a document still names something that is no longer in the graph;
- **lost documentation**: something that documents described now has no document naming it;
- **undocumented new types**: a class, struct, interface, enum or record added with no document
  naming it.

This reads the graph JSON directly and needs no LlamaIndex, so it starts quickly.
"""

import argparse
import json
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

from .ontology import node_type

LINKS = ("mentions", "links_to")
FAIL_ON = ("orphaned-links", "lost-documentation", "undocumented-new")
DOCUMENTED_TYPES = {"class", "struct", "interface", "enum", "record"}
OPTIONS = ("include", "exclude", "ignore_sha", "max_target_files", "include_weak")


class DiffError(Exception):
    """Two graphs that cannot be compared, with what to do about it."""


def load_graph(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise DiffError(f"Cannot read graph {path}: {error}") from None


def load_graph_at(ref, path):
    """The graph file at `path` as committed at Git ref `ref`."""
    path = Path(path).resolve()

    def git(*args):
        try:
            result = subprocess.run(["git", "-C", str(path.parent), *args], capture_output=True, check=False)
        except OSError as error:
            raise DiffError(f"Cannot run git: {error}") from None
        if result.returncode != 0:
            raise DiffError(f"git {' '.join(args)} failed: {result.stderr.decode(errors='replace').strip()}")
        return result.stdout

    top = Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve()
    try:
        relative = path.relative_to(top).as_posix()
    except ValueError:
        raise DiffError(f"{path} is not inside the repository at {top}") from None
    try:
        return json.loads(git("show", f"{ref}:{relative}").decode("utf-8"))
    except ValueError as error:
        raise DiffError(f"{relative} at {ref} is not a graph: {error}") from None


def option_differences(old, new):
    """What differs between the build options of two graphs, as sentences; [] when comparable."""
    first, second = (old.get("receipt") or {}).get("options"), (new.get("receipt") or {}).get("options")
    if first is None or second is None:
        return []
    return [f"{name}: {first.get(name)!r} then {second.get(name)!r}"
            for name in OPTIONS if first.get(name) != second.get(name)]


def node_keys(data):
    """{node ID: identity} where identity is (label, path, name, nth of that name in the file)."""
    seen, keys = Counter(), {}
    for node_id, node in sorted(data.get("nodes", {}).items(),
                                key=lambda item: (item[1]["properties"]["path"],
                                                  item[1]["properties"]["start_line"], item[0])):
        props = node["properties"]
        base = (node["label"], props["path"], props.get("name") or props.get("title") or "")
        keys[node_id] = (*base, seen[base])
        seen[base] += 1
    return keys


def link_edges(data, keys):
    """{(source identity, target identity, label): the edge's evidence} for document links."""
    edges = {}
    for edge in data.get("relations", {}).values():
        if edge["label"] in LINKS and edge["source_id"] in keys and edge["target_id"] in keys:
            edges.setdefault((keys[edge["source_id"]], keys[edge["target_id"]], edge["label"]), edge["properties"])
    return edges


def describe(data, key_to_id, key):
    node = data["nodes"][key_to_id[key]]
    props = node["properties"]
    name = props.get("name") or props.get("title") or props["path"].rsplit("/", 1)[-1]
    return f"{name} [{node_type(node)}] {props['path']}"


def compare(old, new):
    """The differences between two graph dicts, as plain data."""
    old_keys, new_keys = node_keys(old), node_keys(new)
    old_by_key = {key: node_id for node_id, key in old_keys.items()}
    new_by_key = {key: node_id for node_id, key in new_keys.items()}
    old_edges, new_edges = link_edges(old, old_keys), link_edges(new, new_keys)

    def count_types(data, ids):
        return dict(sorted(Counter(node_type(data["nodes"][node_id]) for node_id in ids).items(),
                           key=lambda item: (-item[1], item[0])))

    added = [new_by_key[key] for key in new_by_key.keys() - old_by_key.keys()]
    removed = [old_by_key[key] for key in old_by_key.keys() - new_by_key.keys()]

    # One mention often names a file and the class in it: report them together.
    orphans = defaultdict(list)
    for (source, target, label), evidence in sorted(old_edges.items(), key=lambda item: str(item[0])):
        if target not in new_by_key and source in new_by_key:
            where = (evidence.get("path", source[1]), evidence.get("line"), evidence.get("text", ""))
            orphans[where].append(describe(old, old_by_key, target))
    orphaned = [{"document": document, "line": line, "text": text, "removed": removed}
                for (document, line, text), removed in sorted(orphans.items(), key=lambda item: (
                    item[0][0], item[0][1] or 0, item[0][2]))]

    def incoming(edges):
        counts = defaultdict(set)
        for (source, target, _), evidence in edges.items():
            counts[target].add(evidence.get("path", source[1]))
        return counts

    before, after = incoming(old_edges), incoming(new_edges)
    groups = defaultdict(list)
    for key in sorted(before, key=str):
        if key in new_by_key and not after.get(key):
            groups[(key[1], tuple(sorted(before[key])))].append(describe(new, new_by_key, key))
    lost = [{"targets": targets, "documents": list(documents)} for (_, documents), targets in sorted(groups.items())]
    undocumented = [describe(new, new_by_key, key) for key in sorted(new_by_key.keys() - old_by_key.keys(), key=str)
                    if new["nodes"][new_by_key[key]]["label"] == "symbol"
                    and node_type(new["nodes"][new_by_key[key]]) in DOCUMENTED_TYPES
                    and not after.get(key)]
    return {
        "nodes": {"added": count_types(new, added), "removed": count_types(old, removed)},
        "links": {"added": len(new_edges.keys() - old_edges.keys()), "removed": len(old_edges.keys() - new_edges.keys())},
        "orphaned-links": orphaned,
        "lost-documentation": lost,
        "undocumented-new": undocumented,
    }


def built_from(data):
    git = (data.get("receipt") or {}).get("git")
    return f"commit {git['commit'][:7]}{' + changes' if git['dirty'] else ''}" if git else "unknown commit"


def render(result, old, new, fmt="text", limit=20):
    """The report as text or Markdown."""
    md = fmt == "markdown"

    def heading(text):
        return f"### {text}" if md else text

    def total(counts):
        return sum(counts.values())

    lines = [("## " if md else "") + f"k-graph diff: {built_from(old)} → {built_from(new)}",
             f"Nodes: +{total(result['nodes']['added'])} −{total(result['nodes']['removed'])}; "
             f"document links: +{result['links']['added']} −{result['links']['removed']}."]
    for kind, title, line in (
            ("orphaned-links", "Orphaned links: documents that still name something that was removed",
             lambda f: f"{f['document']}:{f['line']} “{f['text']}” → {'; '.join(f['removed'])}"),
            ("lost-documentation", "Lost documentation: nothing documents these any more",
             lambda f: f"{'; '.join(f['targets'])} (was named in {', '.join(f['documents'][:3])}"
                       f"{' and more' if len(f['documents']) > 3 else ''})"),
            ("undocumented-new", "New types no document names", str)):
        found = result[kind]
        if not found:
            continue
        lines += ["", heading(f"{title} ({len(found)})"),
                  *(f"- {line(finding)}" for finding in found[:limit])]
        if len(found) > limit:
            lines.append(f"- … and {len(found) - limit} more")
    if not any(result[kind] for kind in FAIL_ON):
        lines += ["", "No orphaned links, lost documentation or undocumented new types."]
    return "\n".join(lines)


def emit(text):
    """Print as UTF-8 whatever the console's encoding (Windows defaults to one without arrows or quotes)."""
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:
        print(text)
    else:
        buffer.write((text + "\n").encode("utf-8"))
        buffer.flush()


def failures(result, fail_on):
    return [kind for kind in fail_on if result[kind]]


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="k-graph-diff",
        description="Compare two k-graph graphs of one repository: links broken, documentation lost, "
                    "new types nobody documents.")
    parser.add_argument("old", type=Path, nargs="?", help="The earlier graph (omit with --base-ref)")
    parser.add_argument("new", type=Path, help="The later graph")
    parser.add_argument("--base-ref", metavar="REF",
                        help="Take the earlier graph from Git: the file at the same path as NEW, as committed at REF")
    parser.add_argument("--fail-on", default="", metavar="KINDS",
                        help=f"Comma-separated findings that make the exit code 1: {', '.join(FAIL_ON)}")
    parser.add_argument("--format", choices=("text", "markdown", "json"), default="text")
    parser.add_argument("--limit", type=int, default=20, help="Findings to list per kind (default 20)")
    parser.add_argument("--force", action="store_true",
                        help="Compare even when the graphs were built with different options")
    args = parser.parse_args(argv)
    fail_on = [kind.strip() for kind in args.fail_on.split(",") if kind.strip()]
    unknown = [kind for kind in fail_on if kind not in FAIL_ON]
    if unknown:
        parser.error(f"unknown --fail-on {', '.join(unknown)}; choose from {', '.join(FAIL_ON)}")
    try:
        if args.base_ref:
            if args.old:
                parser.error("give either OLD or --base-ref, not both")
            old = load_graph_at(args.base_ref, args.new)
        elif args.old:
            old = load_graph(args.old)
        else:
            parser.error("give the earlier graph, or --base-ref")
        new = load_graph(args.new)
        differences = option_differences(old, new)
        if differences and not args.force:
            raise DiffError("the graphs were built with different options, so the comparison would show the "
                            "options, not the change (" + "; ".join(differences) + "). Rebuild one with the other's "
                            "options, or pass --force.")
        result = compare(old, new)
    except DiffError as error:
        print(f"k-graph-diff: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    if args.format == "json":
        emit(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        emit(render(result, old, new, args.format, args.limit))
    failed = failures(result, fail_on)
    if failed:
        print(f"k-graph-diff: failing on {', '.join(failed)}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
