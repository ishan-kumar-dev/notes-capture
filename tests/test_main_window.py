"""The main window's logic on a temporary vault: the full flow, stale previews, undo, vaults and settings."""

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_filing as filing  # noqa: E402
from PIL import Image  # noqa: E402
from notes_capture import pipeline  # noqa: E402
from notes_capture.app import main, main_controller, tray  # noqa: E402
from notes_capture.config import settings  # noqa: E402
from notes_capture.vault import ops  # noqa: E402


class MainCase(filing.FilingCase):
    def setUp(self):
        super().setUp()
        Image.new("RGB", (50, 40), "red").save(self.vault / self.job["step_results"]["stage"]["screenshots"][0])
        self.worker, self.applied, self.problems = mock.Mock(), [], []
        self.m = main_controller.MainController(self.store, self.worker, lambda k: (self.applied.append(k), self.problems)[1])
        self.id = self.job["id"]

    def choice(self, **over):
        return {"action": "new", "folder": "AI", "title": "Tools", "tags": ["ai"], "stubs": False} | over


class FlowTest(MainCase):
    def test_review_preview_file_undo(self):
        self.assertEqual([(j["id"], j["ready"]) for j in self.m.inbox()["jobs"]], [(self.id, True)])
        r = self.m.review(self.id)
        self.assertEqual(len(r["images"]), 1)
        self.assertIn(filing.AGENTS, r["notes"])
        self.assertFalse(r["draft_edited"])
        before = self.notes()
        p = self.m.preview(self.id, self.choice())
        self.assertEqual(self.notes(), before)
        done = self.m.file(p["token"])
        self.assertEqual((self.vault / "AI/Tools.md").read_text("utf-8"), p["text"])
        self.assertEqual(self.m.inbox()["jobs"], [])
        self.assertEqual(self.m.undo(done["undo"])["job"], self.id)
        self.assertEqual(self.notes(), before)
        self.assertEqual(self.m.inbox()["ready"], 1)
        self.assertEqual(self.m.activity()["items"], [])

    def test_only_the_preview_on_screen_can_be_filed_and_only_once(self):
        old = self.m.preview(self.id, self.choice())
        new = self.m.preview(self.id, self.choice(title="Newer"))
        for token in (old["token"], "made up", ""):
            with self.assertRaises(ops.OpsError):
                self.m.file(token)
        self.m.file(new["token"])
        with self.assertRaises(ops.OpsError):
            self.m.file(new["token"])
        self.assertFalse((self.vault / "AI/Tools.md").exists())

    def test_existing_note_is_a_problem_shown_before_filing(self):
        self.assertIn("already exists", self.m.preview(self.id, self.choice(title="Prompting"))["problem"])

    def test_undo_asks_first_when_the_note_was_edited(self):
        done = self.m.file(self.m.preview(self.id, self.choice(action="append", note=filing.AGENTS))["token"])
        with open(self.vault / filing.AGENTS, "a", encoding="utf-8") as f:
            f.write("mine\n")
        self.assertIn(filing.AGENTS, self.m.undo(done["undo"])["confirm"])
        self.assertIn("mine", (self.vault / filing.AGENTS).read_text("utf-8"))
        self.m.undo(done["undo"], True)
        self.assertNotIn("mine", (self.vault / filing.AGENTS).read_text("utf-8"))

    def test_activity_groups_filings_and_offers_undo_on_the_latest_only(self):
        self.m.file(self.m.preview(self.id, self.choice(stubs=True))["token"])
        second = pipeline.start(self.store, self.client, str(self.image))
        self.m.file(self.m.preview(second["id"], self.choice(title="Second"))["token"])
        items = self.m.activity()["items"]
        self.assertEqual([i["latest"] for i in items], [True, False])
        self.assertEqual(items[1]["changes"][0]["note"], "AI/Tools.md")
        self.assertGreater(len(items[1]["changes"]), 1)
        with self.assertRaises(ops.OpsError):
            self.m.undo(items[1]["key"])

    def test_nothing_from_hidden_vaults_is_shown_or_opened(self):
        self.m.file(self.m.preview(self.id, self.choice())["token"])
        waiting = pipeline.start(self.store, self.client, str(self.image))
        key = self.m.activity()["items"][0]["key"]
        ops.update_settings(lambda s: s.update(hidden_vaults=["Private", "Main"]))
        self.assertEqual((self.m.inbox()["jobs"], self.m.activity()["items"]), ([], []))
        self.assertNotIn("Main", [v["name"] for v in self.m.vaults()["vaults"]])
        for act in (lambda: self.m.review(waiting["id"]), lambda: self.m.undo(key), lambda: self.m.open_vault("Main"),
                    lambda: self.m.open_note("Main", filing.AGENTS), lambda: self.m.discard(waiting["id"])):
            with self.assertRaises(ops.OpsError):
                act()

    def test_failed_and_moved_captures_go_back_to_the_worker(self):
        self.m.move(self.id, "Other")
        self.worker.submit.assert_called_once_with(self.id)
        self.assertEqual(self.m.inbox()["jobs"][0]["label"], "Saving the draft")
        with self.assertRaises(ops.OpsError):
            self.m.retry(self.id)
        self.store.update(self.id, status="failed", error="route: plan limit")
        self.m.retry(self.id)
        self.assertEqual(self.worker.submit.call_count, 2)


