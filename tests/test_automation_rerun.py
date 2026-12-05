"""Change impact and next-revision re-runs: what a changed input reaches runs again, the rest is reused, approvals never carry over."""
import threading
import time

import pytest

from automation import DefinitionError, Engine, Registry, Store, TaskResult
from automation.builtins import assert_task

REQS = [{"id": "RA", "text": "A within limit"}, {"id": "RC", "text": "C within limit"}]
DEF = {"id": "chain", "version": 1, "name": "Chain", "tasks": [
    {"id": "a", "type": "MEASURE", "params": {"x": "${inputs.x}"}},
    {"id": "b", "type": "MEASURE", "depends_on": ["a"], "params": {"x": "${tasks.a.outputs.value}"}},
    {"id": "c", "type": "MEASURE", "params": {"x": "${inputs.y}"}},
    {"id": "va", "type": "ASSERT", "depends_on": ["a"], "params": {"source": "${tasks.a.outputs}", "checks": [{"requirement": "RA", "path": "value", "op": "le", "value": 10}]}},
    {"id": "vc", "type": "ASSERT", "depends_on": ["c"], "params": {"source": "${tasks.c.outputs}", "checks": [{"requirement": "RC", "path": "value", "op": "le", "value": 10}]}},
    {"id": "gate", "type": "APPROVAL_GATE", "depends_on": ["b", "va", "vc"]}]}


@pytest.fixture
def env(tmp_path):
    reg = Registry()
    calls, lock = [], threading.Lock()

    @reg.register("MEASURE")
    def measure(ctx):
        with lock:
            calls.append(ctx.task_id)
        return TaskResult(outputs={"value": ctx.params["x"]})

    reg.register("ASSERT", assert_task)
    eng = Engine(Store(str(tmp_path / "r.db")), reg, max_workers=3, poll_seconds=0.02)
    eng.start()
    yield eng, calls
    eng.stop()


def wait(eng, eid, states=("waiting", "completed", "failed", "cancelled")):
    end = time.time() + 8
    while time.time() < end:
        ex = eng.store.get_execution("u", eid)
        if ex["status"] in states:
            return ex
        time.sleep(0.02)
    raise AssertionError(eng.store.get_execution("u", eid)["status"])


def first(eng, x=5, y=5):
    eid = eng.submit("u", DEF, inputs={"x": x, "y": y}, revision="r1", requirements=REQS)
    wait(eng, eid)
    return eid


def st(ex):
    return {t["id"]: t["state"] for t in ex["tasks"]}


def test_impact_names_what_a_change_reaches_and_creates_nothing(env):
    eng, calls = env
    eid = first(eng)
    runs_before = len(eng.store.list_executions("u"))
    p = eng.impact("u", eid, {"x": 7})
    assert p["changedInputs"] == ["x"]
    assert [t["id"] for t in p["rerun"]] == ["a", "b", "va", "gate"]       # a, what reads a, and the approval
    assert [t["id"] for t in p["reuse"]] == ["c", "vc"]
    assert len(eng.store.list_executions("u")) == runs_before


def test_change_to_one_input_reuses_the_other_branch_and_its_evidence(env):
    eng, calls = env
    eid = first(eng)
    calls.clear()
    new = eng.rerun("u", eid, {"x": 7}, revision="r2")
    ex = wait(eng, new)
    assert sorted(calls) == ["a", "b"]                                      # c did NOT run again
    assert {t["id"]: t["reused_from"] for t in ex["tasks"] if t["reused_from"]} == {"c": eid, "vc": eid}
    assert ex["parent_id"] == eid and ex["changed_inputs"] == ["x"] and ex["project_revision"] == "r2"
    ev = {(e["task"], e["requirement"]): e for e in eng.store.evidence("u", new)}
    assert ev[("vc", "RC")]["detail"]["reused_from"] == eid and ev[("vc", "RC")]["revision"] == "r2"
    assert ev[("va", "RA")]["detail"]["measured"] == 7 and "reused_from" not in ev[("va", "RA")]["detail"]   # recomputed, not copied


def test_approval_never_carries_over_to_a_new_revision(env):
    eng, _ = env
    eid = first(eng)
    eng.store.decide("u", eid, "gate", True, "ok")
    assert wait(eng, eid, ("completed",))["status"] == "completed"
    new = eng.rerun("u", eid, {"y": 6}, revision="r2")
    ex = wait(eng, new, ("waiting",))
    assert st(ex)["gate"] == "waiting_approval" and ex["tasks"][-1]["reused_from"] is None
    assert st(ex)["a"] == "completed" and ex["tasks"][0]["reused_from"] == eid        # a, b, va untouched by y


def test_stale_evidence_is_not_copied_so_the_requirement_goes_back_to_unknown_until_rechecked(env):
    eng, _ = env
    eid = first(eng)
    plan = eng._plan("u", eid, {"y": 6}, "r2")
    assert "vc" not in plan["reuse"] and "va" in plan["reuse"]
    new = eng.store.create_execution("u", plan["wf"], plan["inputs"], "r2", plan["src"]["requirements"], parent_id=eid,
                                     changed=["y"], reused={})                      # nothing reused, nothing run yet
    v = eng.validation("u", new)
    assert v["validated"] is False and v["requirementCounts"]["UNKNOWN"] == 2


