"""Background STBatch jobs.

A solve can take longer than an MCP client waits for a tool call (a laptop
client gave up after 140 s). Tools that launch STBatch therefore run the work
in a background thread, wait up to ``wait_s`` and either return the result or
``status: "running"`` with a ``job_id``; :func:`wait` continues from there.

Only one STBatch job runs at a time: two runs in one folder overwrite each
other's files, and STRAP models share ZZMODEL.DIR.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .stbatch import list_processes


@dataclass
class Job:
    id: str
    kind: str
    started: float
    done: threading.Event = field(default_factory=threading.Event)
    result: dict | None = None


_JOBS: dict[str, Job] = {}
_LOCK = threading.Lock()
_COUNTER = itertools.count(1)


def active() -> Job | None:
    return next((j for j in _JOBS.values() if not j.done.is_set()), None)


def get(job_id: str | None) -> Job | None:
    """The job with this id, or the latest one when ``job_id`` is empty."""
    if job_id:
        return _JOBS.get(job_id)
    return next(reversed(_JOBS.values()), None) if _JOBS else None


def submit(kind: str, work: Callable[[], dict]) -> Job | dict:
    """Start ``work`` in the background; a refusal dict if a job is running."""
    with _LOCK:
        busy = active()
        if busy:
            return {"ok": False, "status": "busy", "job_id": busy.id, "kind": busy.kind,
                    "error": f"STBatch job {busy.id} ({busy.kind}) is still running; wait for "
                             "it with strap_job_status before starting another run."}
        job = Job(f"job{next(_COUNTER)}", kind, time.monotonic())
        _JOBS[job.id] = job

    def run() -> None:
        try:
            job.result = work()
        except Exception as exc:                      # reported, never raised in a thread
            job.result = {"ok": False, "status": "error",
                          "error": f"{type(exc).__name__}: {exc}"}
        finally:
            job.done.set()

    threading.Thread(target=run, name=f"strap-{job.id}", daemon=True).start()
    return job


def wait(job: Job, wait_s: float) -> dict:
    """The job's result if it finishes within ``wait_s``, else a progress note."""
    if job.done.wait(max(0.0, float(wait_s))):
        return {**(job.result or {}), "job_id": job.id}
    return {
        "ok": False,
        "status": "running",
        "job_id": job.id,
        "kind": job.kind,
        "elapsed_s": round(time.monotonic() - job.started, 1),
        "strap_processes": sorted({name for name, _ in list_processes().values()}),
        "next": f"call strap_job_status(job_id='{job.id}') to keep waiting; the run "
                "continues in the background",
    }


def launch(kind: str, work: Callable[[], dict], wait_s: float) -> dict:
    job = submit(kind, work)
    return job if isinstance(job, dict) else wait(job, wait_s)
