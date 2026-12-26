"""Blocked windows, clean-up of raw captures, start with Windows, set-up checks, templates and start-up errors."""

import io
import json
import subprocess
import sys
import unittest
import uuid
import winreg
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_main_window as window_tests  # noqa: E402
from PIL import Image  # noqa: E402
from notes_capture import pipeline  # noqa: E402
from notes_capture.app import autostart, controller, main, setup  # noqa: E402
from notes_capture.capture import region, selection, windows  # noqa: E402
from notes_capture.capture.windows import Window  # noqa: E402
from notes_capture.config import settings  # noqa: E402
from notes_capture.jobs import cleanup  # noqa: E402
from notes_capture.vault import ops  # noqa: E402

RULES = {"apps": ["KeePass", "Proton Pass"], "titles": ["bank"], "private": True}


def win(app="notepad", title="Notes", box=(0, 0, 100, 100), opaque=True, handle=1):
    return Window(handle, app, title, box, opaque)


class RulesTest(unittest.TestCase):
    def setUp(self):
        windows._known_private.clear()

    def test_apps_and_titles(self):
        for w in (win("KeePassXC"), win("ProtonPass"), win("firefox", "NetBanking - Login"),
                  win("ApplicationFrameHost", "Proton Pass"), win("firefox", "x — Mozilla Firefox Private Browsing"),
                  win("msedge", "x - [InPrivate] - Microsoft\u200b Edge")):
            with self.subTest(w):
                self.assertTrue(windows.blocked_as(w, RULES))
        for w in (win(), win("firefox", "How KeePass works"), win("", "")):
            with self.subTest(w):
                self.assertIsNone(windows.blocked_as(w, RULES))
        self.assertIsNone(windows.blocked_as(win("KeePass", "bank"), {"apps": [" ", ".exe"], "titles": [""], "private": True}))

    def test_private_chromium_windows(self):
        for name, private in (("Incognito", True), ("InPrivate browsing", True), ("Private", True), ("You", False), ("", False)):
            windows._known_private.clear()
            with self.subTest(name), mock.patch.object(windows, "_profile_button", return_value=name):
                self.assertEqual(bool(windows.blocked_as(win("chrome"), RULES)), private)
                self.assertIsNone(windows.blocked_as(win("chrome"), RULES | {"private": False}))

    def test_a_private_window_stays_blocked_in_full_screen(self):
        with mock.patch.object(windows, "_profile_button", side_effect=["Incognito", ""]):
            self.assertTrue(windows.blocked_as(win("chrome"), RULES))
            self.assertTrue(windows.blocked_as(win("chrome"), RULES))
            self.assertIsNone(windows.blocked_as(win("chrome", handle=2), RULES))

    def test_a_browser_that_cannot_be_checked_is_blocked(self):
        with mock.patch.object(windows, "_profile_button", side_effect=OSError), self.assertLogs(windows.log):
            self.assertIn("couldn't be checked", windows.blocked_as(win("chrome"), RULES))
        with mock.patch.object(windows, "_profile_button", side_effect=lambda h: __import__("time").sleep(1)), \
                mock.patch.object(windows, "CHECK_SECONDS", 0.05):
            self.assertIn("couldn't be checked", windows.blocked_as(win("chrome"), RULES))


class AreaTest(unittest.TestCase):
    def area(self, *stack):
        return sum((b[2] - b[0]) * (b[3] - b[1]) for b, _ in windows.blocked_areas(list(stack), (200, 200), RULES))

    def test_only_what_can_be_seen_is_blocked(self):
        secret = win("KeePass", box=(50, 50, 150, 150))
        self.assertEqual(self.area(secret), 100 * 100)
        self.assertEqual(self.area(win(box=(0, 0, 200, 200)), secret), 0)
        self.assertEqual(self.area(secret, win(box=(0, 0, 200, 200))), 100 * 100)
        self.assertEqual(self.area(win(box=(0, 0, 100, 200)), secret), 50 * 100)
        self.assertEqual(self.area(win(box=(90, 90, 110, 110)), secret), 100 * 100 - 20 * 20)
        self.assertEqual(self.area(win(box=(0, 0, 200, 200), opaque=False), secret), 100 * 100)  # may be see-through
        self.assertEqual(self.area(win("KeePass", box=(-50, 150, 250, 400))), 200 * 50)  # partly off screen

    def test_covered_browsers_are_not_even_checked(self):
        with mock.patch.object(windows, "_profile_button") as look:
            self.area(win(box=(0, 0, 200, 200)), win("chrome"))
            look.assert_not_called()

    def test_real_windows_can_be_listed(self):
        for w in windows.visible():
            self.assertLess(w.box[0], w.box[2])


