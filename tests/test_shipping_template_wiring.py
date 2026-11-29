"""
Checks cad_templates/shipping_crate.py with a fake kernel (tests/fake_cq.py): the boxes land where crate_boxes() puts them, the crate is
hollow where the machine goes, and the solid spans exactly the OUTER size that is checked against the gauge. Real OpenCASCADE validity
is checked by test_shipping_template_geometry.py where CadQuery is installed.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import importlib.util
import sys

import pytest

import fake_cq
from shipping.crate import build_crate, crate_boxes
from shipping.footprint import Triplet

_FAKED = ("cadquery", "cad_templates", "cad_templates._safe_ops", "cad_templates.shipping_crate")
_saved = {k: sys.modules.get(k) for k in _FAKED}
fake_cq.install()
try:
    _path = _Path(__file__).resolve().parents[1] / "cad_templates" / "shipping_crate.py"
    _spec = importlib.util.spec_from_file_location("cad_templates.shipping_crate", _path)
    tpl = importlib.util.module_from_spec(_spec)
    sys.modules["cad_templates.shipping_crate"] = tpl
    _spec.loader.exec_module(tpl)
finally:
    for _k, _v in _saved.items():            # put sys.modules back so real CadQuery tests in the same session are untouched
        if _v is None:
            sys.modules.pop(_k, None)
        else:
            sys.modules[_k] = _v

P = {"machine_length_mm": 2000, "machine_width_mm": 1500, "machine_height_mm": 1800, "mass_kg": 2000}


def test_the_solid_fills_the_boxes_and_leaves_the_machine_space_empty():
    crate = build_crate(Triplet(2000, 1500, 1800), 2000)
    wp = tpl.generate_shipping_crate(P)
    o, i = crate.outer, crate.inner
    z_floor_top = crate.skid_height_mm + crate.floor_thickness_mm
    for b in crate_boxes(crate):
        assert wp.has(b.x + b.width / 2, b.y + b.depth / 2, b.z + b.height / 2), b.name
    assert not wp.has(0.0, 0.0, z_floor_top + i.height_mm / 2)                      # the middle of the crate, where the machine goes
    assert not wp.has(0.0, 0.0, -1.0) and not wp.has(0.0, 0.0, o.height_mm + 1.0)
    assert not wp.has(o.length_mm / 2 + 1.0, 0.0, 100.0) and not wp.has(0.0, o.width_mm / 2 + 1.0, 100.0)


def test_skids_run_the_full_width_and_leave_the_long_sides_open_for_forks():
    crate = build_crate(Triplet(2000, 1500, 1800), 2000)
    wp = tpl.generate_shipping_crate(P)
    assert crate.skid_count == 2                                                      # 2.25 m long: two skids
    h = crate.skid_height_mm / 2
    half_l, half_w = crate.outer.length_mm / 2, crate.outer.width_mm / 2
    for cx in (-half_l + crate.skid_width_mm / 2, half_l - crate.skid_width_mm / 2):
        assert wp.has(cx, 0.0, h)                                                     # the skid itself
        assert wp.has(cx, half_w - 1.0, h) and wp.has(cx, -half_w + 1.0, h)           # and it runs the whole width
    assert not wp.has(0.0, 0.0, h) and not wp.has(0.0, half_w - 1.0, h)               # between the skids: a fork opening on both long sides


def test_defaults_and_bad_inputs():
    default = tpl.generate_shipping_crate({})                                         # no params at all must build the documented default crate
    d = build_crate(Triplet(1500, 1000, 1200), 800)
    assert default.has(-d.outer.length_mm / 2 + d.skid_width_mm / 2, 0.0, d.skid_height_mm / 2)
    for bad in ({"mass_kg": 0}, {"mass_kg": float("nan")}, {"machine_length_mm": 10}, {"machine_height_mm": 99999}, {"machine_width_mm": "wide"}):
        with pytest.raises(ValueError):
            tpl.generate_shipping_crate({**P, **bad})


def test_describe_reports_sizes_and_gauge_verdicts_without_geometry():
    d = tpl.describe_shipping_crate(P)
    pose = d["poses"][0]
    crate = build_crate(Triplet(2000, 1500, 1800), 2000)
    assert pose["crateOuter"]["lengthMm"] == pytest.approx(crate.outer.length_mm, abs=0.1) and pose["grossKg"] == crate.gross_kg
    assert pose["checks"] and d["notices"]
