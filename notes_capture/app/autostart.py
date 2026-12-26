"""Starts the app when the user signs in to Windows, with a per-user Run entry (no admin rights)."""

from __future__ import annotations

import subprocess
import sys
import winreg
from pathlib import Path

from notes_capture.vault import ops

NAME = "NotesCapture"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Where Task Manager's "Startup apps" page records an entry the user switched off there.
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def command() -> str:
    if ops.INSTALLED:
        return subprocess.list2cmdline([sys.executable, "--background"])
    python = Path(sys.executable).with_name("pythonw.exe")
    return subprocess.list2cmdline([str(python), str(ops.ROOT / "start_app.pyw"), "--background"])


def _read(key: str):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return winreg.QueryValueEx(k, NAME)[0]
    except FileNotFoundError:
        return None


def _delete(key: str) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, NAME)
    except FileNotFoundError:
        pass


def enabled() -> bool:
    approved = _read(APPROVED)
    return _read(RUN) == command() and not (approved and approved[0] & 1)  # odd first byte: switched off


def take_over() -> None:
    """If start with Windows was switched on from the project folder, or before a reinstall, start this copy instead."""
    old = _read(RUN)
    if ops.INSTALLED and old and old != command():
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as k:
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, command())


def set_enabled(on: bool) -> None:
    if on == enabled():
        return
    _delete(APPROVED)
    if on:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as k:
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, command())
    else:
        _delete(RUN)
