"""Settings, paths and the Claude API key.

The app, the command line and the /capture skills share one data folder (see notes_capture.vault.ops.data_file),
so they see the same vaults and the same undo stack.
"""

from __future__ import annotations

import os
from pathlib import Path

from notes_capture.vault import ops

MODEL = "claude-opus-5-5"
MODELS = {"claude-opus-5-5": "Opus 5.5 (default)", "claude-opus-5-6": "Opus 5.6",  # all checked with `claude -p`
          "claude-sonnet-5-6": "Sonnet 5.6", "claude-haiku-5-5": "Haiku 5.5"}
KEYRING_SERVICE = "NotesCapture"
KEYRING_USER = "anthropic_api_key"
TEMPLATES_DIR = ops.ROOT / "templates"
TEMPLATE_NAMES = ("detailed", "study", "brief")
FALLBACK_TEMPLATES = {"screenshot": "detailed", "text": "detailed", "url": "detailed",
                      "pdf": "detailed", "youtube": "study", "video": "study"}


# Matched anywhere in the program's name, or in the window's title. The user can change both lists in Settings.
BLOCKED_APPS = ("1Password", "Bitwarden", "KeePass", "LastPass", "Dashlane", "Proton Pass", "NordPass", "Enpass",
                "RoboForm", "Keeper Password")
BLOCKED_TITLES = ("bank",)
MAX_TEMPLATE_INSTRUCTIONS = 4000


def load() -> dict:
    return ops.load_settings()


def jobs_db_path() -> Path:
    return Path(os.environ.get("NOTES_CAPTURE_JOBS_DB") or ops.data_file("jobs.db"))


def model() -> str:
    return load().get("model") or MODEL


def default_template(capture_type: str) -> str:
    chosen = load().get("default_templates", {}).get(capture_type) or FALLBACK_TEMPLATES.get(capture_type, "detailed")
    return chosen if chosen in TEMPLATE_NAMES else "detailed"


def template_text(name: str) -> str:
    if name not in TEMPLATE_NAMES:
        raise ops.OpsError(f"Unknown template '{name}'. Choose one of: {', '.join(TEMPLATE_NAMES)}.")
    text, extra = (TEMPLATES_DIR / f"{name}.md").read_text(encoding="utf-8"), template_instructions(name)
    return text + (f"\nThe user's own instructions for this template:\n{extra}\n" if extra else "")


def template_instructions(name: str) -> str:
    return load().get("template_instructions", {}).get(name, "")


def blocklist() -> dict:
    """{"apps", "titles", "private"}: which windows are never captured."""
    chosen = load().get("blocklist", {})
    return {"apps": chosen.get("apps", list(BLOCKED_APPS)), "titles": chosen.get("titles", list(BLOCKED_TITLES)),
            "private": chosen.get("private", True)}


def retention_days() -> int:
    """Days to keep raw captures after filing. 0 keeps them for good."""
    days = load().get("raw_media_retention_days", 7)
    return days if type(days) is int and days > 0 else 0


def pick_vault(requested: str | None) -> str:
    """The vault to use: the one asked for, else the default the user set, else last used."""
    settings = load()
    chosen = settings.get("default_vault") if settings.get("use_default_vault") else None
    name = requested or chosen or settings.get("last_used_vault") or settings.get("default_vault")
    if not name:
        raise ops.OpsError("No vault given and no default set. Use --vault <name>.")
    ops.resolve_vault(name)  # refuses hidden, unknown and missing vaults
    return name


def api_key() -> str | None:
    """The key from Windows Credential Manager, else ANTHROPIC_API_KEY, else None.

    None lets the SDK use its own credential chain (for example `ant auth login`).
    """
    try:
        import keyring
        stored = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
    except Exception:  # no usable keyring backend: fall through to the environment
        stored = None
    return stored or os.environ.get("ANTHROPIC_API_KEY") or None
