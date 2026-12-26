"""Moves the data from the project folder (settings.json and state/) to its own folder, once.

The data is copied to a side folder, checked, and only then renamed into place, so half-copied data is never used.
The old files stay as a backup. To go back, rename the new folder: the project folder is then used again.
"""

from __future__ import annotations

import ctypes
import json
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from notes_capture.vault import ops

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.OpenMutexW.restype = ctypes.c_void_p
_kernel.CloseHandle.argtypes = [ctypes.c_void_p]
NOT_COPIED = ("locks", "ops.lock", "jobs.db*")  # the database has its own copy step


def app_running() -> bool:
    handle = _kernel.OpenMutexW(0x100000, False, f"Local\\{ops.INSTANCE}App")  # SYNCHRONIZE
    if handle:
        _kernel.CloseHandle(handle)
    return bool(handle)


def move_data() -> dict:
    """Copy, check and switch. Does nothing if the data has already moved or there is none to move."""
    if not ops.uses_old_data():
        return {"moved": False, "folder": str(ops.data_file("settings.json").parent)}
    old_state, new = ops.ROOT / "state", ops.HOME_DATA
    side = new.with_name(new.name + ".partial")
    if side.exists():  # an earlier attempt that never finished
        shutil.rmtree(side)
    with ops.exclusive():
        if old_state.is_dir():
            shutil.copytree(old_state, side, ignore=shutil.ignore_patterns(*NOT_COPIED))
        side.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ops.ROOT / "settings.json", side)
        jobs = _copy_jobs(old_state / "jobs.db", side / "jobs.db", old_state / "captures", new / "captures")
        _check(old_state, side)
        ops.save_json(side / ops.MOVED_MARKER, {"from": str(ops.ROOT), "time": datetime.now().isoformat(timespec="seconds")})
    side.rename(new)
    return {"moved": True, "folder": str(new), "captures": jobs, "backup": [str(ops.ROOT / "settings.json"), str(old_state)]}


def _copy_jobs(source: Path, target: Path, old: Path, new: Path) -> int:
    """Copy the database, pointing saved paths at the new captures folder."""
    if not source.is_file():
        return 0

    def moved(value):
        if isinstance(value, dict):
            return {k: moved(v) for k, v in value.items()}
        if isinstance(value, list):
            return [moved(v) for v in value]
        if isinstance(value, str) and value.lower().startswith(str(old).lower() + "\\"):
            return str(new) + value[len(str(old)):]
        return value
    with closing(sqlite3.connect(source)) as a, closing(sqlite3.connect(target)) as b:
        a.backup(b)
        rows = b.execute("SELECT id, source_ref, step_results FROM jobs").fetchall()
        for job_id, ref, steps in rows:
            b.execute("UPDATE jobs SET source_ref = ?, step_results = ? WHERE id = ?",
                      (moved(ref), json.dumps(moved(json.loads(steps)), ensure_ascii=False), job_id))
        b.commit()
        if a.execute("SELECT id, status, vault FROM jobs ORDER BY id").fetchall() != \
                b.execute("SELECT id, status, vault FROM jobs ORDER BY id").fetchall():
            raise ops.OpsError("Moving the data failed: the list of captures doesn't match. Nothing was changed.")
    return len(rows)


def _check(old_state: Path, side: Path) -> None:
    pairs = [(ops.ROOT / "settings.json", side / "settings.json")]
    for path in old_state.rglob("*") if old_state.is_dir() else ():
        rel = path.relative_to(old_state)
        if path.is_file() and rel.parts[0] not in ("locks", "logs", "ops.lock") and not rel.parts[0].startswith("jobs.db"):
            pairs.append((path, side / rel))
    for a, b in pairs:
        if not b.is_file() or ops.file_hash(a) != ops.file_hash(b):
            raise ops.OpsError(f"Moving the data failed: {a.name} wasn't copied correctly. Nothing was changed.")
