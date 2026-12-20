# k-graph

Generate a local, evidence-backed knowledge graph of a repository using
[tree-sitter](https://github.com/tree-sitter/tree-sitter) and
[LlamaIndex](https://github.com/run-llama/llama_index). No model, API key, or
network connection is needed after installation.

## Run locally

Requires Python 3.10+ and Git (for Git ignore rules).

```sh
python -m pip install .
k-graph /path/to/My-First-Board-Game --output knowledge-graph.json
```

The output is a LlamaIndex `SimplePropertyGraphStore` JSON file:

```python
from llama_index.core.graph_stores import SimplePropertyGraphStore

graph = SimplePropertyGraphStore.from_persist_path("knowledge-graph.json")
for source, edge, target in graph.get_triplets(relation_names=["mentions", "links_to"]):
    print(source.id, edge.label, target.id, edge.properties)
```

Re-run after changes; the graph is rebuilt from the current files, so deleted
files and obsolete edges disappear. The output itself is excluded from the scan.
Run `python -m unittest discover -s tests -v` to run the tests.

## GitHub Actions

Add the following to the game repository as `.github/workflows/knowledge-graph.yml`.
It regenerates the graph on pushes and makes the JSON available as a workflow
artifact. Pin the action to a reviewed commit SHA instead of `main` for production.

```yaml
name: Knowledge graph
on:
  push:
  workflow_dispatch:
permissions:
  contents: read
jobs:
  graph:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4.2.2
      - uses: actions/setup-python@v5.6.0
        with:
          python-version: "3.12"
      - uses: philspins/k-graph@main
        id: graph
        with:
          repository: .
          output: knowledge-graph.json
      - uses: actions/upload-artifact@v4.6.2
        with:
          name: knowledge-graph
          path: ${{ steps.graph.outputs.graph }}
```

The workflow must run in the repository being analyzed, or explicitly check that
repository out and pass its local path in `repository`. Artifacts are subject to
GitHub retention and repository access settings; the action does not commit the
graph back to the repository.

## Graph and limitations

Markdown, text, and reStructuredText files are split at Markdown headings into
sections. Tree-sitter extracts named declarations from Python, JavaScript,
TypeScript, C#, GDScript, Java, Go, Rust, C, and C++, and keys from JSON and YAML.
CSV and TOML are included as files. All supported files have file nodes.
Nodes record a repository-relative path and 1-based line range (0–0 for an
empty file); paths in node IDs are URL-encoded. `contains` edges
associate files with sections and extracted symbols/keys. `links_to` records
local Markdown links to supported files. `mentions` records a case-insensitive
name match between a document section and a file stem, symbol, or data key,
including camelCase, underscores, and hyphens. Very short and common generic
names are excluded. The edge records the matched text, document line, target
path, and target line.

These are **candidate links**, not proof that code implements a rule: review
the evidence and add explicit links or matching names to improve coverage.
Natural-language synonyms and unsupported formats are not inferred. Files are
read as UTF-8; binary and undecodable files are skipped. Git-ignored files,
symlinks, and common dependency/build directories are excluded. Outside a Git
repository the tool walks files, excluding the same directories and symlinks.
The output contains repository text, so treat it like the source repository and
avoid publishing sensitive content.

The requested game repository was unavailable to the development environment,
so its actual formats and generated links have not been verified. Tests use a
small representative game fixture and check node and edge evidence against the
files on disk. The requested AI Counsel design validation could not be run
without a configured Counsel service and model provider; it remains a separate
validation step.
