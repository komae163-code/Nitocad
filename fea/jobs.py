"""
In-process background jobs for FEA runs (a solve or a topology run takes seconds to minutes).

  submit()   queue a run on a small worker pool (CPU-heavy, so FEA_MAX_CONCURRENT is small)
  get()      status, the steps reached so far, and the result or the error
  cancel()   stop it (kills the running ccx process)

Jobs live in this process's memory and are dropped after a while. That is right for one server process;
with several replicas, a job is only visible on the replica that runs it (pin the sticky session or move the
registry to the database before scaling out).
"""
from __future__ import annotations

import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from .cancel import CancelToken
from .errors import SolverCancelled, SolverTimeout, category_of, code_of

MAX_STEPS = 60
ACTIVE = ("queued", "running")


class JobLimit(Exception):
    """Too many runs queued or running (for this person, or for the server)."""


@dataclass
class Job:
    id: str
    owner: str
    kind: str
    status: str = "queued"           # queued | running | done | failed | cancelled
    steps: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: dict[str, str] | None = None
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    token: CancelToken = field(default_factory=CancelToken)
    timed_out: bool = False

    def public(self, with_result: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {"jobId": self.id, "kind": self.kind, "status": self.status, "steps": self.steps[-MAX_STEPS:],
                               "createdAt": self.created, "updatedAt": self.updated}
        if self.error:
            out["error"] = self.error
        if with_result and self.result is not None:
            out["result"] = self.result
        return out


class JobRegistry:
    def __init__(self, *, max_concurrent: int = 1, max_active_per_owner: int = 2, max_queued_total: int = 20,
                 job_max_seconds: float = 1800.0, ttl_seconds: float = 3600.0) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=max(1, max_concurrent), thread_name_prefix="nitocad-fea")
        self.max_active_per_owner = max_active_per_owner
        self.max_queued_total = max_queued_total
        self.job_max_seconds = job_max_seconds
        self.ttl_seconds = ttl_seconds

    def _reap(self) -> None:
        cutoff = time.time() - self.ttl_seconds
        for jid in [j.id for j in self._jobs.values() if j.status not in ACTIVE and j.updated < cutoff]:
            self._jobs.pop(jid, None)

    def submit(self, owner: str, kind: str, work: Callable[[CancelToken, Callable[[str], None]], dict[str, Any]]) -> Job:
        with self._lock:
            self._reap()
            active = [j for j in self._jobs.values() if j.status in ACTIVE]
            if sum(1 for j in active if j.owner == owner) >= self.max_active_per_owner:
                raise JobLimit("You already have the maximum number of analyses running. Wait for one to finish or cancel it.")
            if len(active) >= self.max_queued_total:
                raise JobLimit("The analysis queue is full. Try again in a few minutes.")
            job = Job(id=secrets.token_urlsafe(12), owner=owner, kind=kind)
            self._jobs[job.id] = job
        self._pool.submit(self._run, job, work)
        return job

    def _step(self, job: Job, message: str) -> None:
        with self._lock:
            job.steps.append({"t": time.time(), "message": message})
            del job.steps[:-MAX_STEPS]
            job.updated = time.time()

    def _run(self, job: Job, work) -> None:
        with self._lock:
            if job.status == "cancelled":
                return
            job.status = "running"
            job.updated = time.time()

        def expire() -> None:
            job.timed_out = True
            job.token.cancel()

        timer = threading.Timer(self.job_max_seconds, expire)
        timer.daemon = True
        timer.start()
        try:
            result = work(job.token, lambda m: self._step(job, m))
            with self._lock:
                job.result, job.status, job.updated = result, "done", time.time()
        except BaseException as error:  # noqa: BLE001  (a worker thread must record every failure)
            with self._lock:
                if job.timed_out and isinstance(error, SolverCancelled):
                    error = SolverTimeout("JOB_TIME_LIMIT", f"The analysis ran past its {int(self.job_max_seconds)} s limit and was stopped.")
                if isinstance(error, SolverCancelled):
                    job.status = "cancelled"
                    job.error = {"category": "cancellation", "code": code_of(error), "message": str(error)}
                else:
                    job.status = "failed"
                    job.error = {"category": category_of(error), "code": code_of(error), "message": str(error) or error.__class__.__name__}
                job.updated = time.time()
        finally:
            timer.cancel()

    def get(self, job_id: str, owner: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job if job and job.owner == owner else None

    def list_for(self, owner: str) -> list[Job]:
        with self._lock:
            return sorted((j for j in self._jobs.values() if j.owner == owner), key=lambda j: -j.created)

    def cancel(self, job_id: str, owner: str) -> Job | None:
        job = self.get(job_id, owner)
        if job is None:
            return None
        with self._lock:
            if job.status == "queued":
                job.status, job.updated = "cancelled", time.time()
                job.error = {"category": "cancellation", "code": "SOLVER_CANCELLED", "message": "Cancelled before it started."}
        job.token.cancel()
        return job
