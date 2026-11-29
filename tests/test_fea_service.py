"""Service and job-registry tests: validation, the full static and topology pipelines (meshing replaced by a synthetic
box, `ccx` by the test double), progress, cancel and per-person limits. No gmsh, CalculiX or web stack needed."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):           # tests/ has no __init__.py: import siblings and the project root by path
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import base64
import math
import threading
import time

import pytest

pytest.importorskip("scipy")

from fea import service
from fea.errors import FEAInputError, SolverFailure
from fea.jobs import JobLimit, JobRegistry

from fea_helpers import box_mesh, reference_ccx

BODY = {
    "material": {"name": "S235 steel"},
    "supports": [{"selector": {"strategy": "minXPlanar"}}],
    "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1.0, "unit": "kN"}}],
    "mesh": {"elementOrder": 2},
}
STEP = b"ISO-10303-21;\nHEADER;\nENDSEC;\n"


@pytest.fixture
def fake_pipeline(tmp_path, monkeypatch):
    seen = {}

    def preprocess(step, supports, loads, *, element_order=2, mesh_size_m=None, min_feature_m=None):
        seen.update(order=element_order, supports=supports, loads=loads)
        return box_mesh(1.0, 0.1, 0.1, 6, 2, 2, order=element_order), "test-gmsh"

    monkeypatch.setattr(service, "preprocess_step", preprocess)
    monkeypatch.setenv("NITOCAD_CCX", reference_ccx(tmp_path))
    return seen


def test_static_pipeline_reports_summary_checks_and_notes(fake_pipeline):
    steps = []
    out = service.run_static(STEP, {**BODY, "expectedMaxExtentMm": 1000}, progress=steps.append)
    s = out["summary"]
    assert s["elementType"] == "C3D10" and s["material"] == "S235 steel"
    assert 0.17 < s["maxDisplacementMm"] < 0.21                                    # beam theory 0.1905 mm
    assert s["yieldRatio"] == pytest.approx(s["maxVonMisesMpa"] / 235, rel=1e-9)
    assert s["massKg"] == pytest.approx(7850 * 0.1 * 0.1 * 1.0, rel=1e-6)
    assert {c["id"] for c in out["checks"]} == {"scale", "equilibrium"}
    assert any("singularity" in w for w in out["warnings"]) and "certified" in out["scope"]
    assert out["versions"]["gmsh"] == "test-gmsh" and out["bounds"]["maxMm"][0] == pytest.approx(1000)
    assert out["units"]["vonMisesStress"] == "Pa" and len(out["mesh"]["positions"]) == len(out["mesh"]["fields"]["vonMisesStress"])
    assert steps[0] == "Checking the request" and any(x.startswith("Solving") for x in steps)
    assert fake_pipeline["order"] == 2


def test_first_order_static_warns_about_stress(fake_pipeline):
    out = service.run_static(STEP, {**BODY, "mesh": {"elementOrder": 1}})
    assert out["summary"]["elementType"] == "C3D4" and any("First-order" in w for w in out["warnings"])


def test_wrong_units_are_caught_by_the_expected_size(fake_pipeline):
    with pytest.raises(SolverFailure) as e:
        service.run_static(STEP, {**BODY, "expectedMaxExtentMm": 1.0})
    assert e.value.code == "SOLVER_GEOMETRY_SCALE_INVALID" and "units" in str(e.value)


@pytest.mark.parametrize("patch", [
    {"supports": []}, {"loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"unit": "N"}}]},
    {"loads": [{"region": {"selector": {"strategy": "nope"}}, "force": {"y": 1.0}}]},
    {"material": {"name": "unobtainium"}}, {"mesh": {"elementOrder": 3}},
    {"loads": [{"region": {"selector": {"strategy": "centroidInBox", "min": [1, 1, 1], "max": [0, 0, 0]}}, "force": {"y": 1.0}}]},
])
def test_bad_requests_fail_before_any_meshing(fake_pipeline, patch):
    with pytest.raises(FEAInputError):
        service.run_static(STEP, {**BODY, **patch})
    assert not fake_pipeline                                                       # preprocess never ran


def test_topology_pipeline_forces_first_order_and_reports(fake_pipeline):
    request = {**BODY, "objective": {"objective": "minimizeCompliance"},
               "constraints": [{"constraint": "volumeFraction", "value": 0.7}], "config": {"maxIterations": 6}}
    out = service.run_topology(STEP, request)
    assert fake_pipeline["order"] == 1 and out["kind"] == "topologyResult"
    assert 0.65 < out["metrics"]["volumeFraction"] < 0.72 and out["versions"]["BESO"].startswith("nitocad-beso")
    assert any("concept layout" in w for w in out["warnings"])


def test_availability_reports_missing_tools(monkeypatch):
    monkeypatch.delenv("NITOCAD_CCX", raising=False)
    import shutil
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    out = service.availability()
    assert out["available"] is False and "CalculiX (ccx)" in out["missing"]


# ---------------------------------------------------------------- jobs

def _wait(job, status, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end and job.status not in status:
        time.sleep(0.01)
    return job.status


def test_job_runs_records_steps_and_hides_other_owners():
    reg = JobRegistry(max_concurrent=1)
    job = reg.submit("alice", "static", lambda token, progress: (progress("working"), {"ok": True})[1])
    assert _wait(job, ("done",)) == "done"
    pub = reg.get(job.id, "alice").public()
    assert pub["result"] == {"ok": True} and pub["steps"][0]["message"] == "working"
    assert reg.get(job.id, "mallory") is None and reg.cancel(job.id, "mallory") is None
    assert "result" not in reg.get(job.id, "alice").public(with_result=False)


def test_job_failure_is_recorded_with_category_and_code():
    def boom(token, progress):
        raise SolverFailure("SOLVER_FORCE_IMBALANCE", "does not balance")
    reg = JobRegistry()
    job = reg.submit("a", "static", boom)
    assert _wait(job, ("failed",)) == "failed"
    assert job.error == {"category": "solver", "code": "SOLVER_FORCE_IMBALANCE", "message": "does not balance"}


def test_cancel_stops_a_running_job_and_limits_apply():
    gate = threading.Event()

    def slow(token, progress):
        while not token.cancelled:
            time.sleep(0.01)
        token.check()
        gate.set()

    reg = JobRegistry(max_concurrent=1, max_active_per_owner=2, max_queued_total=3)
    first = reg.submit("a", "static", slow)
    second = reg.submit("a", "static", slow)                                       # queued behind the first
    with pytest.raises(JobLimit):
        reg.submit("a", "static", slow)                                            # third for the same person
    reg.submit("b", "static", slow)
    with pytest.raises(JobLimit):
        reg.submit("c", "static", slow)                                            # server-wide queue full
    reg.cancel(second.id, "a")
    assert second.status == "cancelled"
    reg.cancel(first.id, "a")
    assert _wait(first, ("cancelled",)) == "cancelled" and first.error["category"] == "cancellation"
    for j in reg.list_for("b"):
        reg.cancel(j.id, "b")


def test_time_limit_ends_a_stuck_job_as_a_timeout():
    def stuck(token, progress):
        while True:
            time.sleep(0.01)
            token.check()
    reg = JobRegistry(job_max_seconds=0.2)
    job = reg.submit("a", "static", stuck)
    assert _wait(job, ("failed",)) == "failed" and job.error["category"] == "timeout"
