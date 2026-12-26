"""The data folder move, and what changes when the app runs installed."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notes_capture.app import autostart, main, setup, tray  # noqa: E402
from notes_capture.config import migrate, settings  # noqa: E402
from notes_capture.jobs import cleanup  # noqa: E402
from notes_capture.jobs.store import JobStore  # noqa: E402
from notes_capture.vault import ops  # noqa: E402


class DataCase(unittest.TestCase):
    """A pretend project folder and home folder. The real ones are never touched."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root, self.home = self.tmp / "project", self.tmp / "home" / ".notes-capture"
        self.home.parent.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("NOTES_CAPTURE_")}
        for patch in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(ops, "ROOT", self.root),
                      mock.patch.object(ops, "HOME_DATA", self.home)):
            patch.start()
            self.addCleanup(patch.stop)

    def old_data(self):
        raw = self.root / "state/captures/raw-1"
        raw.mkdir(parents=True)
        (raw / "shot-01.png").write_bytes(b"picture")
        (self.root / "settings.json").write_text(json.dumps({"hidden_vaults": ["Private"], "x": "é"}, ensure_ascii=False), "utf-8")
        (self.root / "state/undo-stack.json").write_text('[{"note": "a.md"}]', "utf-8")
        store = JobStore()
        self.job = store.create("screenshot", str(raw), "Main", "brief")["id"]
        store.update(self.job, status="awaiting_review", step_results={
            "extract": {"images": [str(raw / "shot-01.png")], "text": f"see {raw}"}})
        self.own = store.create("video", r"C:\mine\film.mp4", "Main", "study")["id"]

    def snapshot(self, folder):
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
                if p.is_file() and "lock" not in p.as_posix()}


class MoveTest(DataCase):
    def test_everything_moves_and_the_old_copy_stays(self):
        self.old_data()
        self.assertTrue(ops.settings_path().is_relative_to(self.root))
        before = self.snapshot(self.root)
        self.assertTrue(migrate.move_data()["moved"])
        self.assertEqual(self.snapshot(self.root), before)
        self.assertEqual(ops.settings_path(), self.home / "settings.json")
        self.assertEqual(settings.load(), {"hidden_vaults": ["Private"], "x": "é"})
        self.assertEqual(ops.cmd_last_undo(None)["entry"], {"note": "a.md"})
        store = JobStore()
        job = store.get(self.job)
        new_raw = self.home / "captures/raw-1"
        self.assertEqual(job["source_ref"], str(new_raw))
        self.assertEqual(Path(job["step_results"]["extract"]["images"][0]).read_bytes(), b"picture")
        self.assertIn(str(self.root), job["step_results"]["extract"]["text"])  # captured text isn't a path to change
        self.assertEqual(store.get(self.own)["source_ref"], r"C:\mine\film.mp4")
        self.assertEqual(cleanup._folders(self.home / "captures", job), [new_raw])  # clean-up still finds it
        self.assertFalse(migrate.move_data()["moved"])

    def test_a_failed_copy_changes_nothing_and_can_be_repeated(self):
        self.old_data()
        with mock.patch.object(migrate.shutil, "copy2", side_effect=lambda a, b: (Path(b) / Path(a).name).write_text("{}")), \
                self.assertRaisesRegex(ops.OpsError, "wasn't copied"):
            migrate.move_data()
        self.assertFalse(self.home.exists())
        self.assertTrue(ops.uses_old_data())
        self.assertTrue(migrate.move_data()["moved"])
        self.assertEqual(settings.load()["hidden_vaults"], ["Private"])

    def test_two_sets_of_data_are_refused_instead_of_losing_hidden_vaults(self):
        self.old_data()
        self.home.mkdir()
        for act in (migrate.move_data, settings.load, ops.known_vaults):
            with self.assertRaisesRegex(ops.OpsError, "two sets of data"):
                act()

    def test_going_back_is_renaming_the_folder(self):
        self.old_data()
        migrate.move_data()
        self.home.rename(self.home.with_name("aside"))
        self.assertEqual(settings.load()["hidden_vaults"], ["Private"])

    def test_a_new_computer_has_nothing_to_move(self):
        self.root.mkdir()
        self.assertFalse(migrate.move_data()["moved"])
        self.assertEqual(settings.jobs_db_path(), self.home / "jobs.db")
        self.assertFalse(self.home.exists())

    def test_the_command_waits_for_the_app_to_be_closed(self):
        self.old_data()
        with mock.patch.object(migrate, "app_running", return_value=True), self.assertRaisesRegex(ops.OpsError, "Quit it"):
            ops.cmd_move_data(None)
        self.assertFalse(self.home.exists())


