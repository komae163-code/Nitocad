"""A cancel flag that travels with one run (no process-wide signal handlers: this runs inside a web server)."""
from __future__ import annotations

import threading

from .errors import SolverCancelled


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._child = None  # the running ccx subprocess, so cancel() can stop it at once

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            child = self._child
        if child is not None and child.poll() is None:
            from .calculix import terminate_process_group
            terminate_process_group(child)

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise SolverCancelled("SOLVER_CANCELLED", "The analysis was cancelled.")

    def attach(self, child) -> None:
        with self._lock:
            self._child = child

    def detach(self) -> None:
        with self._lock:
            self._child = None

