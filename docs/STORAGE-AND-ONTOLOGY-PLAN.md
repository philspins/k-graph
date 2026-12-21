# Plan: smaller graph storage, and model-assisted ontology

Two independent pieces of work. Numbers below were measured on the game repository's graph
(`game.json`, 60.3 MB: 54,640 nodes, 70,368 edges).

---

## Part 1: storing the graph more efficiently

### What the 57-60 MB is

`save()` in [graph.py](../k_graph/graph.py) writes `json.dumps(data, indent=2, sort_keys=True)`.
That file holds three things, one of them redundant:

| Part | Size (compact JSON) | Notes |
|---|---|---|
| `nodes` | 19 MB | 43,582 `data_key`, 6,387 `symbol`, 2,842 `section` (2.3 MB of section text), 803 assets |
| `relations` | 22 MB | 52,811 `contains`, 14,964 `mentions`, 2,593 `links_to` |
| `triplets` | 8 MB | a copy of every relation as `[source, label, target]` |

Measured alternatives, same graph:

| Form | Size | gzip |
|---|---|---|
| Today (indent=2) | 60.3 MB | 3.1 MB |
| Compact separators, same content | 48.0 MB | 3.0 MB |
| Compact, no `triplets` | 40.1 MB | 2.5 MB |
| Compact, no `triplets`, no `contains` edges | 26.5 MB | 2.0 MB |
| SQLite with plain tables and indexes (long string IDs as-is) | 33.8 MB | n/a |

Findings:
- Most of the size is whitespace and repetition (every ID carries its path; every node
  repeats `path`). It compresses 20 to 1, so gzip sees it as highly redundant.
- `triplets` is pure duplication.
- `contains` is 75% of edges and is derivable: [graph.py](../k_graph/graph.py) only adds it from
  a file node to the sections, symbols and data keys inside it, and each child's path names its
  file. (Phase 1 verifies this with a test before relying on it.)
- Parsing is not the bottleneck: `GraphIndex` loads and indexes this graph in about 0.8 s. The real
  costs are (a) each Claude Code hook starts a fresh process and pays that ~1 s on every prompt,
  (b) memory held by the full dictionaries, and (c) git churn: a rebuild changes a huge file, so
  committed graphs bloat the repository history.
- SQLite is not smaller by itself, so it would not fix size. It would fix query cost.

### Approach: keep JSON as the interchange format, shrink it, and add a query cache

**Phase 1: compact the JSON (small, safe)**
1. `save()` writes compact, sorted JSON (output stays byte-deterministic). Do not write `triplets`
   when `from_persist_path` still loads without them. Test that spike first. If LlamaIndex needs
   the key, write `"triplets": []` and rebuild them on load for callers that want a
   `SimplePropertyGraphStore`.
2. Stop writing `contains` edges. `GraphIndex` re-derives them on load (file to each child by path)
   so the explorer's "include contains edges" and `verify_graph` behave the same. Test:
   derived edges equal the old stored ones on the game graph and the fixtures.
3. A `"format": 2` field, so older readers fail with a clear message and new readers still read
   format 1 (including its `contains` and `triplets`). This and the build receipt from the
   enola plan ([ENOLA-IDEAS-PLAN.md](ENOLA-IDEAS-PLAN.md), item 3) share one schema change; do them together.
4. Expected result: about 26 MB uncompressed for the game graph, 2 MB when gzipped.

**Phase 2: gzip support**
- Readers accept `*.json.gz` (and `find_graph` lists `knowledge-graph.json.gz`); `k-graph --output x.json.gz`
  writes it with a fixed gzip mtime so output stays deterministic. About 2 MB on disk and in git.
  Trade-off: a gzipped graph is not human-diffable; keep plain JSON as the default.

**Phase 3: a query cache for hooks and the MCP server (the real speed-up)**
- On first use `MemoryBank` builds `.k-graph/index.db` (SQLite, standard library, git-ignored,
  never the source of truth) from the JSON: `nodes`, `edges`, an integer path table so paths and
  IDs are not repeated, and an FTS5 table over names, titles and section text.
- It is keyed by the receipt's digest (or file size and mtime if there is none), so a changed
  graph rebuilds it. If the file is missing or stale, fall back to loading the JSON as today.
- Hooks then run a few indexed queries instead of parsing the whole graph: target is well under
  200 ms per prompt for this graph (the README currently says about one second). `search`, `node`,
  `related` and `ontology` read from SQLite lazily. The explorer keeps loading JSON.
- Measure before committing: parse time, per-query time and peak memory with `tracemalloc`,
  on the game graph, against the current numbers. Do not proceed if it saves less than half.
- The ontology tree is computed from all nodes today (`partition`, `Ontology`), so cache its
  result in the same database, keyed by graph digest plus the rules file's hash.

**Not recommended now**
- Per-file shards (git-friendly, incremental rebuild). Edges cross files, since a term's links depend on
  where it is defined repository-wide, so a changed file can change other shards. Revisit only if
  full rebuild time becomes the problem.
- Parquet, Neo4j or another graph database. They add dependencies and give no advantage at this size.

**Tests and docs for Part 1:** round trip (generate, save, load, `verify_graph`) for format 1 and 2;
derived `contains` equals stored; byte-identical output across two runs; SQLite cache gives the same
answers as the JSON path for every tool (run the existing memory tests against both); README sizes
and the "about one second" claim updated with new measurements.

---

## Part 2: using a model for ontology groupings and depth

### Where the ontology is today

