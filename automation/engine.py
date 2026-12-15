"""
The scheduler and workers.

A dispatcher thread repeatedly: promotes tasks whose dependencies are complete, fails tasks that ran past their
timeout, and hands ready tasks to a small worker pool. Independent branches therefore run at the same time, and a task
never starts before everything it depends on has completed. Runs live in SQLite, so after a restart the engine picks
up where it stopped (see Store.requeue_interrupted).

What this engine will not do: turn a failure into a success because attempts ran out, accept a result from a worker
that lost its lease, let an executor approve a gate, or call a run "validated" because its tasks finished.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import correction
from .errors import DefinitionError, LimitError
from .registry import EVIDENCE_STATUSES, Registry, TaskContext, TaskFailure, TaskResult
from .store import Store
from .workflow import WorkflowDef, parse_definition

log = logging.getLogger("nitocad.automation")
REF = re.compile(r"^\$\{([A-Za-z0-9_.\-\[\]]+)\}$")
MAX_INPUT_BYTES = 256 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024
MAX_AUTO_REVISIONS = 5
_MISSING = object()


class RefError(Exception):
    pass


def input_roots(value: Any) -> set[str]:
    """The top-level run inputs a task's (unresolved) params read. "*" means the whole inputs object."""
    out: set[str] = set()
    if isinstance(value, str):
        m = REF.match(value)
        if m:
            parts = m.group(1).replace("[", ".").replace("]", "").split(".")
            if parts[0] == "inputs":
                out.add(parts[1] if len(parts) > 1 else "*")
    elif isinstance(value, dict):
        for v in value.values():
            out |= input_roots(v)
    elif isinstance(value, list):
        for v in value:
            out |= input_roots(v)
    return out


def _dig(value: Any, parts: list[str]) -> Any:
    for p in parts:
        if isinstance(value, dict) and p in value:
            value = value[p]
        elif isinstance(value, list) and p.isdigit() and int(p) < len(value):
            value = value[int(p)]
        else:
            return _MISSING
    return value


def resolve(value: Any, inputs: dict, upstream: dict[str, dict]) -> Any:
    """Replace whole-string references: ${inputs.a.b} and ${tasks.<id>.outputs.a.b}. A task may only read tasks it depends on."""
    if isinstance(value, str):
        m = REF.match(value)
        if not m:
            return value
        parts = m.group(1).replace("[", ".").replace("]", "").split(".")
        if parts[0] == "inputs":
            got = _dig(inputs, parts[1:])
        elif parts[0] == "tasks" and len(parts) >= 3 and parts[2] == "outputs":
            if parts[1] not in upstream:
                raise RefError(f"{value} reads task {parts[1]!r}, which is not in depends_on")
            got = _dig(upstream[parts[1]], parts[3:])
        else:
            raise RefError(f"{value} is not a valid reference")
        if got is _MISSING:
            raise RefError(f"{value} has no value")
        return got
    if isinstance(value, dict):
        return {k: resolve(v, inputs, upstream) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, inputs, upstream) for v in value]
    return value


def _size_ok(v: Any, limit: int) -> bool:
    try:
        return len(json.dumps(v, default=str)) <= limit
    except (TypeError, ValueError):
        return False


