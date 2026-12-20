import argparse
import json
from pathlib import Path

from .graph import build_graph


def main():
    parser = argparse.ArgumentParser(description="Generate an evidence-backed repository knowledge graph.")
    parser.add_argument("repository", type=Path, help="Local repository to scan")
    parser.add_argument("--output", type=Path, default=Path("knowledge-graph.json"))
    args = parser.parse_args()
    try:
        graph = build_graph(args.repository, args.output)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(graph.graph.model_dump_json())
        data["triplets"].sort()
        args.output.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.exit(1, f"k-graph: {error}\n")
    print(f"Wrote {len(graph.get())} nodes and {len(graph.graph.triplets)} edges to {args.output}")


if __name__ == "__main__":
    main()
