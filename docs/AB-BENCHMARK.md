# Does the memory bank help an agent? A manual A/B

The offline measurements (`k-graph-bench`) say whether the graph finds what grep finds, how many
tokens a call costs and whether notes notice changed code. They cannot say whether an agent
answers better with the memory bank. This protocol measures that. Run it on a repository you know,
and report it including the questions where plain search was enough.

## Setup

1. Pick 8 to 12 questions about the repository whose answers you know and can check. Mix kinds:
   - *Where is it described?* "Which documents describe how `DamageRules` resolves a hit?"
   - *What does a change touch?* "I am changing `ScenarioLoader`: which documents must change too?"
   - *Decision recall.* "Why does `Hurt` not check for death?" (answer saved as a note beforehand)
   - *Orientation.* "Where do monster rules live, and what documents cover them?"
   - *No answer in the graph.* A question grep answers just as well, to see whether it costs more.
2. Write each answer's ground truth: the documents and files that must appear, and facts that must be
   stated. Decide how a question is scored before running anything.
3. Build a fresh graph (`k-graph <repo> --output ...`) and run `k-graph-mcp doctor`.
4. Use the same model, the same prompt wording and a new session for every run.

## Runs

For each question, run it twice, in random order:

- **A, without**: the memory bank disabled (no k-graph MCP server, no hooks).
- **B, with**: `k-graph-mcp install` done, `K_GRAPH_LOG=1` set.

Repeat each pair three times if you can; agents vary.

## Record

| question | run | correct (0, 0.5, 1) | tool calls | tokens used | seconds | notes |
|---|---|---|---|---|---|---|

- *Correct*: the share of required documents, files and facts present, with nothing made up.
- *Tool calls*, *tokens* and *seconds*: from the agent's own session summary.
- For the B runs, also run `k-graph-mcp --usage` afterwards: calls per tool, tokens put into
  context, how often the hook printed nothing.

## Report

- Correct answers: A against B, per question kind.
- Median tokens and seconds, A against B.
- Questions where B was no better, or worse. Say why (the answer was one grep away, the name never
  appeared as code so the hook stayed silent, the graph was out of date).
- What you changed in the graph or notes after seeing the results, if anything, and a re-run.

Check the sampling honestly: choose the questions before the first run, and do not drop any after.
