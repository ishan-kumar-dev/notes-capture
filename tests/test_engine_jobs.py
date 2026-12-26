"""Tests for notes_capture.jobs (store + step runner) and notes_capture.config."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.config import settings  # noqa: E402
from notes_capture.jobs.runner import StepFailed, run_steps  # noqa: E402
from notes_capture.jobs.store import JobStore  # noqa: E402


class JobStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = JobStore(Path(self.tmp.name) / "jobs.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_get_update(self):
        job = self.store.create("text", "hello", "Main", "detailed", "brief please")
        got = self.store.get(job["id"])
        self.assertEqual(got["status"], "captured")
        self.assertEqual(got["step_results"], {})
        self.store.save_step(job["id"], "extract", {"text": "hello"})
        self.store.update(job["id"], target_note="AI/X.md")
        got = self.store.get(job["id"])
        self.assertEqual(got["step_results"], {"extract": {"text": "hello"}})
        self.assertEqual(got["target_note"], "AI/X.md")
        self.assertEqual([j["id"] for j in self.store.recent()], [job["id"]])

    def test_unknown_job_and_field(self):
        with self.assertRaises(KeyError):
            self.store.get("nope")
        job = self.store.create("text", "x", "Main", "detailed")
        with self.assertRaises(ValueError):
            self.store.update(job["id"], **{"id = 'x'; --": 1})

    def test_retry_runs_only_the_failed_step_onwards(self):
        calls = []
        fail = {"verify": True}

        def step(name):
            def run(job):
                calls.append(name)
                if fail.get(name):
                    raise RuntimeError("API down")
                return {"done": name, "seen": sorted(job["step_results"])}
            return run

        steps = [(n, n + "ing", step(n)) for n in ("extract", "summarize", "verify", "stage")]
        job = self.store.create("text", "x", "Main", "detailed")
        with self.assertRaises(StepFailed) as ctx:
            run_steps(self.store, job["id"], steps, "awaiting_review")
        self.assertEqual(ctx.exception.step, "verify")
        failed = self.store.get(job["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertIn("API down", failed["error"])
        self.assertEqual(sorted(failed["step_results"]), ["extract", "summarize"])

        fail["verify"] = False
        calls.clear()
        done = run_steps(self.store, job["id"], steps, "awaiting_review")
        self.assertEqual(calls, ["verify", "stage"])  # extract and summarize are not re-run
        self.assertEqual(done["status"], "awaiting_review")
        self.assertIsNone(done["error"])
        self.assertEqual(done["step_results"]["stage"]["seen"], ["extract", "summarize", "verify"])


class ConfigTest(unittest.TestCase):
    def test_api_key_falls_back_to_environment_then_none(self):
        with mock.patch("keyring.get_password", return_value=None):
            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}):
                self.assertEqual(settings.api_key(), "test-key")
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertIsNone(settings.api_key())

    def test_api_key_prefers_keyring(self):
        with mock.patch("keyring.get_password", return_value="stored"), \
             mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "env"}):
            self.assertEqual(settings.api_key(), "stored")

    def test_api_key_survives_broken_keyring(self):
        with mock.patch("keyring.get_password", side_effect=RuntimeError("no backend")), \
             mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(settings.api_key())

    def test_templates(self):
        self.assertIn("Template: Study notes", settings.template_text("study"))
        with self.assertRaises(Exception):
            settings.template_text("../settings")
        with mock.patch.object(settings, "load", return_value={"default_templates": {"youtube": "bogus"}}):
            self.assertEqual(settings.default_template("youtube"), "detailed")
            self.assertEqual(settings.default_template("video"), "study")


if __name__ == "__main__":
    unittest.main()
