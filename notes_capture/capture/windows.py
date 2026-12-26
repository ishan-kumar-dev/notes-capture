"""Finds windows that must not be captured: password managers, private browser windows, banking pages.

If a browser can't be checked, it counts as private: a refused capture is better than a leaked one.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import PureWindowsPath

log = logging.getLogger(__name__)
_user = ctypes.WinDLL("user32", use_last_error=True)
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_dwm = ctypes.WinDLL("dwmapi")
_user.GetForegroundWindow.restype = wintypes.HWND
_user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user.GetLayeredWindowAttributes.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
                                             ctypes.POINTER(ctypes.c_ubyte), ctypes.POINTER(wintypes.DWORD)]
_user.IsWindowVisible.argtypes = _user.IsIconic.argtypes = [wintypes.HWND]
_dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
_kernel.OpenProcess.restype = wintypes.HANDLE
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

FRAME_BOUNDS, CLOAKED = 9, 14  # DWM attributes
LAYERED, LWA_ALPHA = 0x80000, 2
NEVER_COVERS = 0x20 | 0x80 | 0x8000000  # click-through, tool and no-activate windows are often see-through overlays
CHROMIUM = {"chrome", "msedge", "comet", "brave", "vivaldi", "opera", "chromium"}
PRIVATE_TITLES = ("[inprivate]", "mozilla firefox private browsing", "firefox private browsing")
PRIVATE_BUTTONS = ("incognito", "inprivate", "private")  # the profile button's name in a private window
CHECK_SECONDS = 5
_known_private: set[tuple[int, str]] = set()  # a window never stops being private, but full screen hides the button

Box = tuple[int, int, int, int]  # left, top, right, bottom in physical pixels


@dataclass(frozen=True)
class Window:
    handle: int
    app: str  # the program's name without .exe
    title: str
    box: Box
    opaque: bool = True  # certain to hide what is behind it


def _describe(handle: int) -> Window:
    size = wintypes.DWORD(1024)
    path, title = ctypes.create_unicode_buffer(size.value), ctypes.create_unicode_buffer(1024)
    pid, box = wintypes.DWORD(), wintypes.RECT()
    _user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    process = _kernel.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if process:
        _kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
        _kernel.CloseHandle(process)
    _user.GetWindowTextW(handle, title, 1024)
    _dwm.DwmGetWindowAttribute(handle, FRAME_BOUNDS, ctypes.byref(box), ctypes.sizeof(box))
    style = _user.GetWindowLongW(handle, -20)
    opaque = bool(title.value) and not style & NEVER_COVERS
    if opaque and style & LAYERED:
        key, alpha, flags = wintypes.DWORD(), ctypes.c_ubyte(), wintypes.DWORD()
        opaque = bool(_user.GetLayeredWindowAttributes(handle, ctypes.byref(key), ctypes.byref(alpha),
                                                       ctypes.byref(flags))) and flags.value == LWA_ALPHA \
            and alpha.value == 255
    return Window(handle, PureWindowsPath(path.value).stem, title.value, (box.left, box.top, box.right, box.bottom),
                  opaque)


def visible() -> list[Window]:
    """Every window on screen, front to back."""
    found: list[Window] = []

    def each(handle, _):
        hidden = wintypes.DWORD()
        _dwm.DwmGetWindowAttribute(handle, CLOAKED, ctypes.byref(hidden), 4)  # e.g. on another desktop
        if _user.IsWindowVisible(handle) and not _user.IsIconic(handle) and not hidden.value:
            window = _describe(handle)
            if window.box[2] > window.box[0] and window.box[3] > window.box[1]:
                found.append(window)
        return True
    _user.EnumWindows(_EnumProc(each), 0)
    return found


def front() -> Window | None:
    handle = _user.GetForegroundWindow()
    return _describe(handle) if handle else None


# ---------- rules ----------

def _squash(text: str) -> str:
    return "".join(text.lower().split())


def blocked_as(window: Window, rules: dict) -> str | None:
    """Why this window may not be captured, or None. `rules` is settings.blocklist()."""
    app, title = _squash(window.app), window.title.lower()
    for rule in rules["apps"]:
        name = _squash(rule).removesuffix(".exe")
        # Store apps all run as ApplicationFrameHost; their own name is only in the title.
        if name and (name in app or (app == "applicationframehost" and name in _squash(title))):
            return window.app if app != "applicationframehost" else rule
    for word in rules["titles"]:
        if word.strip() and word.strip().lower() in title:
            return f'a window with "{word.strip()}" in its title'
    if rules["private"]:
        return _private(window, app, title)
    return None


def _private(window: Window, app: str, title: str) -> str | None:
    if any(t in title for t in PRIVATE_TITLES):
        return "a private browser window"
    if app not in CHROMIUM:
        return None
    key, answer = (window.handle, app), []
    if key in _known_private:
        return "a private browser window"

    def look():
        try:
            answer.append(_profile_button(window.handle).lower().startswith(PRIVATE_BUTTONS))
        except Exception:
            log.warning("Couldn't check a %s window", app, exc_info=True)
    thread = threading.Thread(target=look, daemon=True)  # a browser that hangs would block the call for good
    thread.start()
    thread.join(CHECK_SECONDS)
    if not answer:
        return "a browser window that couldn't be checked for private browsing"
    if answer[0]:
        _known_private.add(key)
        return "a private browser window"
    return None


def warm_up() -> None:
    """The first check takes about two seconds to load Windows' accessibility parts, so do that at start."""
    try:
        _profile_button(_user.GetDesktopWindow(), look_inside=False)
    except Exception:
        log.warning("Private browser windows can't be checked", exc_info=True)


