# Claude handoff: outstanding validation

## Context

`k-graph` builds a LlamaIndex property graph from a local repository. Tree-sitter
extracts supported source declarations and JSON/YAML keys. Markdown sections can
link to local files and receive candidate `mentions` edges when a section
contains a file stem, symbol, or data key. These edges include source text and
line/path provenance; they are evidence-backed candidates, not proof of
implementation. The generator and fixture tests are in `k_graph/` and `tests/`.

The original request also named `philspins/My-First-Board-Game` and asked for
design validation using [The AI Counsel](https://github.com/jacob-bd/the-ai-counsel).
Neither dependency was available to the implementation environment: GitHub
returned 404 for the game repository, and no configured AI Counsel service or
model provider was available. Do not treat either validation as completed.

## Task 1: Validate against the game repository

### Prerequisites

- Obtain authorized read access to `philspins/My-First-Board-Game` and check it
  out locally. If it is unavailable, ask the project owner for access; do not
  try to bypass repository permissions.
- Use the `k-graph` CLI from this repository and the game repository as its
  input. Do not copy game source or private documents into this repository.

### Work

1. Inventory the game's documentation, planning files, source languages, and
   data formats. Compare them with the currently supported file types and
   parsers described in the root README.
2. Run `k-graph /path/to/My-First-Board-Game --output /tmp/game-knowledge-graph.json`.
3. Inspect `mentions` and `links_to` edges. Confirm their cited document text,
   document line, target file, and target symbol/key line against the checked
   out repository. Record useful links missed, ambiguous matches, and false
   positives. Do not treat a name match alone as proof that a rule is
   implemented.
4. If changes are needed, add small representative fixtures and tests under
   `tests/` before extending extraction or matching. Keep edge provenance
   verifiable against actual source lines, and avoid storing game contents in
   committed test fixtures unless the owner has authorized it.
5. Add a workflow to the game repository that checks it out and runs this
   action. Pin `philspins/k-graph` to a reviewed commit SHA, keep permissions
   read-only unless a separately approved publishing step requires more, and
   upload the graph as an artifact. Do not commit generated graph data back to
   the game repository by default.
6. Run the tests and the workflow, then report coverage limitations and example
   verified edges to the project owner.

### Acceptance criteria

- At least one real game rule/design/planning section links to a real source
  symbol or data key, with both ends and the cited text/line verified in the
  repository.
- Tests prevent unsupported or stale graph links from passing unnoticed.
- The game repository's workflow produces a reloadable graph artifact without
  exposing secrets or granting unnecessary permissions.
- Document unsupported formats, false-positive risks, and any remaining gaps.

## Task 2: Obtain an AI Counsel design review

### Prerequisites

- The project owner authorizes using The AI Counsel and the chosen model
  providers for this design review.
- A working Counsel deployment or MCP connection and configured providers are
  available. Provider calls may transmit the submitted design and incur cost;
  never put API keys or other credentials in prompts, source files, or logs.

### Work

1. Review the current implementation, README, tests, and this handoff. Provide
   the Counsel a concise design brief describing the goal, the offline
   tree-sitter/LlamaIndex pipeline, candidate matching and provenance, Action
   workflow, security boundaries, and the known validation gaps.
2. Ask the Counsel to identify correctness risks, graph/data-model gaps, parser
   and language coverage concerns, workflow/security issues, and concrete
   improvements. Ask it to distinguish verified facts from assumptions and
   prioritize actionable findings.
3. Use a deliberation/review mode appropriate for design tradeoffs (for example
   the Counsel's advisor review or full council deliberation, if available).
   Do not submit the private game repository's contents unless specifically
   authorized.
4. Independently validate each actionable recommendation against the code and
   tests. Make only relevant changes, add regression tests, and record accepted
   and declined recommendations with reasons.

### Acceptance criteria

- Record whether a Counsel review actually ran, which review mode was used,
  and a concise, non-sensitive summary of the findings.
- Address or explicitly disposition each actionable finding; do not present
  model output as proof of correctness.
- Re-run the targeted tests and security checks after any code changes.
