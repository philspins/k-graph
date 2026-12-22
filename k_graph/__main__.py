import argparse
import re
import sys
from pathlib import Path

from llama_index.core.graph_stores import SimplePropertyGraphStore

from .graph import MAX_TARGET_FILES, generate, load_receipt, save, verify_graph, verify_receipt

UNRESOLVED_FILE = "unresolved-terms.txt"


def regex(pattern):
    try:
        re.compile(pattern)
    except re.error as error:
        raise argparse.ArgumentTypeError(f"invalid regular expression {pattern!r}: {error}") from None
    return pattern


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate an evidence-backed repository knowledge graph.")
    parser.add_argument("repository", type=Path, help="Local repository to scan")
    parser.add_argument("--output", type=Path, default=Path("knowledge-graph.json"))
    parser.add_argument("--include", action="append", default=[], type=regex, metavar="REGEX",
                        help="Scan only repository-relative paths (like docs/rules.md) that REGEX "
                             "matches anywhere, e.g. '^(docs|src)/' (repeatable: any may match)")
    parser.add_argument("--exclude", action="append", default=[], type=regex, metavar="REGEX",
                        help="Skip repository-relative paths that REGEX matches anywhere, "
                             "e.g. '^vendor/' or '\\.min\\.js$' (repeatable; applied after --include)")
    parser.add_argument("--ignore-file", type=Path, metavar="PATH",
                        help="Skip paths matching this file's .gitignore-style patterns "
                             "(default: .kgraphignore at the repository root, if present)")
    parser.add_argument("--max-target-files", type=int, default=MAX_TARGET_FILES, metavar="N",
                        help="Do not link a term defined in more than N files of one kind "
                             f"(default {MAX_TARGET_FILES})")
    parser.add_argument("--include-weak", action="store_true",
                        help="Also link lone prose words (e.g. 'first' to a First() method); noisy")
    parser.add_argument("--verify", action="store_true",
                        help="Check an existing --output graph against the repository instead of generating")
    parser.add_argument("--unresolved", action="store_true",
                        help="List the terms an existing --output graph did not link because too many files "
                             "define them, then exit")
    parser.add_argument("--unresolved-file", type=Path, nargs="?", const=Path(UNRESOLVED_FILE), metavar="PATH",
                        help="Also write every term not linked to PATH, one per line with how many files define "
                             f"it, as a start for a list of terms to ignore (default {UNRESOLVED_FILE})")
    args = parser.parse_args(argv)
    try:
        if args.unresolved:
            ambiguous = load_receipt(args.output).get("ambiguous")
            if ambiguous is None:
                parser.exit(1, f"k-graph: {args.output} has no build receipt; regenerate it first\n")
            for term, kinds in ambiguous["terms"].items():
                print(f"{term}: " + ", ".join(f"{count} {kind} files" for kind, count in sorted(kinds.items())))
            if args.unresolved_file:
                write_terms(args.unresolved_file, ambiguous["terms"])
                print(f"Wrote {len(ambiguous['terms'])} terms to {args.unresolved_file}")
            hidden = ambiguous["total"] - len(ambiguous["terms"])
            print(f"{ambiguous['total']} terms not linked" + (f" ({hidden} beyond the {len(ambiguous['terms'])} kept)"
                                                              if hidden else ""))
            return
        if args.verify:
            graph = SimplePropertyGraphStore.from_persist_path(str(args.output))
            problems = verify_graph(graph, args.repository)
            problems += verify_receipt(load_receipt(args.output), args.repository, args.output, args.ignore_file)
            for problem in problems:
                print(problem, file=sys.stderr)
            if problems:
                parser.exit(1, f"k-graph: {len(problems)} stale or unverifiable graph entries\n")
            print(f"Verified {len(graph.graph.nodes)} nodes and {len(graph.graph.triplets)} edges")
            return
        graph, report = generate(args.repository, args.output, args.exclude, args.max_target_files,
                                 args.include_weak, args.include, args.ignore_file)
        save(graph, args.output, report.receipt)
        if args.unresolved_file:
            write_terms(args.unresolved_file, report.ambiguous_terms)
    except (OSError, ValueError) as error:
        parser.exit(1, f"k-graph: {error}\n")
    print(f"Wrote {len(graph.get())} nodes and {len(graph.graph.triplets)} edges to {args.output}")
    if args.unresolved_file:
        print(f"Wrote {len(report.ambiguous_terms)} unlinked terms to {args.unresolved_file}")
    if report.ambiguous_terms:
        terms = sorted(report.ambiguous_terms.items(), key=lambda item: -max(item[1].values()))
        shown = ", ".join(f"{term} ({max(kinds.values())} files)" for term, kinds in terms[:20])
        more = f", and {len(terms) - 20} more" if len(terms) > 20 else ""
        print(f"Not linked: {len(terms)} terms defined in more than {args.max_target_files} files: "
              f"{shown}{more}")


def write_terms(path, terms):
    """Write terms not linked, most widely defined first: `term  # 12 data_key files` per line."""
    ranked = sorted(terms.items(), key=lambda item: (-max(item[1].values()), item[0]))
    lines = ["# Terms k-graph did not link because too many files define them (term  # files defining it)."]
    lines += [f"{term}  # " + ", ".join(f"{count} {kind} files" for kind, count in sorted(kinds.items()))
              for term, kinds in ranked]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