class CaptureTest(window_tests.MainCase):
    def setUp(self):
        super().setUp()
        self.ui, self.notes_shown = mock.Mock(), []
        self.c = controller.Controller(self.store, self.worker, self.ui, lambda *a: self.notes_shown.append(a))

    def shoot(self, before, after, rect):
        with mock.patch.object(windows, "visible", side_effect=[before, after]), \
                mock.patch.object(region, "grab_screen", return_value=Image.new("RGB", (400, 300), "red")):
            self.c.start("region")
        self.shown = self.ui.show_overlay.call_args[0][0]
        return self.c.region_selected(dict(zip("xywh", rect)), 400)

    def test_blocked_windows_are_blacked_out_before_anything_is_shown(self):
        secret = win("KeePass", box=(0, 0, 200, 300))
        for before, after in (([secret], []), ([], [secret])):  # closed or opened during the grab
            self.assertTrue(self.shoot(before, after, (100, 0, 200, 100)))
            self.assertNotEqual(self.shown.getpixel((150, 250)), (255, 0, 0))
            self.assertEqual(self.shown.getpixel((250, 50)), (255, 0, 0))
            shot = Image.open(io.BytesIO(self.c._pending["shots"][0]))
            self.assertNotEqual(shot.getpixel((99, 90)), (255, 0, 0))
            self.assertEqual(shot.getpixel((101, 90)), (255, 0, 0))
            self.c.cancel()

    def test_selecting_only_a_blocked_window_captures_nothing(self):
        self.assertTrue(self.shoot([win("KeePass", box=(0, 0, 200, 300))], [], (10, 10, 100, 100)))
        self.assertIsNone(self.c._pending)
        self.assertIn("blocked", self.notes_shown[-1][1])

    def test_no_copy_is_sent_to_a_blocked_window(self):
        with mock.patch.object(selection, "_send_copy") as copy, mock.patch.object(selection, "_wait", return_value=True), \
                mock.patch.object(selection, "snapshot") as read, \
                mock.patch.object(windows, "front", return_value=win("KeePass")):
            self.c.start("text")
            copy.assert_not_called()
            read.assert_not_called()
        self.assertIn("blocked", self.notes_shown[-1][1])

    def test_no_copy_if_another_window_came_forward_during_the_check(self):
        with mock.patch.object(windows, "front", side_effect=[win(), win(handle=2)]), \
                self.assertRaises(selection.SelectionError):
            self.c._check_front()
        with mock.patch.object(windows, "front", return_value=win()):
            self.c._check_front()


