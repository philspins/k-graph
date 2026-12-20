# Validation

This records how k-graph was validated against the board game repository and reviewed
with The AI Counsel. The game repository is private, so this public file gives only
aggregate results and no game file names, identifiers or text. Concrete verified edges were
reported to the project owner.

## Task 1: board game repository

### Method

- Checked out a fixed commit of the game repository into a temporary directory, so the
  graph could be compared with files that were not changing underneath it. (The working
  copy was being edited during validation, and `--verify` correctly reported the graph as
  stale against it.)
- Ran `k-graph <checkout> --output <tmp>/game.json`, then `--verify` against the same
  checkout. Sampled `mentions` of each match kind and read both ends of each sampled edge
  in the checkout. Hand-checked rule-section examples from both ends.
- Ran the composite action's shell step locally with Git Bash, including `exclude` input
  parsing, generation and verification.

### Repository inventory (about 2,750 tracked files)

| Content | Files | Coverage |
|---|---|---|
| C# (Unity engine, rules, tests) | ~480 | Parsed: classes, structs, records, interfaces, enums and members, methods, delegates |
| JSON (third-party reference data, Unity settings) | ~300 | Parsed as data keys |
| Markdown (rules, scenario design, planning, glossary) | ~200 | Sectioned and matched |
| Text (golden test transcripts, notes) | ~17 | Sectioned and matched |
| YAML (CI workflows) | 6 | Parsed as data keys |
| Python | ~7 | Parsed |
| Unity `.meta`, `.asset`, `.unity`, `.prefab`, `.mat`, shaders, `.asmdef`, `.csproj` | ~900 | Not parsed |
| Images, PDFs, fonts, models | ~800 | `asset` nodes (no content read); Markdown links to them are `links_to` edges |

### Problems found and fixed

| Problem | Effect on the game repository | Fix | Regression test |
|---|---|---|---|
| Matching compiled a regex for every section × target pair | Did not finish in 10 minutes (2,782 sections × 49,000 targets) | Indexed matcher: one pass over each section's words | `test_many_sections_and_targets_scale_linearly` |
| Lone prose words matched one-word identifiers | 68,000 of 87,000 `mentions` were words like "first" or "named" matched to methods | Match kinds; `weak` matches dropped unless `--include-weak` | `test_match_strength_is_recorded_and_lone_prose_words_are_not_linked` |
| Common names defined in many files | A section using a common stat name linked to ~1,000 data keys | First definition per file; names in more than 5 files of a kind are reported, not linked | `test_terms_defined_in_many_files_are_reported_not_linked` |
| Names inside link destinations and anchors | 776 matches came from `(file-name.md#anchor)` text | Link destinations and URLs are not searched | `test_link_destinations_and_urls_are_not_mentions` |
| One-word backticked names matched regardless of case | About half of one-word code matches were commands or keywords | One-word `code` matches must match case exactly | (same test, `Plan`) |
| Qualified names not linked | `Class.Member` references, the most precise in planning docs, were unlinked when the member name was generic | `qualified` matches resolve `A.B` to member `B` declared inside `A` | `test_qualified_names_link_members_even_when_the_member_name_is_ambiguous` |
| YAML blocks ending at end of file | 16 nodes had an end line past the end of the file | Nodes ending at column 0 end on the previous line | `test_yaml_blocks_at_end_of_file_stay_inside_the_file` |
| Headings inside code fences split sections | Code comments such as `# note` started new sections | Fenced lines are not headings | `test_headings_inside_code_fences_do_not_split_sections` |
| Artwork invisible to the graph | About 1,990 links from rules and scenario documents to artwork had no target | `asset` nodes for images, PDFs, fonts, audio and models; `document` label and a `category` on every node | `test_assets_and_documents_have_their_own_node_types_and_categories` |
| Many C# declaration kinds missing | Enums, enum members, structs, records and delegates had no nodes | Added to the declaration set | `test_csharp_enums_structs_and_records_are_symbols` |
| No way to detect a stale graph | Edges could silently point at moved or changed lines | `--verify` re-checks every node and edge; the action runs it | `test_verify_detects_stale_evidence`, `test_verify_rejects_edges_whose_text_does_not_name_the_target`, `test_cli_verify_exit_status` |

