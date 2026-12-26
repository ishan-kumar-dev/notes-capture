"""Runs captures one at a time on a background thread."""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable

from notes_capture import pipeline
from notes_capture.jobs.lock import JobBusy
from notes_capture.jobs.runner import StepFailed
from notes_capture.jobs.store import JobStore

log = logging.getLogger(__name__)


class Worker(threading.Thread):
    """`on_done(job)` is called after each job, whether it is ready for review or failed."""

    def __init__(self, store: JobStore, make_client: Callable, on_done: Callable[[dict], None]):
        super().__init__(name="capture-worker", daemon=True)  # quitting never waits minutes for Claude
        self.store, self.make_client, self.on_done = store, make_client, on_done
        self._queue: queue.Queue = queue.Queue()

    def submit(self, job_id: str) -> None:
        self._queue.put(job_id)

    def recover(self) -> None:
        """Queue jobs a crash or restart interrupted. Failed jobs wait for a manual retry."""
        for job in self.store.unfinished():
            self.submit(job["id"])

    def stop(self) -> None:
        self._queue.put(None)

    def run(self) -> None:
        while (job_id := self._queue.get()) is not None:
            try:
                pipeline.resume(self.store, self.make_client(), job_id)
            except JobBusy as e:
                log.info("%s", e)
                continue
            except StepFailed as e:
                log.warning("Job %s: %s", job_id, e)
            except Exception as e:  # e.g. Claude Code isn't installed: the app must keep running
                log.exception("Job %s failed", job_id)
                self.store.update(job_id, status="failed", error=str(e))
            try:
                self.on_done(self.store.get(job_id))
            except Exception:
                log.exception("Couldn't report job %s", job_id)
