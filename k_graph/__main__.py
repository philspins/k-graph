import argparse
import json
import sys
from pathlib import Path

from llama_index.core.graph_stores import SimplePropertyGraphStore

from .graph import MAX_TARGET_FILES, generate, verify_graph


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate an evidence-backed repository knowledge graph.")
    parser.add_argument("repository", type=Path, help="Local repository to scan")
    parser.add_argument("--output", type=Path, default=Path("knowledge-graph.json"))
    parser.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                        help="Skip repository-relative paths matching GLOB (repeatable; * also matches /)")
    parser.add_argument("--max-target-files", type=int, default=MAX_TARGET_FILES, metavar="N",
                        help="Do not link a term defined in more than N files of one kind "
                             f"(default {MAX_TARGET_FILES})")
    parser.add_argument("--include-weak", action="store_true",
                        help="Also link lone prose words (e.g. 'first' to a First() method); noisy")
    parser.add_argument("--verify", action="store_true",
                        help="Check an existing --output graph against the repository instead of generating")
    args = parser.parse_args(argv)
    try:
        if args.verify:
            graph = SimplePropertyGraphStore.from_persist_path(str(args.output))
            problems = verify_graph(graph, args.repository)
            for problem in problems:
                print(problem, file=sys.stderr)
            if problems:
                parser.exit(1, f"k-graph: {len(problems)} stale or unverifiable graph entries\n")
            print(f"Verified {len(graph.graph.nodes)} nodes and {len(graph.graph.triplets)} edges")
            return
        graph, report = generate(args.repository, args.output, args.exclude, args.max_target_files,
                                 args.include_weak)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(graph.graph.model_dump_json())
        data["triplets"].sort()
        args.output.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.exit(1, f"k-graph: {error}\n")
    print(f"Wrote {len(graph.get())} nodes and {len(graph.graph.triplets)} edges to {args.output}")
    if report.ambiguous_terms:
        terms = sorted(report.ambiguous_terms.items(), key=lambda item: -max(item[1].values()))
        shown = ", ".join(f"{term} ({max(kinds.values())} files)" for term, kinds in terms[:20])
        more = f", and {len(terms) - 20} more" if len(terms) > 20 else ""
        print(f"Not linked: {len(terms)} terms defined in more than {args.max_target_files} files: "
              f"{shown}{more}")


if __name__ == "__main__":
    main()
