---
name: kgraph-memory
description: Save, recall and re-check notes in the k-graph memory bank. Use when you learn something a later session would want (a decision, gotcha, convention or where something lives), or when recall flags a note as changed or stale.
---

# Notes in the k-graph memory bank

Start a task with `overview` and `recall`. Call `recall` with `about` set to a file before
changing it.

**Saving.** Call `remember` for something a later session would want and cannot get from the code:
a decision and its reason, a gotcha, a convention, where something lives. Keep it short, factual and
self-contained. Anchor it (`about`) to the files, symbols or document sections it is about, using a
path, `path:line` or a name, so it shows up when they are looked at. Never save secrets or
credentials: notes are plain text and may be committed.

**What the flags mean.** Each anchor on a symbol or section carries a hash of its code.
- *current* or *moved*: nothing to do.
- *changed*: the code was edited after the note was saved. Read the code. If the note still holds,
  call `reaffirm` with its ID. If it is wrong, `forget` it and `remember` the corrected note. Do not
  reaffirm a note you have not checked.
- *gone*: the file or name no longer exists. Find where the code went (use `search`), then `forget`
  the note and `remember` it again about the new code.
- *unstamped*: saved before hashes existed; only the name is checked. `k-graph-mcp --stamp` adds hashes.

At the start of a session the hook says how many notes need a look; deal with those before relying
on them.
