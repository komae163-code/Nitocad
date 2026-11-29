"""
Checks that cad_templates/enclosure.py puts every feature where the layout says it should be, using a fake CadQuery
that models solids as point-membership functions (tests/fake_cq.py). It proves the coordinate and boolean wiring.
It does NOT prove the real OpenCASCADE solids are valid: tests/test_enclosure_geometry.py does that where CadQuery exists.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):           # tests/ has no __init__.py: import siblings and the project root by path
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import importlib.util
import pathlib
import sys

import pytest

from enclosure import layout as L

import fake_cq

_FAKED = ("cadquery", "cad_templates", "cad_templates._safe_ops", "cad_templates.enclosure")
_saved = {k: sys.modules.get(k) for k in _FAKED}
fake_cq.install()
try:
    _path = pathlib.Path(__file__).resolve().parents[1] / "cad_templates" / "enclosure.py"
    _spec = importlib.util.spec_from_file_location("cad_templates.enclosure", _path)
    tpl = importlib.util.module_from_spec(_spec)
    sys.modules["cad_templates.enclosure"] = tpl
    _spec.loader.exec_module(tpl)            # binds the fake kernel into the template's own globals
finally:
    for _k, _v in _saved.items():            # then put sys.modules back, so real CadQuery tests in the same session are untouched
        if _v is None:
            sys.modules.pop(_k, None)
        else:
            sys.modules[_k] = _v

BASE = {"board": "rpi4b", "vent_walls": ["N"], "lid_style": "screw"}


def _mid_wall_point(lay, c):
    """A point in the middle of the wall thickness and of the cutout."""
    o, w = lay.outer, lay.wall
    along = c.along0 + c.width / 2
    z = c.z0 + c.height / 2
    return {"S": (along, w / 2, z), "N": (along, o["W"] - w / 2, z), "W": (w / 2, along, z), "E": (o["L"] - w / 2, along, z)}[c.wall]


def test_case_shell_floor_and_cavity():
    lay = L.resolve(BASE)
    case = tpl.generate_enclosure({**BASE, "part": "case"})
    o, w, f = lay.outer, lay.wall, lay.floor
    assert case.has(o["L"] / 2, o["W"] / 2, f / 2)                            # floor
    assert case.has(w / 2, 10.0, f + 3)                                       # a west wall point clear of the microSD cutout
    assert not case.has(o["L"] / 2 + 1.1, o["W"] / 2 + 0.7, f + lay.inner["H"] - 0.3)   # open cavity (clear of posts)
    assert not case.has(o["L"] / 2, o["W"] / 2, o["H"] + 1)                    # nothing above the rim
    assert not case.has(-0.5, 5, 5) and not case.has(o["L"] + 0.5, 5, 5)


def test_every_wall_cutout_is_open_and_its_neighbours_are_solid():
    lay = L.resolve({**BASE, "ports": "all", "vent_walls": ["N", "S"]})
    case = tpl.generate_enclosure({**BASE, "ports": "all", "vent_walls": ["N", "S"], "part": "case"})
    assert lay.wall_cutouts
    for c in lay.wall_cutouts:
        assert not case.has(*_mid_wall_point(lay, c)), c.name
        x, y, z = _mid_wall_point(lay, c)
        # just above the cutout (still in the wall) is solid unless another cutout is there
        probe = (x, y, c.z0 + c.height + 0.4)
        others = [d for d in lay.wall_cutouts if d is not c and d.wall == c.wall and d.along0 - 0.5 <= (probe[0] if c.wall in "NS" else probe[1]) <= d.along0 + d.width + 0.5]
        if not others and probe[2] < lay.outer["H"] - 0.2:
            assert case.has(*probe), c.name


def test_standoffs_and_bosses_are_annuli_in_the_right_place():
    lay = L.resolve(BASE)
    case = tpl.generate_enclosure({**BASE, "part": "case"})
    for s in lay.standoffs + lay.bosses:
        zc = s.z0 + s.h / 2
        ring = (s.od / 2 + s.id / 2) / 2
        assert case.has(s.x + ring, s.y, zc), s.name                       # the wall of the post
        assert not case.has(s.x, s.y, zc), s.name                          # the pilot hole
    top = lay.bosses[0]
    assert not case.has(top.x + (top.od / 2 + top.id / 2) / 2, top.y, lay.floor + lay.inner["H"] + 0.1)   # bosses stop below the rim


def test_standoff_tops_reach_pcb_height():
    lay = L.resolve({**BASE, "standoff_height_mm": 5})
    case = tpl.generate_enclosure({**BASE, "standoff_height_mm": 5, "part": "case"})
    s = lay.standoffs[0]
    ring = (s.od / 2 + s.id / 2) / 2
    assert case.has(s.x + ring, s.y, lay.floor + 4.9) and not case.has(s.x + ring, s.y, lay.floor + 5.1)


def test_circle_cutouts_cut_through_each_wall():
    cuts = [{"id": k, "wall": w, "shape": "circle", "cx": 20, "z": 10, "d": 8} for k, w in enumerate("NESW", 1)]
    p = {"board": "none", "inner_length_mm": 80, "inner_width_mm": 60, "inner_height_mm": 30, "lid_style": "slip", "cutouts": cuts}
    lay = L.resolve(p)
    case = tpl.generate_enclosure({**p, "part": "case"})
    assert len(lay.wall_cutouts) == 4
    for c in lay.wall_cutouts:
        x, y, z = _mid_wall_point(lay, c)
        assert not case.has(x, y, z), c.wall
        r = c.width / 2
        off = r + 0.6                                                            # just outside the hole, along the wall
        px, py = (x + off, y) if c.wall in "NS" else (x, y + off)
        assert case.has(px, py, z), c.wall


def test_tray_retainers_for_boards_without_holes():
    p = {"board": "esp32-devkitc", "lid_style": "slip"}
    lay = L.resolve(p)
    case = tpl.generate_enclosure({**p, "part": "case"})
    assert len(lay.tray_posts) == 4
    for post in lay.tray_posts:
        (x1, y1), (x2, y2) = post.points[0], post.points[1]               # counter-clockwise: the inside is to the left of each edge
        ex, ey = x2 - x1, y2 - y1
        n = (ex ** 2 + ey ** 2) ** 0.5
        inside = ((x1 + x2) / 2 - 0.3 * ey / n, (y1 + y2) / 2 + 0.3 * ex / n)
        outside = ((x1 + x2) / 2 + 0.3 * ey / n, (y1 + y2) / 2 - 0.3 * ex / n)
        z = post.z0 + post.h / 2
        assert case.has(*inside, z) and not case.has(*outside, z), post.name
    for pad in lay.tray_pads:
        assert case.has(pad.x0 + pad.w / 2, pad.y0 + pad.h / 2, lay.floor + 1.0) and pad.height > 0


def test_lid_plate_lip_holes_notches_and_cutouts():
    p = {**BASE, "vent_walls": ["lid"], "cutouts": [{"id": 1, "wall": "lid", "shape": "rect", "cx": 10, "z": 10, "w": 8, "h": 6}]}
    lay = L.resolve(p)
    lid = tpl.generate_enclosure({**p, "part": "lid"})
    ox, t, o = lay.lid_offset_x, lay.lid.thickness, lay.outer
    lp = lay.lid.lip
    ymid = o["W"] / 2 + 0.3
    assert lid.has(ox + 2, ymid, t / 2)                                              # plate
    assert not lid.has(ox + 2, ymid, -0.2) and not lid.has(ox + 2, ymid, t + lp["h"] + 0.2)
    ring_x = ox + lp["out_x0"] + 0.6
    assert lid.has(ring_x, ymid, t + 1.0)                                            # lip ring (west side), clear of the notches
    assert not lid.has(ox + lp["in_x0"] + 2.0, ymid, t + 1.0)                        # inside the ring is open
    assert lay.lid.screw_holes and lay.lid.boss_notches
    for h in lay.lid.screw_holes:
        assert not lid.has(ox + h["x"], h["y"], t / 2)                               # screw hole through the plate
    for n in lay.lid.boss_notches:
        west = n["x"] < o["L"] / 2
        near = (ox + (lp["out_x0"] + 0.6 if west else lp["out_x0"] + lp["out_l"] - 0.6), n["y"])   # a ring point inside this notch's radius
        assert ((near[0] - ox - n["x"]) ** 2 + (near[1] - n["y"]) ** 2) ** 0.5 < n["d"] / 2
        assert not lid.has(*near, t + 1.0), n["name"]                                # ring is notched away here...
        assert lid.has(*near, t / 2), n["name"]                                      # ...but the plate under it stays
    assert lay.lid.cutouts
    for c in lay.lid.cutouts:
        assert not lid.has(ox + c.x0 + c.w / 2, c.y0 + c.h / 2, t / 2), c.name        # vents and the custom cutout
        assert lid.has(ox + c.x0 + c.w / 2, c.y0 - 0.6, t / 2) or c.y0 < 1.0         # solid plate just beside it


def test_both_parts_share_a_plate_without_touching():
    both = tpl.generate_enclosure({**BASE})
    lay = L.resolve(BASE)
    o = lay.outer
    gap_mid = o["L"] + (lay.lid_offset_x - o["L"]) / 2
    assert not both.has(gap_mid, o["W"] / 2, 1.0)
    assert both.has(o["L"] / 2, o["W"] / 2, lay.floor / 2) and both.has(lay.lid_offset_x + 2, o["W"] / 2 + 0.3, lay.lid.thickness / 2)


def test_bad_inputs_become_plain_value_errors():
    for bad in ({"board": "warp9"}, {"part": "half"}, {"ports": ["nope"]}, {"lid_style": "glue"}):
        with pytest.raises(ValueError):
            tpl.generate_enclosure({"board": "rpi4b", **bad})
    assert tpl.describe_enclosure({"board": "rpi5"})["board"]["id"] == "rpi5"
    with pytest.raises(ValueError):
        tpl.describe_enclosure({"board": "warp9"})
