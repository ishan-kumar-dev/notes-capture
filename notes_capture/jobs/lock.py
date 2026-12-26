"""A per-job lock shared by the app and the command line. Windows releases it if the process dies."""

from __future__ import annotations

import msvcrt
from contextlib import contextmanager


class JobBusy(Exception):
    pass


@contextmanager
def job_lock(store, job_id: str):
    folder = store.path.parent / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f"{job_id}.lock", "a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as e:
            raise JobBusy(f"Job {job_id} is already being processed.") from e
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
