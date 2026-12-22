# k-graph

Generate a local, evidence-backed knowledge graph of a repository using
[tree-sitter](https://github.com/tree-sitter/tree-sitter) and
[LlamaIndex](https://github.com/run-llama/llama_index). It links design, rules and
planning documents to the source symbols and data keys they name, groups the nodes into an
ontology (domains › sub-domains › types › entities), and serves both to coding agents such as
Claude Code as a memory bank. No model, API key, or network connection is needed after
installation.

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
| `--verify` | Instead of generating, re-check an existing `--output` graph against the repository, including files added, removed or edited since the build (from its [receipt](#build-receipt)). Exits 1 and lists every stale or unverifiable entry. |
| `--unresolved-file [PATH]` | Also write every term that was not linked to PATH (default `unresolved-terms.txt`), one per line as `term  # 12 data_key files`, most widely defined first: a start for a list of terms to ignore. With `--unresolved` it writes the list from the existing graph. |
| `--unresolved` | Instead of generating, list the terms an existing `--output` graph did not link because more than `--max-target-files` files define them. |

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

A step-by-step walkthrough; the table under [Run locally](#run-locally) lists every option.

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
   `.k-graph/knowledge-graph.json` and add `.k-graph/knowledge-graph.json*` to `.gitignore` (keep
   `.k-graph/memory.jsonl` tracked if you share notes), so no large file is ever committed.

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

## Explore a graph

```sh
k-graph-explore knowledge-graph.json --repository /path/to/My-First-Board-Game
```

This opens a small read-only web app at `http://127.0.0.1:8765/`. The graph must be one
built from the `--repository` folder (`k-graph <folder> --output <graph>`): `--repository`
only tells the explorer where to read source lines from. If the graph's files aren't in that
folder, the explorer prints a warning and shows it in the header.

- **Ontology** (View: Ontology, the default): the [ontology](#ontology) as nested groups, like
  a map. The bar at the top right switches between **Domains**, **Sub-domains**, **Types** and
  **Entities**; click a domain, sub-domain or type to open it, and the trail below the bar to go
  back up, or zoom out past the fitted view to go up a level at a time (to the domains and the
  links between them). Each item is drawn inside an outline for its parent, within a wider outline for its
  grandparent: types inside their sub-domain inside their domain, and entities (sized by
  references, with the reference edges among them) inside their type inside their sub-domain.
  Labels that would overlap appear as you zoom in. A search result opens among the entities of
  its sub-domain.
- **Graph** (View: Graph; the explorer remembers the view you last chose): an animated
  force-directed graph of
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

The explorer names the ontology's domains with the repository's `.kgraph-ontology` rules file
when `--repository` has one (see [Ontology](#ontology)); `--ontology PATH` uses another file.
Use `--port` to change the port and `--no-browser` to not open a browser. The server
binds to `127.0.0.1` by default, uses only the Python standard library and a vendored copy
of [force-graph](https://github.com/vasturiano/force-graph) (MIT), makes no network
requests, and serves source and images only for files that are nodes in the graph. Each node page opens with a `#node-id` URL that
can be bookmarked.

## Ontology

`k-graph-ontology` groups a graph's nodes into a tree of domains, sub-domains, types and entities, with an optional level of subjects, the way the explorer's
Ontology view and the memory bank's `ontology` tool show them:

```sh
k-graph-ontology knowledge-graph.json                         # print domains and sub-domains
k-graph-ontology knowledge-graph.json --output ontology.json  # also write the tree with node IDs
k-graph-ontology knowledge-graph.json --rules repo/.kgraph-ontology  # name groups by concept
k-graph-ontology knowledge-graph.json --brief                 # folders and what they hold, for writing rules
```

### Naming groups by concept

Folder names make poor group names: `Gh/Core` is the rules engine, and its tests belong with it.
A `.kgraph-ontology` file at the repository root names domains and sub-domains by concept. Each
line maps a regular expression, searched for in repository-relative paths, to `Domain >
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
file: a person, or a coding agent asked to "write a `.kgraph-ontology` for this repository from
`k-graph-ontology <graph> --brief` and the project's docs". The explorer and the memory bank
read the file from the repository, and the memory bank regroups as soon as it changes.

| Level | Made from |
|---|---|
| Domain | The rules file's domain for the file, else what the file is for, from its category and path: **Documentation**, **Source code**, **Tests** (files in test folders or named like tests), **Data**, **Assets**, **Configuration** (`ProjectSettings/`, `Packages/`, dotfiles, `pyproject.toml`, `*.toml`, ...), **Build, CI and tooling** (`.github/workflows/`, `tools/`, `scripts/`, `Dockerfile`, ...) and **Third-party** (`vendor/`, `node_modules/`, `Plugins/`, `TextMesh Pro/`, ...). |
| Sub-domain | The rules file's sub-domain for the file, else the domain's remaining files split by folder into about `--subdomains N` (default 8) groups of similar size: the largest folder is split into its subfolders until there are enough groups (a folder holding most of the domain is split even then), at most two folder levels down. A folder with one subfolder and nothing else is skipped over; small leftovers are folded into `other`. Each file weighs the square root of its node count, so a folder of images or a few large data files do not dominate. |
| Type | What a node is: `class`, `method`, `function`, `interface`, `struct`, `enum`, `enum member`, `record`, `test` and `test class` (symbols in test folders or files), `code file`, `data file`, `test file`, `workflow`, `data key`, `document`, `section`, `image`, `PDF`, `audio`, `font`, `3D model`. |
| Subject | Only for a type with more than `--subject-min N` (default 60) entities in one sub-domain, so a small repository's tree stays shallow. The entities are grouped by the rules file's `subject` lines, else by the file they are in (a file's name, without its number and extension), with groups of under three folded into `Other`. A type that would make a single subject is left whole. |
| Entity | The graph's nodes. |

### Subjects

Some types are too big to read as one list, for example 197 FAQ questions in one file. Name
subjects by concept with `subject` lines in the same rules file. The regular expression is
searched for, ignoring case, in an entity's name and the first 400 characters of its text, and
the first matching line wins. Entities no line matches go to `Other`. `@ Domain > Sub-domain`
limits a line to that part of the tree, so a rulebook rule does not regroup tests or data:

```text
subject Resting @ Game design > Rulebook: long rest|short rest|exhaust
subject Conditions @ Game design: poison|wound|curse|stun|immobili
subject Summons and allies @ Game design: summon|ally|companion
```

Subjects nest to any depth: `subject Play overview > Ability cards: ability card` splits the
subject "Play overview" (named by another `subject` line, or by its file) into groups, and
`subject Play overview > Ability cards > Monster: monster` splits that again. A nested line always
applies, however few entities it divides. Entities no line of a level matches go to `Other` there.

`k-graph-ontology <graph> --brief` ends with each large type and a sample of its entities' names,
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

- **What is sent:** folder names with counts and common types, and entity names (class and
  document titles) sampled from the large groups. Never source code or the text of sections. The
  command shows the size (characters divided by four) and asks first; `--yes` skips the question.
  Names can still reveal what a project is about, so use `--prompt-only` if that matters.
- **Checked before it is written:** every line must parse, every rule must match something, and a
  group that leaves most of its entities in `Other` is reported. A bad answer is sent back once with
  the problems listed; if the second one is also bad nothing is written.
- **Where it goes:** `.kgraph-ontology.suggested` next to the graph (`--suggest-output` to choose),
  never over your existing `.kgraph-ontology`.
- **API key:** the `ANTHROPIC_API_KEY` environment variable, else a line `ANTHROPIC_API_KEY=...` in a
  `.env` file in the current folder or next to the graph (the environment wins). Nothing else in
  the file is read. Keep `.env` out of version control.
- **Model:** `--model ID`; the default is `claude-sonnet-5-5`. The call uses only the standard library.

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
| `search` | Nodes whose name, path or section text contains every word; exact names first. Filter by `type` (from the ontology) or `domain`. Matching notes are listed too. |
| `node` | One node by ID, path, `path:line` or name: its place in the ontology, source lines, every link with its cited text and whether that text is still at the cited line, and notes about it. |
| `related` | Before editing a file, folder or symbol: the documents that describe or link to it, grouped by document with the names they matched, what it refers to, and notes anchored to it. |
| `ontology` | Browse domains › sub-domains › types; a type lists its most-referenced nodes. |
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
| `section` | A document split at `#` headings (headings inside code fences are ignored). Holds `title` and `text`. |
| `file` | A source code or data file. |
| `asset` | Artwork and other binary files: images, PDFs, fonts, audio and 3D models. Records `bytes`; content is not read, and `start_line`/`end_line` are 0. |
| `symbol` | Named declarations parsed by tree-sitter from Python, JavaScript, TypeScript, C# (classes, structs, records, interfaces, enums and enum members, methods, delegates), GDScript, Java, Go, Rust, C and C++. Records `name` and `kind` (`class`, `method`, `function`, `enum member`, …; a function inside a class is a `method`). |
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