class CleanupTest(window_tests.MainCase):
    def setUp(self):
        super().setUp()
        self.captures = self.store.path.parent / "captures"
        self.raw = self.captures / "raw-20260101-000000-abc"
        for folder in (self.raw, self.captures / self.id):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "shot-01.png").write_bytes(b"x")
        self.store.update(self.id, source_ref=str(self.raw))
        self.t0 = datetime(2026, 12, 1)

    def clean(self, days):
        return cleanup.clean(self.store, self.t0 + timedelta(days=days))

    def test_only_old_filed_or_discarded_captures_are_deleted(self):
        for status in ("awaiting_review", "kept", "failed", "captured", "summarizing"):
            self.store.update(self.id, status=status)
            self.assertEqual((self.clean(0), self.clean(400)), ([], []), status)
        before = self.notes()
        self.store.update(self.id, status="filed")
        self.assertEqual((self.clean(500), self.clean(506.9)), ([], []))
        self.assertEqual(sorted(self.clean(507)), sorted([self.id, self.raw.name]))
        self.assertFalse(self.raw.exists())
        self.assertEqual((self.clean(520), self.notes()), ([], before))

    def test_reopening_starts_the_count_again(self):
        self.store.update(self.id, status="filed")
        self.clean(0)
        self.store.update(self.id, status="awaiting_review")
        self.clean(6)
        self.store.update(self.id, status="filed")
        self.assertEqual((self.clean(8), self.clean(14)), ([], []))
        self.assertEqual(len(self.clean(15)), 2)

    def test_the_users_own_files_and_shared_folders_stay(self):
        own = self.vault.parent / "raw-mine"
        own.mkdir()
        self.store.update(self.id, status="filed", source_ref=str(own))
        self.store.create("screenshot", str(self.raw), "Main", "brief")
        other = self.store.create("screenshot", str(self.raw), "Main", "brief")
        self.store.update(other["id"], status="discarded")
        self.clean(0)
        self.assertEqual(self.clean(30), [self.id])
        self.assertTrue(own.is_dir() and self.raw.is_dir())

    def test_undo_still_works_after_clean_up(self):
        before = self.notes()
        done = self.m.file(self.m.preview(self.id, self.choice())["token"])
        self.clean(0)
        self.assertEqual(len(self.clean(8)), 2)
        self.m.undo(done["undo"])
        self.assertEqual(self.notes(), before)
        self.m.review(self.id)

    def test_retention_can_be_switched_off(self):
        self.store.update(self.id, status="filed")
        self.clean(0)
        for value in (0, -1, "7", None, True):
            ops.update_settings(lambda s: s.update(raw_media_retention_days=value))
            self.assertEqual(self.clean(99), [], value)


class AutostartTest(unittest.TestCase):
    def setUp(self):
        base = rf"Software\NotesCapture-test-{uuid.uuid4().hex}"
        self.keys = [base + r"\Run", base + r"\Approved", base]
        for name, key in zip(("RUN", "APPROVED"), self.keys):
            patch = mock.patch.object(autostart, name, key)
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        for key in self.keys:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except FileNotFoundError:
                pass

    def test_on_and_off(self):
        self.assertFalse(autostart.enabled())
        for on in (False, True, True, False, True):
            autostart.set_enabled(on)
            self.assertEqual(autostart.enabled(), on)

    def test_switched_off_in_task_manager_counts_as_off(self):
        autostart.set_enabled(True)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, autostart.APPROVED) as k:
            winreg.SetValueEx(k, autostart.NAME, 0, winreg.REG_BINARY, b"\x03" + b"\0" * 11)
        self.assertFalse(autostart.enabled())
        autostart.set_enabled(True)
        self.assertTrue(autostart.enabled())

    def test_the_command_points_at_real_files(self):
        self.assertIn("--background", autostart.command())
        self.assertTrue((ops.ROOT / "start_app.pyw").is_file())
        self.assertTrue(Path(sys.executable).with_name("pythonw.exe").is_file())