### Result at the fixed commit

- About 12 seconds to generate, 54,608 nodes (3,064 documentation, 6,823 code,
  43,918 data, 803 assets) and 70,343 edges: 52,778 `contains`, 14,972 `mentions` and
  2,593 `links_to` (603 to documents, 1,990 to artwork). `--verify` passes for every node
  and edge.
- `mentions` by match kind: 6,997 `code`, 6,865 `phrase`, 646 `identifier`, 464 `qualified`.
- 154 names were reported as ambiguous, almost all keys repeated across the third-party data
  set.
- Acceptance criterion met: rule sections of the game's rules documents link to the C#
  class and enum members that model those rules. Both ends and the cited text and lines were
  read in the checkout.
- Sampled precision: `qualified`, `identifier` and `phrase` samples were all plausible
  references (for example scenario text naming a monster linked to that monster's data
  file). Remaining noise is mostly one-word `code` matches to generic data keys and test
  helpers with the same name.

### Remaining gaps

- One-word rule terms in prose (conditions, elements) are `weak` unless backticked.
- No synonyms or semantic matching.
- Unity assets, scenes and prefabs are not parsed, so links from design documents to scene
  objects are not possible.
- Artwork is linked only by explicit Markdown links; asset file names are not matched in
  prose.
- `links_to` evidence text is the link destination, not the link label.
- The graph is about 60 MB because section text is stored in nodes.

### Game repository workflow

A GitHub workflow was drafted and reviewed, then replaced at the owner's request by a
step in the game repository's local CI script, because the owner's Actions budget is used
up. The script installs k-graph pinned to a reviewed commit, generates and verifies the
graph, and passed alongside the game's own tests (54,418 nodes, every edge verified).
The workflow example in the [README](../README.md#github-actions) remains for repositories
with Actions minutes available.

### Explorer

`k-graph-explore` was run against the game graph and driven in headless Chrome over the
DevTools protocol: the overview graph loads the 300 most-referenced nodes, clicking a node
opens its connections in the right-hand pane, dragging moves and pins a node, the mouse
wheel zooms, category filters reload the graph, and an artwork node's detail page shows
the image and the 56 scenario sections that link to it. Evidence ticks (✓) were checked
against the repository. Loading the 60 MB graph takes under a second; searches take under
0.1 s.

## Task 2: AI Counsel design review: attempted, not completed

No review was obtained, so no Counsel findings are recorded or acted on.

- **Setup.** The AI Counsel v0.16.1 backend ran from a local checkout, bound to
  `127.0.0.1`, with only the local Ollama provider enabled (OpenRouter and every cloud
  provider off, no web search). Nothing was sent off the machine and nothing was billed.
  The brief described k-graph's design and gave aggregate validation numbers only; no game
  repository content was submitted.
- **Mode.** Advisor debate (skeptic, risk assessor, analyst and pragmatist personas; three
  rounds), chosen because the questions are design trade-offs.
- **Model.** The only local model was a 4-billion-parameter reasoning model running on CPU.
- **Attempt 1.** Round 1 returned empty positions: each advisor spent its whole 4,096-token
  context on hidden reasoning. The run then failed with a timeout in the step between
  rounds.
- **Attempt 2.** Larger request timeouts, same model. Same empty output; stopped.
- **Attempt 3.** A local model variant with a 16,384-token context (it answered a short test
  prompt after about six minutes), three personas. After about 40 minutes no round-1
  position had completed, because every request timed out; stopped.
- **Cleanup.** The Counsel's generated `data/` directory (settings and conversations) and
  the temporary Ollama model variant were removed. No tracked files in the Counsel
  checkout were changed.

To complete this task, the project owner needs to choose either a stronger local model
(ideally on a GPU), or cloud providers in the Counsel, authorizing the cost and the
transmission of the design brief. The brief used for these attempts, [counsel-brief.md](counsel-brief.md), is ready to
resubmit; update its numbers if the design changes first.
