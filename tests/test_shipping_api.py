"""
HTTP tests for /shipping (shipping_api.py) through the real app. They use the standard `client` and `wallet_session` fixtures from
conftest.py, so they only run inside the NitoCAD repo. The study is pure arithmetic: nothing is replaced except, for the STEP route,
nothing at all (the STEP test is skipped unless the CAD worker is usable).
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import base64

import pytest

from test_shipping_meshio import binary_stl, box_triangles

pytestmark = pytest.mark.requires_cadquery

DIMS = {"source": {"kind": "dimensions", "lengthMm": 1130, "widthMm": 530, "heightMm": 1170}, "massKg": 52}
ROUTES = [("get", "/shipping/assumptions", None), ("post", "/shipping/study", DIMS)]


def _call(client, method, path, body=None, headers=None):
    return client.get(path, headers=headers) if method == "get" else client.post(path, json=body, headers=headers)


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_every_route_needs_a_signed_in_account(client, method, path, body):
    assert _call(client, method, path, body).status_code == 401


def test_assumptions_lists_the_rules_the_gauges_and_the_default_grid(client, wallet_session):
    r = client.get("/shipping/assumptions", headers=wallet_session["auth_headers"])
    assert r.status_code == 200
    d = r.json()
    assert {g["id"] for g in d["gauges"]} == {"lcl", "20-std", "40-std", "40-hc", "semi"} and d["assumptions"] and d["currency"] == "EUR"
    assert d["tariffs"]["40-std"]["thresholdEur"] == 4300 and "indicative" in d["note"]


def test_study_from_dimensions(client, wallet_session):
    r = client.post("/shipping/study", json=DIMS, headers=wallet_session["auth_headers"])
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "shippingStudy" and [p["pose"] for p in d["poses"]] == ["reference", "A", "B", "C"]
    assert d["unit"]["unit"] == "mm" and d["source"] == "dimensions" and d["headline"] and d["notices"]


def test_study_from_an_stl_recovers_a_skewed_machine(client, wallet_session):
    stl = binary_stl(box_triangles(2200, 900, 1900, 33))
    body = {"source": {"kind": "file", "filename": "machine.stl", "fileBase64": base64.b64encode(stl).decode()}, "massKg": 1800}
    r = client.post("/shipping/study", json=body, headers=wallet_session["auth_headers"])
    assert r.status_code == 200, r.text
    d = r.json()
    a = next(p for p in d["poses"] if p["pose"] == "A")
    assert abs(a["machine"]["lengthMm"] - 2200) < 5 and abs(a["machine"]["widthMm"] - 900) < 5
    assert d["footprintAreaGainPct"] > 20 and d["source"] == "stl mesh"


def test_price_overrides_change_the_result_and_typos_are_rejected(client, wallet_session):
    h = wallet_session["auth_headers"]
    base = client.post("/shipping/study", json=DIMS, headers=h).json()
    cheaper = client.post("/shipping/study", json={**DIMS, "grid": {"currency": "usd", "tariffs": {"lcl": {"thresholdEur": 1}}}}, headers=h).json()
    assert cheaper["currency"] == "USD" and cheaper["poses"][1]["costing"]["total"] < base["poses"][1]["costing"]["total"]
    r = client.post("/shipping/study", json={**DIMS, "grid": {"tariffs": {"40-sdt": {"thresholdEur": 1}}}}, headers=h)
    assert r.status_code == 422 and "40-sdt" in r.json()["detail"]


@pytest.mark.parametrize("patch", [
    {"massKg": 0}, {"massKg": -5}, {"mode": "air"}, {"unit": "furlong"}, {"surprise": 1},
    {"source": {"kind": "dimensions", "lengthMm": 0, "widthMm": 5, "heightMm": 5}},
    {"source": {"kind": "file", "filename": "a.stl", "fileBase64": "!!!notbase64"}},
    {"source": {"kind": "file", "filename": "a.glb", "fileBase64": "AAAAAAAAAAA="}},
    {"source": {"kind": "file", "filename": "a.stl", "fileBase64": base64.b64encode(b"not a mesh at all").decode()}},
])
def test_bad_requests_are_422(client, wallet_session, patch):
    assert client.post("/shipping/study", json={**DIMS, **patch}, headers=wallet_session["auth_headers"]).status_code == 422


def test_a_fake_step_file_is_refused_before_the_worker_runs(client, wallet_session):
    body = {"source": {"kind": "file", "filename": "m.step", "fileBase64": base64.b64encode(b"this is not a STEP file").decode()}, "massKg": 100}
    assert client.post("/shipping/study", json=body, headers=wallet_session["auth_headers"]).status_code == 415
