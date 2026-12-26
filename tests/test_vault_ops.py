"""Tests for notes_capture/vault/ops.py (was scripts/vault_ops.py). Run: python -m unittest discover -s tests -v"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.vault import ops as vault_ops  # noqa: E402


class VaultOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.parent = self.root / "All Vaults"
        self.parent.mkdir()
        self.vault = self.parent / "Main"
        self.vault.mkdir()
        hidden = self.parent / "Private"
        hidden.mkdir()
        obsidian_json = self.root / "obsidian.json"
        obsidian_json.write_text(json.dumps({"vaults": {
            "a": {"path": str(self.vault)}, "b": {"path": str(hidden)}}}), encoding="utf-8")
        self.settings = self.root / "settings.json"
        self.settings.write_text(json.dumps({
            "default_vault": "Main", "hidden_vaults": ["Private"],
            "new_vault_parent": str(self.parent)}), encoding="utf-8")
        self.env = {
            "NOTES_CAPTURE_OBSIDIAN_JSON": str(obsidian_json),
            "NOTES_CAPTURE_SETTINGS": str(self.settings),
            "NOTES_CAPTURE_STATE": str(self.root / "undo.json"),
        }
        self.old_env = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def run_cmd(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = vault_ops.main(list(argv))
        return code, json.loads(buf.getvalue())

    # --- vault registry ---

    def test_a_hidden_vault_inside_another_vault_is_never_read_or_written(self):
        (self.parent / "Private" / "secret.md").write_text("# Secret plans", encoding="utf-8")
        inner = self.parent / "Private" / "Inner"
        inner.mkdir()
        (self.parent / "open.md").write_text("# Open", encoding="utf-8")
        obsidian = Path(self.env["NOTES_CAPTURE_OBSIDIAN_JSON"])
        obsidian.write_text(json.dumps({"vaults": {"a": {"path": str(self.parent)}, "b": {"path": str(inner)}}}), encoding="utf-8")
        _, out = self.run_cmd("list")
        self.assertEqual([v["name"] for v in out["vaults"]], ["All Vaults"])
        _, out = self.run_cmd("index", "All Vaults")
        self.assertEqual([n["path"] for n in out["notes"]], ["open.md"])
        for rel in ("Private/secret.md", "private/new.md", "x/../Private/secret.md", "Private/Inner/a.md"):
            for command in ("check-path", "backup", "record-new"):
                with self.subTest(rel, command=command):
                    code, out = self.run_cmd(command, "All Vaults", rel)
                    self.assertEqual(code, 1)
                    self.assertIn("hidden", out["error"])

    def test_list_hides_hidden_vaults(self):
        code, out = self.run_cmd("list")
        self.assertEqual(code, 0)
        self.assertEqual([v["name"] for v in out["vaults"]], ["Main"])
        self.assertTrue(out["vaults"][0]["default"])

    def test_hidden_vault_is_refused(self):
        code, out = self.run_cmd("resolve", "private")
        self.assertEqual(code, 1)
        self.assertIn("hidden", out["error"])

    def test_unknown_vault_is_refused(self):
        code, out = self.run_cmd("resolve", "Nope")
        self.assertEqual(code, 1)
        self.assertIn("No vault named", out["error"])

    def test_set_last_updates_settings(self):
        code, _ = self.run_cmd("set-last", "Main")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8"))["last_used_vault"], "Main")

    # --- create ---

    def test_create_vault_with_layout_and_lists_it(self):
        code, out = self.run_cmd("create", "New_Vault")
        self.assertEqual(code, 0, out)
        target = self.parent / "New_Vault"
        for d in (".obsidian", "Inbox", "Attachments", "_system", ".capture-backups"):
            self.assertTrue((target / d).is_dir(), d)
        self.assertIn("Vault created", (target / "_system" / "capture-log.md").read_text(encoding="utf-8"))
        self.assertTrue(out["obsidian_uri"].startswith("obsidian://open?path="))
        _, listed = self.run_cmd("list")
        self.assertIn("New_Vault", [v["name"] for v in listed["vaults"]])

    def test_create_refuses_non_empty_folder(self):
        (self.parent / "Busy").mkdir()
        (self.parent / "Busy" / "x.md").write_text("x", encoding="utf-8")
        code, out = self.run_cmd("create", "Busy")
        self.assertEqual(code, 1)
        self.assertIn("isn't empty", out["error"])

    def test_create_refuses_existing_vault_name_and_bad_names(self):
        self.assertEqual(self.run_cmd("create", "main")[0], 1)
        for bad in ("a/b", "x:y", " lead", "trail.", "CON", ""):
            self.assertEqual(self.run_cmd("create", bad)[0], 1, bad)

    # --- backup and undo ---

    def test_backup_then_undo_restores_exact_bytes(self):
        note = self.vault / "AI" / "Agents.md"
        note.parent.mkdir()
        original = b"---\ntags: [ai]\n---\n# Agents\r\nOriginal text\n"
        note.write_bytes(original)
        code, _ = self.run_cmd("backup", "Main", "AI/Agents.md")
        self.assertEqual(code, 0)
        note.write_bytes(original + b"\n## Update\nNew text\n")
        code, out = self.run_cmd("undo")
        self.assertEqual(code, 0, out)
        self.assertEqual(note.read_bytes(), original)
        self.assertEqual(out["remaining"], 0)
        self.assertIn("Undo:", (self.vault / "_system" / "capture-log.md").read_text(encoding="utf-8"))

    def test_undo_of_new_note_moves_it_aside(self):
        note = self.vault / "New.md"
        note.write_text("hello", encoding="utf-8")
        self.assertEqual(self.run_cmd("record-new", "Main", "New.md")[0], 0)
        code, _ = self.run_cmd("undo")
        self.assertEqual(code, 0)
        self.assertFalse(note.exists())
        kept = list((self.vault / ".capture-backups" / "undone").glob("*New.md"))
        self.assertEqual(len(kept), 1)

    def _write_stack(self, entries):
        Path(self.env["NOTES_CAPTURE_STATE"]).write_text(json.dumps(entries), encoding="utf-8")

    def test_undo_refuses_entry_outside_known_vaults(self):
        outside = self.root / "Elsewhere"
        outside.mkdir()
        target = outside / "plan.md"
        target.write_text("keep me", encoding="utf-8")
        self._write_stack([{"action": "created", "vault": str(outside), "note": "plan.md",
                            "backup": None, "time": "t"}])
        code, out = self.run_cmd("undo")
        self.assertEqual(code, 1)
        self.assertIn("isn't a usable vault", out["error"])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep me")
        self.assertFalse((outside / ".capture-backups").exists())
        self.assertFalse((outside / "_system").exists())

    def test_undo_refuses_hidden_vault(self):
        hidden = self.parent / "Private"
        (hidden / "n.md").write_text("x", encoding="utf-8")
        self._write_stack([{"action": "created", "vault": str(hidden), "note": "n.md",
                            "backup": None, "time": "t"}])
        self.assertEqual(self.run_cmd("undo")[0], 1)
        self.assertTrue((hidden / "n.md").exists())

    def test_undo_refuses_backup_outside_backup_folder(self):
        note = self.vault / "n.md"
        note.write_text("note", encoding="utf-8")
        secret = self.root / "secret.txt"
        secret.write_text("SECRET", encoding="utf-8")
        self._write_stack([{"action": "modified", "vault": str(self.vault), "note": "n.md",
                            "backup": str(secret), "time": "t"}])
        code, out = self.run_cmd("undo")
        self.assertEqual(code, 1)
        self.assertIn(".capture-backups", out["error"])
        self.assertEqual(note.read_text(encoding="utf-8"), "note")

    def test_log_message_cannot_add_lines(self):
        self.run_cmd("log", "Main", "Created X\n- 2020-01-01 | fake entry")
        lines = (self.vault / "_system" / "capture-log.md").read_text(encoding="utf-8").splitlines()
        entries = [ln for ln in lines if ln.startswith("- ")]
        self.assertEqual(len(entries), 1)
        self.assertIn("fake entry", entries[0])

    # --- naming, paths, discard ---

    def test_safe_name_cleans_hostile_titles(self):
        cases = {"..": "Untitled", "a/b\\c:d": "a b c d", "Title. ": "Title", "CON": "CON note",
                 "line\nbreak\t": "line break", "": "Untitled"}
        for raw, expected in cases.items():
            _, out = self.run_cmd("safe-name", raw)
            self.assertEqual(out["title"], expected, repr(raw))
        _, out = self.run_cmd("safe-name", "x" * 300)
        self.assertEqual(len(out["title"]), 120)
        _, out = self.run_cmd("safe-name", "!!!")
        self.assertEqual(out["slug"], "untitled")
        _, out = self.run_cmd("safe-name", "a [[b]] #c ^d | `e`")
        self.assertEqual(out["title"], "a b c d e")
        _, out = self.run_cmd("safe-name", "Kubernetes: Services 101")
        self.assertEqual(out["slug"], "kubernetes-services-101")

    def test_check_path_refuses_escape(self):
        self.assertEqual(self.run_cmd("check-path", "Main", "Inbox/a.md")[0], 0)
        for bad in ("../x.md", "..\\..\\x.md", "C:\\Windows\\x.md", "."):
            self.assertEqual(self.run_cmd("check-path", "Main", bad)[0], 1, bad)

    def test_discard_moves_draft_and_attachments_aside(self):
        self.run_cmd("init", "Main")
        draft = self.vault / "Inbox" / "2026-12-16 T.md"
        draft.write_text("draft", encoding="utf-8")
        att = self.vault / "Attachments" / "2026-12-16-t"
        att.mkdir()
        (att / "shot.png").write_bytes(b"png")
        other = self.vault / "Attachments" / "keep"
        other.mkdir()
        code, out = self.run_cmd("discard", "Main", "Inbox/2026-12-16 T.md",
                                 "--attachments", "Attachments/2026-12-16-t")
        self.assertEqual(code, 0, out)
        self.assertFalse(draft.exists())
        self.assertFalse(att.exists())
        self.assertTrue(other.exists())
        self.assertEqual(len(out["moved_to"]), 2)

    def test_discard_refuses_paths_outside_inbox_and_attachments_root(self):
        self.run_cmd("init", "Main")
        (self.vault / "Real.md").write_text("x", encoding="utf-8")
        self.assertEqual(self.run_cmd("discard", "Main", "Real.md")[0], 1)
        self.assertEqual(self.run_cmd("discard", "Main", "Inbox/../Real.md")[0], 1)
        draft = self.vault / "Inbox" / "d.md"
        draft.write_text("d", encoding="utf-8")
        self.assertEqual(self.run_cmd("discard", "Main", "Inbox/d.md", "--attachments", "Attachments")[0], 1)
        self.assertEqual(self.run_cmd("discard", "Main", "Inbox/d.md", "--attachments", "Attachments/..")[0], 1)
        self.assertTrue((self.vault / "Real.md").exists())
        self.assertTrue(draft.exists())

    def test_undo_with_empty_stack(self):
        code, out = self.run_cmd("undo")
        self.assertEqual(code, 1)
        self.assertIn("Nothing to undo", out["error"])

    def test_note_paths_cannot_escape_vault(self):
        (self.parent / "Outside.md").write_text("x", encoding="utf-8")
        for bad in ("../Outside.md", "..\\Outside.md", "notes.txt"):
            code, out = self.run_cmd("backup", "Main", bad)
            self.assertEqual(code, 1, bad)

    # --- index ---

    def test_index_reads_tags_headings_links_and_skips_system_folders(self):
        (self.vault / "Inbox").mkdir()
        (self.vault / "Inbox" / "Draft.md").write_text("# Draft", encoding="utf-8")
        (self.vault / "RAG.md").write_text(
            "---\ntags:\n  - ai\n  - rag\n---\n# Retrieval\nUses [[AI Agents]] and #vectors here.\n## Steps\n",
            encoding="utf-8")
        code, out = self.run_cmd("index", "Main")
        self.assertEqual(code, 0)
        self.assertEqual(out["count"], 1)
        note = out["notes"][0]
        self.assertEqual(note["title"], "RAG")
        self.assertEqual(note["tags"], ["ai", "rag", "vectors"])
        self.assertEqual(note["headings"], ["Retrieval", "Steps"])
        self.assertEqual(note["links"], ["AI Agents"])
        self.assertTrue(note["first_line"].startswith("Uses"))

    def test_index_ignores_links_tags_and_headings_inside_code(self):
        (self.vault / "Howto.md").write_text(
            "Write `[[Note name]]` and `#tag` to link.\n```\n# not a heading\n[[Fake]] #fake\n```\nSee [[Real]].\n",
            encoding="utf-8")
        _, out = self.run_cmd("index", "Main")
        note = out["notes"][0]
        self.assertEqual(note["links"], ["Real"])
        self.assertEqual(note["tags"], [])
        self.assertEqual(note["headings"], [])


if __name__ == "__main__":
    unittest.main()