class VaultAndSettingsTest(MainCase):
    def test_create_vault_and_make_it_the_place_for_captures(self):
        r = self.m.create_vault(" Study ", "", True)
        self.assertTrue((self.vault.parent / "Study" / "Inbox").is_dir())
        self.assertEqual([v["name"] for v in r["vaults"] if v["current"]], ["Study"])
        self.assertEqual({v["name"]: v["notes"] for v in r["vaults"]}["Main"], 5)
        for name in ("Study", "Other", "a/b", "CON", "", "Private"):
            with self.subTest(name), self.assertRaises(ops.OpsError):
                self.m.create_vault(name, "", False)

    def test_settings_are_checked_and_other_keys_are_kept(self):
        s = self.m.settings()
        keys = s["hotkeys"] | {"region": "Ctrl+Alt+R"}
        saved = self.m.save_settings(keys, s["styles"] | {"pdf": "brief"}, "claude-sonnet-5-6")
        self.assertEqual((saved["hotkeys"], saved["styles"]["pdf"], settings.model()), (keys, "brief", "claude-sonnet-5-6"))
        self.assertEqual(self.applied, [keys])
        raw = json.loads(ops.settings_path().read_text("utf-8"))
        self.assertEqual(raw["hidden_vaults"], ["Private"])
        for bad in ((keys | {"text": "nonsense"}, s["styles"], s["model"]), (keys | {"text": "ctrl+alt+r"}, s["styles"], s["model"]),
                    (keys, s["styles"] | {"pdf": "../x"}, s["model"]), (keys, s["styles"], "gpt")):
            with self.assertRaises((ops.OpsError, ValueError)):
                self.m.save_settings(*bad)
        self.assertEqual(json.loads(ops.settings_path().read_text("utf-8")), raw)

    def test_a_shortcut_another_app_uses_is_not_saved(self):
        s, self.problems = self.m.settings(), ["Ctrl+Alt+R is already used by another app."]
        with self.assertRaisesRegex(ops.OpsError, "already used"):
            self.m.save_settings(s["hotkeys"] | {"region": "Ctrl+Alt+R"}, s["styles"], s["model"])
        self.assertEqual(self.applied[-1], s["hotkeys"])  # the old ones are switched back on
        self.assertEqual(self.m.settings()["hotkeys"], s["hotkeys"])


class TrayTest(MainCase):
    def test_menu_rebuilds_take_turns_and_stop_at_quit(self):
        t = tray.Tray(mock.Mock(store=self.store, paused=False), mock.Mock(), mock.Mock())
        busy, clashes, calls = [], [], []

        def rebuild():
            clashes.extend(busy)
            busy.append(1)
            time.sleep(0.01)
            busy.pop()
            calls.append(1)
        t._rebuild = rebuild
        threads = [threading.Thread(target=f) for f in (t.refresh, t.icon.update_menu) * 5]
        [x.start() for x in threads]
        [x.join() for x in threads]
        self.assertEqual((len(calls), clashes), (10, []))
        with mock.patch.object(t.icon, "stop"):
            t.stop()
        t.refresh()
        self.assertEqual(len(calls), 10)


class ApiTest(MainCase):
    def test_page_gets_errors_as_text_and_only_listed_actions(self):
        api = main.MainApi(mock.Mock(main_controller=self.m))
        for name in main.MainApi.ACTIONS:
            self.assertTrue(callable(getattr(self.m, name)), name)
        self.assertIn("error", api.call("__init__", []))
        self.assertIn("No job", api.call("review", ["nope"])["error"])
        self.assertIn("Only web links", api.call("open_link", ["file:///C:/Windows/system32/calc.exe"])["error"])
        self.assertIn("error", api.call("open_note", ["Main", "../../x.md"]))
        self.assertEqual(api.call("inbox", [])["ready"], 1)


if __name__ == "__main__":
    unittest.main()
