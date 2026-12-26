"""Starts the app: pythonw -m notes_capture.app [--background]

The windows own the main thread. The tray, shortcuts and job worker each run on their own thread.
The windows are created once and hidden, so they open at once and the window loop never ends early.
"""

from __future__ import annotations

import ctypes
import json
import logging
import logging.handlers
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

from notes_capture import __version__
from notes_capture.app import autostart, setup
from notes_capture.app.controller import Controller
from notes_capture.app.hotkeys import Hotkeys, configured
from notes_capture.app.main_controller import MainController
from notes_capture.capture import region, windows
from notes_capture.config import migrate, settings
from notes_capture.extract.dispatch import ExtractError
from notes_capture.jobs.cleanup import Cleaner
from notes_capture.jobs.lock import JobBusy
from notes_capture.jobs.store import JobStore
from notes_capture.jobs.worker import Worker
from notes_capture.vault import ops
from notes_capture.vault.ops import OpsError

UI_DIR = Path(__file__).resolve().parent.parent / "ui"
PANEL_WIDTH, PANEL_HEIGHT, MARGIN = 390, 575, 12  # logical pixels
ALREADY_EXISTS = 183
log = logging.getLogger(__name__)
_user = ctypes.WinDLL("user32", use_last_error=True)
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateMutexW.restype = _kernel.CreateEventW.restype = _kernel.OpenEventW.restype = wintypes.HANDLE
_kernel.SetEvent.argtypes = _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
SIGNALS = ("Show", "Quit")  # what a second start can ask the running app to do


def claim_single_instance(name: str = f"Local\\{ops.INSTANCE}App"):
    """A handle to keep while running, or None if the app is already open."""
    handle = _kernel.CreateMutexW(None, False, name)
    if ctypes.get_last_error() == ALREADY_EXISTS:
        _kernel.CloseHandle(wintypes.HANDLE(handle))
        return None
    return handle


def send_signal(name: str) -> bool:
    """Ask the running app to show its window or quit. False if it can't be reached."""
    handle = _kernel.OpenEventW(2, False, f"Local\\{ops.INSTANCE}{name}")  # EVENT_MODIFY_STATE
    if not handle:
        return False
    _user.AllowSetForegroundWindow(-1)  # this program was just clicked, so it may pass the focus on
    sent = bool(_kernel.SetEvent(handle))
    _kernel.CloseHandle(handle)
    return sent


class Signals(threading.Thread):
    """Waits for `send_signal` from another start of the app."""

    def __init__(self, actions: dict):
        super().__init__(name="signals", daemon=True)
        self.actions = [actions[name] for name in SIGNALS]
        # Made at once, so a signal sent while the app is still starting isn't lost.
        self.handles = (wintypes.HANDLE * len(SIGNALS))(
            *(_kernel.CreateEventW(None, False, False, f"Local\\{ops.INSTANCE}{name}") for name in SIGNALS))

    def run(self) -> None:
        while (which := _kernel.WaitForMultipleObjects(len(SIGNALS), self.handles, False, 0xFFFFFFFF)) < len(SIGNALS):
            self.actions[which]()


class OverlayApi:
    """Called from overlay.html. pywebview exposes public names only."""

    def __init__(self, app):
        self._app = app

    def select(self, rect, view_width):
        return self._app.controller.region_selected(rect, view_width)

    def cancel(self):
        self._app.controller.region_cancelled()


class PanelApi:
    """Called from panel.html."""

    def __init__(self, app):
        self._app = app

    def send(self, vault, style, instructions, link):
        return self._app.controller.send(vault, style, instructions, link)

    def cancel(self):
        self._app.controller.cancel()

    def add_another(self):
        self._app.controller.start("region")

    def style_for(self, link):
        return self._app.controller.style_for(link)

    def browse(self):
        import webview
        picked = self._app.panel.create_file_dialog(webview.FileDialog.OPEN)
        return picked[0] if picked else ""


class MainApi:
    """Called from main.html. Every answer is a dict; a problem comes back as {"error": "..."}."""

    ACTIONS = {"inbox", "review", "preview", "file", "keep", "discard", "move", "retry", "activity", "undo", "open_note",
               "open_draft", "open_link", "vaults", "set_default", "create_vault", "open_vault", "show_folder", "settings",
               "save_settings", "templates", "save_template", "setup", "finish_setup", "try_capture"}

    def __init__(self, app):
        self._app = app

    def call(self, action, args):
        if action not in self.ACTIONS:
            return {"error": "Unknown action."}
        try:
            result = getattr(self._app.main_controller, action)(*args)
        except KeyError as e:
            return {"error": str(e.args[0]) if e.args else "Not found."}
        except (OpsError, ExtractError, JobBusy, ValueError, OSError) as e:
            return {"error": str(e)}
        except Exception:
            log.exception("%s failed", action)
            return {"error": f"Something went wrong. Details are in {_log_path()}."}
        if action not in ("inbox", "preview", "review", "setup"):
            self._app.tray.refresh()
        return result

    def browse_folder(self):
        import webview
        picked = self._app.main_window.create_file_dialog(webview.FileDialog.FOLDER)
        return picked[0] if picked else ""


