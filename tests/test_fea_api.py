"""
HTTP tests for /fea (fea_api.py), through the real app: sign-in, validation, job lifecycle, ownership.
The solver itself is replaced by a canned result, so these need neither gmsh nor CalculiX. They use the standard
`client` and `wallet_session` fixtures from conftest.py, so they only run inside the NitoCAD repo.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):           # tests/ has no __init__.py: import siblings and the project root by path
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import base64
import time

import pytest

pytestmark = pytest.mark.requires_cadquery

STEP_B64 = base64.b64encode(b"ISO-10303-21;\nHEADER;\nENDSEC;\n").decode()
BODY = {
    "stepBase64": STEP_B64, "material": {"name": "6061-T6"},
    "supports": [{"selector": {"strategy": "minXPlanar"}}],
    "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -500}}],
}
ROUTES = [("get", "/fea/status", None), ("post", "/fea/static", BODY), ("get", "/fea/jobs", None),
          ("get", "/fea/jobs/abc", None), ("post", "/fea/jobs/abc/cancel", None)]


@pytest.fixture
def fake_tools(monkeypatch):
    import fea_api
    from fea import service
    monkeypatch.setattr(fea_api, "_availability", lambda: {"available": True, "missing": [], "versions": {"gmsh": "t", "CalculiX": "t"}})
    monkeypatch.setattr(service, "run_static", lambda step, payload, **k: (k["progress"]("meshing"), {"kind": "staticResult", "echo": sorted(payload)})[1])
    return fea_api


def _call(client, method, path, body=None, headers=None):
    return client.get(path, headers=headers) if method == "get" else client.post(path, json=body, headers=headers)


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_every_route_needs_a_signed_in_account(client, method, path, body):
    assert _call(client, method, path, body).status_code == 401


def test_static_job_lifecycle_and_ownership(client, wallet_session, fake_tools):
    h = wallet_session["auth_headers"]
    r = client.post("/fea/static", json=BODY, headers=h)
    assert r.status_code == 202, r.text
    jid = r.json()["jobId"]
    for _ in range(100):
        job = client.get(f"/fea/jobs/{jid}", headers=h).json()
        if job["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert job["status"] == "done" and job["result"]["kind"] == "staticResult" and "stepBase64" not in job["result"]["echo"]
    assert job["steps"][0]["message"] == "meshing"
    assert [j["jobId"] for j in client.get("/fea/jobs", headers=h).json()["jobs"]] == [jid]


def test_validation_errors_are_422(client, wallet_session, fake_tools):
    h = wallet_session["auth_headers"]
    assert client.post("/fea/static", json={**BODY, "supports": []}, headers=h).status_code == 422
    assert client.post("/fea/static", json={**BODY, "surprise": 1}, headers=h).status_code == 422          # unknown field
    assert client.post("/fea/static", json={**BODY, "stepBase64": "!!!notbase64"}, headers=h).status_code == 422
    assert client.post("/fea/static", json={**BODY, "stepBase64": base64.b64encode(b"hello").decode()}, headers=h).status_code == 422
    bad_topo = {**BODY, "objective": {"objective": "minimizeMass"}, "constraints": [{"constraint": "volumeFraction", "value": 0.5}]}
    assert client.post("/fea/topology", json=bad_topo, headers=h).status_code == 422


def test_missing_tools_answer_503_with_the_reason(client, wallet_session, monkeypatch):
    import fea_api
    monkeypatch.setattr(fea_api, "_availability", lambda: {"available": False, "missing": ["gmsh"], "versions": {}})
    r = client.post("/fea/static", json=BODY, headers=wallet_session["auth_headers"])
    assert r.status_code == 503 and "gmsh" in r.json()["detail"]


def test_unknown_job_is_404(client, wallet_session, fake_tools):
    h = wallet_session["auth_headers"]
    assert client.get("/fea/jobs/nope", headers=h).status_code == 404
    assert client.post("/fea/jobs/nope/cancel", headers=h).status_code == 404
