"""The first-run checks: is Claude Code ready, and are the video tools there?"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import winreg
from pathlib import Path

from notes_capture import NO_WINDOW

CLAUDE_HELP = "https://code.claude.com/docs/en/setup"
TOOLS = (("ffmpeg", "video files and key frames", "winget install Gyan.FFmpeg"),
         ("yt-dlp", "YouTube links", "winget install yt-dlp.yt-dlp"))


def refresh_path() -> None:
    """Add folders that were put on PATH after this app (or the sign-in session) started, so new tools are found."""
    known = os.environ.get("PATH", "").split(os.pathsep)
    found = []
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(root, key) as k:
                found += os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]).split(os.pathsep)
        except OSError:
            continue
    found.append(str(Path.home() / ".local" / "bin"))  # where Claude Code's own installer puts it
    seen = {p.rstrip("\\").lower() for p in known}
    new = [p for p in dict.fromkeys(found) if p and p.rstrip("\\").lower() not in seen]
    if new:
        os.environ["PATH"] = os.pathsep.join([*known, *new])


def claude() -> dict:
    """{"ok", "text", "command"}: `command` is what the user can run to fix it. Never includes account details."""
    refresh_path()
    exe = shutil.which("claude")
    install = "irm https://claude.ai/install.ps1 | iex"
    if not exe:
        return {"ok": False, "text": "Claude Code isn't installed, or Windows can't find it.", "command": install}
    if exe.lower().endswith((".cmd", ".bat")):  # a batch file cuts our multi-line instructions short
        return {"ok": False, "text": "This is the npm version of Claude Code, which Notes Capture can't use. Install the "
                                     "standard version.", "command": install}
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    try:
        proc = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30, creationflags=NO_WINDOW, env=env)
        status = json.loads(proc.stdout)
        signed_in, method, plan = status["loggedIn"], status.get("authMethod"), status.get("subscriptionType")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return {"ok": False, "text": "Claude Code is installed, but its sign-in couldn't be checked. Update it, then "
                                     "check again.", "command": "claude update"}
    if not signed_in:
        return {"ok": False, "text": "Claude Code is installed but not signed in.", "command": "claude auth login"}
    if method != "claude.ai":
        return {"ok": False, "text": "Claude Code isn't signed in with a Claude plan, so captures could cost money. "
                                     "Sign in with your Claude account.", "command": "claude auth login"}
    return {"ok": True, "text": f"Signed in with your Claude {plan.title()} plan." if plan else "Signed in.",
            "command": ""}


def tools() -> list[dict]:
    return [{"name": name, "ok": bool(shutil.which(name)), "needed_for": why, "command": command}
            for name, why, command in TOOLS]
