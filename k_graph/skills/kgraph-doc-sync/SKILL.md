---
name: kgraph-doc-sync
description: Keep documents and code consistent with the k-graph memory bank. Use before finishing a task that changed source, data or document files in a repository that has the k-graph MCP server.
---

# Keep documents in sync with code (k-graph)

k-graph links this repository's documents to the code, data keys and files they name. Use it
so a change does not leave a design, rules or planning document describing the old behaviour.

1. List the files you changed (`git status`, `git diff --name-only`).
2. For each one, call the k-graph `related` tool. Read the documents it lists under
   "Described or referenced by", at the cited sections.
3. If a document describes behaviour you changed, update it in the same change. If a document
   names something you renamed or removed, fix or remove the reference (otherwise it becomes an
   orphaned link).
4. If you added a class, struct, interface, enum or record that documents should mention, add it
   where the design is described, or say in your summary that nothing describes it.
5. Call `rebuild`, then check `overview`. If k-graph-diff is available, run
   `k-graph-diff --base-ref HEAD <graph>` and fix any orphaned links or lost documentation it lists.
6. In your summary, list the documents you updated and any you left stale and why.

Links are candidates found by name matching, not proof that a document describes the code: read
the cited text before editing a document because of one.
