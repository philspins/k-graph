# Plan: ideas adopted from enola

Eight changes, in five phases. Each phase is a separate commit or PR with its own tests, and
none breaks existing graphs or notes files.

Before starting: `memory.py`, `ontology.py`, `explore.py`, `mcp_server.py` and the tests have
uncommitted edits. Commit or stash those first, so each phase diffs cleanly.

## Dependencies

```
3 receipt ──┬─> 5 unresolved report
            ├─> 4 graph diff + CI
            └─> 6 doctor
1 note hashes ─> 2 session-start check ─> 7 skills (also needs 6)
8 benchmark: logging first (any time), measurement last
```

## Phase A: notes that know when their code changed (items 1 and 2)

Today an anchor stores path, label, name and line ([memory.py](../k_graph/memory.py)
`anchor` / `anchor_status`). A note goes stale only when the name disappears.

**1. Content hash on anchors**
- `anchor()` adds `"hash"`: SHA-1 of the symbol's source lines (start..end from the graph node,
  read from the repository file), whitespace-normalized. For a `section`, hash its text. For a
  file or path anchor, hash the file bytes. Image and other assets: hash the bytes.
- `anchor_status()` returns a state instead of a bool:
  - `current`: name found, hash equal, same line
  - `moved`: name found, hash equal, line differs (fine, no warning)
  - `changed`: name found, hash differs (warn: "code changed since this note was saved")
  - `gone`: file or name missing (today's "stale")
  - `unstamped`: anchor has no hash (notes saved before this change); treated like today
- `format_note()` shows the state; `changed` and `gone` get the existing warning.
- New tool `reaffirm(id)`: after the agent checks that a `changed` note still holds, re-stamp
  its anchors in place (atomic rewrite of one line, same method as `forget`). Never edits note
  text.
- `k-graph-mcp --stamp`: backfill hashes on unstamped notes whose anchors still resolve, and
  list those that do not (renamed or deleted code).
- Cache file reads and hashes per (path, mtime) so `recall` stays fast.
- Tests: save, edit the symbol body, expect `changed`; move it, expect `moved`; delete it,
  expect `gone`; legacy note without hash, expect `unstamped`; `reaffirm` flips `changed` to
  `current`; `--stamp` is idempotent.

**2. Session-start check**
- `MemoryBank.check_notes()` returns counts per state and the IDs not `current` or `moved`.
- `session_context()` appends one line, for example "3 notes need a look (2 changed, 1 gone):
  note-ab12…". Silent when everything is current. `overview` shows the same counts.
- Must stay inside the hook's time budget: reuse the cache from item 1 and cap at about 500
  anchors.
- Tests: hook output with and without drifted notes.

## Phase B: build receipt and honest gaps (items 3 and 5)

**3. Receipt**
- `generate()` returns a receipt alongside the graph:
  `{format, k_graph_version, tree_sitter_pack_version, options: {include, exclude, ignore_file_sha,
  max_target_files, include_weak}, git: {commit, dirty}, source_digest, counts}`.
  `source_digest` is a hash over sorted (path, content-hash) of every scanned file.
  Leave out timestamps, so the same repository still produces identical bytes.
- Storage decision, to settle with a 10-line spike: does `SimplePropertyGraphStore.from_persist_path`
  ignore an extra top-level key? If yes, embed it as `"receipt"` in the graph JSON in
  `save()`. If no, write a sidecar `<graph>.receipt.json` that `find_graph` and `save` handle
  together. Embedding is preferred so graph and receipt cannot be separated.
- `--verify` also compares `source_digest` and reports "built from different files / options".
- `overview` and `session_context` show "built from `abc1234`" and warn if HEAD differs or the
  tree was dirty. This replaces the mtime-only comparison in `freshness()` where a receipt exists.
- Graphs without a receipt keep working and say "no receipt (rebuild to add one)".

**5. Unresolved report**
- Persist `Report.ambiguous_terms` in the receipt: term, number of defining files per kind,
  capped (for example 200 terms). Today they are only printed once at build time.
- `node` on a symbol whose name is in that list adds "prose mentions of this name are not
  linked: defined in N files". `search` says the same when the query is a skipped term. `overview`
  shows the count. A new `--unresolved` flag on `k-graph --verify`, or a short `k-graph-ontology`
  style report, lists them all.
- Tests: ambiguous term is recorded; `node` and `search` explain absence.

## Phase C: graph diff and CI gate (item 4)

- New `k_graph/diff.py` and entry point `k-graph-diff` (a separate command, so the existing
  `k-graph <repository>` form is untouched). It reads graph JSON directly, without importing LlamaIndex.
  - `k-graph-diff old.json new.json`, or `--base-ref REF` to read the graph committed at a git ref.
  - Refuses to compare when receipts show different options, unless `--force` (item 3).
- Report, using node IDs (path-based) as identity:
  - nodes added and removed, by ontology type
  - **orphaned links**: edges whose target was removed but whose source document remains,
    shown with the cited text and line
  - **newly undocumented**: symbols present in both or new that had document mentions before
    and have none now; and new public symbols with none
  - edges added and removed counts
- `--fail-on orphaned-links,undocumented` sets the exit code; the default is report only.
- `action.yml`: new inputs `baseline` (path to a baseline graph) and `fail-on`; writes the
  report to `$GITHUB_STEP_SUMMARY`. Keep the existing generate and verify steps first.
- Tests: fixtures with a removed symbol and a renamed doc; exit codes; mismatched receipts.

## Phase D: install, doctor and skills (items 6 and 7)

**6. `k-graph-mcp install | uninstall | doctor`**
- `main()` currently has flags only, so add subcommand detection for the first argument and
  keep `--hook`, `--print-config` and the server default unchanged.
- New `k_graph/install.py`. `install` previews every file it will change and asks (`--yes`,
  `--dry-run`, `--global`):
  - `.mcp.json`: merge the `k-graph` server entry
  - `.claude/settings.local.json`: merge the SessionStart and UserPromptSubmit hooks, identified
    by a command containing `k-graph-mcp`; idempotent, never touches other entries
  - the skills from item 7, and a short block in `CLAUDE.md` between marker comments
  - reuse the Windows path handling in `config()`
- `uninstall` removes exactly what carries the markers.
- `doctor` checks: graph found, loads and has a receipt (item 3), age and drift; `k-graph-mcp`
  resolves on PATH; hooks present; **hooks actually run** (feed a synthetic SessionStart payload
  and check the output is non-empty); notes file has no unreadable lines; note state counts
  (item 2). Exit 1 if anything fails.
- Later, optional: a Claude Code plugin manifest (`.claude-plugin/`) that bundles the server,
  hooks and skills. Only after `install` is stable.

**7. Skills**, shipped as package data under `k_graph/skills/<name>/SKILL.md` and copied by `install`:
- `kgraph-doc-sync`: before finishing a task, call `related` on each changed file, update the
  documents that describe it, `rebuild`, then run `--verify`; report docs left stale.
- `kgraph-memory`: when to `remember` (decisions, gotchas), how to anchor, what the states mean,
  how to review a `changed` note and `reaffirm` it. Never save secrets.
- `kgraph-ontology`: write `.kgraph-ontology` from `k-graph-ontology --brief` (already described
  in the README).
- Test: skills exist in the built package and `install` copies them.

## Phase E: benchmark (item 8)

- **Usage log** (early, small): opt-in with `K_GRAPH_LOG=1`; appends to `.k-graph/usage.jsonl`
  one record per tool call and hook run: name, response characters, milliseconds, whether it
  returned anything. Off by default, local only, no prompts or note text stored.
  `k-graph-mcp --usage` summarizes median payload (characters / 4 as the token estimate) and latency.
- **Offline bench** in `bench/`, run against the game repository and a small fixture repository
  in CI:
  - For N sampled files, `related` recall and precision versus a plain-text grep baseline of the
    documents that name the file or its symbols
  - Hook hit rate over a prompt corpus: the fraction of prompts that name code where the hook
    returns the right node
  - Payload size and latency for `overview`, `related`, `search`, hook; tracked against the
    "about one second with a 60 MB graph" claim in the README
  - Note-drift detection: mutate symbols in a copy of the repository, check that the matching
    notes turn `changed`
- **Agent A/B** (manual, documented in `bench/AB.md`): a fixed set of questions about the
  game repository, answered with and without the MCP server; record correctness, tool calls and
  tokens. Report the result, including where plain grep was enough.

## Order and size

| Phase | Items | Size | Touches |
|---|---|---|---|
| A | 1, 2 | small | `memory.py`, `mcp_server.py`, tests |
| B | 3, 5 | medium | `graph.py`, `__main__.py`, `memory.py`, `explore.py` |
| C | 4 | medium | new `diff.py`, `pyproject.toml`, `action.yml` |
| D | 6, 7 | medium | new `install.py`, `skills/`, `mcp_server.py` |
| E | 8 | medium | `mcp_server.py` log, new `bench/` |

Each phase also updates the README and adds its tests to `tests/`.

## Decisions to confirm

1. Receipt embedded in the graph JSON (preferred) or as a sidecar file, pending the spike.
2. The diff as a separate `k-graph-diff` command (recommended, does not disturb the current CLI).
3. The usage log stays opt-in and local.
4. Claude Code plugin packaging is deferred until after `install` works.
