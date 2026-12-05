"""
HTTP tests for /automation (automation_api.py) through the real app. They use the standard `client` and `wallet_session`
fixtures from conftest.py, so they only run inside the NitoCAD repo. Only the ASSERT task type is used (no CAD, no credits).
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import time

import pytest

ROUTES = [("get", "/automation/task-types", None), ("post", "/automation/plan", {"goal": "check my assembly clearance please"}),
          ("get", "/automation/executions/x/proposals", None), ("post", "/automation/executions/x/proposals/apply", {"proposalId": "abc"}),
          ("get", "/automation/executions/x/tasks/t/package", None),
          ("post", "/automation/executions/x/impact", {"inputs": {"a": 1}}), ("post", "/automation/executions/x/rerun", {"inputs": {"a": 1}, "projectRevision": "r2"}),
          ("get", "/automation/status", None), ("get", "/automation/templates", None), ("get", "/automation/executions", None),
          ("post", "/automation/executions", {"template": "assembly_review_v1"}), ("get", "/automation/executions/x", None),
          ("get", "/automation/executions/x/events", None), ("get", "/automation/executions/x/evidence", None),
          ("post", "/automation/executions/x/cancel", None), ("post", "/automation/executions/x/tasks/g/decision", {"decision": "approve"})]

DEFINITION = {"id": "api_check", "version": 1, "name": "API check", "tasks": [
    {"id": "verify", "type": "ASSERT", "params": {"source": "${inputs.data}", "checks": "${inputs.checks}"}},
    {"id": "gate", "type": "APPROVAL_GATE", "depends_on": ["verify"]}]}
BODY = {"definition": DEFINITION, "inputs": {"data": {"gap_mm": 0.8}, "checks": [{"requirement": "R1", "path": "gap_mm", "op": "ge", "value": 0.5}]},
        "requirements": [{"id": "R1", "text": "gap at least 0.5 mm"}]}


@pytest.fixture
def engine(tmp_path):
    import web_app
    from automation import Store
    eng = web_app.automation_router.engine
    old = eng.store
    eng.store = Store(str(tmp_path / "auto.db"))
    eng.start()
    yield eng
    eng.stop()
    eng.store = old


def _call(client, method, path, body=None, headers=None):
    return client.get(path, headers=headers) if method == "get" else client.post(path, json=body, headers=headers)


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_every_route_needs_a_signed_in_account(client, method, path, body):
    assert _call(client, method, path, body).status_code == 401


def _wait(client, h, eid, want):
    for _ in range(200):
        ex = client.get(f"/automation/executions/{eid}", headers=h).json()
        if ex["status"] in want:
            return ex
        time.sleep(0.05)
    raise AssertionError(ex["status"])


def test_run_waits_at_the_gate_then_completes_but_validation_is_separate(client, wallet_session, engine):
    h = wallet_session["auth_headers"]
    r = client.post("/automation/executions", json=BODY, headers=h)
    assert r.status_code == 200, r.text
    eid = r.json()["executionId"]
    ex = _wait(client, h, eid, ("waiting",))
    assert {t["id"]: t["state"] for t in ex["tasks"]} == {"verify": "completed", "gate": "waiting_approval"}
    assert ex["validation"]["requirements"][0]["status"] == "PASS"
    assert client.post(f"/automation/executions/{eid}/tasks/verify/decision", json={"decision": "approve"}, headers=h).status_code == 404
    assert client.post(f"/automation/executions/{eid}/tasks/gate/decision", json={"decision": "approve", "note": "ok"}, headers=h).status_code == 200
    ex = _wait(client, h, eid, ("completed",))
    assert ex["validation"]["validated"] is True
    assert any(e["kind"] == "approval_approved" for e in client.get(f"/automation/executions/{eid}/events", headers=h).json()["events"])
    assert client.get(f"/automation/executions/{eid}/evidence", headers=h).json()["evidence"][0]["status"] == "PASS"


def test_bad_definitions_are_422_with_every_problem(client, wallet_session, engine):
    h = wallet_session["auth_headers"]
    bad = {"definition": {"id": "x", "tasks": [{"id": "a", "type": "NOPE"}, {"id": "b", "type": "ASSERT", "depends_on": ["zzz"]}]}}
    r = client.post("/automation/executions", json=bad, headers=h)
    assert r.status_code == 422 and len(r.json()["detail"]) >= 2
    assert client.post("/automation/executions", json={}, headers=h).status_code == 422                       # neither template nor definition
    assert client.post("/automation/executions", json={**BODY, "template": "assembly_review_v1"}, headers=h).status_code == 422
    assert client.post("/automation/executions", json={"template": "nope"}, headers=h).status_code == 404
    assert client.post("/automation/executions", json={**BODY, "surprise": 1}, headers=h).status_code == 422


def test_unknown_run_is_404(client, wallet_session, engine):
    h = wallet_session["auth_headers"]
    for path in ("/automation/executions/nope", "/automation/executions/nope/events", "/automation/executions/nope/evidence"):
        assert client.get(path, headers=h).status_code == 404
    assert client.post("/automation/executions/nope/cancel", headers=h).status_code == 404


def test_cancel(client, wallet_session, engine):
    h = wallet_session["auth_headers"]
    eid = client.post("/automation/executions", json=BODY, headers=h).json()["executionId"]
    _wait(client, h, eid, ("waiting",))
    assert client.post(f"/automation/executions/{eid}/cancel", headers=h).status_code == 200
    assert _wait(client, h, eid, ("cancelled",))["status"] == "cancelled"


def test_change_preview_and_next_revision(client, wallet_session, engine):
    h = wallet_session["auth_headers"]
    eid = client.post("/automation/executions", json=BODY, headers=h).json()["executionId"]
    _wait(client, h, eid, ("waiting",))
    client.post(f"/automation/executions/{eid}/cancel", headers=h)
    _wait(client, h, eid, ("cancelled",))
    change = {"inputs": {"data": {"gap_mm": 0.2}}, "projectRevision": "r2"}
    p = client.post(f"/automation/executions/{eid}/impact", json=change, headers=h)
    assert p.status_code == 200 and p.json()["changedInputs"] == ["data"]
    assert client.post(f"/automation/executions/{eid}/rerun", json={"inputs": {"data": {"gap_mm": 0.2}}}, headers=h).status_code == 422     # revision required
    assert client.post(f"/automation/executions/{eid}/rerun", json={**change, "projectRevision": "r1"}, headers=h).status_code == 422          # same revision
    r = client.post(f"/automation/executions/{eid}/rerun", json=change, headers=h)
    assert r.status_code == 200, r.text
    ex = _wait(client, h, r.json()["executionId"], ("waiting",))
    assert ex["parent_id"] == eid and ex["validation"]["requirements"][0]["status"] == "FAIL"        # 0.2 mm is under the 0.5 mm limit
    assert client.post("/automation/executions/nope/impact", json=change, headers=h).status_code == 404


LEVER_DEF = {"id": "lever_check", "version": 1, "name": "Lever check", "tasks": [
    {"id": "verify", "type": "ASSERT", "params": {"source": "${inputs.data}", "checks": "${inputs.checks}"}},
    {"id": "gate", "type": "APPROVAL_GATE", "depends_on": ["verify"]}]}
LEVER = {"id": "gap", "path": "data.gap_mm", "min": 0, "max": 5, "step": 0.5, "improves": {"R1": "+"}}


def test_task_types_lists_documented_types(client, wallet_session, engine):
    r = client.get("/automation/task-types", headers=wallet_session["auth_headers"])
    assert r.status_code == 200 and {"ASSERT", "APPROVAL_GATE"} <= {t["type"] for t in r.json()["taskTypes"]}


def test_planner_is_unavailable_without_a_key_and_validates_the_goal(client, wallet_session, engine, monkeypatch):
    from config import settings
    h = wallet_session["auth_headers"]
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)
    assert client.post("/automation/plan", json={"goal": "check my assembly clearance please"}, headers=h).status_code == 503
    assert client.post("/automation/plan", json={"goal": "short"}, headers=h).status_code == 422


def test_proposal_then_apply_runs_the_fixed_revision(client, wallet_session, engine):
    h = wallet_session["auth_headers"]
    body = {"definition": LEVER_DEF, "levers": [LEVER], "inputs": {"data": {"gap_mm": 0.2}, "checks": [{"requirement": "R1", "path": "gap_mm", "op": "ge", "value": 0.5}]},
            "requirements": [{"id": "R1", "text": "gap at least 0.5 mm"}]}
    eid = client.post("/automation/executions", json=body, headers=h).json()["executionId"]
    _wait(client, h, eid, ("waiting",))
    client.post(f"/automation/executions/{eid}/cancel", headers=h)
    _wait(client, h, eid, ("cancelled",))
    p = client.get(f"/automation/executions/{eid}/proposals", headers=h).json()
    assert p["changes"][0]["to"] == 0.7 and p["suggestedRevision"] == "r2"
    assert client.post(f"/automation/executions/{eid}/proposals/apply", json={"proposalId": "stale"}, headers=h).status_code == 422
    r = client.post(f"/automation/executions/{eid}/proposals/apply", json={"proposalId": p["id"]}, headers=h)
    assert r.status_code == 200, r.text
    ex = _wait(client, h, r.json()["executionId"], ("waiting",))
    assert ex["validation"]["requirements"][0]["status"] == "PASS" and ex["parent_id"] == eid


def test_auto_correct_needs_levers(client, wallet_session, engine):
    h = wallet_session["auth_headers"]
    assert client.post("/automation/executions", json={**BODY, "autoCorrect": 2}, headers=h).status_code == 422
    assert client.post("/automation/executions", json={**BODY, "autoCorrect": 9}, headers=h).status_code == 422


def test_package_download_needs_a_finished_package_task(client, wallet_session, engine):
    h = wallet_session["auth_headers"]
    eid = client.post("/automation/executions", json=BODY, headers=h).json()["executionId"]
    assert client.get(f"/automation/executions/{eid}/tasks/verify/package", headers=h).status_code == 404
