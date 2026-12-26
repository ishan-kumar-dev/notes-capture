"""The tray icon and its menu."""

from __future__ import annotations

import logging
import threading
import time

import pystray
from PIL import Image, ImageDraw
from pystray import Menu, MenuItem as Item

from notes_capture.app.hotkeys import configured
from notes_capture.config import settings
from notes_capture.vault import ops

NAME = "Notes Capture"
log = logging.getLogger(__name__)


def icon_image() -> Image.Image:
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((4, 4, 60, 60), 14, fill="#8250df")
    for y, right in ((22, 48), (32, 48), (42, 36)):
        draw.line((16, y, right, y), fill="white", width=5)
    return image


def _saving_to() -> str | None:
    try:
        return settings.pick_vault(None)
    except ops.OpsError:
        return None


class Tray:
    def __init__(self, controller, open_inbox, on_quit):
        self.c, self.store, self.on_quit = controller, controller.store, on_quit
        self.icon = pystray.Icon("notes-capture", icon_image(), NAME, Menu(
            Item(lambda _: f"Open Inbox ({self._waiting()} to review)", lambda: self._thread(open_inbox), default=True),
            Menu.SEPARATOR,
            Item(lambda _: f"Capture screen region\t{configured()['region']}", self._later("region")),
            # Opening this menu takes focus from the selection, so text only works by shortcut.
            Item(lambda _: f"Capture selected text\t{configured()['text']}", None, enabled=False),
            Item(lambda _: f"Add file or link\t{configured()['link']}", self._later("link")),
            Menu.SEPARATOR,
            Item(lambda _: f"Retry failed captures ({len(self.store.with_status('failed'))})",
                 self._retry, visible=lambda _: bool(self.store.with_status("failed"))),
            Item("Saving to", Menu(self._vaults)),
            Item("Pause capturing", self._pause, checked=lambda _: self.c.paused),
            Menu.SEPARATOR,
            Item("Quit", lambda: self.on_quit())))
        # pystray rebuilds the menu after every click, and so do finished jobs. Two rebuilds at once would free
        # the same menu twice, so they take turns.
        self._menu_lock, self._stopped = threading.RLock(), False
        self._rebuild, self.icon.update_menu = self.icon.update_menu, self.refresh

    def start(self) -> None:
        # Not run_detached: its thread isn't a daemon, so one lost stop message kept the app half-closed for good.
        self._loop = threading.Thread(target=self.icon.run, name="tray", daemon=True)
        self._loop.start()

    def finish(self, timeout: float = 3) -> None:
        """Called when the app is ending: give the icon a moment to go away, but never wait for it forever."""
        self._loop.join(timeout)
        if self._loop.is_alive():
            log.warning("The tray icon didn't stop in time")
            self.icon.visible = False

    def _later(self, action: str):
        def run():
            time.sleep(0.3)  # let the menu fade out before the screen is grabbed
            self.c.start(action)
        return lambda: self._thread(run)

    @staticmethod
    def _thread(run) -> None:
        threading.Thread(target=run, daemon=True).start()

    def _waiting(self) -> int:
        return len(self.store.with_status("awaiting_review"))

    def _vaults(self):
        def choose(name):
            def run(_icon, _item):
                ops.set_default(name)
                self.refresh()
            return run

        def is_current(name):
            return lambda _: _saving_to() == name
        return [Item(v["name"], choose(v["name"]), checked=is_current(v["name"]), radio=True)
                for v in ops.known_vaults()]

    def _retry(self) -> None:
        self.c.retry_failed()
        self.refresh()

    def _pause(self) -> None:
        self.c.paused = not self.c.paused
        self.refresh()

    def refresh(self) -> None:
        with self._menu_lock:
            if not self._stopped:
                self._rebuild()

    def stop(self) -> None:
        with self._menu_lock:
            self._stopped = True
        self.icon.stop()

    def notify(self, title: str, message: str) -> None:
        self.icon.notify(message if len(message) < 240 else message[:237] + "...", title[:60])
