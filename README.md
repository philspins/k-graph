# k-graph

Generate a local, evidence-backed knowledge graph of a repository using
[tree-sitter](https://github.com/tree-sitter/tree-sitter) and
[LlamaIndex](https://github.com/run-llama/llama_index). It links design, rules and
planning documents to the source symbols and data keys they name, groups the nodes into an
ontology of concepts (domains › sub-domains › subjects › entities), and serves both to coding agents such as
Claude Code as a memory bank. No model, API key, or network connection is needed after
installation.

## Run locally

Requires Python 3.10+ and Git (for Git ignore rules).

```sh
python -m pip install .
k-graph /path/to/My-First-Board-Game --output knowledge-graph.json
k-graph /path/to/My-First-Board-Game --output knowledge-graph.json --verify
```

Every command and option is listed, with common examples, in the
[command reference](#command-reference).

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

## Generate a graph

A step-by-step walkthrough; the [command reference](#command-reference) lists every option.

1. **Install** k-graph (Python 3.10+ and Git; see [Run locally](#run-locally)):

   ```sh
   python -m pip install .
   ```

2. **Decide what to scan.** Git-ignored files are skipped automatically. For large data
   sets, generated folders or third-party content, add a `.kgraphignore` to the repository
   root (see [Choosing what to scan](#choosing-what-to-scan)); every JSON or YAML key is a
   node, so ignoring bulk data keeps the graph small.

3. **Generate** the graph, pointing at the repository and choosing where to write it:

   ```sh
   k-graph /path/to/repo --output /path/to/repo/docs/k-graph/knowledge-graph.json
   ```

   `python -m k_graph ...` does the same without the installed command. The default output
   is `knowledge-graph.json` in the current folder. The memory bank looks for the graph at
   `docs/k-graph/knowledge-graph.json`, `knowledge-graph.json` or
   `.k-graph/knowledge-graph.json` in the repository, so writing it to one of those means
   `k-graph-mcp` needs no `--graph` option. The output file itself is never scanned.
   A graph can reach tens of megabytes, so for a large repository write it to
   `.k-graph/knowledge-graph.json` and add `.k-graph/knowledge-graph.json*` to `.gitignore`, so no
   large file is ever committed. Keep the small files beside it tracked: `.k-graph/.kgraph-ontology`
   (the [ontology rules](#naming-groups-by-concept)) and, if you share notes, `.k-graph/memory.jsonl`.

   When it finishes it prints the node and edge counts and, if any, the terms it did not
   link because they are defined in more than `--max-target-files` files (default 5).

4. **Verify** that every node and edge still matches the files:

   ```sh
   k-graph /path/to/repo --output /path/to/repo/docs/k-graph/knowledge-graph.json --verify
   ```

   This exits 1 and lists each stale or unverifiable entry, for example after the
   repository changed without a rebuild.

5. **Keep it current.** Generation always rebuilds from the current files, so deleted files
   and obsolete links disappear: re-run step 3 after changes. A coding agent using the
   memory bank can do this itself with the `rebuild` tool, and the
   [GitHub Action](#github-actions) generates and verifies the graph in CI.

What gets scanned:

| Kind | Files | Becomes |
|---|---|---|
| Documents | `.md`, `.markdown`, `.txt`, `.rst` | a `document` with a `section` per heading |
| Source code | `.py`, `.js`, `.jsx`, `.ts`, `.tsx`, `.cs`, `.gd`, `.java`, `.go`, `.rs`, `.c`, `.h`, `.cpp`, `.hpp` | a `file` with a `symbol` per declaration |
| Data | `.json`, `.yaml`, `.yml` (keys); `.csv`, `.toml` (file only) | a `file` with a `data_key` per key |
| Assets | images, PDF, fonts, audio, 3D models | an `asset` (size only; content is not read) |

Other files are skipped, as are files that are not UTF-8 text. Nothing is sent anywhere: the
generator uses no model and makes no network requests. The result is deterministic, so
regenerating an unchanged repository gives an identical file. The graph contains repository
text (document sections), so treat it like the repository. Its structure is described under
[Graph](#graph), and to look at it, see [Explore a graph](#explore-a-graph).

### Build receipt

Every graph carries a `receipt`: the k-graph version, the options it was built with (include
and exclude patterns, ignore file hash, `--max-target-files`, `--include-weak`), the Git commit and
whether any scanned file had uncommitted changes, the number of files read and a digest of their
contents, and the terms that were not linked because too many files define them (up to 2,000, most
widely defined first). It holds no timestamp, so the same files still give identical bytes, and
LlamaIndex loads the file as before. `--verify` rereads the files with the receipt's options and
fails when any were added, removed or edited since the build, and `--unresolved` lists the skipped
terms. The memory bank shows the commit in `overview` and the session-start line (and when the
repository has moved on), says "Not linked from documents" in `node` and `search` for a name whose
mentions were skipped, and asks for a rebuild when a graph has no receipt.

## Command reference

Installing the package adds six commands. Each prints its options with `--help`.

| Command | What it does | Uses a model |
|---|---|---|
| `k-graph` | Scans a repository and writes the graph; also verifies a graph and lists unlinked terms. | No |
| `k-graph-ontology` | Groups a graph's nodes into a tree of concepts, from a rules file if there is one. | Only with `--suggest` |
| `k-graph-explore` | Serves the graph and its ontology as a local web app. | No |
| `k-graph-diff` | Compares two graphs of one repository. | No |
| `k-graph-mcp` | Serves the graph and notes to coding agents; installs and checks that setup. | No |
| `k-graph-bench` | Measures the memory bank. | No |

### `k-graph <repository>`

| Option | Default | Effect |
|---|---|---|
| `--output PATH` | `knowledge-graph.json` | Where to write the graph, or which graph `--verify` and `--unresolved` read. |
| `--ignore-file PATH` | `.kgraphignore` in the repository | Use this file's `.gitignore`-style patterns (see [Choosing what to scan](#choosing-what-to-scan)). |
| `--include REGEX` | everything | Scan only files whose repository-relative path (for example `docs/rules.md`) matches `REGEX` anywhere. Repeatable; a path needs to match one. Anchor with `^` for a directory: `--include '^(docs\|src)/'`. |
| `--exclude REGEX` | nothing | Skip files whose repository-relative path matches `REGEX` anywhere, for example `'^vendor/'` or `'\.min\.js$'`. Repeatable; applied after `--include`. |
| `--max-target-files N` | 5 | Don't link a term defined in more than `N` files of one kind. Skipped terms are printed. |
| `--include-weak` | off | Also link lone prose words, such as "first" to a `First()` method. Noisy. |
| `--unresolved-file [PATH]` | off; `unresolved-terms.txt` when no PATH is given | Also write every term that was not linked, one per line as `term  # 12 data_key files`, most widely defined first: a start for a list of terms to ignore. With `--unresolved` it writes the list from the existing graph. |
| `--verify` | | Instead of generating, re-check the `--output` graph against the repository, including files added, removed or edited since the build (from its [receipt](#build-receipt)). Exits 1 and lists every stale or unverifiable entry. |
| `--unresolved` | | Instead of generating, list the terms the `--output` graph did not link because more than `--max-target-files` files define them. |

### `k-graph-ontology <graph>`

Without `--brief` or `--suggest` it prints the tree. Described under [Ontology](#ontology).

| Option | Default | Effect |
|---|---|---|
| `--rules PATH` | none: groups by folder | The [rules file](#naming-groups-by-concept) that names groups by concept, usually `<repository>/.k-graph/.kgraph-ontology`. |
| `--output PATH` | not written | Also write the tree, with the node IDs of each innermost group, as JSON. |
| `--subject-min N` | 60 | Split a sub-domain with more than `N` entities into subjects. |
| `--subdomains N` | 8 | About how many sub-domains to make in each domain. |
| `--brief` | | Instead of the tree, print the folders and what they hold: what a person or agent needs to write a rules file. |
| `--suggest` | | Instead of the tree, [ask a model](#having-a-model-draft-the-rules) to draft the rules. Without `--rules` it drafts a whole file; with `--rules` only lines to add to that file. |

These only apply with `--suggest`:

| Option | Default | Effect |
|---|---|---|
| `--deepen N` | 0 | After the draft, up to `N` rounds of dividing every group that still holds more than 10 entities. With `--rules`, only this is asked. |
| `--model ID` | `claude-opus-5-5` | The Anthropic model. |
| `--yes` | asks first | Send without the "Send it?" question. Needed when there is no terminal. |
| `--prompt-only` | | Print the prompt and send nothing, to read it or give it to another model or agent. |
| `--rules-from FILE` | | Check an answer saved in `FILE` and send nothing. Writes the rules only if the answer has no problems. |
| `--suggest-output PATH` | `.kgraph-ontology.suggested` next to the graph | Where to write the draft. It never overwrites the rules file in use. |

### `k-graph-explore <graph>`

Described under [Explore a graph](#explore-a-graph).

| Option | Default | Effect |
|---|---|---|
| `--repository PATH` | none | The repository the graph was built from: shows source lines and images, and marks each edge current or stale. |
| `--ontology PATH` | `.k-graph/.kgraph-ontology` in `--repository`, if present | The rules file that names the ontology's groups. |
| `--host HOST` | `127.0.0.1` | Address to listen on. |
| `--port N` | 8765 | Port to listen on. |
| `--no-browser` | | Don't open a browser. |

### `k-graph-diff [old] <new>`

Described under [Compare two graphs](#compare-two-graphs).

| Option | Default | Effect |
|---|---|---|
| `--base-ref REF` | | Take the earlier graph from Git: the file at the same path as `new`, as committed at `REF`. Leave `old` out. |
| `--fail-on KINDS` | none: always exits 0 | Comma-separated findings that make the exit code 1: `orphaned-links`, `lost-documentation`, `undocumented-new`. |
| `--format text\|markdown\|json` | `text` | How to print the comparison. |
| `--limit N` | 20 | Findings to list for each kind. |
| `--force` | | Compare even when the graphs were built with different options (otherwise exit 2). |

### `k-graph-mcp`

With no command it serves the [memory bank](#memory-bank-for-coding-agents) over stdio, which is
what Claude Code starts. `install`, `uninstall` and `doctor` are described under
[Set up, remove and check](#set-up-remove-and-check).

| Option | Applies to | Default | Effect |
|---|---|---|---|
| `--repository PATH` | all | the current folder (a hook: its project folder) | The repository the graph describes. |
| `--graph PATH` | serving, `doctor` | `docs/k-graph/knowledge-graph.json`, `knowledge-graph.json` or `.k-graph/knowledge-graph.json` in the repository | The graph file. |
| `--notes PATH` | serving, `doctor` | `.k-graph/memory.jsonl` in the repository | The notes file. |
| `--hook` | serving | | Run as a Claude Code `SessionStart` or `UserPromptSubmit` hook: read the event from stdin and print context for it. |
| `--stamp` | serving | | Record a code hash on saved notes that lack one, then exit. |
| `--usage` | serving | | Summarize `.k-graph/usage.jsonl` (recorded when `K_GRAPH_LOG=1`), then exit. |
| `--print-config` | serving | | Print the `.mcp.json` and hook settings for this install, then exit. |
| `--global` | `install`, `uninstall` | this repository | Put the hooks, skills and `CLAUDE.md` block in `~/.claude`. |
| `--yes`, `-y` | `install`, `uninstall` | asks first | Apply without asking. |
| `--dry-run` | `install`, `uninstall` | | Show what would change and write nothing. |

### `k-graph-bench <drift|related|hook|latency|all>`

Described under [Measure it](#measure-it).

| Option | Default | Effect |
|---|---|---|
| `--repository PATH` | | The repository the graph describes. `drift` needs none. |
| `--graph PATH` | found in the repository | The graph file. |
| `--samples N` | 30 | Files or names to sample. |
| `--seed N` | 1 | Seed for the sampling, so a run can be repeated. |
| `--prompts FILE` | | `hook`: a file of your real prompts, one per line. |
| `--format markdown\|json` | `markdown` | How to print the results. |

### `scripts\scan_game_repo.ps1`

A PowerShell script that runs the whole chain on one repository: back up the old graph,
generate, verify, list unlinked terms, build the ontology, ask a model for rules, compare with
the previous graph, then open the explorer. It activates `.venv` if no virtual environment is
active.

| Parameter | Default | Effect |
|---|---|---|
| `-Repository PATH` | `..\My First Board Game` | The repository to scan. Its rules file is read from `.k-graph\.kgraph-ontology` there. |
| `-OutputDir PATH` | `.k-graph\output` in this repository | Folder for the files below. |
| `-Graph NAME` | `game.json` | The graph file. A name with a folder in it is used as given. |
| `-OntologyJson NAME` | `game-ontology.json` | The ontology tree. |
| `-UnresolvedFile NAME` | `unresolved-terms.txt` | The list of unlinked terms. |
| `-NoSuggest` | | Don't ask a model for rules, so nothing is sent anywhere. |
| `-FromScratch` | | Ask for a whole rules file, without showing the model the repository's own. Without it, and with a rules file in the repository, the model is asked only for lines to add to that file. |
| `-Deepen N` | 0 | Also run `N` rounds of dividing the large groups (`--deepen`). |
| `-NoExplore` | | Don't open the explorer at the end. |
| `-Doctor` | | Also run `k-graph-mcp doctor`. |
| `-Bench` | | Also run `k-graph-bench all` (slow). |
| `-NoSpinner` | | No animation while a step is working. |

### Common examples

Build a graph, check it and look at it, with no model involved:

```sh
k-graph /path/to/repo --output /path/to/repo/.k-graph/knowledge-graph.json
k-graph /path/to/repo --output /path/to/repo/.k-graph/knowledge-graph.json --verify
k-graph-explore /path/to/repo/.k-graph/knowledge-graph.json --repository /path/to/repo
```

Have a model draft the whole ontology, then look at the draft before adopting it. The draft is
written next to the graph as `.kgraph-ontology.suggested`, and nothing uses it until you pass it
with `--rules` or `--ontology`, or save it as the repository's rules file:

```sh
k-graph-ontology graph.json --suggest --deepen 2                  # whole file, then 2 rounds of dividing
k-graph-ontology graph.json --rules .kgraph-ontology.suggested    # print the tree the draft gives
k-graph-explore graph.json --repository /path/to/repo --ontology .kgraph-ontology.suggested
cp .kgraph-ontology.suggested /path/to/repo/.k-graph/.kgraph-ontology   # adopt it
```

The same with the scan script, which also rebuilds the graph first:

```powershell
.\scripts\scan_game_repo.ps1 -FromScratch -Deepen 2 -NoExplore
k-graph-explore .k-graph\output\game.json --repository "..\My First Board Game" --ontology .k-graph\output\.kgraph-ontology.suggested
```

Keep your own rules file and have the model only divide its large groups:

```sh
k-graph-ontology graph.json --suggest --rules /path/to/repo/.k-graph/.kgraph-ontology --deepen 2
```

See what would be sent, use any model or agent, and check its answer:

```sh
k-graph-ontology graph.json --suggest --prompt-only > prompt.txt
k-graph-ontology graph.json --suggest --rules-from answer.md
```

Scan only part of a repository, and write the list of terms that were not linked:

```sh
k-graph /path/to/repo --include '^(docs|src)/' --exclude '\.min\.js$' --unresolved-file
```

Fail a check when a change breaks a link from a document:

```sh
k-graph-diff --base-ref origin/main docs/k-graph/knowledge-graph.json --fail-on orphaned-links
```

Set up the memory bank for Claude Code in a repository, and check it:

```sh
k-graph-mcp install
k-graph-mcp doctor
```

## Explore a graph

```sh
k-graph-explore knowledge-graph.json --repository /path/to/My-First-Board-Game
```

This opens a small read-only web app at `http://127.0.0.1:8765/`. The graph must be one
built from the `--repository` folder (`k-graph <folder> --output <graph>`): `--repository`
only tells the explorer where to read source lines from. If the graph's files aren't in that
folder, the explorer prints a warning and shows it in the header.

- **Ontology** (View: Ontology, the default): the [ontology](#ontology) as nested groups, like
  a map. The bar at the top right switches between **Domains**, **Sub-domains**, **Subjects** and
  **Entities**; click a domain, sub-domain or subject to open it (a sub-domain too small to have
  subjects opens straight to its entities), and the trail below the bar to go
  back up. Zooming and panning never change the level, so you can zoom out to see where an
  item's edges go. Each item is drawn inside an outline for its parent, within a wider outline for its
  grandparent: subjects inside their sub-domain inside their domain, and entities (sized by
  references, with the reference edges among them) inside their subject or sub-domain. What a node
  is (a class, a method, a section, an image) is not a level: hover over an item to see it.
  Labels that would overlap appear as you zoom in. Edges are drawn with a slight curve, and each
  item has small dots around it for what it holds one level down (its biggest sub-items, or its
  most-referenced entities, with "+N" for the rest): they are named once you zoom in, and clicking
  a dot opens that sub-item directly. A search result opens among the entities of
  its sub-domain.
- **Graph** (View: Graph; the explorer remembers the view you last chose): an animated
  force-directed graph of
  the most-referenced nodes, sized by number of references (`mentions` and `links_to`
  edges) and colored by category. Drag nodes to move and pin them, drag the background to
  pan, scroll to zoom. Click a node to highlight its neighbours and list its connections in a
  pane on the right. Click a connection to centre the view on it at the current zoom; one the
  overview left out is added beside the node you came from. **Back** in the pane returns to
  the previous node. Selecting never leaves the graph: everything but the node and its
  neighbours is greyed out, picking a result in the left list selects it in place, and the full
  details page opens only from the pane's "Open details and source" link. The selected node's
  edges are labelled with what they are (`mentions · code`, `links to`, `contains`), and every
  edge is labelled once you zoom in. The file or document that holds the node is drawn with what
  it holds (up to 40), joined by `contains` edges, and removed again when you select something
  elsewhere. Choose how many nodes to show,
  include `contains` edges, or switch to a layered layout (documents on one side, what they
  reference on the other; without `contains` edges the reference graph is acyclic).
- **Search and filters** (left): search names, titles and paths, filter by node type, and
  limit search and the overview to Docs, Code, Data or Assets. The button beside the search
  box collapses the panel.
- **Images and code files** are not drawn in the Graph and Ontology views: an image belongs to
  what links to it and a code file to the type it implements. They are listed on the details
  of what refers to them and are nodes of its neighbourhood; search still finds them.
- **Details** ("Open details and source"): a node's neighbourhood, its source lines or
  artwork preview, and every edge with its evidence. The neighbourhood is drawn as a graph:
  an arrow for each connection, pointing the way the edge does and labelled with what it is
  (thicker when there are several); a neighbour is sized by how much refers to it and has a
  ring, with names beside it, for what it holds (a document's sections, a type's members). Filter mentions by match kind, and click
  a cited line to show it in the source pane.

With `--repository`, source lines and images are read from the repository, and each edge
is marked ✓ if its text is still at the cited line or ✗ stale if not. Without it, only
section text stored in the graph is shown.

The explorer names the ontology's domains with the repository's `.k-graph/.kgraph-ontology` rules
file when `--repository` has one (see [Ontology](#ontology)); `--ontology PATH` uses another file.
Use `--port` to change the port and `--no-browser` to not open a browser. The server
binds to `127.0.0.1` by default, uses only the Python standard library and a vendored copy
of [force-graph](https://github.com/vasturiano/force-graph) (MIT), makes no network
requests, and serves source and images only for files that are nodes in the graph. Each node page opens with a `#node-id` URL that
can be bookmarked.

## Ontology

`k-graph-ontology` groups a graph's nodes into a tree of concepts: domains, sub-domains, subjects
(only where a sub-domain is large) and entities, the way the explorer's
Ontology view and the memory bank's `ontology` tool show them:

```sh
k-graph-ontology knowledge-graph.json                         # print domains and sub-domains
k-graph-ontology knowledge-graph.json --output ontology.json  # also write the tree with node IDs
k-graph-ontology knowledge-graph.json --rules repo/.k-graph/.kgraph-ontology  # name groups by concept
k-graph-ontology knowledge-graph.json --brief                 # folders and what they hold, for writing rules
```

### Naming groups by concept

Folder names make poor group names: `Gh/Core` is the rules engine, and its tests belong with it.
A `.kgraph-ontology` file in the repository's `.k-graph` folder names domains and sub-domains by
concept. Each line maps a regular expression, searched for in repository-relative paths, to `Domain >
Sub-domain` or just `Domain`; the first line that matches a file places it:

```text
# Rules engine: the engine and its tests, by area
Rules engine > Combat: ^Assets/Gh/Core(\.Tests)?/(Combat|Modifiers)/
Rules engine > Monsters and AI: ^Assets/Gh/Core(\.Tests)?/Monsters/
Game content > Scenarios: ^(data/scenarios/|Assets/Gh/Content/Scenarios/)
Game design: ^docs/design/
```

A domain given without a sub-domain is split by folder, as below, and a file no line matches is
grouped automatically. k-graph never calls a model, so the concepts come from whoever writes the
file: a person, or a coding agent asked to "write a `.k-graph/.kgraph-ontology` for this repository
from `k-graph-ontology <graph> --brief` and the project's docs". The explorer and the memory bank
read the file from the repository's `.k-graph` folder, and the memory bank regroups as soon as it
changes. A `.kgraph-ontology` at the repository root, where the file used to go, is still read
when the `.k-graph` folder has none. The file is small and meant to be committed, unlike the graph.

| Level | Made from |
|---|---|
| Domain | The rules file's domain for the file, else what the file is for, from its category and path: **Documentation**, **Source code**, **Tests** (files in test folders or named like tests), **Data**, **Assets**, **Configuration** (`ProjectSettings/`, `Packages/`, dotfiles, `pyproject.toml`, `*.toml`, ...), **Build, CI and tooling** (`.github/workflows/`, `tools/`, `scripts/`, `Dockerfile`, ...) and **Third-party** (`vendor/`, `node_modules/`, `Plugins/`, `TextMesh Pro/`, ...). |
| Sub-domain | The rules file's sub-domain for the file, else the domain's remaining files split by folder into about `--subdomains N` (default 8) groups of similar size: the largest folder is split into its subfolders until there are enough groups (a folder holding most of the domain is split even then), at most two folder levels down. A folder with one subfolder and nothing else is skipped over; small leftovers are folded into `other`. Each file weighs the square root of its node count, so a folder of images or a few large data files do not dominate. |
| Subject | For a sub-domain with more than `--subject-min N` (default 60) entities, so a small repository's tree stays shallow (a smaller one is divided only by `subject` lines written for it with `@ Domain > Sub-domain`). The entities are grouped by the rules file's `subject` lines, else by the file they are in (a file's name, without its number and extension), so a document sits with its sections and a class with its methods; groups of under three are folded into `Other`. An image or other asset that a document of the same sub-domain links to goes where the linking section goes, so a diagram sits with the text that shows it. A sub-domain that would make a single subject is left whole. A group of more than 10 sections, in a sub-domain of any size, is then split by the headings they are under, at the first level where they part: a FAQ's questions go under its own chapters ("Player rules", "Monster turns"), each heading with what is under it. Lines in the rules file come first. |
| Entity | The graph's nodes. A data record (an element of an array in a JSON or YAML file: one card of a deck) is one entity, and a data file is one; their keys are values, not entities. A concept that data shares is one too: it goes in the group most of the records that hold it are in, with the leftovers when they are spread out, unless a `subject` line matches its name. Files that are not knowledge themselves are not entities: an image or other asset belongs to what links to it, and a code file to the type it implements (a code file with no type in the graph is still one). They are found from the details of what refers to them. |

Every level is a concept: what a group's contents are about. What a node *is* is not a level of the
tree. It is a fact about each entity, its type, shown beside its name, counted to describe a
group ("312 section, 223 image") and usable as a search filter: `class`, `method`, `function`,
`interface`, `struct`, `enum`, `enum member`, `record`, `test` and `test class` (symbols in test
folders or files), `code file`, `data file`, `test file`, `workflow`, `data record`, `concept`, `data key`,
`document`, `section`, `image`, `PDF`, `audio`, `font`, `3D model`.

### Subjects

Grouping by file is only a start: one file can hold 197 FAQ questions, and one concept can be
spread over many files. Name
subjects by concept with `subject` lines in the same rules file. The regular expression is
searched for, ignoring case, in an entity's name (a file's name, for a file) and the first 400
characters of its text, and the first matching line wins; `^` and `$` are the ends of a line, so
`^(Long rest|Short rest)$` names entities exactly. Entities no line matches go to `Other`.
`@ Domain > Sub-domain` limits a line to that part of the tree, so a rulebook rule does not
regroup tests or data:

```text
subject Resting @ Game design > Rulebook: long rest|short rest|exhaust
subject Conditions @ Game design: poison|wound|curse|stun|immobili
subject Summons and allies @ Game design: summon|ally|companion
```

Subjects nest to any depth: `subject Play overview > Ability cards: ability card` splits the
subject "Play overview" (named by another `subject` line, or by its file) into groups, and
`subject Play overview > Ability cards > Monster: monster` splits that again. A nested line always
applies, however few entities it divides. Entities no line of a level matches go to `Other` there.
`subject * > Ability cards: ability card` divides every subject of that level the same way.

A name or a file name is a weak sign of what something is, so data records are grouped by what
they hold. The scan writes each record's values as `key=value` (every value in it, at any depth,
that is 40 characters or shorter), and a subject line is searched for in those too. This groups
each class's cards, whichever file they are in, by what the card does:

```text
subject * > Ranged attacks @ Game content > Characters and cards: type=attack\b.*type=range\b
subject * > Melee attacks @ Game content > Characters and cards: type=attack\b
subject * > Healing and protection @ Game content > Characters and cards: type=(heal|shield)\b
```

`k-graph-ontology <graph> --brief` ends with each large sub-domain and a sample of its entities' names,
which is what a person or agent needs to write these lines.

### Having a model draft the rules

Writing concept names for a big repository by hand is slow, so `--suggest` asks a model to
draft the rules file. This is the only part of k-graph that can use a model, it is off unless you
ask for it, and the output is a plain file you review and commit, so the tree stays the same for the
same graph and rules.

```sh
k-graph-ontology graph.json --suggest --prompt-only > prompt.txt   # see exactly what would be sent
export ANTHROPIC_API_KEY=...                                        # PowerShell: $env:ANTHROPIC_API_KEY = "..."; or see below
k-graph-ontology graph.json --suggest                               # asks first, then calls the API
k-graph-ontology graph.json --suggest --rules-from answer.md        # check an answer from any model or agent
k-graph-ontology graph.json --rules .kgraph-ontology.suggested      # look at the result before adopting it
```

- **What is sent:** folder names with counts and common types, entity names (class and
  document titles, names of data records) sampled from the large groups, for each group of data
  records the values that several of them share with how many hold each (`type: attack 316,
  move 249`; a value only one record holds, such as a name, an ID or a key, is not sent), and
  with `--rules FILE` the text of that file. Never source code or the text of sections. The
  command shows the size (characters divided by four) and asks first; `--yes` skips the question.
  Names can still reveal what a project is about, so use `--prompt-only` if that matters.
- **Starting from your own rules:** with `--rules FILE` the model is shown that file and asked only
  for lines to add to it: `subject` lines that divide its large groups, and path lines for files it
  leaves ungrouped. Your domains and sub-domains stay, and the proposal is your file with the
  additions after it. Without `--rules` it proposes a whole file, written the way a person writes
  one: path lines first, each domain one concern of the project with its code, tests, data and
  documents together, and `subject` lines only for a group whose entity names were sent and can
  be covered. A group it leaves alone is divided by file.
- **Dividing the large groups:** `--deepen N` runs up to N rounds. A round asks about every group
  that still holds more than 10 entities, a few groups per request (at most 8 groups and about
  3,000 tokens of names each, so an answer stays well inside the output limit, and at most 25
  requests a round). Each request lists the name of every entity in its groups, and for data
  records the values they share, and asks for lines that divide each group by concept: a FAQ's
  questions by what they ask about. The next round is shown the parts that are still too large,
  so the tree gets as deep as its contents need. A request whose answer cannot be used is skipped
  and the round keeps the others. Groups of sections, code and data records are asked
  about before groups of keys and images. With `--rules FILE` only this is asked, and the lines
  are added to that file. A group of leftovers (`Other`) is not divided. The log says how many
  requests a round makes; start with one or two rounds and look at the result.
- **Checked before it is written:** every line must parse, every rule must match something, a
  group named after a kind of file or code ("Sections", "Classes") is rejected, and a
  group that leaves most of its entities in `Other` is reported. An answer with problems is sent
  back once with the problems listed, and with names of the entities its subject rules left in
  `Other`. If the second answer has problems too it is still written, so an answer you paid for is
  not thrown away: the lines the checks reject are commented out, each with the reason, and what is
  left to review is listed at the top of the file. Only an answer with no usable rule writes
  nothing. The problems of each attempt are printed. An answer that was cut off at the output
  limit, or that the model declined to give, is reported as that and is not retried.
  `--rules-from` only checks: it writes nothing while the file has problems.
- **Where it goes:** `.kgraph-ontology.suggested` next to the graph (`--suggest-output` to choose),
  never over your existing rules file. To adopt it, save it as `.k-graph/.kgraph-ontology` in the
  repository.
- **API key:** the `ANTHROPIC_API_KEY` environment variable, else a line `ANTHROPIC_API_KEY=...` in a
  `.env` file in the current folder or next to the graph (the environment wins). Nothing else in
  the file is read. Keep `.env` out of version control.
- **Model:** `--model ID`; the default is `claude-opus-5-5` (`--model claude-sonnet-5-5` costs about
  half as much). The call uses only the standard library and is streamed, with room for 64,000
  output tokens, which the model's thinking counts toward. It opts in to the API's server-side
  fallback, so if a safety classifier declines the request another model may answer it.
- **Its own step:** `--suggest` only drafts rules. Run the command again without it to print the
  outline or write the tree with `--output`.

The tree is computed from the graph and the rules, deterministically and without a model: the
same graph and rules always give the same tree. Symbol types need a graph built by this version, which records each
symbol's `kind`; an older graph shows them as `symbol`.

## Compare two graphs

`k-graph-diff` shows what a change did to the links between documents and code:

```sh
k-graph-diff before.json after.json                       # two graph files
k-graph-diff --base-ref origin/main docs/k-graph/knowledge-graph.json   # the committed graph, against the file now
k-graph-diff before.json after.json --fail-on orphaned-links,lost-documentation
```

| Finding (`--fail-on` name) | Meaning |
|---|---|
| Orphaned links (`orphaned-links`) | A document still names something that is no longer in the graph, with the cited text and line. |
| Lost documentation (`lost-documentation`) | Something that documents named now has no document naming it. |
| New types no document names (`undocumented-new`) | A class, struct, interface, enum or record that was added and that no document names. |

Nodes are matched by kind, path and name, not by ID, so moving code to another line is not a
change. By default it only reports and exits 0; `--fail-on` makes it exit 1 for the findings you
name. It exits 2 when the graphs cannot be compared, including when their receipts show they were
built with different options (`--force` compares anyway). `--format markdown` and `--format json`
are also available.

In CI, build the graph for the pull request's base commit (check it out in another folder), then
pass its graph as the action's `baseline` input. The comparison is written to the job summary, and
`fail-on` fails the job:

```yaml
      - uses: philspins/k-graph@<reviewed-commit-sha>
        with:
          output: ${{ runner.temp }}/knowledge-graph.json
          baseline: ${{ runner.temp }}/base-graph.json
          fail-on: orphaned-links
```

## Memory bank for coding agents

`k-graph-mcp` serves the graph, the ontology and notes that agents save to Claude Code (or any
[MCP](https://modelcontextprotocol.io) client) over stdio. It uses only the Python standard
library, runs locally, makes no network requests, and reads the graph from
`docs/k-graph/knowledge-graph.json`, `knowledge-graph.json` or `.k-graph/knowledge-graph.json`
in the project folder, whichever exists (or `--graph`). It reloads the graph when the file
changes.

Register it in the repository you work on:

```sh
claude mcp add k-graph -- k-graph-mcp            # or with the full path to k-graph-mcp
k-graph-mcp --print-config                       # the .mcp.json and hook settings for this install
```

| Tool | Use |
|---|---|
| `overview` | The map: graph size and age, files changed since it was built, domains and sub-domains with their commonest types, the most-referenced documents and code, and the number of notes. |
| `search` | Nodes whose name, path or section text contains every word; exact names first. Filter by `type` (what a node is: `class`, `section`, ...) or `domain`. Matching notes are listed too. |
| `node` | One node by ID, path, `path:line` or name: its place in the ontology, source lines, every link with its cited text and whether that text is still at the cited line, and notes about it. |
| `related` | Before editing a file, folder or symbol: the documents that describe or link to it, grouped by document with the names they matched, what it refers to, and notes anchored to it. |
| `ontology` | Browse domains › sub-domains › subjects; the innermost group lists its most-referenced nodes. |
| `recall` | Saved notes, best match or newest first, or only those about a path. |
| `remember` | Save a note for later sessions, anchored to paths, `path:line`, names or node IDs, with tags. |
| `forget` | Delete a note. |
| `reaffirm` | Record that a note still holds for its code as it is now, after checking it. Re-stamps the note's anchors; never edits its text. |
| `rebuild` | Regenerate the graph from the current files, honouring `.kgraphignore`. |

### Set up, remove and check

```sh
k-graph-mcp install            # show what will change, ask, then write it
k-graph-mcp install --dry-run  # only show it
k-graph-mcp install --global   # hooks, skills and CLAUDE.md in ~/.claude instead
k-graph-mcp uninstall          # remove exactly what install added
k-graph-mcp doctor             # check that it all works
```

`install` merges into what is already there and never replaces it: the `k-graph` entry in
`.mcp.json`, the `SessionStart` and `UserPromptSubmit` hooks in `.claude/settings.local.json`,
three [skills](#skills) in `.claude/skills/`, and a marked block in `CLAUDE.md`. It shows a diff and
asks first (`--yes` skips the question; without a terminal it refuses unless `--yes` or `--dry-run`
is given), and running it again changes nothing. It refuses to touch a settings file that is not
valid JSON. With `--global` there is no `.mcp.json` change: register the server for every project with
`claude mcp add --scope user k-graph -- k-graph-mcp`. Restart Claude Code afterwards.

`doctor` exits 1 if the graph is missing or does not load, or the hook fails, and otherwise prints
warnings for anything worth fixing: no build receipt, files changed since the build, notes that
need a look or have no code hash, a server or hook or skill that is not set up, and unreadable lines
in the notes file. It runs the configured `SessionStart` hook for real and checks that it prints.

### Skills

`install` copies three short skills for Claude Code:

| Skill | Use |
|---|---|
| `kgraph-doc-sync` | Before finishing a task, call `related` on each changed file, update the documents that describe it, rebuild, and report documents left stale. |
| `kgraph-memory` | When to save notes, how to anchor them, and what to do with notes marked changed, gone or unstamped. |
| `kgraph-ontology` | Write a `.kgraph-ontology` file from `k-graph-ontology --brief`. |

The server tells Claude when to use each tool: start with `overview` and `recall`, call
`related` before changing a file, and `remember` lessons a later session would want.

**Notes** are kept in `.k-graph/memory.jsonl` in the repository (or `--notes PATH`), one JSON
object per line. Commit the file to share notes with other people and machines, or ignore it to
keep them local. An anchor records the node's path, kind and name rather than its line, so a note
follows a method that moves. When an anchored file is deleted, or the name is no longer in it,
`recall`, `node` and `related` mark the note stale.

An anchor on a symbol or document section also records a short hash of its code (ignoring
indentation and blank lines), so a note knows when the code it is about was edited. Each note
is reported as **current**, **moved** (same code, another line), **changed** (the name is
still there but its code differs: read the code, and if the note holds, call `reaffirm`),
**gone** (the file or name no longer exists: forget the note and save it again) or
**unstamped** (saved before hashes existed, so only the name is checked). Changed and gone notes
are flagged wherever a note is shown, and `overview` and the `SessionStart` hook say how many
need a look. Anchors on whole files or assets only record that the file exists. Run
`k-graph-mcp --stamp` once to add hashes to older notes, trusting the code as it is now; it
never overwrites a note that is already marked changed.

Don't save secrets in notes: they are plain text.

**Hooks** bring the memory to Claude without a tool call. `k-graph-mcp --hook` reads a Claude
Code hook event on stdin. On `SessionStart` it prints a one-paragraph orientation (domains, graph
age, number of notes). On `UserPromptSubmit` it looks up the code names, `backticked` terms and
paths in the prompt and prints the matching nodes, the documents that describe them, and notes
about them, or nothing if none match. Claude Code adds what a hook prints to the conversation. Add both to
`.claude/settings.local.json` (the paths are specific to your machine; `--print-config` prints
the entry). A hook never blocks a prompt: on any problem it prints to stderr and exits 0. With a
60 MB graph each prompt takes about a second.

## Measure it

```sh
k-graph-bench drift                                       # do notes notice edited, moved and deleted code?
k-graph-bench related  --repository R --graph G           # does related find the documents grep finds?
k-graph-bench hook     --repository R --prompts mine.txt  # does the hook recognise names in prompts?
k-graph-bench latency  --repository R                     # tokens and milliseconds per tool and hook
k-graph-bench all      --repository R --format json
```

`drift` builds a small repository, saves a note about each class, edits some, moves some and
deletes some, and counts how many notes notice: edits must be flagged *changed*, deletions *gone*,
and moved or re-indented code must stay quiet. The others sample files and names from the graph
with a fixed `--seed`. `related` compares with a plain word-boundary search of the documents for
the names a file declares and reports what both find, what only the graph finds, and what only grep
finds (a lone word in prose, for example, is not linked unless you build with `--include-weak`).
`hook` reports how often the prompt hook names a class when the prompt writes it in backticks, in
plain words, or as a path, and with `--prompts` how many of your real prompts got any context.
`latency` reports median and maximum tokens (characters / 4) and median and p95 milliseconds for
each tool and hook, and the cold graph load time.

To measure real sessions, set `K_GRAPH_LOG=1` where the server and hooks run. Each tool call and hook
run then appends a line to `.k-graph/usage.jsonl` (when, which, characters returned, milliseconds,
whether it failed; never prompts, notes or graph content), and `k-graph-mcp --usage` summarizes
calls, median tokens, latency and how often nothing came back. Add that file to `.gitignore`.
[docs/AB-BENCHMARK.md](docs/AB-BENCHMARK.md) describes a manual with-and-without comparison for the
question the offline numbers cannot answer: whether an agent answers better.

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
`max-target-files`, `include-weak` (`"true"` to enable), and `baseline` and `fail-on`
(see [Compare two graphs](#compare-two-graphs)). Inputs reach the shell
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
| `section` | A document split at `#` headings (headings inside code fences are ignored). Holds `title` and `text`. Numbering in front of a heading is not part of the title: "13.3 Lost actions", "4. Scenario setup", "Step 2 — Determining initiative" and "Appendix E: Treasure index" are titled without it, and it is kept as `number`. An ID the text is known by ("D-112 ...") stays. A title has no colons: one at the end is dropped ("Scenario 47:" is "Scenario 47") and one between two parts becomes a dash ("Game Variant: Solo Play" is "Game Variant — Solo Play"). A heading that is only a number ("12.") is titled "Section 12". |
| `file` | A source code or data file. A JSON or YAML file records `facts`: its values outside its data records, unnamed array elements included, as `key=value; ...` (at most 600 characters). A file whose name does not say what it is gets a `title`, shown as its name: the name its top-level object gives itself (`44.json` holding `"name": "Tribal Assault"`), else for a file named only by a number its folder and the number (`data/scenarios/45.json` is "Scenario 45"). |
| `asset` | Artwork and other binary files: images, PDFs, fonts, audio and 3D models. Records `bytes`; content is not read, and `start_line`/`end_line` are 0. |
| `symbol` | Named declarations parsed by tree-sitter from Python, JavaScript, TypeScript, C# (classes, structs, records, interfaces, enums and enum members, methods, delegates), GDScript, Java, Go, Rust, C and C++. Records `name` and `kind` (`class`, `method`, `function`, `enum member`, …; a function inside a class is a `method`). Types are always nodes. A method, function or enum member is a node only if a document refers to it; otherwise its name is listed in `members` of the type around it, or of its file (at most 1,000 characters), and a note or lookup by that name finds the holder. |
| `data_record` | A named object that is an element of an array in a JSON or YAML file and is not inside another one: a card, a workflow step. Only an element with a `name`, `title` or `label` is a record; an unnamed one (a level's stats, a perk, a room) is part of its file, and its values go in the file's `facts`. Records `name`, `collection` (the key of the array) and `facts` (its values as `key=value; ...`, at most 600 characters). |
| `concept` | A value that at least 3 data files or records share, such as `"group": "solo"` in every solo scenario: the thing those records have in common, as a node of its own ("Solo"). Only a word or a few words count (letters, up to 40 characters, at least 4 letters): not a number, an ID, `true`/`false`, or a record's own `name`, `title` or `label`. Values are compared without case. Records `name` ("inox-archer" is "Inox archer"), `value` (as first written), `keys` (the keys it is a value of), `shared_by` (how many hold it); its `path` and line are where it is first written. |
| (no node) | Keys of JSON and YAML files are not nodes: they are the names of values, kept in `facts`. A document that names a key links to its file, and the edge's evidence adds `key` and `key_line`. CSV and TOML files get file nodes only. Graphs built before this have `data_key` nodes, which still load. |

| Edge | Meaning and evidence |
|---|---|
| `has_value` | Data file or record → a `concept` it holds as a value: `path`, `line`, `text` (the value as written there) and `key`. A reference, not structure: it counts toward a node's size in the explorer. |
| `implements` | Source file → each type declared at its top level (class, struct, interface, record, enum, delegate): the file implements that concept. |
| `contains` | Document → its top-level sections; section → the sections under its heading (a `###` question in its `##` chapter); data file → its records; file or type → code in it that is a node (a referenced method sits in its class). |
| `links_to` | A relative Markdown link or image from a section to a scanned file or asset: `path`, `line`, `text`. |
| `mentions` | A section names a file stem, symbol, data key or concept: `path`, `line`, `text` (the matched document text), `match`, `target_path`, `target_line`. |

Matching normalizes names, so `roll_dice`, `rollDice` and `roll-dice` match "roll dice",
"roll_dice" or "rolldice". Each match is classed, and a section keeps the strongest, then
earliest, occurrence of each term:

| `match` | Document text | Example |
|---|---|---|
| `code` | Inside backticks or a code fence | `` `DamageRules` `` |
| `identifier` | Has the same word boundaries as the name | `LineOfSight`, `line-of-sight` |
| `phrase` | Several prose words, none a stopword | "difficult terrain" → `DifficultTerrain` |
| `word` | A lone prose word that is a `concept`'s name, in a section about it: the word is in the section's heading, or the section uses it 3 or more times | "Game Variant: Solo Play" → the concept Solo |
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
