"""
Real-geometry checks for the enclosure template. Needs CadQuery/OCCT, so it is marked requires_cadquery like
test_template_geometry.py:

    pytest -m requires_cadquery tests/test_enclosure_geometry.py

test_enclosure_template_wiring.py already proves the coordinates with a fake kernel; this file proves the same
placements and that the solids are valid, whole and the right size in the real kernel. It was written without a
CadQuery install to run it on: run it before you trust the template, and treat a failure as a real finding.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):           # tests/ has no __init__.py: import siblings and the project root by path
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
cq = pytest.importorskip("cadquery", reason="requires a real CadQuery/OCCT install")

from cad_templates import TEMPLATES  # noqa: E402
from enclosure import boards as B  # noqa: E402
from enclosure import layout as L  # noqa: E402

pytestmark = pytest.mark.requires_cadquery
GEN = TEMPLATES["enclosure"]
BOARDS = [b["id"] for b in B.list_boards()]


def solids(wp):
    return wp.solids().vals()


def inside(wp, x, y, z):
    return any(s.isInside(cq.Vector(x, y, z)) for s in solids(wp))


def volume(wp):
    return sum(s.Volume() for s in solids(wp))


def test_template_is_registered_and_builds_with_no_parameters():
    wp = GEN({})
    assert len(solids(wp)) == 2 and all(s.isValid() for s in solids(wp))


@pytest.mark.parametrize("bid", BOARDS)
def test_every_board_gives_one_valid_solid_for_case_and_for_lid(bid):
    for part in ("case", "lid"):
        ss = solids(GEN({"board": bid, "part": part, "ports": "all", "vent_walls": ["N", "lid"]}))
        assert len(ss) == 1, (bid, part, len(ss))
        assert ss[0].isValid() and ss[0].Volume() > 1.0, (bid, part)


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
@pytest.mark.parametrize("style", ["screw", "slip"])
def test_rotations_and_lid_styles_build(rot, style):
    wp = GEN({"board": "rpi4b", "board_rotation_deg": rot, "lid_style": style})
    assert all(s.isValid() for s in solids(wp)) and len(solids(wp)) == 2


def test_case_bounding_box_matches_the_resolved_outer_size():
    lay = L.resolve({"board": "rpi5"})
    b = GEN({"board": "rpi5", "part": "case"}).val().BoundingBox()
    assert b.xlen == pytest.approx(lay.outer["L"], abs=0.05)
    assert b.ylen == pytest.approx(lay.outer["W"], abs=0.05)
    assert b.zlen == pytest.approx(lay.outer["H"], abs=0.05)


def test_both_parts_sit_side_by_side_by_the_layout_gap():
    lay = L.resolve({"board": "rpi4b", "layout_gap_mm": 15})
    b = GEN({"board": "rpi4b", "layout_gap_mm": 15}).val().BoundingBox()
    assert b.xlen == pytest.approx(2 * lay.outer["L"] + 15, abs=0.05)


def test_every_port_cutout_is_open_in_the_real_solid_and_the_wall_above_it_is_not():
    p = {"board": "rpi4b", "ports": "all", "lid_style": "slip"}
    lay = L.resolve(p)
    case = GEN({**p, "part": "case"})
    o, w = lay.outer, lay.wall
    for c in lay.wall_cutouts:
        along, z = c.along0 + c.width / 2, c.z0 + c.height / 2
        x, y = {"S": (along, w / 2), "N": (along, o["W"] - w / 2), "W": (w / 2, along), "E": (o["L"] - w / 2, along)}[c.wall]
        assert not inside(case, x, y, z), c.name
        if c.z0 + c.height + 0.5 < o["H"] - 0.3:
            neighbours = [d for d in lay.wall_cutouts if d is not c and d.wall == c.wall
                          and d.along0 - 0.5 <= along <= d.along0 + d.width + 0.5 and d.z0 <= c.z0 + c.height + 0.5 <= d.z0 + d.height]
            if not neighbours:
                assert inside(case, x, y, c.z0 + c.height + 0.5), c.name


def test_standoffs_and_screw_bosses_are_hollow_posts():
    lay = L.resolve({"board": "rpi4b"})
    case = GEN({"board": "rpi4b", "part": "case"})
    for s in lay.standoffs + lay.bosses:
        zc = s.z0 + s.h / 2
        assert inside(case, s.x + (s.od / 2 + s.id / 2) / 2, s.y, zc), s.name
        assert not inside(case, s.x, s.y, zc), s.name


def test_lid_has_screw_holes_and_a_hollow_lip():
    lay = L.resolve({"board": "rpi4b", "lid_style": "screw"})
    lid = GEN({"board": "rpi4b", "lid_style": "screw", "part": "lid"})
    ox, t, o, lp = lay.lid_offset_x, lay.lid.thickness, lay.outer, lay.lid.lip
    for h in lay.lid.screw_holes:
        assert not inside(lid, ox + h["x"], h["y"], t / 2)
    assert inside(lid, ox + lp["out_x0"] + 0.6, o["W"] / 2 + 0.3, t + 1.0)
    assert not inside(lid, ox + o["L"] / 2, o["W"] / 2, t + 1.0)


def test_features_remove_material_in_the_expected_direction():
    base = {"board": "rpi4b", "part": "case", "lid_style": "slip"}
    v_none = volume(GEN({**base, "ports": "none"}))
    v_all = volume(GEN({**base, "ports": "all"}))
    v_vent = volume(GEN({**base, "ports": "none", "vent_walls": ["N", "S"]}))
    assert v_all < v_none and v_vent < v_none
    assert volume(GEN({**base, "wall_mm": 3.5})) > volume(GEN({**base, "wall_mm": 2.0}))


def test_circle_cutout_on_the_lid_and_a_wall():
    p = {"board": "none", "inner_length_mm": 80, "inner_width_mm": 60, "inner_height_mm": 30, "lid_style": "slip",
         "cutouts": [{"id": 1, "wall": "N", "shape": "circle", "cx": 20, "z": 10, "d": 8}, {"id": 2, "wall": "lid", "shape": "circle", "cx": 40, "z": 30, "d": 10}]}
    lay = L.resolve(p)
    case, lid = GEN({**p, "part": "case"}), GEN({**p, "part": "lid"})
    c = lay.wall_cutouts[0]
    assert not inside(case, c.along0 + c.width / 2, lay.outer["W"] - lay.wall / 2, c.z0 + c.height / 2)
    lc = lay.lid.cutouts[0]
    assert not inside(lid, lay.lid_offset_x + lc.x0 + lc.w / 2, lc.y0 + lc.h / 2, lay.lid.thickness / 2)


def test_validator_to_template_contract_for_clamped_inputs():
    from validator import validate_parameters
    for request in ({"wall_mm": 0.2}, {"standoff_height_mm": 40}, {"inner_length_mm": 5000, "board": "none"}, {"lip_clearance_mm": 9}):
        params, res = validate_parameters("enclosure", request)
        assert not res.errors, request
        assert all(s.isValid() for s in solids(GEN(dict(params)))), request
