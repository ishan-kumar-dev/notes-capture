"""Tests for background use of the engine: capture folders, job locks, crash recovery and the worker."""

import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_engine_pipeline as fixtures  # noqa: E402
from notes_capture import pipeline  # noqa: E402
from notes_capture.ai.client import AIError, FakeClient  # noqa: E402
from notes_capture.capture import intake  # noqa: E402
from notes_capture.extract import dispatch  # noqa: E402
from notes_capture.jobs.lock import JobBusy, job_lock  # noqa: E402
from notes_capture.jobs.worker import Worker  # noqa: E402
from notes_capture.vault import writer  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\nfake"


class EngineCase(unittest.TestCase):
    setUp = fixtures.PipelineTest.setUp
    tearDown = fixtures.PipelineTest.tearDown

    def attachments(self):
        d = self.vault / "Attachments"
        return sorted(p.name for p in d.iterdir()) if d.exists() else []

    def drafts(self):
        d = self.vault / "Inbox"
        return sorted(p.name for p in d.iterdir()) if d.exists() else []


class IntakeTest(EngineCase):
    def test_three_shots_make_one_note_with_three_images(self):
        ref = intake.save_shots(self.store, [PNG + bytes([i]) for i in range(3)])
        job = pipeline.start(self.store, self.client, ref)
        self.assertEqual(job["capture_type"], "screenshot")
        images = [c for c in self.client.calls[0]["content"] if c["type"] == "image"]
        self.assertEqual(len(images), 3)
        draft = (self.vault / job["step_results"]["stage"]["draft"]).read_text("utf-8")
        for i in (1, 2, 3):
            self.assertIn(f"/screenshot-{i}.png]]", draft)

    def test_selected_text_is_never_read_as_a_link_or_a_file(self):
        secret = Path(self.tmp.name) / "secret.txt"
        secret.write_text("do not read", "utf-8")
        for text in ("https://www.youtube.com/watch?v=abcdefghijk", str(secret)):
            ref = intake.save_text(self.store, text)
            self.assertEqual(dispatch.detect(ref), "text")
            got = dispatch.extract(ref, "text", Path(self.tmp.name))
            self.assertEqual((got["text"], got["source"]), (text, "selected text"))

    def test_missing_or_unknown_sources_give_clear_errors(self):
        with self.assertRaisesRegex(dispatch.ExtractError, "no longer"):
            dispatch.extract(str(Path(self.tmp.name) / "gone.png"), "screenshot", Path(self.tmp.name))
        with self.assertRaisesRegex(dispatch.ExtractError, "folder"):
            dispatch.detect(self.tmp.name)


class CrashTest(EngineCase):
    def crash_then_resume(self, target, name):
        """The process dies right after `name` did its work but before the result was saved."""
        real = getattr(target, name)

        def die(*a, **k):
            real(*a, **k)
            raise KeyboardInterrupt
        job = pipeline.create(self.store, str(self.image))
        with mock.patch.object(target, name, die), self.assertRaises(KeyboardInterrupt):
            pipeline.resume(self.store, self.client, job["id"])
        self.assertIn(job["id"], [j["id"] for j in self.store.unfinished()])
        return pipeline.resume(self.store, self.client, job["id"])

    def test_crash_while_staging_leaves_one_draft_and_one_folder(self):
        for name in ("stage", "write_draft"):
            with self.subTest(name):
                before = len(self.drafts()), len(self.attachments())
                job = self.crash_then_resume(writer, name)
                self.assertEqual(job["status"], "awaiting_review")
                self.assertEqual((len(self.drafts()), len(self.attachments())), (before[0] + 1, before[1] + 1))
        self.assertEqual([c["task"] for c in self.client.calls].count("summarize"), 2)  # once per job

    def test_same_title_twice_keeps_both_drafts(self):
        a = pipeline.start(self.store, self.client, str(self.image))
        b = pipeline.start(self.store, self.client, str(self.image))
        self.assertNotEqual(a["step_results"]["stage"]["draft"], b["step_results"]["stage"]["draft"])
        self.assertNotEqual(a["step_results"]["stage"]["attachments"], b["step_results"]["stage"]["attachments"])

    def test_a_job_cannot_run_twice_at_once(self):
        job = pipeline.create(self.store, str(self.image))
        with job_lock(self.store, job["id"]):
            with self.assertRaises(JobBusy):
                pipeline.resume(self.store, self.client, job["id"])
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.store.get(job["id"])["status"], "captured")


class WorkerTest(EngineCase):
    def run_worker(self, client, act):
        done, events = threading.Event(), []

        def on_done(job):
            events.append((job["id"], job["status"]))
            if len(events) == self.expected:
                done.set()
        w = Worker(self.store, lambda: client, on_done)
        act(w)
        w.start()
        self.assertTrue(done.wait(20), events)
        w.stop()
        w.join(5)
        self.assertFalse(w.is_alive())
        return events

    def test_failure_does_not_stop_the_next_job(self):
        a, b = (pipeline.create(self.store, str(self.image)) for _ in range(2))
        client, first = FakeClient(fixtures.answers()), [True]

        def summarize(_):
            if first:
                first.pop()
                raise AIError("plan limit reached")
            return fixtures.summary()
        client.answers["summarize"] = summarize
        self.expected = 2
        events = self.run_worker(client, lambda w: (w.submit(a["id"]), w.submit(b["id"])))
        self.assertEqual(events, [(a["id"], "failed"), (b["id"], "awaiting_review")])
        self.assertIn("plan limit", self.store.get(a["id"])["error"])

    def test_restart_resumes_unfinished_but_not_failed_jobs(self):
        unfinished = pipeline.create(self.store, str(self.image))
        failed = pipeline.create(self.store, str(self.image))
        self.store.update(unfinished["id"], status="summarizing")
        self.store.update(failed["id"], status="failed")
        self.expected = 1
        events = self.run_worker(self.client, lambda w: w.recover())
        self.assertEqual(events, [(unfinished["id"], "awaiting_review")])

    def test_client_that_cannot_start_fails_the_job(self):
        job = pipeline.create(self.store, str(self.image))
        self.expected = 1

        def act(w):
            w.make_client = mock.Mock(side_effect=AIError("Claude Code isn't installed"))
            w.submit(job["id"])
        self.assertEqual(self.run_worker(None, act), [(job["id"], "failed")])
        self.assertIn("isn't installed", self.store.get(job["id"])["error"])


class NoConsoleTest(unittest.TestCase):
    def test_every_child_process_is_started_without_a_window(self):
        root = Path(__file__).resolve().parent.parent / "notes_capture"
        for path in root.rglob("*.py"):
            text = path.read_text("utf-8")
            calls = text.count("subprocess.run(") + text.count("subprocess.Popen(")
            self.assertEqual(calls, text.count("creationflags=NO_WINDOW"), path.name)
        from notes_capture import NO_WINDOW
        self.assertEqual(NO_WINDOW, subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    unittest.main()
