"""Runs the FEA pipeline with the REAL gmsh and CalculiX. Skipped when either is missing, so it only guards where it can run."""
import shutil
import tempfile
from pathlib import Path

import pytest

gmsh = pytest.importorskip("gmsh")
cq = pytest.importorskip("cadquery")
pytestmark = pytest.mark.skipif(shutil.which("ccx") is None and shutil.which("ccx_2.21") is None, reason="CalculiX (ccx) not installed")


def _beam_step(length=1000.0, side=100.0) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "beam.step"
        cq.exporters.export(cq.Workplane("XY").box(length, side, side, centered=(False, True, True)), str(p))
        return p.read_bytes()


def test_cantilever_matches_beam_theory_with_real_calculix():
    from fea import service
    req = {"material": {"name": "S235 steel"}, "supports": [{"selector": {"strategy": "minXPlanar"}}],
           "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1000.0, "unit": "N"}}],
           "mesh": {"elementOrder": 2, "sizeMm": 25}, "expectedMaxExtentMm": 1000}
    out = service.run_static(_beam_step(), req)["summary"]
    expected_mm = 1000.0 * 1.0 ** 3 / (3 * 210e9 * (0.1 ** 4 / 12)) * 1000.0     # P L^3 / 3 E I, in mm
    assert out["maxDisplacementMm"] == pytest.approx(expected_mm, rel=0.05)
    assert out["maxVonMisesMpa"] == pytest.approx(6.0, rel=0.10)                 # M c / I = 6 MPa at the root


@pytest.mark.parametrize("size_mm", [25, 40, 100])
def test_real_calculix_accepts_decks_at_other_element_sizes(size_mm):
    # The metre-deck bug depended on element size, so it needs more than one size to stay fixed.
    from fea import service
    req = {"material": {"name": "S235 steel"}, "supports": [{"selector": {"strategy": "minXPlanar"}}],
           "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1000.0, "unit": "N"}}],
           "mesh": {"elementOrder": 2, "sizeMm": size_mm}, "expectedMaxExtentMm": 1000}
    assert service.run_static(_beam_step(), req)["summary"]["maxDisplacementMm"] > 0


def test_meshing_works_from_a_worker_thread():
    # Regression: gmsh.initialize() raised "signal only works in main thread" off the main thread, and the web routes and the
    # job pool both run it in worker threads. Direct calls in the main thread (every other test) never showed it.
    from concurrent.futures import ThreadPoolExecutor
    from fea import mesh
    with ThreadPoolExecutor(max_workers=1) as pool:
        data, _ = pool.submit(mesh.preprocess_step, _beam_step(), [{"selector": {"strategy": "minXPlanar"}}],
                              [{"selector": {"strategy": "maxXPlanar"}}], element_order=2, mesh_size_m=0.05).result()
    assert len(data.tet10) > 100


def test_static_analysis_through_http_runs_in_a_worker_thread(client, wallet_session):
    import base64
    import time
    h = wallet_session["auth_headers"]
    body = {"stepBase64": base64.b64encode(_beam_step()).decode(), "material": {"name": "S235 steel"},
            "supports": [{"selector": {"strategy": "minXPlanar"}}],
            "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1000.0, "unit": "N"}}],
            "mesh": {"elementOrder": 2, "sizeMm": 25}, "expectedMaxExtentMm": 1000}
    r = client.post("/fea/static", json=body, headers=h)
    assert r.status_code == 202, r.text
    jid = r.json()["jobId"]
    for _ in range(600):
        job = client.get(f"/fea/jobs/{jid}", headers=h).json()
        if job["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert job["status"] == "done", job
    assert job["result"]["summary"]["maxDisplacementMm"] == pytest.approx(0.1905, rel=0.05)
