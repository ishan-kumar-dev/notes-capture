"""Runs a job's steps in order, saving each result so a retry resumes at the failed step."""

from __future__ import annotations

from typing import Callable

from notes_capture.jobs.store import JobStore

# A step takes the job (with the results of earlier steps) and returns a JSON-able result.
Step = tuple[str, str, Callable[[dict], object]]  # (name, status while running, function)


class StepFailed(Exception):
    def __init__(self, step: str, cause: Exception):
        super().__init__(f"Step '{step}' failed: {cause}")
        self.step = step
        self.cause = cause


def run_steps(store: JobStore, job_id: str, steps: list[Step], done_status: str) -> dict:
    """Run every step that has no saved result yet; stop at the first failure."""
    for name, running_status, func in steps:
        job = store.get(job_id)
        if name in job["step_results"]:
            continue
        store.update(job_id, status=running_status, error=None)
        try:
            result = func(job)
        except Exception as e:
            store.update(job_id, status="failed", error=f"{name}: {e}")
            raise StepFailed(name, e) from e
        store.save_step(job_id, name, result)
    store.update(job_id, status=done_status, error=None)
    return store.get(job_id)