[ontology.py](../k_graph/ontology.py) is deterministic and has a fixed shape: `LEVELS = ("domain",
"subdomain", "type", "entity")`. Domains come from path and category rules. Sub-domains come from
`partition()`, which splits folders into about 8 groups of similar weight, at most two folder levels
down. A `.kgraph-ontology` rules file can name groups by concept, one `Domain > Sub-domain` per
regular expression. It already says a coding agent can write that file from `k-graph-ontology --brief`.

So there are two separate questions: variable depth, and who names things.

### Is a model worth it?

- **Depth does not need a model.** Small repositories get too many levels or too few because the
  rule is a fixed two-level split. A size-driven rule fixes that deterministically.
- **Naming is where a model helps.** Folder names like `Gh/Core` are poor concept names; an LLM
  reading the folder brief and document headings can propose "Rules engine > Combat". That is
  the only part that benefits.
- **The project's promise is "no model, API key or network".** So the model must be optional,
  separate from the build, and its output must be a plain, committed, reviewable rules file.
  Nothing at runtime changes: the same graph and rules always give the same tree.
- **Cost is trivial.** The brief for a large repository is a few thousand tokens, once, so one or a
  few calls, not an ongoing bill.

Recommendation: build the deterministic depth work first (Phase 1 below); then add an opt-in
`--suggest` (Phases 2 and 3). Skip embeddings or per-file model calls: they would need to send source
code and would break determinism.

### Phase 1: variable depth, no model

- Generalise the hierarchy from the fixed two levels to `domain > area (1..N levels) > type > entity`.
  Items carry their depth, so `LEVELS` stops being a constant. Where `Ontology._add` and
  `placement` assume four positions, use a path of item IDs instead.
- `partition()` becomes recursive: split a group again while it holds more than a threshold of
  weight (default: more than 12% of its domain and more than about 400 nodes) and a folder
  split gives at least two balanced children, up to `--max-depth` (default 4 area levels). A
  small repository stops at one area level; a large one goes deeper.
- Rules lines accept any depth: `Rules engine > Combat > Modifiers: regex`.
- Consumers: the explorer's level switch and breadcrumb ([explorer.html](../k_graph/explorer.html)),
  the `ontology` tool's `scope` argument, `outline()`, and `node` output must read depth from
  the data rather than a four-name list. The "Domains / Sub-domains / Types / Entities" buttons
  become one button per level present.
- Tests: tiny fixture stays shallow; a synthetic deep tree splits to the limit; the game graph
  gives a plausible tree (review by eye); old rules files still parse; same input gives the same tree.

### Phase 2: `k-graph-ontology --suggest` (opt-in)

- Input: the existing `brief()` (folders, node counts, common types, a few symbol names) plus
  document titles and headings. **No source code, section bodies or note text.** The command
  prints exactly what would be sent and its size and asks for confirmation (`--yes` to skip).
- Provider layer in a new `k_graph/suggest.py`: a small interface (`complete(prompt) -> text`)
  with an Anthropic implementation over the Messages API using the standard library (`urllib`), so
  no new dependency. API key from `ANTHROPIC_API_KEY`; model chosen by `--model` with a sensible
  default (a current Claude Sonnet). Other providers: an OpenAI-compatible adapter behind the same
  interface, added only if wanted; local models work through that one too.
- No API key path: `--suggest --prompt-only` prints the prompt so you can paste it into any model or
  agent, and `--rules-from FILE` accepts the answer. This keeps the zero-network option first class.
- Output: a proposed `.kgraph-ontology` written to a new file (never overwriting the existing
  rules; show a diff), with each line a regex mapped to `Domain > Area > ...`.
- Prompt asks for: concept names, depth appropriate to the repository's size, regexes that match
  the given paths, and nothing else.

### Phase 3: validate before accepting

A model's regexes can be wrong, so check them deterministically, then ask for a retry once:
- every rule compiles and matches at least one file; no rule shadowed completely by earlier ones
- coverage: the share of files placed by a rule (report the rest as automatic)
- balance: no group above about 40% of its domain; none below a minimum size (fold tiny ones)
- depth within `--max-depth`
Print a short report (coverage, group sizes, rules that matched nothing). If it fails twice, write
nothing and say why. The accepted file is committed like any rules file, so the tree stays reproducible.

### Privacy and cost notes (for the README)
- Off by default, only runs on `--suggest`; the payload is shown before it is sent.
- Paths, folder counts and symbol names can reveal project structure: say so, and let the user pass
  `--redact-names` to send only counts and folder names.
- Show the token estimate (characters divided by four) and stop above a cap.

### Tests for Part 2
Fake provider returning canned rules (no network in tests); validator unit tests (bad regex, shadowed
rule, low coverage); prompt contains no section text; `--prompt-only` and `--rules-from` round trip.

---

## Order and decisions

1. Part 1 Phases 1 and 2 (compact JSON, gzip), combined with the receipt/format change from the enola plan.
2. Part 2 Phase 1 (variable depth).
3. Part 1 Phase 3 (SQLite cache), after measuring.
4. Part 2 Phases 2 and 3 (`--suggest` and validation).

Decisions to confirm:
- Dropping `triplets` and `contains` from the saved file, with format 2 and a reader that supports format 1.
- Whether anything must still read the file as a raw LlamaIndex `SimplePropertyGraphStore` JSON
  (the README currently documents that). If yes, keep `triplets` and write the compact form only.
- Cloud provider scope for `--suggest`: Anthropic only to start, or an OpenAI-compatible adapter as well.
- Default `--max-depth` and split thresholds, to be tuned on the game graph.
