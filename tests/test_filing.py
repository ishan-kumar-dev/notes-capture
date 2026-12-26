"""Filing exactly once, title and tag edits, undo that reopens a capture, and moving between vaults."""

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_engine_pipeline as fixtures  # noqa: E402
from notes_capture import pipeline  # noqa: E402
from notes_capture.config import settings  # noqa: E402
from notes_capture.vault import ops, writer  # noqa: E402

AGENTS = "AI/AI Agents.md"


class FilingCase(unittest.TestCase):
    tearDown = fixtures.PipelineTest.tearDown

    def setUp(self):
        fixtures.PipelineTest.setUp(self)
        self.other = self.vault.parent / "Other"
        self.other.mkdir()
        ops.update_settings(lambda s: s.update(extra_vaults=[str(self.other)]))
        self.job = pipeline.start(self.store, self.client, str(self.image))

    def fresh(self):
        self.job = self.store.get(self.job["id"])
        return self.job

    def file(self, action="new", **kw):
        plan = pipeline.plan_filing(self.fresh(), action, **kw)
        return pipeline.file(self.store, self.job, plan), plan

    def notes(self, vault=None):
        root = vault or self.vault
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*.md")
                if ".capture-backups" not in p.parts and "_system" not in p.parts}


class OnceTest(FilingCase):
    def test_the_same_plan_cannot_be_filed_twice_even_at_once(self):
        plan = pipeline.plan_filing(self.job, "append", note=AGENTS)
        errors, start = [], threading.Barrier(4)

        def go():
            start.wait()
            try:
                pipeline.file(self.store, self.job, plan)
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=go) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(errors), 3)
        self.assertEqual((self.vault / AGENTS).read_text("utf-8").count("## Update "), 1)
        self.assertEqual(len(writer.undo_entries()), 1)

    def test_target_changed_after_preview_is_refused(self):
        plan = pipeline.plan_filing(self.job, "append", note=AGENTS)
        with open(self.vault / AGENTS, "a", encoding="utf-8") as f:
            f.write("my edit\n")
        before = self.notes()
        with self.assertRaisesRegex(ops.OpsError, "changed after the preview"):
            pipeline.file(self.store, self.job, plan)
        self.assertEqual(self.notes(), before)
        self.assertEqual(self.fresh()["status"], "awaiting_review")

    def test_reserved_folders_cannot_be_appended_to(self):
        draft = self.job["step_results"]["stage"]["draft"]
        for note in ("_system/capture-log.md", draft):
            with self.subTest(note), self.assertRaisesRegex(ops.OpsError, "can't be filed"):
                self.file("append", note=note)

    def test_missing_draft_does_not_stop_filing_or_discarding(self):
        (self.vault / self.job["step_results"]["stage"]["draft"]).unlink()
        job, plan = self.file()
        self.assertEqual(job["status"], "filed")
        pipeline.undo(self.store)
        draft = self.vault / self.fresh()["step_results"]["stage"]["draft"]
        self.assertTrue(draft.is_file())
        self.assertFalse(pipeline.draft_edited(self.job))
        draft.unlink()
        self.assertEqual(pipeline.discard(self.store, self.job)["status"], "discarded")
        self.assertEqual(list((self.vault / "Attachments").iterdir()), [])

    def test_failed_write_is_taken_back(self):
        before = self.notes()
        real = writer._create

        def fail_on_stub(vault, target, rel, body, job):
            if "Ghost" in rel:
                raise OSError("disk full")
            real(vault, target, rel, body, job)
        for action, kw in (("new", {}), ("append", {"note": AGENTS})):
            with self.subTest(action), mock.patch.object(writer, "_create", fail_on_stub):
                with self.assertRaises(OSError):
                    self.file(action, with_stubs=True, **kw)
                self.assertEqual(self.notes(), before)
                self.assertEqual(writer.undo_entries(), [])
        self.assertEqual(self.file()[0]["status"], "filed")

    def test_closed_after_writing_does_not_write_again(self):
        plan = pipeline.plan_filing(self.job, "append", note=AGENTS)
        with mock.patch.object(self.store, "update", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            pipeline.file(self.store, self.job, plan)
        with self.assertRaisesRegex(ops.OpsError, "already filed"):
            self.file("append", note=AGENTS)
        self.assertEqual((self.vault / AGENTS).read_text("utf-8").count("## Update "), 1)
        self.assertEqual(self.fresh()["status"], "filed")

    def test_filed_captures_cannot_be_kept_discarded_or_moved(self):
        self.file()
        for act in (lambda: pipeline.keep(self.store, self.job), lambda: pipeline.discard(self.store, self.job),
                    lambda: pipeline.move(self.store, self.job["id"], "Other")):
            with self.assertRaises(ops.OpsError):
                act()


class EditTest(FilingCase):
    def test_title_and_tags_reach_the_file_name_heading_and_frontmatter(self):
        job, plan = self.file(title="My  own: title", tags=["New Tag", "ai"], folder="AI")
        text = (self.vault / "AI/My own title.md").read_text("utf-8")
        self.assertEqual(text, plan["text"])
        self.assertIn('title: "My own: title"', text)
        self.assertIn("# My own: title\n", text)
        self.assertIn("tags: [ai, new-tag]", text)

    def test_title_names_the_source_of_an_append(self):
        self.assertIn("(from: Mine)", pipeline.plan_filing(self.job, "append", note=AGENTS, title="Mine")["text"])


class UndoTest(FilingCase):
    def test_file_undo_and_file_somewhere_else(self):
        before = self.notes()
        for action, kw in (("append", {"note": AGENTS}), ("new", {"with_stubs": True})):
            self.file(action, **kw)
            self.assertNotEqual(self.notes(), before)
            pipeline.undo(self.store, self.job["id"])
            self.assertEqual(self.notes(), before)  # the draft is back and every note is byte-identical
            self.assertEqual(self.fresh()["status"], "awaiting_review")
        self.assertEqual(self.file()[0]["status"], "filed")

    def test_only_the_latest_filing_can_be_undone(self):
        first = self.job
        self.file("append", note=AGENTS)
        self.job = pipeline.start(self.store, self.client, str(self.image))
        self.file()
        with self.assertRaisesRegex(ops.OpsError, "latest"):
            pipeline.undo(self.store, first["id"])
        pipeline.undo(self.store)
        pipeline.undo(self.store, first["id"])

    def test_edits_after_filing_are_reported_and_a_copy_is_kept(self):
        job, _ = self.file("append", note=AGENTS)
        self.assertEqual(pipeline.edited_since_filing(job), [])
        with open(self.vault / AGENTS, "a", encoding="utf-8") as f:
            f.write("later edit\n")
        self.assertEqual(pipeline.edited_since_filing(job), [AGENTS])
        pipeline.undo(self.store)
        copies = (self.vault / ".capture-backups/undone").glob("*AI Agents.md")
        self.assertTrue(any("later edit" in p.read_text("utf-8") for p in copies))

    def test_draft_edits_are_noticed_and_survive_undo(self):
        self.assertFalse(pipeline.draft_edited(self.job))
        with open(self.vault / self.job["step_results"]["stage"]["draft"], "a", encoding="utf-8") as f:
            f.write("typed in Obsidian\n")
        self.assertTrue(pipeline.draft_edited(self.job))
        self.file()
        pipeline.undo(self.store)
        self.assertTrue(pipeline.draft_edited(self.fresh()))


class MoveTest(FilingCase):
    def test_move_leaves_nothing_behind_and_does_not_summarize_again(self):
        pipeline.move(self.store, self.job["id"], "Other")
        job = pipeline.resume(self.store, self.client, self.job["id"])
        self.assertEqual((job["status"], job["vault"]), ("awaiting_review", "Other"))
        self.assertEqual([list((self.vault / d).iterdir()) for d in ("Inbox", "Attachments")], [[], []])
        self.assertTrue((self.other / job["step_results"]["stage"]["draft"]).is_file())
        self.assertTrue((self.other / job["step_results"]["stage"]["screenshots"][0]).is_file())
        self.assertEqual([c["task"] for c in self.client.calls].count("summarize"), 1)

    def test_move_is_refused_before_anything_changes(self):
        for name in ("Private", "Nope", "Main"):
            with self.subTest(name), self.assertRaises(ops.OpsError):
                pipeline.move(self.store, self.job["id"], name)
        self.image.unlink()
        with self.assertRaisesRegex(ops.OpsError, "is gone"):
            pipeline.move(self.store, self.job["id"], "Other")
        self.assertTrue((self.vault / self.job["step_results"]["stage"]["draft"]).is_file())
        self.assertEqual(self.fresh()["vault"], "Main")


class SettingsTest(FilingCase):
    def test_a_default_set_by_the_user_beats_the_last_used_vault(self):
        ops.cmd_set_last(mock.Mock(vault="Other"))
        self.assertEqual(settings.pick_vault(None), "Other")
        ops.set_default("Main")
        self.assertEqual(settings.pick_vault(None), "Main")
        with self.assertRaises(ops.OpsError):
            ops.set_default("Private")

    def test_changes_made_at_once_are_all_saved(self):
        threads = [threading.Thread(target=ops.update_settings, args=(lambda s, i=i: s.update({f"k{i}": i}),))
                   for i in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        saved = json.loads(ops.settings_path().read_text("utf-8"))
        self.assertEqual([saved[f"k{i}"] for i in range(12)], list(range(12)))
        self.assertEqual(saved["hidden_vaults"], ["Private"])


if __name__ == "__main__":
    unittest.main()