class InstalledTest(DataCase):
    def test_the_installed_app_never_uses_its_program_folder_for_data(self):
        self.old_data()
        with mock.patch.object(ops, "INSTALLED", True):
            self.assertEqual(ops.settings_path(), self.home / "settings.json")

    def test_autostart_takes_over_only_an_existing_entry(self):
        key = rf"Software\NotesCapture-test-{uuid.uuid4().hex}"
        self.addCleanup(lambda: autostart.winreg.DeleteKey(autostart.winreg.HKEY_CURRENT_USER, key))
        with mock.patch.object(autostart, "RUN", key), mock.patch.object(autostart, "APPROVED", key + "x"):
            with mock.patch.object(ops, "INSTALLED", True):
                autostart.take_over()
                self.assertIsNone(autostart._read(key))
            autostart.set_enabled(True)  # from the project folder
            with mock.patch.object(ops, "INSTALLED", True):
                self.assertFalse(autostart.enabled())
                autostart.take_over()
                self.assertTrue(autostart.enabled())
                self.assertNotIn("start_app", autostart._read(key))

    def test_tools_installed_later_are_found(self):
        with mock.patch.dict(os.environ, {"PATH": r"C:\only"}):
            setup.refresh_path()
            parts = os.environ["PATH"].split(os.pathsep)
            self.assertEqual(parts[0], r"C:\only")
            self.assertIn(str(Path.home() / ".local" / "bin"), parts)
            self.assertTrue(any(p.lower().rstrip("\\").endswith("system32") for p in parts))
            setup.refresh_path()
            self.assertEqual(os.environ["PATH"].split(os.pathsep), parts)

    def test_the_npm_version_of_claude_code_is_refused(self):
        with mock.patch.object(setup.shutil, "which", return_value=r"C:\npm\claude.CMD"), \
                mock.patch.object(setup.subprocess, "run") as run:
            self.assertIn("npm version", setup.claude()["text"])
            run.assert_not_called()


class SignalTest(unittest.TestCase):
    def test_a_second_start_reaches_the_running_app(self):
        with mock.patch.object(ops, "INSTANCE", f"Test{uuid.uuid4().hex}"):
            self.assertFalse(main.send_signal("Show"))
            seen, both = [], threading.Barrier(2)
            signals = main.Signals({n: (lambda n=n: (seen.append(n), both.wait(5))) for n in main.SIGNALS})
            self.assertTrue(main.send_signal("Show"))  # sent before the app has finished starting
            signals.start()
            both.wait(5)
            main.send_signal("Quit")
            both.wait(5)
            self.assertEqual(seen, ["Show", "Quit"])

    def test_second_start_and_quit(self):
        for args, sent in (([], "Show"), (["--quit"], "Quit")):
            with mock.patch.object(main, "claim_single_instance", return_value=None), mock.patch.object(main, "App") as app, \
                    mock.patch.object(main._user, "SetProcessDpiAwarenessContext"), mock.patch.object(sys, "argv", ["app", *args]), \
                    mock.patch.object(main, "send_signal", return_value=True) as send, mock.patch.object(main._user, "MessageBoxW") as box:
                main.main()
                send.assert_called_once_with(sent)
                app.assert_not_called()
                box.assert_not_called()



class TrayEndTest(unittest.TestCase):
    """The app once stayed half-closed after Quit, because its tray thread never got the stop message."""

    def make(self):
        icon = mock.Mock(visible=True)
        with mock.patch.object(tray.pystray, "Icon", return_value=icon):
            t = tray.Tray(mock.Mock(), None, None)
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        icon.run.side_effect = lambda: self.release.wait(30)
        t.start()
        return t, icon

    def test_a_lost_stop_message_does_not_keep_the_app_running(self):
        t, icon = self.make()
        with self.assertLogs(tray.log, "WARNING"):
            t.finish(0.05)
        self.assertTrue(t._loop.daemon)  # Python doesn't wait for it when the program ends
        self.assertFalse(icon.visible)

    def test_a_normal_stop_is_quiet(self):
        t, icon = self.make()
        icon.stop.side_effect = self.release.set
        t.stop()
        with self.assertNoLogs(tray.log):
            t.finish(5)
        self.assertTrue(icon.visible)  # pystray has already taken it away itself


if __name__ == "__main__":
    unittest.main()