def _profile_button(handle: int, look_inside: bool = True) -> str:
    """The name of a Chromium browser's profile button, such as "Incognito". Empty if it isn't on screen."""
    import clr  # pythonnet, installed with pywebview
    folder = os.path.join(os.environ["WINDIR"], "Microsoft.NET", "Framework64", "v4.0.30319", "WPF")
    if folder not in sys.path:
        sys.path.append(folder)
    clr.AddReference("UIAutomationClient")
    clr.AddReference("UIAutomationTypes")
    from System import IntPtr
    from System.Windows.Automation import AutomationElement, ControlType, TreeWalker
    walker, todo = TreeWalker.ControlViewWalker, [AutomationElement.FromHandle(IntPtr(handle))]
    while todo:
        element = todo.pop()
        now = element.Current
        if now.ControlType == ControlType.Document:  # the web page: huge, and it could fake the button
            continue
        if now.ControlType == ControlType.Button and "AvatarToolbarButton" in now.ClassName:
            return now.Name or ""
        child = walker.GetFirstChild(element) if look_inside else None
        while child is not None:
            todo.append(child)
            child = walker.GetNextSibling(child)
    return ""


# ---------- what part of the screen is blocked ----------

def _outside(box: Box, cover: Box) -> list[Box]:
    """The parts of `box` that `cover` doesn't hide."""
    l, t, r, b = box
    cl, ct, cr, cb = max(l, cover[0]), max(t, cover[1]), min(r, cover[2]), min(b, cover[3])
    if cl >= cr or ct >= cb:
        return [box]
    parts = [(l, t, r, ct), (l, cb, r, b), (l, ct, cl, cb), (cr, ct, r, cb)]
    return [p for p in parts if p[0] < p[2] and p[1] < p[3]]


def blocked_areas(windows: list[Window], size: tuple[int, int], rules: dict) -> list[tuple[Box, str]]:
    """The visible parts of blocked windows, given all windows front to back."""
    areas, covers = [], []
    for window in windows:
        l, t, r, b = window.box
        parts = [(max(l, 0), max(t, 0), min(r, size[0]), min(b, size[1]))]
        parts = [p for p in parts if p[0] < p[2] and p[1] < p[3]]
        for cover in covers:
            parts = [q for p in parts for q in _outside(p, cover)]
        if parts and (why := blocked_as(window, rules)):
            areas += [(p, why) for p in parts]
        if window.opaque:
            covers.append(window.box)
    return areas
