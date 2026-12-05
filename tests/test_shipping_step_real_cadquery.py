"""
A real STEP file, converted with real CadQuery, through POST /shipping/study. The repo's sandboxed converter (file_import) is replaced
by a stand-in with the same contract (format_of, sniff_cad, async process_cad -> {"stl": bytes}), so what is exercised for real is
STEP writing and reading, tessellation, STL parsing, the footprint search and the units. Run it again against the real
file_import by deleting the monkeypatch fixture.
"""
import base64
import sys
import tempfile
import types
from pathlib import Path

import pytest

cq = pytest.importorskip("cadquery")


@pytest.fixture(autouse=True)
def stand_in_converter(monkeypatch):
    mod = types.ModuleType("file_import")

    class UnsupportedUpload(ValueError):
        pass

    def format_of(name):
        return name.rsplit(".", 1)[-1].lower().replace("stp", "step")

    def sniff_cad(fmt, head):
        return b"ISO-10303" in head if fmt == "step" else True

    async def process_cad(data, fmt, _a, _b):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "in.step", Path(d) / "out.stl"
            src.write_bytes(data)
            shape = cq.importers.importStep(str(src))
            cq.exporters.export(shape, str(out), tolerance=0.05, angularTolerance=0.1)
            return {"stl": out.read_bytes()}

    mod.UnsupportedUpload, mod.format_of, mod.sniff_cad, mod.process_cad = UnsupportedUpload, format_of, sniff_cad, process_cad
    monkeypatch.setitem(sys.modules, "file_import", mod)


def _step_b64(wp) -> str:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "m.step"
        cq.exporters.export(wp, str(p))
        return base64.b64encode(p.read_bytes()).decode()


def _pose(client, headers, wp, name="machine.step", **extra):
    body = {"source": {"kind": "file", "filename": name, "fileBase64": _step_b64(wp)}, "massKg": 1800, **extra}
    r = client.post("/shipping/study", json=body, headers=headers)
    assert r.status_code == 200, r.text
    d = r.json()
    return d, next(p for p in d["poses"] if p["pose"] == "A")


def test_step_box_gives_its_real_dimensions_in_mm(client, wallet_session):
    d, a = _pose(client, wallet_session["auth_headers"], cq.Workplane("XY").box(2200, 900, 1900, centered=False))
    assert d["source"].startswith("step file") and d["unit"]["unit"] == "mm"
    assert sorted([a["machine"]["lengthMm"], a["machine"]["widthMm"], a["machine"]["heightMm"]]) == pytest.approx([900, 1900, 2200], abs=3)


def test_step_machine_turned_33_degrees_is_straightened(client, wallet_session):
    wp = cq.Workplane("XY").box(2200, 900, 1900, centered=False).rotate((0, 0, 0), (0, 0, 1), 33)
    d, a = _pose(client, wallet_session["auth_headers"], wp)
    assert abs(a["machine"]["lengthMm"] - 2200) < 5 and abs(a["machine"]["widthMm"] - 900) < 5
    assert d["footprintAreaGainPct"] > 20


def test_step_with_curved_surfaces_and_holes(client, wallet_session):
    wp = cq.Workplane("XY").box(1200, 800, 1000, centered=False).faces(">Z").workplane().hole(120).edges("|Z").fillet(40)
    _, a = _pose(client, wallet_session["auth_headers"], wp)
    assert sorted([a["machine"]["lengthMm"], a["machine"]["widthMm"]]) == pytest.approx([800, 1200], abs=3)
    assert a["machine"]["heightMm"] == pytest.approx(1000, abs=3)


def test_a_text_file_named_step_is_refused(client, wallet_session):
    # 422 here because the stand-in's UnsupportedUpload is a ValueError. With the repo's real class the route may answer 415 or 422,
    # depending on its base class and on any app-level handler. Check which one the front end expects.
    body = {"source": {"kind": "file", "filename": "x.step", "fileBase64": base64.b64encode(b"hello").decode()}, "massKg": 100}
    r = client.post("/shipping/study", json=body, headers=wallet_session["auth_headers"])
    assert r.status_code in (415, 422) and "step" in r.json()["detail"].lower()