class Engine:
    def __init__(self, store: Store, registry: Registry, *, max_workers: int = 2, poll_seconds: float = 0.4,
                 max_active_per_owner: int = 3) -> None:
        self.store, self.registry = store, registry
        self.max_workers = max(1, max_workers)
        self.poll = poll_seconds
        self.max_active_per_owner = max_active_per_owner
        self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="nitocad-auto")
        self._inflight = 0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        n = self.store.requeue_interrupted(frozenset(self.registry.not_repeatable))
        if n:
            log.warning("automation: %d task(s) were running when the server stopped", n)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="nitocad-auto-dispatch", daemon=True)
        self._thread.start()

    def stop(self, wait: bool = True, drain_seconds: float = 1.5) -> None:
        """Stop dispatching, give tasks already running a moment to finish writing their result, then shut the pool.
        Anything still running after that is left as 'running' in the database; the next start() requeues or fails it."""
        self._stop.set()
        self._wake.set()
        if self._thread and wait:
            self._thread.join(timeout=5)
        if wait:
            end = time.time() + max(0.0, drain_seconds)
            while time.time() < end:
                with self._lock:
                    if self._inflight == 0:
                        break
                time.sleep(0.01)
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------ API used by the routes
    def submit(self, owner: str, definition: Any, *, inputs: dict | None = None, revision: str = "r1",
               requirements: list[dict[str, str]] | None = None, auto_correct: int | None = None, origin: str | None = None, model: str | None = None) -> str:
        wf: WorkflowDef = parse_definition(definition, self.registry)
        inputs = inputs or {}
        if not isinstance(inputs, dict) or not _size_ok(inputs, MAX_INPUT_BYTES):
            raise DefinitionError(f"inputs: a JSON object under {MAX_INPUT_BYTES // 1024} KB")
        if not isinstance(revision, str) or not re.match(r"^[A-Za-z0-9_.\-]{1,40}$", revision):
            raise DefinitionError("projectRevision: letters, digits, _ . - up to 40 characters")
        merged: dict[str, dict[str, str]] = {r["id"]: dict(r) for r in wf.requirements}
        for r in requirements or []:
            if not isinstance(r, dict) or not re.match(r"^[A-Za-z][A-Za-z0-9_.\-]{0,47}$", str(r.get("id", ""))):
                raise DefinitionError("requirements: each needs an id (letters, digits, _ . -)")
            merged[r["id"]] = {"id": r["id"], "text": str(r.get("text", ""))[:300]}
        if len(merged) > 200:
            raise DefinitionError("requirements: at most 200")
        if self.store.count_active(owner) >= self.max_active_per_owner:
            raise LimitError("You already have the maximum number of automation runs active. Wait for one to finish or cancel it.")
        policy = None
        if auto_correct is not None:
            if not isinstance(auto_correct, int) or isinstance(auto_correct, bool) or not 1 <= auto_correct <= MAX_AUTO_REVISIONS:
                raise DefinitionError(f"autoCorrect: a whole number from 1 to {MAX_AUTO_REVISIONS} (how many fixed revisions it may try)")
            if not wf.levers:
                raise DefinitionError("autoCorrect needs levers: say which inputs a fix may change, how far, and which requirement they help.")
            policy = {"auto_left": auto_correct}
        eid = self.store.create_execution(owner, wf, inputs, revision, list(merged.values()), policy=policy, origin=origin, model=model)
        self.store.tick()
        self._wake.set()
        return eid

    # ------------------------------------------------------------------ change impact and re-run
    def impact(self, owner: str, eid: str, inputs_patch: dict, revision: str | None = None) -> dict[str, Any]:
        """Which tasks a change to the run's inputs touches. Nothing is created or run."""
        return self._plan(owner, eid, inputs_patch, revision)["summary"]

    def rerun(self, owner: str, eid: str, inputs_patch: dict, *, revision: str,
              requirements: list[dict[str, str]] | None = None, origin: str | None = None, enforce_limit: bool = True) -> str:
        """Start the next revision of a run with some inputs changed. Tasks the change does not reach keep their results and
        evidence (marked as reused); everything it does reach runs again, so its evidence is missing (UNKNOWN) until it does.
        Approvals are never reused: a person approved one revision, not the next."""
        plan = self._plan(owner, eid, inputs_patch, revision)
        if enforce_limit and self.store.count_active(owner) >= self.max_active_per_owner:
            raise LimitError("You already have the maximum number of automation runs active. Wait for one to finish or cancel it.")
        src, wf = plan["src"], plan["wf"]
        left = (src.get("policy") or {}).get("auto_left")
        policy = {"auto_left": max(0, left - 1) if origin == "auto_correct" else left} if left is not None else None
        merged: dict[str, dict[str, str]] = {r["id"]: dict(r) for r in src["requirements"]}
        for r in requirements or []:
            if not isinstance(r, dict) or not re.match(r"^[A-Za-z][A-Za-z0-9_.\-]{0,47}$", str(r.get("id", ""))):
                raise DefinitionError("requirements: each needs an id (letters, digits, _ . -)")
            merged[r["id"]] = {"id": r["id"], "text": str(r.get("text", ""))[:300]}
        by_task: dict[str, list[dict]] = {}
        for e in self.store.evidence(owner, eid):
            by_task.setdefault(e["task"], []).append({"requirement": e["requirement"], "status": e["status"], "detail": e["detail"]})
        by_id = {t["id"]: t for t in src["tasks"]}
        reused = {tid: {"outputs": by_id[tid]["outputs"] or {}, "evidence": by_task.get(tid, []), "from": eid} for tid in plan["reuse"]}
        new_id = self.store.create_execution(owner, wf, plan["inputs"], revision, list(merged.values()), parent_id=eid,
                                             changed=sorted(plan["changed"]), reused=reused, policy=policy, origin=origin, model=src.get("model"))
        self.store.tick()
        self._wake.set()
        return new_id

    # ------------------------------------------------------------------ proposals for failed requirements
    def propose(self, owner: str, eid: str) -> dict[str, Any]:
        """What to change, within the limits the workflow declared, to fix the failed requirements. Changes nothing."""
        src = self.store.get_execution(owner, eid)
        wf = parse_definition(self.store.definition(owner, eid), self.registry)
        val = self.validation(owner, eid)
        out = correction.propose(src["inputs"], list(wf.levers), val["requirements"], self.store.evidence(owner, eid))
        out["suggestedRevision"] = correction.next_revision(src["project_revision"])
        out["failed"] = [r["id"] for r in val["requirements"] if r["status"] == "FAIL"]
        out["impact"], out["autoApplicable"] = None, False
        if out["changes"] and src["status"] != "running":
            try:
                out["impact"] = self.impact(owner, eid, out["inputsPatch"], out["suggestedRevision"])
                out["autoApplicable"] = not out["impact"]["rerunSpendsCredits"]
            except DefinitionError as exc:
                out["impact"] = {"error": "; ".join(exc.messages)}
        return out

    def apply_proposal(self, owner: str, eid: str, proposal_id: str, revision: str | None = None) -> str:
        """Run the next revision with a proposal's changes. The proposal is recomputed now: an id that no longer matches (the run or
        the levers changed) is refused, so a stale or made-up proposal cannot be applied."""
        p = self.propose(owner, eid)
        if not p["id"] or p["id"] != proposal_id:
            raise DefinitionError("That proposal is out of date. Ask for the current proposal and apply that one.")
        return self.rerun(owner, eid, p["inputsPatch"], revision=revision or p["suggestedRevision"], origin="proposal")

    def _auto_correct(self) -> None:
        """Runs that asked for automatic correction: when one has nothing left to run, try the next revision with the proposed fix.
        Bounded by the run's budget and the levers' limits. It never spends credits, never overrides a task that failed, and the
        approval gate is asked again for every revision, so a person still signs off the one that is kept."""
        for r in self.store.pending_auto_correct():
            eid, owner, left = r["id"], r["owner"], (r["policy"] or {}).get("auto_left", 0)
            try:
                ex = self.store.get_execution(owner, eid)
                if any(t["state"] in ("failed", "blocked") for t in ex["tasks"]):
                    self.store.mark_auto_checked(eid, "auto_correct_stopped", {"reason": "a task failed; that needs a person, not a different input"})
                    continue
                val = self.validation(owner, eid)
                if not val["requirementCounts"]["FAIL"]:
                    self.store.mark_auto_checked(eid, "auto_correct_not_needed", {})
                    continue
                if left <= 0:
                    self.store.mark_auto_checked(eid, "auto_correct_stopped", {"reason": "the revision budget is used up", "failed": [x["id"] for x in val["requirements"] if x["status"] == "FAIL"]})
                    continue
                p = self.propose(owner, eid)
                if not p["changes"]:
                    self.store.mark_auto_checked(eid, "auto_correct_stopped", {"reason": "no automatic fix is possible", "unresolved": p["unresolved"]})
                    continue
                if not p["autoApplicable"]:
                    self.store.mark_auto_checked(eid, "auto_correct_stopped", {"reason": "the fix would spend credits, which is never done automatically", "proposal": p["id"]})
                    continue
                new = self.rerun(owner, eid, p["inputsPatch"], revision=p["suggestedRevision"], origin="auto_correct", enforce_limit=False)
                self.store.supersede(owner, eid, new)
            except Exception:  # noqa: BLE001 - one run's problem must not stop the others
                log.exception("automatic correction failed for %s", eid)
                self.store.mark_auto_checked(eid, "auto_correct_stopped", {"reason": "an internal error; the run is left as it was"})

    def _plan(self, owner: str, eid: str, inputs_patch: Any, revision: str | None) -> dict[str, Any]:
        src = self.store.get_execution(owner, eid)
        if src["status"] in ("running",):
            raise DefinitionError("Wait for the run to stop, or cancel it, before starting its next revision.")
        if not isinstance(inputs_patch, dict) or not _size_ok(inputs_patch, MAX_INPUT_BYTES):
            raise DefinitionError(f"inputs: a JSON object under {MAX_INPUT_BYTES // 1024} KB")
        if revision is not None and revision == src["project_revision"]:
            raise DefinitionError(f"projectRevision: {revision!r} is the revision you are changing. Use a new one.")
        wf = parse_definition(self.store.definition(owner, eid), self.registry)
        new_inputs = {**src["inputs"], **inputs_patch}
        changed = {k for k in set(src["inputs"]) | set(new_inputs) if json.dumps(src["inputs"].get(k), sort_keys=True) != json.dumps(new_inputs.get(k), sort_keys=True)}
        if not changed:
            raise DefinitionError("Nothing changed: those inputs are the same as in the run you are changing.")
        state = {t["id"]: t["state"] for t in src["tasks"]}
        direct = {t.id for t in wf.tasks if ("*" in input_roots(t.params)) or (input_roots(t.params) & changed)}
        direct |= {tid for tid, s in state.items() if s != "completed"}          # work that never finished has to run
        direct |= {t.id for t in wf.tasks if t.type == "APPROVAL_GATE"}            # an approval does not carry to a new revision
        dependents: dict[str, list[str]] = {t.id: [] for t in wf.tasks}
        for t in wf.tasks:
            for d in t.depends_on:
                dependents[d].append(t.id)
        rerun, stack = set(), list(direct)
        while stack:
            x = stack.pop()
            if x in rerun:
                continue
            rerun.add(x)
            stack.extend(dependents[x])
        order = [t.id for t in wf.tasks]
        reuse = [t for t in order if t not in rerun]
        titles = {t.id: (t.title or t.id) for t in wf.tasks}
        types = {t.id: t.type for t in wf.tasks}
        summary = {"changedInputs": sorted(changed),
                   "rerun": [{"id": t, "title": titles[t], "type": types[t]} for t in order if t in rerun],
                   "reuse": [{"id": t, "title": titles[t], "type": types[t]} for t in reuse],
                   "rerunSpendsCredits": sorted({types[t] for t in rerun} & self.registry.not_repeatable)}
        return {"src": src, "wf": wf, "inputs": new_inputs, "changed": changed, "reuse": reuse, "summary": summary}

    def validation(self, owner: str, eid: str) -> dict[str, Any]:
        """Engineering validation, computed only from evidence. Never from task completion."""
        ex = self.store.get_execution(owner, eid)
        latest: dict[tuple[str, str], str] = {}
        for e in self.store.evidence(owner, eid):
            latest[(e["task"], e["requirement"])] = e["status"]
        rows, counts = [], {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
        for r in ex["requirements"]:
            sts = [s for (t, rid), s in latest.items() if rid == r["id"]]
            status = "UNKNOWN" if not sts else "FAIL" if "FAIL" in sts else "UNKNOWN" if "UNKNOWN" in sts else "PASS"
            counts[status] += 1
            rows.append({"id": r["id"], "text": r["text"], "status": status, "evidenceCount": len(sts)})
        task_counts: dict[str, int] = {}
        for t in ex["tasks"]:
            task_counts[t["state"]] = task_counts.get(t["state"], 0) + 1
        validated = bool(rows) and counts["PASS"] == len(rows)
        note = ("Every declared requirement has passing evidence." if validated else
                "No requirements were declared, so nothing is validated." if not rows else
                "Not validated: " + ", ".join(f"{v} {k}" for k, v in counts.items() if v and k != "PASS") + ".")
        return {"validated": validated, "note": note, "requirements": rows, "requirementCounts": counts,
                "taskCounts": task_counts, "projectRevision": ex["project_revision"]}

    # ------------------------------------------------------------------ dispatcher
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._step()
            except Exception:  # noqa: BLE001 - the dispatcher must not die
                log.exception("automation dispatcher error")
            self._wake.wait(self.poll)
            self._wake.clear()

    def _step(self) -> None:
        self.store.tick()
        self._auto_correct()
        now = time.time()
        for o in self.store.overdue(now):
            self._fail_or_retry(o["execution_id"], o["task_id"], o["lease"], o["type"], o["attempts"], o["max_attempts"],
                                "TIMEOUT", "The task ran longer than its time limit.", retryable=True)
        with self._lock:
            free = self.max_workers - self._inflight
        for claim in self.store.claim(free, dict(self.registry.caps)):
            with self._lock:
                self._inflight += 1
            self._pool.submit(self._run, claim)

    def _fail_or_retry(self, eid: str, tid: str, lease: str, ttype: str, attempt: int, max_attempts: int,
                       code: str, message: str, *, retryable: bool) -> None:
        can_retry = retryable and attempt < max_attempts and ttype not in self.registry.not_repeatable
        err: dict[str, Any] = {"code": code, "message": message[:500], "attempt": attempt}
        if retryable and not can_retry:
            err["retries_exhausted"] = attempt >= max_attempts
        retry_at = time.time() + min(60.0, 2.0 * (2 ** (attempt - 1))) if can_retry else None
        self.store.finish(eid, tid, lease, error=err, retry_at=retry_at)

    # ------------------------------------------------------------------ one attempt
    def _run(self, c: dict[str, Any]) -> None:
        eid, tid, lease = c["execution_id"], c["task_id"], c["lease"]
        try:
            upstream = self.store.upstream_outputs(eid, c["depends_on"])
            try:
                params = resolve(c["params"], c["inputs"], upstream)
            except RefError as exc:
                return self._fail_or_retry(eid, tid, lease, c["type"], c["attempt"], c["max_attempts"], "INPUT_MISSING", str(exc), retryable=False)
            fn = self.registry.get(c["type"])
            if fn is None:
                return self._fail_or_retry(eid, tid, lease, c["type"], c["attempt"], c["max_attempts"], "NO_EXECUTOR",
                                           f"No executor is installed for {c['type']}.", retryable=False)
            ctx = TaskContext(execution_id=eid, task_id=tid, owner=c["owner"], task_type=c["type"], params=params, inputs=c["inputs"],
                              upstream=upstream, project_revision=c["revision"], attempt=c["attempt"],
                              is_cancelled=lambda: self.store.is_cancelled(eid), model=c.get("model"))
            try:
                res = fn(ctx)
            except TaskFailure as f:
                return self._fail_or_retry(eid, tid, lease, c["type"], c["attempt"], c["max_attempts"], f.code, f.message, retryable=f.retryable)
            except Exception as exc:  # noqa: BLE001
                log.exception("automation task %s/%s crashed", eid, tid)
                return self._fail_or_retry(eid, tid, lease, c["type"], c["attempt"], c["max_attempts"], "INTERNAL",
                                           f"{type(exc).__name__}: {str(exc)[:200]}", retryable=True)
            bad = self._check_result(eid, res)
            if bad:
                return self._fail_or_retry(eid, tid, lease, c["type"], c["attempt"], c["max_attempts"], "BAD_RESULT", bad, retryable=False)
            self.store.finish(eid, tid, lease, outputs=res.outputs, evidence=res.evidence)
        finally:
            with self._lock:
                self._inflight -= 1
            self._wake.set()

    def _check_result(self, eid: str, res: Any) -> str | None:
        """An executor's result is data, not truth: check its shape before it can become project state."""
        if not isinstance(res, TaskResult) or not isinstance(res.outputs, dict):
            return "The executor did not return a TaskResult."
        if not _size_ok(res.outputs, MAX_OUTPUT_BYTES):
            return f"The task output is larger than {MAX_OUTPUT_BYTES // 1024} KB or is not JSON."
        declared = self.store.requirement_ids(eid)
        for i, ev in enumerate(res.evidence or []):
            if not isinstance(ev, dict) or ev.get("status") not in EVIDENCE_STATUSES:
                return f"evidence[{i}]: status must be PASS, FAIL or UNKNOWN"
            if ev.get("requirement") not in declared:
                return f"evidence[{i}]: requirement {ev.get('requirement')!r} was not declared for this run"
            d = ev.get("detail", {})
            if not isinstance(d, dict) or not _size_ok(d, 64 * 1024):
                return f"evidence[{i}]: detail must be a small JSON object"
            if ev["status"] == "PASS" and not (d.get("method") and "measured" in d):
                return f"evidence[{i}]: a PASS needs detail.method and detail.measured (what was checked, and the value found)"
        return None