class App:
    def __init__(self, store: JobStore, make_client, open_page: str | None = None):
        """`open_page` is the main window's page to show once the app is up, or None to start in the tray."""
        import webview
        self.quitting, self.open_page = False, open_page
        self.cleaner = Cleaner(store)
        self.signals = Signals({"Show": self.show_main, "Quit": self.quit})
        self.worker = Worker(store, make_client, self._job_done)
        self.controller = Controller(store, self.worker, self, self.notify)
        self.overlay = webview.create_window(
            "Notes Capture overlay", html=(UI_DIR / "overlay.html").read_text("utf-8"), js_api=OverlayApi(self),
            frameless=True, easy_drag=False, fullscreen=True, on_top=True, hidden=True, background_color="#1c1c1c")
        self.panel = webview.create_window(
            "Quick capture", html=(UI_DIR / "panel.html").read_text("utf-8"), js_api=PanelApi(self),
            width=PANEL_WIDTH, height=PANEL_HEIGHT, frameless=True, easy_drag=False, resizable=False,
            on_top=True, hidden=True)
        self.main_controller = MainController(store, self.worker, self._apply_hotkeys, self._try_capture)
        self.main_window = webview.create_window(
            "Notes Capture", html=(UI_DIR / "main.html").read_text("utf-8"), js_api=MainApi(self),
            width=1280, height=800, min_size=(960, 600), hidden=True)
        self.windows = (self.overlay, self.panel, self.main_window)
        # Alt+F4 only puts a window away; Quit in the tray ends the app.
        self.overlay.events.closing += lambda: self._closing(self.controller.region_cancelled)
        self.panel.events.closing += lambda: self._closing(self.controller.cancel)
        self.main_window.events.closing += lambda: self._closing(self.hide_main)
        from notes_capture.app.tray import Tray
        self.tray = Tray(self.controller, self.show_main, self.quit)
        self.hotkeys = Hotkeys(configured(), self._pressed)

    # ---------- windows (used by the controller) ----------

    def show_overlay(self, image) -> None:
        self.overlay.evaluate_js(f"setImage({json.dumps(region.data_url(image))})")
        self.overlay.show()
        self._focus(self.overlay)

    def hide_overlay(self) -> None:
        self.overlay.hide()
        self.overlay.evaluate_js("setImage('')")

    def show_panel(self, state: dict) -> None:
        self.panel.evaluate_js(f"render({json.dumps(state)})")
        self._place_panel()
        self.panel.show()
        self._focus(self.panel)

    def hide_panel(self) -> None:
        self.panel.hide()

    def show_main(self, page: str | None = None) -> None:
        self.main_window.restore()  # in case it was minimized
        self.main_window.show()
        self._focus(self.main_window)
        self.main_window.evaluate_js(f"setActive(true, {json.dumps(page)})")

    def _try_capture(self) -> None:
        self.hide_main()
        time.sleep(0.3)  # let the window fade out before the screen is grabbed
        self._pressed("region")

    def hide_main(self) -> None:
        self.main_window.hide()
        self.main_window.evaluate_js("setActive(false)")  # stops the Inbox refreshing

    def _place_panel(self) -> None:
        """Bottom right, above the taskbar. Sized here too: Windows trims a borderless window's asked-for size."""
        area = wintypes.RECT()
        _user.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # SPI_GETWORKAREA, physical pixels
        scale = _user.GetDpiForSystem() / 96
        width, height, margin = (round(n * scale) for n in (PANEL_WIDTH, PANEL_HEIGHT, MARGIN))
        _user.SetWindowPos(wintypes.HWND(self.panel.native.Handle.ToInt64()), None, area.right - width - margin,
                           area.bottom - height - margin, width, height, 0x14)  # keep z-order, don't activate

    @staticmethod
    def _focus(window) -> None:
        from System import Action  # pythonnet, loaded by pywebview
        form = window.native

        def focus():
            _user.SetForegroundWindow(wintypes.HWND(form.Handle.ToInt64()))
            form.browser.webview.Focus()  # the page, not only the window, must receive keys
        form.Invoke(Action(focus))

    def _closing(self, put_away) -> bool:
        if self.quitting:
            return True
        threading.Thread(target=put_away, daemon=True).start()
        return False

    # ---------- events ----------

    def _pressed(self, action: str) -> None:
        threading.Thread(target=self.controller.start, args=(action,), daemon=True).start()

    def _apply_hotkeys(self, keys: dict[str, str]) -> list[str]:
        self.hotkeys.stop()
        self.hotkeys.join(5)
        self.hotkeys = Hotkeys(keys, self._pressed)
        self.hotkeys.start()
        self.hotkeys.ready.wait(5)
        return self.hotkeys.problems

    def _job_done(self, job: dict) -> None:
        self.controller.job_done(job)
        self.tray.refresh()

    def notify(self, title: str, message: str) -> None:
        log.info("%s: %s", title, message)
        self.tray.notify(title, message)

    def _accept_drops(self) -> None:
        from webview.dom import DOMEventHandler

        def dropped(event):
            files = event.get("dataTransfer", {}).get("files", [])
            if files and files[0].get("pywebviewFullPath"):
                self.panel.evaluate_js(f"setLink({json.dumps(files[0]['pywebviewFullPath'])})")
        events = self.panel.dom.document.events
        events.dragover += DOMEventHandler(lambda _: None, True, True)
        events.drop += DOMEventHandler(dropped, True, True)

    def _started(self) -> None:
        try:
            for window in self.windows:
                if not window.events.loaded.wait(30):
                    raise RuntimeError("A window didn't load. Check that Microsoft Edge WebView2 Runtime is installed.")
            self._accept_drops()
            self.worker.recover()
            self.worker.start()
            self.cleaner.start()
            threading.Thread(target=windows.warm_up, daemon=True).start()
            self.hotkeys.start()
            self.hotkeys.ready.wait(5)
            if self.hotkeys.problems:
                self.notify("Some shortcuts are off", " ".join(self.hotkeys.problems)
                            + " Change them in Settings.")
            if self.open_page:
                self.show_main(self.open_page)
            self.signals.start()
            log.info("Started %s", __version__)
        except Exception as e:
            _report_failure(e)
            self.quit()

    def run(self) -> None:
        import webview
        self.tray.start()
        try:
            webview.start(self._started, gui="edgechromium")
        except Exception:
            self.tray.stop()
            raise
        finally:
            self.tray.finish()
        log.info("Quit")

    def quit(self) -> None:
        """A job in progress is picked up again at the next start."""
        self.quitting = True
        self.hotkeys.stop() if self.hotkeys.is_alive() else None
        self.worker.stop()
        self.cleaner.stop()
        self.tray.stop()
        for window in self.windows:
            window.destroy()


