"""Deletes the original screenshots and video frames of filed and discarded captures after a few days.

Only state/captures is touched, never a vault. Anything waiting, failed or in progress keeps its files.
The days count from when a capture is first seen filed or discarded, and start again if it is reopened.
"""

from __future__ import annotations

import logging
import shutil
import threading
from datetime import datetime, timedelta
from pathlib import Path

from notes_capture.config import settings
from notes_capture.jobs.lock import JobBusy, job_lock
from notes_capture.vault import ops

log = logging.getLogger(__name__)
DONE = ("filed", "discarded")
HOURS_BETWEEN = 12


def _folders(captures: Path, job: dict) -> list[Path]:
    """This job's own folders in state/captures. A file the user pointed at elsewhere is never included."""
    found = [captures / job["id"]]
    source = Path(job["source_ref"])
    if source.name.startswith("raw-") and source.parent == captures:
        found.append(source)
    return [f for f in found if f.is_dir()]


def clean(store, now: datetime | None = None) -> list[str]:
    """Delete what is due and return the names of the deleted folders."""
    days = settings.retention_days()
    captures = store.path.parent / "captures"
    if not days or not captures.is_dir():
        return []
    now, seen_path, deleted = now or datetime.now(), store.path.parent / "cleanup.json", []
    jobs = store.sources()
    in_use = {j["source_ref"] for j in jobs if j["status"] not in DONE}
    before = ops.load_json(seen_path, {})
    seen = {j["id"]: before.get(j["id"], now.isoformat(timespec="seconds")) for j in jobs
            if j["status"] in DONE and _folders(captures, j)}
    for job in jobs:
        if job["id"] not in seen or now - datetime.fromisoformat(seen[job["id"]]) < timedelta(days=days):
            continue
        try:
            with job_lock(store, job["id"]):
                if store.get(job["id"])["status"] not in DONE:  # undone a moment ago
                    continue
                for folder in _folders(captures, job):
                    if str(folder) not in in_use:
                        shutil.rmtree(folder)
                        deleted.append(folder.name)
        except (JobBusy, OSError) as e:
            log.warning("Couldn't clean up capture %s: %s", job["id"], e)
    ops.save_json(seen_path, seen)
    return deleted


class Cleaner(threading.Thread):
    """Cleans up at start and twice a day while the app is open."""

    def __init__(self, store):
        super().__init__(name="cleanup", daemon=True)
        self.store, self._stop_now = store, threading.Event()

    def stop(self) -> None:
        self._stop_now.set()

    def run(self) -> None:
        while True:
            try:
                deleted = clean(self.store)
                if deleted:
                    log.info("Deleted old raw captures: %s", ", ".join(deleted))
            except Exception:
                log.exception("Clean-up failed")
            if self._stop_now.wait(HOURS_BETWEEN * 3600):
                return
