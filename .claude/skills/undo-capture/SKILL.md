---
name: undo-capture
description: Undo the last note change made by /capture (restore an appended note to its previous version, or remove a newly created note). Use when the user runs /undo-capture or asks to undo or revert the last capture or filing.
---

# Undo capture

1. **Show what will be undone.** Run `python scripts/vault_ops.py last-undo` (if `entry` is null, say "Nothing to undo" and stop). Tell the user in one line: "Undo: restore `<note>` in `<vault>` to its version from `<time>`" or "Undo: remove the new note `<note>` from `<vault>`".
2. **If the note changed since it was filed** (compare its current content with what the capture wrote, or check its modified time is after the entry's `time`), warn that those later edits will be replaced. The current version is kept in `.capture-backups/undone/` either way. Ask before continuing.
3. **Undo:** `python scripts/vault_ops.py undo`. On `{"error": ...}`, report it and stop.
4. **Report** the `result` line, where the previous version was kept, and how many more steps can be undone (`remaining`).

Each run undoes one change. Never delete files yourself; `vault_ops.py undo` moves removed notes to `.capture-backups/undone/`.
