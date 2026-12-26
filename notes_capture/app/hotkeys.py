"""Global shortcuts through Windows' RegisterHotKey: no keyboard hook, and conflicts are reported."""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes
from typing import Callable

from notes_capture.config import settings

log = logging.getLogger(__name__)
DEFAULTS = {"region": "Ctrl+Alt+N", "text": "Ctrl+Alt+T", "link": "Ctrl+Alt+F"}
_MODS = {"alt": 1, "ctrl": 2, "shift": 4, "win": 8}
_NO_REPEAT, _WM_HOTKEY, _WM_QUIT = 0x4000, 0x0312, 0x0012


def configured() -> dict[str, str]:
    """Defaults, overridden by "hotkeys" in settings.json."""
    chosen = settings.load().get("hotkeys") or {}
    return {action: str(chosen.get(action) or keys) for action, keys in DEFAULTS.items()}


def parse(keys: str) -> tuple[int, int]:
    """(modifiers, virtual key) for text such as "Ctrl+Alt+N"."""
    *mods, key = [p.strip().lower() for p in keys.split("+")]
    if not mods or any(m not in _MODS for m in mods) or len(key) != 1 or not (key.isascii() and key.isalnum()):
        raise ValueError(f"'{keys}' isn't a valid shortcut. Use something like Ctrl+Alt+N.")
    return sum(_MODS[m] for m in set(mods)), ord(key.upper())


class Hotkeys(threading.Thread):
    def __init__(self, bindings: dict[str, str], on_press: Callable[[str], None]):
        super().__init__(name="hotkeys", daemon=True)
        self.bindings, self.on_press = bindings, on_press
        self.problems: list[str] = []
        self.ready = threading.Event()
        self._thread_id = 0

    def run(self) -> None:
        user = ctypes.WinDLL("user32", use_last_error=True)
        self._thread_id = ctypes.WinDLL("kernel32").GetCurrentThreadId()
        actions = dict(enumerate(self.bindings, 1))
        registered = []
        for number, action in actions.items():
            try:
                mods, key = parse(self.bindings[action])
            except ValueError as e:
                self.problems.append(str(e))
                continue
            if user.RegisterHotKey(None, number, mods | _NO_REPEAT, key):
                registered.append(number)
            else:
                self.problems.append(f"{self.bindings[action]} is already used by another app.")
        msg = wintypes.MSG()
        user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # creates the queue that stop() posts to
        self.ready.set()
        while user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == _WM_HOTKEY:
                try:
                    self.on_press(actions[msg.wParam])
                except Exception:
                    log.exception("Shortcut failed")
        for number in registered:
            user.UnregisterHotKey(None, number)

    def stop(self) -> None:
        self.ready.wait(5)
        ctypes.WinDLL("user32").PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
