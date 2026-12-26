"""SQLite job store: one row per capture, with every finished step's result saved."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from notes_capture.config import settings

COLUMNS = ("id", "created_at", "capture_type", "source_ref", "vault", "template", "instructions",
           "status", "step_results", "target_note", "backup_path", "error")

SETTLED = ("awaiting_review", "kept", "filed", "discarded", "failed")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    capture_type TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    vault TEXT NOT NULL,
    template TEXT NOT NULL,
    instructions TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    step_results TEXT NOT NULL DEFAULT '{}',
    target_note TEXT,
    backup_path TEXT,
    error TEXT
)"""


class JobStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or settings.jobs_db_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(_SCHEMA)

    @contextmanager
    def _connect(self):
        """One connection per operation: commit on success, always close (Windows keeps open files locked)."""
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, capture_type: str, source_ref: str, vault: str, template: str, instructions: str = "") -> dict:
        job = {"id": uuid.uuid4().hex[:8], "created_at": datetime.now().isoformat(timespec="seconds"),
               "capture_type": capture_type, "source_ref": source_ref, "vault": vault, "template": template,
               "instructions": instructions, "status": "captured", "step_results": {},
               "target_note": None, "backup_path": None, "error": None}
        with self._connect() as db:
            db.execute(f"INSERT INTO jobs ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                       [json.dumps(job[c]) if c == "step_results" else job[c] for c in COLUMNS])
        return job

    def get(self, job_id: str) -> dict:
        with self._connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"No job with id '{job_id}'.")
        job = dict(row)
        job["step_results"] = json.loads(job["step_results"])
        return job

    def update(self, job_id: str, **fields) -> None:
        unknown = set(fields) - set(COLUMNS[1:])
        if unknown:
            raise ValueError(f"Unknown job fields: {sorted(unknown)}")
        if "step_results" in fields:
            fields["step_results"] = json.dumps(fields["step_results"], ensure_ascii=False)
        with self._connect() as db:
            db.execute(f"UPDATE jobs SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                       [*fields.values(), job_id])

    def save_step(self, job_id: str, step: str, result) -> None:
        results = self.get(job_id)["step_results"]
        results[step] = result
        self.update(job_id, step_results=results)

    def unfinished(self) -> list[dict]:
        """Jobs that were captured but neither finished nor failed, oldest first."""
        with self._connect() as db:
            rows = db.execute(f"SELECT id, status FROM jobs WHERE status NOT IN ({', '.join('?' * len(SETTLED))}) "
                              "ORDER BY created_at, rowid", SETTLED).fetchall()
        return [dict(r) for r in rows]

    def with_status(self, status: str) -> list[dict]:
        """Oldest first."""
        with self._connect() as db:
            rows = db.execute("SELECT id, status FROM jobs WHERE status = ? ORDER BY created_at, rowid",
                              (status,)).fetchall()
        return [dict(r) for r in rows]

    def inbox(self) -> list[dict]:
        """Everything not yet filed or discarded, newest first, with its title once there is one."""
        with self._connect() as db:
            rows = db.execute("SELECT id, created_at, capture_type, source_ref, vault, status, error, "
                              "json_extract(step_results, '$.verify.summary.title') AS title FROM jobs "
                              "WHERE status NOT IN ('filed', 'discarded') ORDER BY created_at DESC, rowid DESC").fetchall()
        return [dict(r) for r in rows]

    def sources(self) -> list[dict]:
        with self._connect() as db:
            return [dict(r) for r in db.execute("SELECT id, status, source_ref FROM jobs").fetchall()]

    def recent(self, limit: int = 20) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT id, created_at, capture_type, source_ref, vault, status, target_note, error "
                              "FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
