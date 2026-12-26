"""Reads the text selected in whichever app is in front, by asking that app to copy it."""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

_user = ctypes.WinDLL("user32", use_last_error=True)
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_user.OpenClipboard.argtypes = [wintypes.HWND]
_user.GetClipboardData.argtypes = [wintypes.UINT]
_user.GetClipboardData.restype = wintypes.HANDLE
_user.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user.SetClipboardData.restype = wintypes.HANDLE
_user.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
_user.GetAsyncKeyState.restype = ctypes.c_short
_kernel.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel.GlobalLock.restype = wintypes.LPVOID
_kernel.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel.GlobalSize.argtypes = [wintypes.HGLOBAL]
_kernel.GlobalSize.restype = ctypes.c_size_t

CF_DIB, CF_UNICODETEXT, CF_HDROP, GMEM_MOVEABLE = 8, 13, 15, 2
# Plain text, images, copied files and formatted text: what gets put back after a capture.
KEPT_FORMATS = (CF_UNICODETEXT, CF_DIB, CF_HDROP,
                *(_user.RegisterClipboardFormatW(n) for n in ("PNG", "HTML Format", "Rich Text Format")))
MAX_KEPT_BYTES = 200_000_000
VK_CONTROL, VK_INSERT = 0x11, 0x2D
MODIFIERS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, both Windows keys
KEY_EXTENDED, KEY_UP = 1, 2


class SelectionError(Exception):
    pass


class _Clipboard:
    def __enter__(self):
        for _ in range(40):  # another app may hold it for a moment
            if _user.OpenClipboard(None):
                return self
            time.sleep(0.025)
        raise SelectionError("Another app is using the clipboard. Try again.")

    def __exit__(self, *_):
        _user.CloseClipboard()


def _read(fmt: int) -> bytes | None:
    handle = _user.GetClipboardData(fmt)
    size = _kernel.GlobalSize(handle) if handle else 0
    if not 0 < size <= MAX_KEPT_BYTES:
        return None
    pointer = _kernel.GlobalLock(handle)
    try:
        return ctypes.string_at(pointer, size) if pointer else None
    finally:
        _kernel.GlobalUnlock(handle)


def read_text() -> str | None:
    with _Clipboard():
        data = _read(CF_UNICODETEXT)
    return data.decode("utf-16-le", errors="replace").split("\0", 1)[0] if data else None


def snapshot() -> dict[int, bytes]:
    with _Clipboard():
        return {fmt: data for fmt in KEPT_FORMATS
                if _user.IsClipboardFormatAvailable(fmt) and (data := _read(fmt))}


def _put(fmt: int, data: bytes) -> None:
    handle = _kernel.GlobalAlloc(GMEM_MOVEABLE, len(data))
    ctypes.memmove(_kernel.GlobalLock(handle), data, len(data))
    _kernel.GlobalUnlock(handle)
    _user.SetClipboardData(fmt, handle)  # Windows owns the memory from here


def restore(saved: dict[int, bytes]) -> None:
    """Put the earlier contents back, asking clipboard history not to record them (it may be a copied password)."""
    with _Clipboard():
        _user.EmptyClipboard()
        for fmt, data in saved.items():
            _put(fmt, data)
        _put(_user.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing"), b"\0\0\0\0")


def _send_copy() -> None:
    """Ctrl+Insert, not Ctrl+C: in a terminal with nothing selected, Ctrl+C would stop the running program."""
    _user.keybd_event(VK_CONTROL, 0, 0, 0)
    _user.keybd_event(VK_INSERT, 0, KEY_EXTENDED, 0)
    _user.keybd_event(VK_INSERT, 0, KEY_EXTENDED | KEY_UP, 0)
    _user.keybd_event(VK_CONTROL, 0, KEY_UP, 0)


def _wait(condition, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


def selected_text(check=lambda: None) -> str:
    """`check` runs right before the copy, and raises SelectionError if the app in front is off limits."""
    if not _wait(lambda: not any(_user.GetAsyncKeyState(k) & 0x8000 for k in MODIFIERS), 3):
        raise SelectionError("Let go of the shortcut keys, then try again.")
    check()
    saved, before = snapshot(), _user.GetClipboardSequenceNumber()
    _send_copy()
    if not _wait(lambda: _user.GetClipboardSequenceNumber() != before, 1.2):
        raise SelectionError("No selected text found. Select some text first.")
    time.sleep(0.05)  # some apps write several formats one after another
    try:
        text = read_text()
    finally:
        if saved:
            restore(saved)
    if not text or not text.strip():
        raise SelectionError("The selection has no text. Use the screen region shortcut instead.")
    return text
