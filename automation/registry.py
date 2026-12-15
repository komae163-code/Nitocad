"""Task types. An executor is a plain function  fn(ctx: TaskContext) -> TaskResult  registered under an UPPER_SNAKE name."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

TYPE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,47}$")
ENGINE_TYPES = {"APPROVAL_GATE"}          # handled by the engine itself; they have no executor
EVIDENCE_STATUSES = ("PASS", "FAIL", "UNKNOWN")


class TaskFailure(Exception):
    """Raise from an executor for a failure you understand. retryable=True means trying again could help (a busy tool,
    a timeout); retryable=False means it cannot (bad input, a constraint that cannot be met)."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        self.code, self.message, self.retryable = code, message, retryable
        super().__init__(f"{code}: {message}")


@dataclass
class TaskResult:
    outputs: dict[str, Any] = field(default_factory=dict)
    # each: {"requirement": "R1", "status": "PASS"|"FAIL"|"UNKNOWN", "detail": {...}}. A PASS needs detail.method and detail.measured.
    evidence: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class TaskContext:
    execution_id: str
    task_id: str
    owner: str
    task_type: str
    params: dict[str, Any]                      # with ${...} references already resolved
    inputs: dict[str, Any]                      # the run's inputs
    upstream: dict[str, dict[str, Any]]         # task id -> outputs, for tasks this one depends on
    project_revision: str
    attempt: int
    is_cancelled: Callable[[], bool]
    model: str | None = None                    # the AI model id the person chose for this run (None: the best their plan allows)

    def check_cancelled(self) -> None:
        if self.is_cancelled():
            raise TaskFailure("CANCELLED", "The run was cancelled.", retryable=False)


class Registry:
    def __init__(self) -> None:
        self._fns: dict[str, Callable[[TaskContext], TaskResult]] = {}
        self.not_repeatable: set[str] = set()
        self.caps: dict[str, int] = {}              # task type -> most that may run at once (heavy tools)
        self.docs: dict[str, dict[str, Any]] = {}   # task type -> what it does and takes (for the planner and the page)

    def register(self, name: str, fn: Callable[[TaskContext], TaskResult] | None = None, *, repeatable: bool = True,
                 max_concurrent: int | None = None, doc: dict[str, Any] | None = None):
        """repeatable=False for executors with outside effects (they spend credits): after a crash or a timeout the
        engine fails such a task instead of running it a second time."""
        if not TYPE_RE.match(name) or name in ENGINE_TYPES:
            raise ValueError(f"bad task type name: {name!r}")

        def _add(f: Callable[[TaskContext], TaskResult]):
            self._fns[name] = f
            if not repeatable:
                self.not_repeatable.add(name)
            if max_concurrent is not None:
                self.caps[name] = max(1, int(max_concurrent))
            if doc:
                self.docs[name] = doc
            return f
        return _add(fn) if fn is not None else _add

    def get(self, name: str) -> Callable[[TaskContext], TaskResult] | None:
        return self._fns.get(name)

    def catalogue(self) -> list[dict[str, Any]]:
        """What each task type does, takes and produces. `spendsCredits` is true for types that cannot safely run twice."""
        out = []
        for name in self.types():
            d = dict(self.docs.get(name) or {})
            out.append({"type": name, "summary": d.get("summary", ""), "params": d.get("params", {}), "outputs": d.get("outputs", ""),
                        "spendsCredits": name in self.not_repeatable, "heavy": name in self.caps, "needsApproval": name == "APPROVAL_GATE"})
        return out

    def types(self) -> list[str]:
        return sorted(set(self._fns) | ENGINE_TYPES)

    def knows(self, name: str) -> bool:
        return name in self._fns or name in ENGINE_TYPES
