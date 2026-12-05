"""
The first automation milestone with NO stand-ins: the assembly_review_v1 template runs your real assembly_spec and
assembly_analysis on the wheel-corner example. Pure Python (no CadQuery, no network, no credits).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import assembly_templates as AT  # noqa: E402
from automation import Engine, Registry, Store  # noqa: E402
from automation.builtins import register_builtins  # noqa: E402
from automation.templates import get_template  # noqa: E402

REQS = [{"id": "R-OK", "text": "the assembly resolves without interface errors"},
        {"id": "R-CLR", "text": "non-mating clearance of at least 0.5 mm"}]


def checks(min_clearance):
    return [{"requirement": "R-OK", "path": "ok", "op": "eq", "value": True},
            {"requirement": "R-CLR", "path": "clearances.min_non_mating_clearance_mm", "op": "ge", "value": min_clearance}]


@pytest.fixture
def eng(tmp_path):
    e = Engine(Store(str(tmp_path / "a.db")), register_builtins(Registry()), max_workers=2, poll_seconds=0.02)
    e.start()
    yield e
    e.stop()


def run(eng, inputs, states=("waiting", "completed", "failed")):
    eid = eng.submit("u", get_template("assembly_review_v1"), inputs=inputs, requirements=REQS)
    end = time.time() + 20
    while time.time() < end:
        ex = eng.store.get_execution("u", eid)
        if ex["status"] in states:
            return eid, ex
        time.sleep(0.03)
    raise AssertionError(ex["status"])


def inputs(spec, min_clearance):
    return {"spec": spec, "sweep": None, "stack_up": None, "load_case": None, "checks": checks(min_clearance)}


def test_real_assembly_passes_and_waits_for_the_engineer(eng):
    eid, ex = run(eng, inputs(AT.corner_module(), 0.5))
    assert ex["status"] == "waiting"
    assert {t["id"]: t["state"] for t in ex["tasks"]} == {"resolve": "completed", "measure": "completed", "verify": "completed", "release_review": "waiting_approval"}
    v = eng.validation("u", eid)
    assert v["validated"] is True
    ev = {e["requirement"]: e for e in eng.store.evidence("u", eid)}
    assert ev["R-CLR"]["detail"]["measured"] >= 0.5 and ev["R-CLR"]["detail"]["method"] == "assert:ge"


def test_a_requirement_the_design_does_not_meet_is_a_fail_not_a_crash(eng):
    eid, ex = run(eng, inputs(AT.corner_module(), 500.0))          # no real corner has 500 mm of clearance
    assert ex["tasks"][2]["state"] == "completed"                   # the check ran fine...
    v = eng.validation("u", eid)
    assert v["validated"] is False and {r["id"]: r["status"] for r in v["requirements"]}["R-CLR"] == "FAIL"   # ...and the requirement failed


def test_an_invalid_assembly_stops_the_run_with_the_real_error(eng):
    eid, ex = run(eng, {"spec": {"name": "x", "parts": "nope"}, "sweep": None, "stack_up": None, "load_case": None, "checks": []})
    assert ex["status"] == "failed"
    t = {t["id"]: t for t in ex["tasks"]}
    assert t["resolve"]["state"] == "failed" and t["resolve"]["error"]["code"] == "ASSEMBLY_SPEC_INVALID"
    assert t["measure"]["state"] == "blocked" and t["release_review"]["state"] == "blocked"
    assert eng.validation("u", eid)["validated"] is False


def test_bad_sweep_input_is_a_clear_failure(eng):
    spec = AT.corner_module()
    eid, ex = run(eng, {"spec": spec, "sweep": {"min_deg": 5, "max_deg": -5}, "stack_up": None, "load_case": None, "checks": []})
    t = {t["id"]: t for t in ex["tasks"]}
    assert t["measure"]["state"] == "failed" and t["measure"]["error"]["code"] == "ANALYSIS_INPUT"