class SetupTest(window_tests.MainCase):
    def claude(self, out, exe="claude.exe"):
        run = mock.Mock(return_value=mock.Mock(stdout=out)) if isinstance(out, str) else mock.Mock(side_effect=out)
        with mock.patch.object(setup.shutil, "which", return_value=exe), mock.patch.object(setup.subprocess, "run", run):
            return setup.claude()

    def test_claude_states(self):
        ok = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "pro", "email": "someone@example.com"}
        r = self.claude(json.dumps(ok))
        self.assertTrue(r["ok"])
        self.assertIn("Pro", r["text"])
        self.assertNotIn("example.com", json.dumps(r))
        for out, words in ((json.dumps(ok | {"loggedIn": False}), "not signed in"), ("Unknown command", "couldn't be checked"),
                           ("[]", "couldn't be checked"), (json.dumps(ok | {"authMethod": "console"}), "cost money"),
                           (subprocess.TimeoutExpired("claude", 30), "couldn't be checked")):
            with self.subTest(words):
                r = self.claude(out)
                self.assertFalse(r["ok"])
                self.assertIn(words, r["text"])
                self.assertTrue(r["command"])
        self.assertIn("isn't installed", self.claude("", exe=None)["text"])

    def test_setup_page_and_try_a_capture(self):
        started = []
        self.m.start_capture = lambda: started.append(settings.load()["setup_done"])
        with mock.patch.object(setup, "claude", return_value={"ok": True}):
            r = self.m.setup()
        self.assertNotIn("Private", r["vaults"])
        self.assertIn(r["saving_to"], r["vaults"])
        self.m.try_capture()
        self.assertEqual(started, [True])

    def test_a_vault_is_never_created_in_the_current_folder(self):
        ops.update_settings(lambda s: s.pop("new_vault_parent", None))
        with self.assertRaisesRegex(ops.OpsError, "Choose a folder"):
            self.m.create_vault("Fresh", "", False)
        self.assertTrue(Path(self.m.vaults()["parent"]).is_absolute())


class SettingsTest(window_tests.MainCase):
    def test_blocklist_is_cleaned_saved_and_can_be_emptied(self):
        s = self.m.settings()
        self.assertIn("KeePass", s["blocklist"]["apps"])
        rest = (s["hotkeys"], s["styles"], s["model"])
        with mock.patch.object(autostart, "set_enabled") as start:
            self.m.save_settings(*rest, {"apps": [" MyBank ", "", "MyBank"], "titles": [], "private": False}, True)
            start.assert_called_once_with(True)
        self.assertEqual(settings.blocklist(), {"apps": ["MyBank"], "titles": [], "private": False})
        self.m.save_settings(*rest)  # not given: unchanged
        self.assertEqual(settings.blocklist()["apps"], ["MyBank"])

    def test_template_instructions_reach_claude(self):
        self.m.save_template("detailed", "  Explain for a beginner.  ")
        with mock.patch.object(pipeline.tasks, "summarize", side_effect=pipeline.tasks.summarize) as summarize:
            pipeline.start(self.store, self.client, str(self.image), template="detailed")
        self.assertIn("own instructions for this template:\nExplain for a beginner.", summarize.call_args[0][2])
        self.assertNotIn("beginner", settings.template_text("study"))
        self.m.save_template("detailed", "")
        self.assertNotIn("own instructions", settings.template_text("detailed"))
        for name, text in (("../x", "a"), ("brief", "a" * 4001)):
            with self.assertRaises(ops.OpsError):
                self.m.save_template(name, text)


class StartTest(window_tests.MainCase):
    def start(self, *args, **patches):
        app = mock.Mock(**patches)
        with mock.patch.object(main, "App", app), mock.patch.object(main, "claim_single_instance", return_value=1), \
                mock.patch.object(main._user, "SetProcessDpiAwarenessContext"), mock.patch.object(main.logging, "basicConfig"), \
                mock.patch.object(main.logging.handlers, "RotatingFileHandler"), \
                mock.patch.object(main.migrate, "move_data", return_value={"moved": False}), \
                mock.patch.object(main._user, "MessageBoxW") as box, mock.patch.object(sys, "argv", ["app", *args]):
            main.main(lambda: None)
        return app, (box.call_args[0][1] if box.called else None)

    def test_which_page_opens(self):
        self.assertEqual(self.start("--background")[0].call_args[0][2], "setup")
        self.m.finish_setup()
        self.assertEqual(self.start()[0].call_args[0][2], "inbox")
        self.assertIsNone(self.start("--background")[0].call_args[0][2])

    def test_problems_are_shown(self):
        with self.assertLogs(main.log):
            self.assertIn("no WebView2", self.start(side_effect=RuntimeError("no WebView2"))[1])
            ops.settings_path().write_text("{ oops", "utf-8")
            shown = self.start()[1]
        self.assertIn("typing mistake", shown)
        self.assertIn(str(ops.settings_path()), shown)


if __name__ == "__main__":
    unittest.main()
