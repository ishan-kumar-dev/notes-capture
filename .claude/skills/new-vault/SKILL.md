---
name: new-vault
description: Create a new Obsidian vault with the Notes Capture layout (Inbox, Attachments, capture log, backups) and open it in Obsidian. Use when the user runs /new-vault or asks to create or add a new vault.
argument-hint: <name> [location]
---

# New vault

1. **Get the name.** From the arguments; if missing, ask. Allowed: letters, numbers, spaces, `_` and `-`; no `\ / : * ? " < > |`.
2. **Location.** The second argument if given; otherwise `new_vault_parent` from `python scripts/vault_ops.py settings`.
3. **Confirm in one line**, using AskUserQuestion: "Create vault `<name>` in `<location>`, add the standard folders and open it in Obsidian?" Options: "Create and open (Recommended)", "Create, also make it the default", "Cancel".
4. **Create:** `python scripts/vault_ops.py create "<name>" [--parent "<location>"] --open [--make-default]`. On `{"error": ...}`, tell the user what's wrong (name taken, folder not empty, bad name) and stop. Never delete or reuse a non-empty folder.
5. **Check Obsidian registered it.** Wait a few seconds, then read `%APPDATA%\obsidian\obsidian.json`.
   - If the new path is listed, it's done.
   - If not, tell the user: "In Obsidian, choose *Open another vault*, then *Open folder as vault*, and pick `<path>`. You only need to do this once." The vault still works for captures meanwhile (it's in `extra_vaults` in `settings.json`).
   - Never edit `obsidian.json` yourself.
6. **Report:** the path, the folders created, whether it's now the default, and that `/capture ... --vault <name>` files into it.
