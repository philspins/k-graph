# Handoff: validation status

## Context

`k-graph` builds a LlamaIndex property graph from a local repository. Tree-sitter
extracts source declarations and JSON/YAML keys. Markdown sections link to local files
(`links_to`) and to the files, symbols and data keys they name (`mentions`). Every edge
records the document text, line and target line, and `k-graph --verify` re-checks all of
it against the repository. Edges are evidence-backed candidates, not proof of
implementation. `k-graph-explore` serves a local web app for browsing a graph.

The original handoff asked for validation against `philspins/My-First-Board-Game` and a
design review with [The AI Counsel](https://github.com/jacob-bd/the-ai-counsel). Both have
now been run from local checkouts. Results are in [VALIDATION.md](VALIDATION.md). The game
repository is private and this one is public, so neither file contains game content.

## Task 1: validate against the game repository: done

Done:

- Inventoried the repository's formats and compared them with the supported parsers.
- Generated the graph from a fixed commit and verified it. Hand-checked rule sections that
  link to the C# classes and enum members implementing them, at both ends.
- Fixed what the real repository exposed: run time (did not finish in 10 minutes, now
  about 13 seconds), noise from lone prose words and repeated data keys, matches inside
  link destinations, missing C# declaration kinds, headings in code fences, YAML line
  ranges past the end of file, and unlinked `Class.Member` references. Each fix has a
  regression test using small generic fixtures, not game content.
- Added `--verify` and made the action run it, so stale or unverifiable edges fail.
- Ran the action's shell step locally against the checkout.

- Added k-graph to the game repository's local CI script instead of a GitHub workflow,
  because the owner's GitHub Actions budget is used up (philspins/My-First-Board-Game#158).
  `tools/ci/run-local-ci.sh` installs k-graph pinned to commit `7107346` into a cached
  venv, writes `TestResults/knowledge-graph.json`, verifies it and prints the explorer
  command; `--no-graph` skips it. It passed there with the game's own tests.

To update the game repository to a newer k-graph, change `k_graph_sha` in that script
after reviewing the new commit's dependencies and network access.

## CI

GitHub Actions workflows are disabled in this repository and in the game repository
(2026-12-20) because the Actions budget is used up. Run `python -m unittest discover -s tests`
locally before pushing. Re-enable with `gh workflow enable "Knowledge graph"` when the
budget allows. The README's workflow example still works for repositories with Actions
minutes available.

## Task 2: AI Counsel design review: open

The Counsel was run locally three times with the only available model (a small reasoning
model on CPU, local Ollama only, nothing sent off the machine) and produced no usable
review. See [VALIDATION.md](VALIDATION.md#task-2-ai-counsel-design-review-attempted-not-completed).
Before retrying, the owner needs to authorize a stronger local model or cloud providers.
Then submit the design brief, record the mode and findings, and validate each actionable
finding against the code with tests, as the original task describes.

## Explorer

`k-graph-explore graph.json --repository <repo>` serves a local, read-only web app: a
force-directed overview of the most-referenced nodes (drag, pan, zoom, category filters,
a connections pane), and detail pages with evidence checks, source lines and artwork
previews. It uses a vendored copy of force-graph 1.52.1 (MIT, `k_graph/static/`) taken from
the npm registry tarball.
