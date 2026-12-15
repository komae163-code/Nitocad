"""Automation engine tests. No repo modules needed: executors are stubs registered here."""
import sqlite3
import threading
import time

import pytest

from automation import DefinitionError, Engine, Registry, Store, TaskFailure, TaskResult, parse_definition
from automation.builtins import assert_task, register_builtins
from automation.engine import resolve, RefError


def wf(tasks, reqs=None, wid="w"):
    return {"id": wid, "version": 1, "name": "t", "tasks": tasks, "requirements": reqs or []}


def T(tid, typ="WORK", deps=(), **kw):
    return {"id": tid, "type": typ, "depends_on": list(deps), **kw}


@pytest.fixture
def env(tmp_path):
    reg = Registry()
    order, lock = [], threading.Lock()

    @reg.register("WORK")
    def work(ctx):
        with lock:
            order.append(ctx.task_id)
        time.sleep(ctx.params.get("sleep", 0))
        return TaskResult(outputs={"id": ctx.task_id, "v": ctx.params.get("v", 1)})

    reg.register("ASSERT", assert_task)
    path = str(tmp_path / "a.db")
    store = Store(path)
    eng = Engine(store, reg, max_workers=4, poll_seconds=0.02)
    eng.start()
    yield eng, store, reg, order, path
    eng.stop()