def test_a_failed_check_is_rerun_after_the_fix(env):
    eng, _ = env
    eid = first(eng, x=50)                                                          # RA fails: 50 > 10
    assert eng.validation("u", eid)["requirementCounts"]["FAIL"] == 1
    wait(eng, eid)
    eng.store.cancel("u", eid)
    new = eng.rerun("u", eid, {"x": 4}, revision="r2")
    wait(eng, new)
    v = eng.validation("u", new)
    assert {r["id"]: r["status"] for r in v["requirements"]} == {"RA": "PASS", "RC": "PASS"} and v["validated"] is True


def test_unfinished_work_in_the_source_run_runs_again(env):
    eng, calls = env
    eid = eng.submit("u", DEF, inputs={"x": 5, "y": 5}, revision="r1", requirements=REQS)
    wait(eng, eid)
    eng.store.cancel("u", eid)
    # make the source look like a run where "vc" never finished
    import sqlite3
    c = sqlite3.connect(eng.store.path)
    c.execute("UPDATE tasks SET state='failed' WHERE execution_id=? AND task_id='vc'", (eid,))
    c.commit(); c.close()
    p = eng.impact("u", eid, {"x": 6})
    assert "vc" in [t["id"] for t in p["rerun"]]


def test_refusals(env):
    eng, _ = env
    eid = first(eng)
    with pytest.raises(DefinitionError, match="new one"):
        eng.rerun("u", eid, {"x": 7}, revision="r1")
    with pytest.raises(DefinitionError, match="Nothing changed"):
        eng.rerun("u", eid, {"x": 5}, revision="r2")
    with pytest.raises(DefinitionError):
        eng.rerun("u", eid, {"x": "y" * 300_000}, revision="r2")
    from automation import NotFound
    with pytest.raises(NotFound):
        eng.impact("someone-else", eid, {"x": 7})


def test_cannot_rerun_while_running(tmp_path):
    reg = Registry()
    gate = threading.Event()
    reg.register("MEASURE", lambda c: (gate.wait(3), TaskResult(outputs={"value": 1}))[1])
    eng = Engine(Store(str(tmp_path / "w.db")), reg, poll_seconds=0.02)
    eng.start()
    try:
        eid = eng.submit("u", {"id": "w", "tasks": [{"id": "a", "type": "MEASURE", "params": {"x": "${inputs.x}"}}]}, inputs={"x": 1}, revision="r1")
        time.sleep(0.2)
        with pytest.raises(DefinitionError, match="Wait for the run to stop"):
            eng.rerun("u", eid, {"x": 2}, revision="r2")
    finally:
        gate.set()
        eng.stop()


def test_credit_spending_tasks_are_flagged_in_the_preview_and_reused_when_untouched(tmp_path):
    reg = Registry()
    spent = []
    reg.register("SPEND", lambda c: (spent.append(c.task_id), TaskResult(outputs={"v": 1}))[1], repeatable=False)
    reg.register("MEASURE", lambda c: TaskResult(outputs={"value": c.params["x"]}))
    d = {"id": "s", "tasks": [{"id": "gen", "type": "SPEND", "params": {"d": "${inputs.d}"}}, {"id": "m", "type": "MEASURE", "params": {"x": "${inputs.x}"}}]}
    eng = Engine(Store(str(tmp_path / "s.db")), reg, poll_seconds=0.02)
    eng.start()
    try:
        eid = eng.submit("u", d, inputs={"d": "a", "x": 1}, revision="r1")
        wait(eng, eid)
        assert eng.impact("u", eid, {"x": 2})["rerunSpendsCredits"] == []
        assert eng.impact("u", eid, {"d": "b"})["rerunSpendsCredits"] == ["SPEND"]
        new = eng.rerun("u", eid, {"x": 2}, revision="r2")
        wait(eng, new)
        assert spent == ["gen"]                                                     # the part was not generated (or charged) again
    finally:
        eng.stop()


def test_old_database_without_the_new_columns_is_upgraded(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE executions(id TEXT PRIMARY KEY, owner TEXT NOT NULL, workflow_id TEXT NOT NULL, workflow_version INTEGER NOT NULL, "
                    "name TEXT NOT NULL, status TEXT NOT NULL, project_revision TEXT NOT NULL, inputs TEXT NOT NULL, requirements TEXT NOT NULL, "
                    "definition TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL, finished REAL);"
                    "CREATE TABLE tasks(execution_id TEXT NOT NULL, task_id TEXT NOT NULL, type TEXT NOT NULL, title TEXT NOT NULL, state TEXT NOT NULL, "
                    "depends_on TEXT NOT NULL, params TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL, "
                    "timeout_seconds INTEGER NOT NULL, not_before REAL NOT NULL DEFAULT 0, lease TEXT, outputs TEXT, error TEXT, started REAL, "
                    "finished REAL, updated REAL NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(execution_id, task_id));")
    c.commit(); c.close()
    Store(path)                                                                     # opens, creates the rest, adds the columns
    cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(tasks)")}
    assert "reused_from" in cols
