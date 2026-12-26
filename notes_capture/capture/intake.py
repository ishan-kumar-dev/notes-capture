"""Saves raw captures (screenshots, selected text) as a folder that becomes a job's source."""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

from notes_capture.extract.dispatch import SELECTION_FILE, SHOT_GLOB


def _new_folder(store) -> Path:
    name = f"raw-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    folder = store.path.parent / "captures" / name
    folder.mkdir(parents=True)
    return folder


def save_shots(store, pngs: list[bytes]) -> str:
    if not pngs:
        raise ValueError("No screenshots to save.")
    folder = _new_folder(store)
    for i, data in enumerate(pngs, 1):
        (folder / SHOT_GLOB.replace("*", f"{i:02d}")).write_bytes(data)
    return str(folder)


def save_text(store, text: str) -> str:
    folder = _new_folder(store)
    (folder / SELECTION_FILE).write_text(text, encoding="utf-8", newline="\n")
    return str(folder)
