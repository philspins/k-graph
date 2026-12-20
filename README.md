# k-graph

Generate a local, evidence-backed knowledge graph of a repository using
[tree-sitter](https://github.com/tree-sitter/tree-sitter) and
[LlamaIndex](https://github.com/run-llama/llama_index). It links design, rules and
planning documents to the source symbols and data keys they name. No model, API key, or
network connection is needed after installation.

## Run locally

Requires Python 3.10+ and Git (for Git ignore rules).

```sh
python -m pip install .
k-graph /path/to/My-First-Board-Game --output knowledge-graph.json
k-graph /path/to/My-First-Board-Game --output knowledge-graph.json --verify
```

| Option | Effect |
|---|---|
| `--ignore-file PATH` | Use this file's `.gitignore`-style patterns instead of the repository's `.kgraphignore` (see below). |
| `--include REGEX` | Scan only files whose repository-relative path (for example `docs/rules.md`) matches `REGEX` anywhere. Repeatable; a path needs to match one. Anchor with `^` for a directory: `--include '^(docs\|src)/'`. |
| `--exclude REGEX` | Skip files whose repository-relative path matches `REGEX` anywhere, for example `'^vendor/'` or `'\.min\.js$'`. Repeatable; applied after `--include`. |
| `--max-target-files N` | Don't link a term defined in more than `N` files of one kind (default 5). Skipped terms are printed. |
| `--include-weak` | Also link lone prose words, such as "first" to a `First()` method. Noisy. |
| `--verify` | Instead of generating, re-check an existing `--output` graph against the repository. Exits 1 and lists every stale or unverifiable entry. |

The output is a LlamaIndex `SimplePropertyGraphStore` JSON file:

```python
from llama_index.core.graph_stores import SimplePropertyGraphStore

graph = SimplePropertyGraphStore.from_persist_path("knowledge-graph.json")
for source, edge, target in graph.get_triplets(relation_names=["mentions", "links_to"]):
    print(source.id, edge.label, target.id, edge.properties)
```

Re-run after changes; the graph is rebuilt from the current files, so deleted
files and obsolete edges disappear. The output itself is excluded from the scan.

### Choosing what to scan

Git-ignored files are always skipped. To skip more, commit a `.kgraphignore` file at the
repository root. It uses `.gitignore` syntax: a trailing `/` matches a directory, a leading
`/` anchors a pattern at the root, `!` re-includes a path, and `#` starts a comment.
Only the root `.kgraphignore` is read.

```gitignore
# Unity metadata and generated folders
*.meta
/Library/
obj/
# Third-party content
/Assets/Samples/
```

For a one-off run, `--include` and `--exclude` filter with regular expressions as well.
Large data sets dominate a graph, because every JSON or YAML key is a node. Ignoring them
keeps the graph small, but documents then no longer link to the ignored files. `--verify`
needs no filters, since it checks only what the graph contains.
Run `python -m unittest discover -s tests -v` to run the tests.

## Explore a graph

```sh
k-graph-explore knowledge-graph.json --repository /path/to/My-First-Board-Game
```

This opens a small read-only web app at `http://127.0.0.1:8765/`. The graph must be one
built from the `--repository` folder (`k-graph <folder> --output <graph>`): `--repository`
only tells the explorer where to read source lines from. If the graph's files aren't in that
folder, the explorer prints a warning and shows it in the header.

- **Overview** (click "k-graph explorer" in the header): an animated force-directed graph of
  the most-referenced nodes, sized by number of references (`mentions` and `links_to`
  edges) and colored by category. Drag nodes to move and pin them, drag the background to
  pan, scroll to zoom. Click a node to highlight its neighbours and list its connections in a
  pane on the right. Click a connection to centre the view on it at the current zoom; one the
  overview left out is added beside the node you came from. **Back** in the pane returns to
  the previous node. Choose how many nodes to show,
  include `contains` edges, or switch to a layered layout (documents on one side, what they
  reference on the other; without `contains` edges the reference graph is acyclic).
- **Search and filters** (left): search names, titles and paths, filter by node type, and
  limit search and the overview to Docs, Code, Data or Assets. The button beside the search
  box collapses the panel.
- **Details** ("Open details and source"): a node's neighbourhood, its source lines or
  artwork preview, and every edge with its evidence. Filter mentions by match kind, and click
  a cited line to show it in the source pane.

With `--repository`, source lines and images are read from the repository, and each edge
is marked ✓ if its text is still at the cited line or ✗ stale if not. Without it, only
section text stored in the graph is shown.

Use `--port` to change the port and `--no-browser` to not open a browser. The server
binds to `127.0.0.1` by default, uses only the Python standard library and a vendored copy
of [force-graph](https://github.com/vasturiano/force-graph) (MIT), makes no network
requests, and serves source and images only for files that are nodes in the graph. Each node page opens with a `#node-id` URL that
can be bookmarked.

## GitHub Actions

The action generates the graph, then runs `--verify` on it. Add a workflow like this
to the repository being analyzed, for example `.github/workflows/knowledge-graph.yml`.
Pin `philspins/k-graph` to the full SHA of a commit you have reviewed.

```yaml
name: Knowledge graph
on:
  workflow_dispatch:
permissions:
  contents: read
jobs:
  graph:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@v7
        with:
          lfs: false                 # documents and code only; skip large binary assets
          persist-credentials: false
      - uses: actions/setup-python@v6
        with:
          python-version: "3.12"
      - uses: philspins/k-graph@<reviewed-commit-sha>
        id: graph
        with:
          output: ${{ runner.temp }}/knowledge-graph.json
          # exclude: |
          #   ^vendor/
      - uses: actions/upload-artifact@v7
        with:
          name: knowledge-graph
          path: ${{ steps.graph.outputs.graph }}
          if-no-files-found: error
          retention-days: 14
```

Inputs: `repository` (default `.`), `output`, `include` and `exclude` (newline-separated
regular expressions),
`max-target-files`, and `include-weak` (`"true"` to enable). Inputs reach the shell
through environment variables, not template expansion. The job needs only
`contents: read`; the graph is uploaded as an artifact and never committed back.
Artifacts follow GitHub retention and repository access settings, and the graph contains
repository text, so treat it like the repository.

## Graph

Nodes record a repository-relative `path`, a 1-based `start_line`/`end_line`
(0–0 for an empty file or an asset), and a `category`: `doc`, `code`, `data` or `asset`.
Every file node's ID is `file:` plus its URL-encoded path.

| Node label | Source |
|---|---|
| `document` | A Markdown, text or reStructuredText file. |
| `section` | A document split at `#` headings (headings inside code fences are ignored). Holds `title` and `text`. |
| `file` | A source code or data file. |
| `asset` | Artwork and other binary files: images, PDFs, fonts, audio and 3D models. Records `bytes`; content is not read, and `start_line`/`end_line` are 0. |
| `symbol` | Named declarations parsed by tree-sitter from Python, JavaScript, TypeScript, C# (classes, structs, records, interfaces, enums and enum members, methods, delegates), GDScript, Java, Go, Rust, C and C++. |
| `data_key` | Keys in JSON and YAML files. CSV and TOML files get file nodes only. |

| Edge | Meaning and evidence |
|---|---|
| `contains` | File → its sections, symbols and data keys. |
| `links_to` | A relative Markdown link or image from a section to a scanned file or asset: `path`, `line`, `text`. |
| `mentions` | A section names a file stem, symbol or data key: `path`, `line`, `text` (the matched document text), `match`, `target_path`, `target_line`. |

Matching normalizes names, so `roll_dice`, `rollDice` and `roll-dice` match "roll dice",
"roll_dice" or "rolldice". Each match is classed, and a section keeps the strongest, then
earliest, occurrence of each term:

| `match` | Document text | Example |
|---|---|---|
| `code` | Inside backticks or a code fence | `` `DamageRules` `` |
| `identifier` | Has the same word boundaries as the name | `LineOfSight`, `line-of-sight` |
| `phrase` | Several prose words, none a stopword | "difficult terrain" → `DifficultTerrain` |
| `weak` | A lone prose word, or a phrase with a stopword | "first" → `First()`; only with `--include-weak` |

These are **candidate links**, not proof that code implements a rule. Review the
evidence, or put names in backticks in documents to make links explicit. To limit noise:

- Only the first definition of a name in each file is a target.
- A name defined in more than `--max-target-files` files of one kind (file stem,
  symbol, data key) is not linked; the CLI prints these ambiguous terms.
- Very short names (under 4 letters) and a few generic names (`name`, `type`, `value`, …)
  are never linked.
- Link destinations and URLs are not searched for names, so `(02-scenario-setup.md)` does
  not mention `ScenarioSetup`.

`--verify` checks every node's line range, section text and symbol name, and every edge's
text at its cited line, against the files on disk. It also checks that the matched text
normalizes to the target's name. Use it to detect a graph that is stale against its
repository.

## Limitations

- No synonyms or semantic matching: "hit points" does not match `Health`.
- Qualified names (`Gh.Core`, `Engine.Apply`) are not linked as a whole; each part is
  linked only if it appears by itself.
- One-word rule terms (for example a condition named in prose) are `weak` matches, so they
  link only when written in backticks or with `--include-weak`.
- The ambiguity cap hides real links for names that are defined in many files, such as
  stats repeated in a large data set. Raise `--max-target-files` or `--exclude` the data.
- Not parsed: Unity scenes, prefabs and `.asset`/`.meta` files, shaders, `.csproj` and
  `.asmdef` files, PowerShell and shell scripts. Links to those files create no edges.
  Artwork assets are nodes, but are reached only by explicit links, not by name.
- Reference-style Markdown links (`[text][ref]`), setext (underlined) headings and link
  destinations containing spaces are not recognized.
- Files are read as UTF-8; binary and undecodable files are skipped. Git-ignored files,
  symlinks, and common dependency/build directories are excluded. Outside a Git
  repository the tool walks files, excluding the same directories and symlinks.
- Section text is stored in the graph, so output for a documentation-heavy repository can
  be large (about 60 MB for a repository with 28,000 lines of Markdown and 300 JSON
  data files).

See [docs/VALIDATION.md](docs/VALIDATION.md) for results against the board game repository
and the AI Counsel design review.