def _log_path() -> Path:
    return settings.jobs_db_path().parent / "logs" / "app.log"


def _report_failure(error: Exception) -> None:
    log.error("Start-up failed", exc_info=error)
    reason = f"{type(error).__name__}: {error}"
    if isinstance(error, json.JSONDecodeError):
        reason = f"A settings file can't be read. Check {ops.settings_path()} for a typing mistake.\n\n{reason}"
    elif isinstance(error, OpsError):
        reason = str(error)
    try:
        reason += f"\n\nDetails: {_log_path()}"
    except OpsError:  # the data folder itself is the problem
        pass
    _user.MessageBoxW(None, f"Notes Capture couldn't start.\n\n{reason}", "Notes Capture", 0x10)


def main(make_client=None) -> None:
    _user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor: real pixels everywhere
    if ops.INSTALLED:
        _kernel.SetDllDirectoryW(None)  # or yt-dlp and other programs we start would load this app's DLLs
    instance = claim_single_instance()
    if "--quit" in sys.argv:  # used by the installer
        if not instance:
            send_signal("Quit")
        return
    if not instance and send_signal("Show"):
        return
    if not instance:
        _user.MessageBoxW(None, "Notes Capture is already running. Click its purple icon in the tray, next to the "
                          "clock. It may be behind the ^ arrow.",
                          "Notes Capture", 0x40)
        return
    try:
        moved = migrate.move_data()  # safe here: nothing else is running, because this copy holds the instance
        _log_path().parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(_log_path(), maxBytes=500_000, backupCount=2, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")
        if make_client is None:
            from notes_capture.cli import _client as make_client
        if moved["moved"]:
            log.info("Moved the data to %s", moved["folder"])
        setup.refresh_path()
        autostart.take_over()
        # Started by hand, the window opens: Windows often hides new tray icons behind the ^ arrow.
        page = "setup" if not settings.load().get("setup_done") else None if "--background" in sys.argv else "inbox"
        App(JobStore(), make_client, page).run()
    except Exception as e:
        _report_failure(e)
