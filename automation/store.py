"""
SQLite persistence for automation runs. One file, WAL mode, one short connection per operation, one process-wide
write lock (this is a single-process service; with several replicas move this to Postgres first).

Append-only: `events` (the audit log) and `evidence` cannot be updated or deleted; SQL triggers refuse it.
Every state change of a task is a single transaction, and a result is only accepted from the worker that holds the
task's lease, so a late or duplicate result (after a timeout, a cancel or a restart) is ignored and logged.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

from .errors import NotFound
from .workflow import WorkflowDef

ACTIVE_TASK = ("pending", "ready", "running", "waiting_approval")
DEAD_TASK = ("failed", "cancelled", "blocked")

SCHEMA = """
CREATE TABLE IF NOT EXISTS executions(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, workflow_id TEXT NOT NULL, workflow_version INTEGER NOT NULL,
  name TEXT NOT NULL, status TEXT NOT NULL, project_revision TEXT NOT NULL, inputs TEXT NOT NULL,
  requirements TEXT NOT NULL, definition TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, updated REAL NOT NULL, finished REAL, parent_id TEXT, changed TEXT, policy TEXT, superseded_by TEXT, auto_checked INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_exec_owner ON executions(owner, created DESC);
CREATE INDEX IF NOT EXISTS ix_exec_status ON executions(status);
CREATE TABLE IF NOT EXISTS tasks(
  execution_id TEXT NOT NULL REFERENCES executions(id), task_id TEXT NOT NULL, type TEXT NOT NULL, title TEXT NOT NULL,
  state TEXT NOT NULL, depends_on TEXT NOT NULL, params TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL, timeout_seconds INTEGER NOT NULL, not_before REAL NOT NULL DEFAULT 0, lease TEXT,
  outputs TEXT, error TEXT, started REAL, finished REAL, updated REAL NOT NULL, position INTEGER NOT NULL, reused_from TEXT,
  PRIMARY KEY(execution_id, task_id));
CREATE INDEX IF NOT EXISTS ix_task_state ON tasks(state);
CREATE TABLE IF NOT EXISTS evidence(
  id INTEGER PRIMARY KEY AUTOINCREMENT, execution_id TEXT NOT NULL, task_id TEXT NOT NULL, requirement TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('PASS','FAIL','UNKNOWN')), detail TEXT NOT NULL, project_revision TEXT NOT NULL,
  created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_ev_exec ON evidence(execution_id, id);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, execution_id TEXT NOT NULL, task_id TEXT, kind TEXT NOT NULL,
  detail TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_ev2_exec ON events(execution_id, id);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS evidence_no_update BEFORE UPDATE ON evidence BEGIN SELECT RAISE(ABORT,'evidence is append-only'); END;
CREATE TRIGGER IF NOT EXISTS evidence_no_delete BEFORE DELETE ON evidence BEGIN SELECT RAISE(ABORT,'evidence is append-only'); END;
"""


def _j(v: Any) -> str:
    return json.dumps(v, separators=(",", ":"), sort_keys=True, default=str)


def _l(s: str | None) -> Any:
    return None if s is None else json.loads(s)


class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self._wlock = threading.RLock()
        with self._conn() as c:
            c.executescript(SCHEMA)
            for table, col, ddl in (("executions", "parent_id", "TEXT"), ("executions", "changed", "TEXT"), ("tasks", "reused_from", "TEXT"),
                                     ("executions", "policy", "TEXT"), ("executions", "superseded_by", "TEXT"), ("executions", "auto_checked", "INTEGER NOT NULL DEFAULT 0"), ("executions", "model", "TEXT")):
                if col not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    # ------------------------------------------------------------------ plumbing
    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=30000")
            yield c
        finally:
            c.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._wlock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    @staticmethod
    def _event(c: sqlite3.Connection, execution_id: str, task_id: str | None, kind: str, detail: dict | None = None) -> None:
        c.execute("INSERT INTO events(execution_id,task_id,kind,detail,created) VALUES(?,?,?,?,?)",
                  (execution_id, task_id, kind, _j(detail or {}), time.time()))

    # ------------------------------------------------------------------ create
    def create_execution(self, owner: str, wf: WorkflowDef, inputs: dict, revision: str,
                         requirements: list[dict[str, str]], *, parent_id: str | None = None,
                         changed: list[str] | None = None, reused: dict[str, dict[str, Any]] | None = None,
                         policy: dict[str, Any] | None = None, origin: str | None = None, model: str | None = None) -> str:
        """`model` is the AI model the person chose for the build steps that write code (None: the strongest their plan allows).
        `reused` maps task id -> {"outputs", "evidence", "from"}: results carried over from an earlier revision of this
        run because nothing they depend on changed. They start out completed, and their evidence is copied (marked)."""
        eid = secrets.token_urlsafe(12)
        now = time.time()
        reused = reused or {}
        with self._tx() as c:
            c.execute("INSERT INTO executions(id,owner,workflow_id,workflow_version,name,status,project_revision,inputs,"
                      "requirements,definition,created,updated,parent_id,changed,policy,model) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (eid, owner, wf.id, wf.version, wf.name, "running", revision, _j(inputs), _j(requirements),
                       _j(wf.to_dict()), now, now, parent_id, _j(changed) if changed is not None else None,
                       _j(policy) if policy else None, model))
            for i, t in enumerate(wf.tasks):
                r = reused.get(t.id)
                c.execute("INSERT INTO tasks(execution_id,task_id,type,title,state,depends_on,params,max_attempts,"
                          "timeout_seconds,updated,position,outputs,finished,reused_from) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (eid, t.id, t.type, t.title, "completed" if r else "pending", _j(list(t.depends_on)), _j(t.params),
                           t.max_attempts, t.timeout_seconds, now, i, _j(r["outputs"]) if r else None, now if r else None,
                           r["from"] if r else None))
                if r:
                    for ev in r.get("evidence", []):
                        c.execute("INSERT INTO evidence(execution_id,task_id,requirement,status,detail,project_revision,created) "
                                  "VALUES(?,?,?,?,?,?,?)", (eid, t.id, ev["requirement"], ev["status"],
                                                            _j({**ev.get("detail", {}), "reused_from": r["from"]}), revision, now))
                    self._event(c, eid, t.id, "task_reused", {"from": r["from"]})
            self._event(c, eid, None, "execution_created", {"workflow": wf.id, "version": wf.version, "revision": revision,
                                                             "parent": parent_id, "changed_inputs": changed, "reused": sorted(reused), "origin": origin})
        return eid

    def definition(self, owner: str, eid: str) -> dict[str, Any]:
        with self._conn() as c:
            r = c.execute("SELECT definition FROM executions WHERE id=? AND owner=?", (eid, owner)).fetchone()
        if r is None:
            raise NotFound("No such run.")
        return _l(r["definition"])

    # ------------------------------------------------------------------ state machine
    def promote(self, c: sqlite3.Connection, eid: str) -> None:
        """pending -> ready / waiting_approval / blocked, until nothing more changes."""
        now = time.time()
        while True:
            rows = c.execute("SELECT task_id,type,depends_on,state FROM tasks WHERE execution_id=?", (eid,)).fetchall()
            state = {r["task_id"]: r["state"] for r in rows}
            changed = False
            for r in rows:
                if r["state"] != "pending":
                    continue
                deps = _l(r["depends_on"])
                if any(state[d] in DEAD_TASK for d in deps):
                    new = "blocked"
                elif all(state[d] == "completed" for d in deps):
                    new = "waiting_approval" if r["type"] == "APPROVAL_GATE" else "ready"
                else:
                    continue
                c.execute("UPDATE tasks SET state=?, updated=? WHERE execution_id=? AND task_id=?", (new, now, eid, r["task_id"]))
                self._event(c, eid, r["task_id"], "task_" + new, {})
                state[r["task_id"]] = new
                changed = True
            if not changed:
                return

    def settle(self, c: sqlite3.Connection, eid: str) -> None:
        """Recompute the run's status from its tasks."""
        ex = c.execute("SELECT status,cancel_requested FROM executions WHERE id=?", (eid,)).fetchone()
        if ex is None or ex["status"] in ("completed", "failed", "cancelled"):
            return
        counts = {r["state"]: r["n"] for r in c.execute("SELECT state,COUNT(*) n FROM tasks WHERE execution_id=? GROUP BY state", (eid,))}
        busy = sum(counts.get(s, 0) for s in ("pending", "ready", "running"))
        waiting = counts.get("waiting_approval", 0)
        now = time.time()
        if busy == 0 and waiting == 0:
            if ex["cancel_requested"]:
                status = "cancelled"
            elif counts.get("failed", 0) or counts.get("blocked", 0) or counts.get("cancelled", 0):
                status = "failed"
            else:
                status = "completed"
            c.execute("UPDATE executions SET status=?, updated=?, finished=? WHERE id=?", (status, now, now, eid))
            self._event(c, eid, None, "execution_" + status, {k: v for k, v in counts.items()})
        else:
            no_work = counts.get("ready", 0) + counts.get("running", 0) == 0
            status = "waiting" if (waiting and no_work) else "running"
            if status != ex["status"]:
                c.execute("UPDATE executions SET status=?, updated=? WHERE id=?", (status, now, eid))

    def tick(self) -> None:
        """Promote and settle every unfinished run."""
        with self._tx() as c:
            for r in c.execute("SELECT id FROM executions WHERE status IN ('running','waiting') AND cancel_requested=0").fetchall():
                self.promote(c, r["id"])
                self.settle(c, r["id"])

    def claim(self, limit: int, caps: dict[str, int] | None = None) -> list[dict[str, Any]]:
        """Atomically move up to `limit` ready tasks to running and hand them to the caller, each with its own lease.
        `caps` limits how many tasks of a type run at once across all runs (CPU-heavy tools such as the FEA solver)."""
        if limit <= 0:
            return []
        now = time.time()
        caps = caps or {}
        out: list[dict[str, Any]] = []
        with self._tx() as c:
            running = {r["type"]: r["n"] for r in c.execute("SELECT type,COUNT(*) n FROM tasks WHERE state='running' GROUP BY type")}
            rows = c.execute(
                "SELECT t.*, e.owner, e.inputs, e.project_revision, e.model FROM tasks t JOIN executions e ON e.id=t.execution_id "
                "WHERE t.state='ready' AND t.not_before<=? AND e.cancel_requested=0 AND e.status IN ('running','waiting') "
                "ORDER BY e.created, t.position LIMIT ?", (now, max(limit * 20, 50))).fetchall()
            for r in rows:
                if len(out) >= limit:
                    break
                cap = caps.get(r["type"])
                if cap is not None and running.get(r["type"], 0) >= cap:
                    continue
                running[r["type"]] = running.get(r["type"], 0) + 1
                lease = secrets.token_hex(8)
                c.execute("UPDATE tasks SET state='running', attempts=attempts+1, lease=?, started=?, updated=? "
                          "WHERE execution_id=? AND task_id=?", (lease, now, now, r["execution_id"], r["task_id"]))
                self._event(c, r["execution_id"], r["task_id"], "task_started", {"attempt": r["attempts"] + 1})
                out.append({"execution_id": r["execution_id"], "task_id": r["task_id"], "type": r["type"], "owner": r["owner"],
                            "params": _l(r["params"]), "inputs": _l(r["inputs"]), "depends_on": _l(r["depends_on"]),
                            "revision": r["project_revision"], "attempt": r["attempts"] + 1, "max_attempts": r["max_attempts"], "lease": lease,
                            "timeout_seconds": r["timeout_seconds"], "model": r["model"]})
        return out

    def upstream_outputs(self, eid: str, deps: list[str]) -> dict[str, dict[str, Any]]:
        if not deps:
            return {}
        with self._conn() as c:
            q = ",".join("?" * len(deps))
            return {r["task_id"]: _l(r["outputs"]) or {} for r in
                    c.execute(f"SELECT task_id,outputs FROM tasks WHERE execution_id=? AND task_id IN ({q})", (eid, *deps))}

    def is_cancelled(self, eid: str) -> bool:
        with self._conn() as c:
            r = c.execute("SELECT cancel_requested FROM executions WHERE id=?", (eid,)).fetchone()
        return bool(r and r["cancel_requested"])

    def finish(self, eid: str, task_id: str, lease: str, *, outputs: dict | None = None, evidence: list[dict] | None = None,
               error: dict | None = None, retry_at: float | None = None) -> bool:
        """Record the outcome of one attempt. Returns False (and logs it) if this worker no longer holds the lease."""
        now = time.time()
        with self._tx() as c:
            t = c.execute("SELECT state,lease FROM tasks WHERE execution_id=? AND task_id=?", (eid, task_id)).fetchone()
            if t is None or t["state"] != "running" or t["lease"] != lease:
                self._event(c, eid, task_id, "stale_result_ignored", {})
                return False
            if error is None:
                c.execute("UPDATE tasks SET state='completed', outputs=?, error=NULL, lease=NULL, finished=?, updated=? "
                          "WHERE execution_id=? AND task_id=?", (_j(outputs or {}), now, now, eid, task_id))
                rev = c.execute("SELECT project_revision FROM executions WHERE id=?", (eid,)).fetchone()["project_revision"]
                for ev in evidence or []:
                    c.execute("INSERT INTO evidence(execution_id,task_id,requirement,status,detail,project_revision,created) "
                              "VALUES(?,?,?,?,?,?,?)", (eid, task_id, ev["requirement"], ev["status"], _j(ev.get("detail", {})), rev, now))
                self._event(c, eid, task_id, "task_completed", {"evidence": len(evidence or [])})
            elif retry_at is not None:
                c.execute("UPDATE tasks SET state='ready', error=?, lease=NULL, not_before=?, updated=? WHERE execution_id=? AND task_id=?",
                          (_j(error), retry_at, now, eid, task_id))
                self._event(c, eid, task_id, "task_retry_scheduled", error)
            else:
                c.execute("UPDATE tasks SET state='failed', error=?, lease=NULL, finished=?, updated=? WHERE execution_id=? AND task_id=?",
                          (_j(error), now, now, eid, task_id))
                self._event(c, eid, task_id, "task_failed", error)
            self.promote(c, eid)
            self.settle(c, eid)
        return True

    def requeue_interrupted(self, not_repeatable: frozenset[str] = frozenset()) -> int:
        """At start-up: whatever was running when the process stopped is unfinished. Retry it if attempts remain, else fail it.
        Task types in `not_repeatable` (they spend credits or have outside effects) are failed, never run a second time."""
        now = time.time()
        n = 0
        with self._tx() as c:
            for r in c.execute("SELECT execution_id,task_id,type,attempts,max_attempts FROM tasks WHERE state='running'").fetchall():
                n += 1
                if r["attempts"] < r["max_attempts"] and r["type"] not in not_repeatable:
                    c.execute("UPDATE tasks SET state='ready', lease=NULL, updated=? WHERE execution_id=? AND task_id=?",
                              (now, r["execution_id"], r["task_id"]))
                    self._event(c, r["execution_id"], r["task_id"], "interrupted_requeued", {"attempts": r["attempts"]})
                else:
                    err = {"code": "INTERRUPTED", "message": "The server stopped while this task was running and no attempts remain.",
                           "retries_exhausted": True}
                    c.execute("UPDATE tasks SET state='failed', error=?, lease=NULL, finished=?, updated=? WHERE execution_id=? AND task_id=?",
                              (_j(err), now, now, r["execution_id"], r["task_id"]))
                    self._event(c, r["execution_id"], r["task_id"], "task_failed", err)
            for r in c.execute("SELECT id FROM executions WHERE status IN ('running','waiting')").fetchall():
                self.promote(c, r["id"])
                self.settle(c, r["id"])
        return n

    def overdue(self, now: float) -> list[dict[str, Any]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT execution_id,task_id,type,lease,attempts,max_attempts FROM tasks "
                "WHERE state='running' AND started IS NOT NULL AND started + timeout_seconds < ?", (now,))]

    # ------------------------------------------------------------------ people-facing actions
    def cancel(self, owner: str, eid: str) -> None:
        now = time.time()
        with self._tx() as c:
            ex = c.execute("SELECT status FROM executions WHERE id=? AND owner=?", (eid, owner)).fetchone()
            if ex is None:
                raise NotFound("No such run.")
            if ex["status"] in ("completed", "failed", "cancelled"):
                return
            c.execute("UPDATE executions SET cancel_requested=1, updated=? WHERE id=?", (now, eid))
            c.execute("UPDATE tasks SET state='cancelled', lease=NULL, finished=?, updated=? WHERE execution_id=? "
                      "AND state IN ('pending','ready','running','waiting_approval')", (now, now, eid))
            self._event(c, eid, None, "cancel_requested", {})
            self.settle(c, eid)

    def decide(self, owner: str, eid: str, task_id: str, approve: bool, note: str) -> None:
        """A person approves or rejects a gate. Only the run's owner can; agents and executors have no path to this."""
        now = time.time()
        with self._tx() as c:
            r = c.execute("SELECT t.state, t.type FROM tasks t JOIN executions e ON e.id=t.execution_id "
                          "WHERE t.execution_id=? AND t.task_id=? AND e.owner=?", (eid, task_id, owner)).fetchone()
            if r is None:
                raise NotFound("No such task.")
            if r["type"] != "APPROVAL_GATE" or r["state"] != "waiting_approval":
                raise NotFound("That task is not waiting for approval.")
            decision = {"decision": "approved" if approve else "rejected", "by": owner, "note": note[:500], "at": now}
            if approve:
                c.execute("UPDATE tasks SET state='completed', outputs=?, finished=?, updated=? WHERE execution_id=? AND task_id=?",
                          (_j(decision), now, now, eid, task_id))
            else:
                err = {"code": "REJECTED", "message": "A person rejected this gate.", **decision}
                c.execute("UPDATE tasks SET state='failed', error=?, finished=?, updated=? WHERE execution_id=? AND task_id=?",
                          (_j(err), now, now, eid, task_id))
            self._event(c, eid, task_id, "approval_" + decision["decision"], decision)
            self.promote(c, eid)
            self.settle(c, eid)

    # ------------------------------------------------------------------ reads (always scoped to the owner)
    def count_active(self, owner: str) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) n FROM executions WHERE owner=? AND status IN ('running','waiting')", (owner,)).fetchone()["n"]

    def list_executions(self, owner: str, limit: int = 30) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT id,workflow_id,workflow_version,name,status,project_revision,created,updated,finished "
                             "FROM executions WHERE owner=? ORDER BY created DESC LIMIT ?", (owner, limit)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["tasks"] = {x["state"]: x["n"] for x in c.execute(
                    "SELECT state,COUNT(*) n FROM tasks WHERE execution_id=? GROUP BY state", (r["id"],))}
                out.append(d)
            return out

    def get_execution(self, owner: str, eid: str) -> dict[str, Any]:
        with self._conn() as c:
            e = c.execute("SELECT * FROM executions WHERE id=? AND owner=?", (eid, owner)).fetchone()
            if e is None:
                raise NotFound("No such run.")
            tasks = c.execute("SELECT * FROM tasks WHERE execution_id=? ORDER BY position", (eid,)).fetchall()
        d = {k: e[k] for k in ("id", "workflow_id", "workflow_version", "name", "status", "project_revision", "created", "updated", "finished")}
        d["requirements"] = _l(e["requirements"])
        d["inputs"] = _l(e["inputs"])
        d["cancel_requested"] = bool(e["cancel_requested"])
        d["parent_id"] = e["parent_id"]
        d["superseded_by"] = e["superseded_by"]
        d["policy"] = _l(e["policy"])
        d["model"] = e["model"]
        d["changed_inputs"] = _l(e["changed"])
        d["tasks"] = [{"id": t["task_id"], "type": t["type"], "title": t["title"], "state": t["state"], "depends_on": _l(t["depends_on"]),
                       "attempts": t["attempts"], "max_attempts": t["max_attempts"], "outputs": _l(t["outputs"]), "error": _l(t["error"]),
                       "started": t["started"], "finished": t["finished"], "reused_from": t["reused_from"]} for t in tasks]
        return d

    def events(self, owner: str, eid: str, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        with self._conn() as c:
            if c.execute("SELECT 1 FROM executions WHERE id=? AND owner=?", (eid, owner)).fetchone() is None:
                raise NotFound("No such run.")
            return [{"id": r["id"], "task": r["task_id"], "kind": r["kind"], "detail": _l(r["detail"]), "at": r["created"]}
                    for r in c.execute("SELECT * FROM events WHERE execution_id=? AND id>? ORDER BY id LIMIT ?", (eid, after, limit))]

    def evidence(self, owner: str, eid: str) -> list[dict[str, Any]]:
        with self._conn() as c:
            if c.execute("SELECT 1 FROM executions WHERE id=? AND owner=?", (eid, owner)).fetchone() is None:
                raise NotFound("No such run.")
            return [{"id": r["id"], "task": r["task_id"], "requirement": r["requirement"], "status": r["status"],
                     "detail": _l(r["detail"]), "revision": r["project_revision"], "at": r["created"]}
                    for r in c.execute("SELECT * FROM evidence WHERE execution_id=? ORDER BY id", (eid,))]

    def active_execution_ids(self) -> list[str]:
        with self._conn() as c:
            return [r["id"] for r in c.execute("SELECT id FROM executions WHERE status IN ('running','waiting')")]

    def requirement_ids(self, eid: str) -> set[str]:
        with self._conn() as c:
            r = c.execute("SELECT requirements FROM executions WHERE id=?", (eid,)).fetchone()
        return {x["id"] for x in _l(r["requirements"])} if r else set()

    # ------------------------------------------------------------------ automatic correction bookkeeping
    def pending_auto_correct(self) -> list[dict[str, Any]]:
        """Runs that asked for automatic correction, have nothing left to run (finished, or only waiting for a person), and have
        not been looked at yet."""
        with self._conn() as c:
            return [{"id": r["id"], "owner": r["owner"], "policy": _l(r["policy"])} for r in c.execute(
                "SELECT id,owner,policy FROM executions WHERE auto_checked=0 AND policy IS NOT NULL AND status IN ('waiting','completed','failed')")]

    def mark_auto_checked(self, eid: str, kind: str, detail: dict | None = None) -> None:
        with self._tx() as c:
            c.execute("UPDATE executions SET auto_checked=1 WHERE id=?", (eid,))
            self._event(c, eid, None, kind, detail or {})

    def supersede(self, owner: str, eid: str, by: str) -> None:
        """The run was replaced by an automatic next revision: stop it and point at the replacement. Its evidence stays."""
        now = time.time()
        with self._tx() as c:
            c.execute("UPDATE executions SET superseded_by=?, auto_checked=1, cancel_requested=1, updated=? WHERE id=? AND owner=?", (by, now, eid, owner))
            c.execute("UPDATE tasks SET state='cancelled', lease=NULL, finished=?, updated=? WHERE execution_id=? AND state IN ('pending','ready','running','waiting_approval')", (now, now, eid))
            self._event(c, eid, None, "superseded", {"by": by})
            ex = c.execute("SELECT status FROM executions WHERE id=?", (eid,)).fetchone()
            if ex and ex["status"] in ("running", "waiting"):
                c.execute("UPDATE executions SET status='cancelled', finished=? WHERE id=?", (now, eid))