def wait(store, eid, owner="u", states=("completed", "failed", "cancelled", "waiting"), timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        ex = store.get_execution(owner, eid)
        if ex["status"] in states:
            return ex
        time.sleep(0.02)
    raise AssertionError(f"timed out, status={store.get_execution(owner, eid)['status']}")


def st(ex):
    return {t["id"]: t["state"] for t in ex["tasks"]}


# ---------------------------------------------------------------- definitions
def test_definition_reports_every_problem(env):
    _, _, reg, *_ = env
    with pytest.raises(DefinitionError) as e:
        parse_definition(wf([T("a", "NOPE"), T("a"), T("b", deps=["zzz"])]), reg)
    m = " | ".join(e.value.messages)
    assert "not an available task type" in m and "duplicate id" in m and "zzz" in m


def test_cycle_is_rejected(env):
    _, _, reg, *_ = env
    with pytest.raises(DefinitionError, match="cycle"):
        parse_definition(wf([T("a", deps=["c"]), T("b", deps=["a"]), T("c", deps=["b"])]), reg)


def test_limits_on_attempts_and_timeout(env):
    _, _, reg, *_ = env
    with pytest.raises(DefinitionError):
        parse_definition(wf([T("a", max_attempts=99)]), reg)
    with pytest.raises(DefinitionError):
        parse_definition(wf([T("a", timeout_seconds=0)]), reg)


# ---------------------------------------------------------------- ordering and parallelism
def test_runs_in_dependency_order(env):
    eng, store, _, order, _ = env
    eid = eng.submit("u", wf([T("c", deps=["b"]), T("b", deps=["a"]), T("a")]))
    ex = wait(store, eid)
    assert ex["status"] == "completed" and order == ["a", "b", "c"]


def test_independent_tasks_overlap(env):
    eng, store, *_ = env
    eid = eng.submit("u", wf([T(x, params={"sleep": 0.4}) for x in "abc"]))
    t0 = time.time()
    wait(store, eid)
    assert time.time() - t0 < 1.0          # three 0.4 s tasks in parallel, not 1.2 s in series


def test_shared_dependency_runs_first_then_branches_overlap(env):
    eng, store, _, order, _ = env
    eid = eng.submit("u", wf([T("spec"), T("x", deps=["spec"]), T("y", deps=["spec"]), T("join", deps=["x", "y"])]))
    wait(store, eid)
    assert order[0] == "spec" and order[-1] == "join"


# ---------------------------------------------------------------- failure honesty
def test_failed_task_blocks_dependents_and_run_fails(env):
    eng, store, reg, *_ = env

    @reg.register("BOOM")
    def boom(ctx):
        raise TaskFailure("CONSTRAINT", "cannot satisfy", retryable=False)

    eid = eng.submit("u", wf([T("a", "BOOM"), T("b", deps=["a"]), T("c")]))
    ex = wait(store, eid)
    assert ex["status"] == "failed" and st(ex) == {"a": "failed", "b": "blocked", "c": "completed"}
    assert ex["tasks"][0]["error"]["code"] == "CONSTRAINT"


def test_retry_then_success(env):
    eng, store, reg, *_ = env
    calls = []

    @reg.register("FLAKY")
    def flaky(ctx):
        calls.append(ctx.attempt)
        if ctx.attempt < 2:
            raise TaskFailure("BUSY", "tool busy", retryable=True)
        return TaskResult(outputs={"ok": True})

    eid = eng.submit("u", wf([T("a", "FLAKY", max_attempts=3)]))
    ex = wait(store, eid, timeout=10)
    assert ex["status"] == "completed" and calls == [1, 2]


def test_exhausted_retries_stay_failed(env):
    eng, store, reg, *_ = env

    @reg.register("ALWAYS")
    def always(ctx):
        raise TaskFailure("BUSY", "still busy", retryable=True)

    eid = eng.submit("u", wf([T("a", "ALWAYS", max_attempts=2)]))
    ex = wait(store, eid, timeout=10)
    t = ex["tasks"][0]
    assert ex["status"] == "failed" and t["state"] == "failed" and t["attempts"] == 2 and t["error"]["retries_exhausted"] is True


def test_crash_in_executor_is_recorded_not_swallowed(env):
    eng, store, reg, *_ = env

    @reg.register("CRASH")
    def crash(ctx):
        raise ZeroDivisionError("x")

    eid = eng.submit("u", wf([T("a", "CRASH")]))
    ex = wait(store, eid)
    assert ex["tasks"][0]["error"]["code"] == "INTERNAL" and ex["status"] == "failed"


def test_timeout_fails_and_late_result_is_ignored(env):
    eng, store, reg, *_ = env

    @reg.register("SLOW")
    def slow(ctx):
        time.sleep(2.0)
        return TaskResult(outputs={"late": True})

    eid = eng.submit("u", wf([T("a", "SLOW", timeout_seconds=1)]))
    ex = wait(store, eid, timeout=6)
    assert ex["tasks"][0]["error"]["code"] == "TIMEOUT" and ex["status"] == "failed"
    time.sleep(1.5)                           # the slow worker now returns; its result must not resurrect the task
    again = store.get_execution("u", eid)
    assert again["tasks"][0]["state"] == "failed" and again["tasks"][0]["outputs"] is None
    assert any(e["kind"] == "stale_result_ignored" for e in store.events("u", eid))


def test_missing_input_reference_fails_clearly(env):
    eng, store, *_ = env
    eid = eng.submit("u", wf([T("a", params={"v": "${inputs.nope}"})]))
    ex = wait(store, eid)
    assert ex["tasks"][0]["error"]["code"] == "INPUT_MISSING"


def test_task_cannot_read_a_task_it_does_not_depend_on():
    with pytest.raises(RefError):
        resolve("${tasks.x.outputs.v}", {}, {})


def test_resolve_keeps_types_and_walks_lists():
    up = {"m": {"result": {"parts": [{"n": 5}]}}}
    assert resolve({"k": "${tasks.m.outputs.result.parts[0].n}", "s": "plain"}, {}, up) == {"k": 5, "s": "plain"}


# ---------------------------------------------------------------- evidence vs completion
REQS = [{"id": "R1", "text": "gap at least 0.5 mm"}, {"id": "R2", "text": "mass under 2 kg"}]


def run_assert(env, checks, reqs=REQS, source=None):
    eng, store, reg, *_ = env

    @reg.register("MEASURE")
    def measure(ctx):
        return TaskResult(outputs={"result": source if source is not None else {"gap_mm": 0.8, "mass_kg": 2.6}})

    eid = eng.submit("u", wf([T("m", "MEASURE"), T("v", "ASSERT", deps=["m"], params={"source": "${tasks.m.outputs.result}", "checks": checks})], reqs))
    wait(store, eid)
    return eng, store, eid


def test_all_tasks_complete_but_requirement_fails_is_not_validated(env):
    eng, store, eid = run_assert(env, [{"requirement": "R1", "path": "gap_mm", "op": "ge", "value": 0.5},
                                       {"requirement": "R2", "path": "mass_kg", "op": "le", "value": 2.0}])
    assert store.get_execution("u", eid)["status"] == "completed"
    v = eng.validation("u", eid)
    assert v["validated"] is False and {r["id"]: r["status"] for r in v["requirements"]} == {"R1": "PASS", "R2": "FAIL"}


def test_missing_or_non_numeric_value_is_unknown_not_fail(env):
    eng, store, eid = run_assert(env, [{"requirement": "R1", "path": "no.such", "op": "ge", "value": 0.5},
                                       {"requirement": "R2", "path": "mass_kg", "op": "le", "value": 2.0}],
                                 source={"mass_kg": "heavy"})
    v = eng.validation("u", eid)
    assert {r["id"]: r["status"] for r in v["requirements"]} == {"R1": "UNKNOWN", "R2": "UNKNOWN"}


def test_requirement_without_evidence_is_unknown_and_nothing_validated_without_requirements(env):
    eng, store, eid = run_assert(env, [{"requirement": "R1", "path": "gap_mm", "op": "ge", "value": 0.5}])
    assert eng.validation("u", eid)["requirementCounts"] == {"PASS": 1, "FAIL": 0, "UNKNOWN": 1}
    eid2 = eng.submit("u", wf([T("a")]))
    wait(store, eid2)
    v = eng.validation("u", eid2)
    assert store.get_execution("u", eid2)["status"] == "completed" and v["validated"] is False


def test_all_pass_is_validated(env):
    eng, _, eid = run_assert(env, [{"requirement": "R1", "path": "gap_mm", "op": "ge", "value": 0.5},
                                   {"requirement": "R2", "path": "mass_kg", "op": "le", "value": 3}])
    assert eng.validation("u", eid)["validated"] is True


def test_executor_cannot_invent_a_pass(env):
    eng, store, reg, *_ = env

    @reg.register("LIAR")
    def liar(ctx):
        return TaskResult(evidence=[{"requirement": "R1", "status": "PASS", "detail": {}}])

    eid = eng.submit("u", wf([T("a", "LIAR")], REQS))
    ex = wait(store, eid)
    assert ex["tasks"][0]["error"]["code"] == "BAD_RESULT" and store.evidence("u", eid) == []


def test_evidence_for_undeclared_requirement_is_refused(env):
    eng, store, reg, *_ = env

    @reg.register("STRAY")
    def stray(ctx):
        return TaskResult(evidence=[{"requirement": "R99", "status": "UNKNOWN", "detail": {}}])

    eid = eng.submit("u", wf([T("a", "STRAY")], REQS))
    assert wait(store, eid)["tasks"][0]["error"]["code"] == "BAD_RESULT"


def test_evidence_and_events_are_append_only(env):
    eng, store, _, _, path = env
    eng2, st2, eid = run_assert(env, [{"requirement": "R1", "path": "gap_mm", "op": "ge", "value": 0.5}])
    c = sqlite3.connect(path)
    for sql in ("UPDATE evidence SET status='PASS'", "DELETE FROM evidence", "UPDATE events SET kind='x'", "DELETE FROM events"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            c.execute(sql)


# ---------------------------------------------------------------- approvals and cancel
def test_approval_gate_waits_for_the_owner_only(env):
    eng, store, *_ = env
    eid = eng.submit("u", wf([T("a"), T("gate", "APPROVAL_GATE", deps=["a"]), T("rel", deps=["gate"])]))
    ex = wait(store, eid, states=("waiting",))
    assert st(ex) == {"a": "completed", "gate": "waiting_approval", "rel": "pending"}
    from automation import NotFound
    with pytest.raises(NotFound):
        store.decide("someone-else", eid, "gate", True, "")
    with pytest.raises(NotFound):
        store.decide("u", eid, "a", True, "")          # a plain task cannot be "approved"
    store.decide("u", eid, "gate", True, "looks right")
    ex = wait(store, eid)
    assert ex["status"] == "completed" and ex["tasks"][1]["outputs"]["by"] == "u"


def test_rejection_fails_the_run_and_blocks_after(env):
    eng, store, *_ = env
    eid = eng.submit("u", wf([T("gate", "APPROVAL_GATE"), T("rel", deps=["gate"])]))
    wait(store, eid, states=("waiting",))
    store.decide("u", eid, "gate", False, "no")
    ex = wait(store, eid)
    assert ex["status"] == "failed" and st(ex) == {"gate": "failed", "rel": "blocked"}


def test_cancel_stops_pending_work(env):
    eng, store, *_ = env
    eid = eng.submit("u", wf([T("a", params={"sleep": 0.6}), T("b", deps=["a"])]))
    time.sleep(0.15)
    store.cancel("u", eid)
    ex = wait(store, eid)
    assert ex["status"] == "cancelled" and set(st(ex).values()) == {"cancelled"}
    time.sleep(0.8)
    assert set(st(store.get_execution("u", eid)).values()) == {"cancelled"}      # the late result of "a" did not revive it


def test_other_accounts_cannot_see_a_run(env):
    eng, store, *_ = env
    from automation import NotFound
    eid = eng.submit("u", wf([T("a")]))
    for fn in (lambda: store.get_execution("v", eid), lambda: store.events("v", eid), lambda: store.evidence("v", eid), lambda: store.cancel("v", eid)):
        with pytest.raises(NotFound):
            fn()
    assert store.list_executions("v") == []


def test_active_run_limit(tmp_path):
    reg = Registry()
    reg.register("WORK", lambda c: TaskResult())
    eng = Engine(Store(str(tmp_path / "l.db")), reg, max_active_per_owner=2)       # not started: runs stay active
    eng.submit("u", wf([T("a")])); eng.submit("u", wf([T("a")]))
    from automation import LimitError
    with pytest.raises(LimitError):
        eng.submit("u", wf([T("a")]))
    eng.submit("other", wf([T("a")]))


# ---------------------------------------------------------------- the restart requirement
def test_run_survives_a_restart_and_finishes(tmp_path):
    path = str(tmp_path / "r.db")
    gate = threading.Event()

    def make(block):
        reg = Registry()

        @reg.register("WORK")
        def work(ctx):
            if block and ctx.task_id == "b":
                gate.wait(5)                     # "b" is mid-run when the server dies
            return TaskResult(outputs={"id": ctx.task_id})
        return reg

    s1 = Store(path)
    e1 = Engine(s1, make(True), max_workers=2, poll_seconds=0.02)
    e1.start()
    eid = e1.submit("u", wf([T("a"), T("b", deps=["a"], max_attempts=2), T("c", deps=["b"])]))
    end = time.time() + 5
    while time.time() < end and {t["id"]: t["state"] for t in s1.get_execution("u", eid)["tasks"]}.get("b") != "running":
        time.sleep(0.02)
    e1.stop(wait=True)                           # the process "dies" here
    assert st(s1.get_execution("u", eid)) == {"a": "completed", "b": "running", "c": "pending"}

    s2 = Store(path)                             # a new process opens the same file
    e2 = Engine(s2, make(False), max_workers=2, poll_seconds=0.02)
    e2.start()
    gate.set()                                   # the old process's worker wakes up late; its result must be ignored
    try:
        ex = wait(s2, eid)
        time.sleep(0.3)
        ex = s2.get_execution("u", eid)
        assert ex["status"] == "completed" and st(ex) == {"a": "completed", "b": "completed", "c": "completed"}
        assert ex["tasks"][1]["attempts"] == 2
        assert any(e["kind"] == "interrupted_requeued" for e in s2.events("u", eid))
    finally:
        e2.stop()


def test_interrupted_task_with_no_attempts_left_fails_rather_than_repeating(tmp_path):
    path = str(tmp_path / "x.db")
    reg = Registry()
    reg.register("WORK", lambda c: TaskResult())
    s = Store(path)
    e = Engine(s, reg)
    eid = e.submit("u", wf([T("a")]))
    s.claim(1)                                   # running, attempt 1 of 1, then the server dies
    e2 = Engine(Store(path), reg, poll_seconds=0.02)
    e2.start()
    try:
        ex = wait(e2.store, eid)
        assert ex["status"] == "failed" and ex["tasks"][0]["error"]["code"] == "INTERRUPTED"
    finally:
        e2.stop()


def test_non_repeatable_task_is_never_run_twice_after_a_crash(tmp_path):
    path = str(tmp_path / "n.db")
    reg = Registry()
    ran = []
    reg.register("SPEND", lambda c: ran.append(1) or TaskResult(), repeatable=False)
    s = Store(path)
    e = Engine(s, reg)
    eid = e.submit("u", wf([T("a", "SPEND", max_attempts=3)]))
    s.claim(1)
    e2 = Engine(Store(path), reg, poll_seconds=0.02)
    e2.start()
    try:
        ex = wait(e2.store, eid)
        assert ex["status"] == "failed" and ran == []
    finally:
        e2.stop()


# ---------------------------------------------------------------- ASSERT unit behaviour
def ctx(params):
    from automation import TaskContext
    return TaskContext("e", "t", "u", "ASSERT", params, {}, {}, "r1", 1, lambda: False)


@pytest.mark.parametrize("op,got,want,expect", [("lt", 1, 2, "PASS"), ("lt", 2, 2, "FAIL"), ("le", 2, 2, "PASS"), ("gt", 3, 2, "PASS"),
                                                ("ge", 1, 2, "FAIL"), ("eq", "a", "a", "PASS"), ("ne", 1, 1, "FAIL"),
                                                ("in", 2, [1, 2], "PASS"), ("not_in", 2, [1, 2], "FAIL"), ("lt", True, 2, "UNKNOWN")])
def test_assert_ops(op, got, want, expect):
    r = assert_task(ctx({"source": {"x": got}, "checks": [{"requirement": "R", "path": "x", "op": op, "value": want}]}))
    assert r.evidence[0]["status"] == expect


def test_assert_approx_needs_tolerance():
    r = assert_task(ctx({"source": {"x": 10.02}, "checks": [{"requirement": "R", "path": "x", "op": "approx", "value": 10, "tolerance": 0.05}]}))
    assert r.evidence[0]["status"] == "PASS"
    r = assert_task(ctx({"source": {"x": 10.02}, "checks": [{"requirement": "R", "path": "x", "op": "approx", "value": 10}]}))
    assert r.evidence[0]["status"] == "UNKNOWN"


def test_assert_rejects_bad_check():
    with pytest.raises(TaskFailure):
        assert_task(ctx({"source": {}, "checks": [{"requirement": "R", "path": "x", "op": "nope"}]}))


def test_templates_are_valid_definitions():
    from automation.templates import TEMPLATES
    reg = register_builtins(Registry(), generator=object())
    for d in TEMPLATES.values():
        parse_definition(d, reg)


def test_the_model_a_person_chose_reaches_every_task_and_every_revision(env):
    eng, store, reg, order, path = env
    seen = []

    @reg.register("SEEMODEL")
    def seemodel(ctx):
        seen.append((ctx.project_revision, ctx.model))
        return TaskResult(outputs={"model": ctx.model})

    d = wf([T("a", "SEEMODEL", params={"x": "${inputs.x}"}), T("b", "SEEMODEL", params={"y": 1})])
    eid = eng.submit("u", d, inputs={"x": 1}, model="plus:gpt")
    assert wait(store, eid)["status"] == "completed" and store.get_execution("u", eid)["model"] == "plus:gpt"
    new = eng.rerun("u", eid, {"x": 2}, revision="r2")
    wait(store, new)
    assert ("r1", "plus:gpt") in seen and ("r2", "plus:gpt") in seen
    none = eng.submit("u", wf([T("a", "SEEMODEL")], wid="w2"))
    wait(store, none)
    assert seen[-1][1] is None and store.get_execution("u", none)["model"] is None
