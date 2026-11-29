"""Tests for the enclosure layout resolver (enclosure/): pure Python, no CadQuery."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):           # tests/ has no __init__.py: import siblings and the project root by path
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import math

import pytest

from enclosure import boards as B
from enclosure import layout as L

ALL = [b["id"] for b in B.list_boards()]


# ---------------------------------------------------------------- board data audit

@pytest.mark.parametrize("bid", ALL)
def test_board_data_is_physically_consistent(bid):
    b = B.get_board(bid)
    assert b.length > 0 and b.width > 0 and b.pcb_thickness > 0 and b.height_above > 0
    for h in b.holes:
        assert 0 < h.x < b.length and 0 < h.y < b.width and 1.0 < h.d < 6.0, (bid, h)
    for p in b.ports:
        extent = b.length if p.edge in ("S", "N") else b.width
        assert p.edge in B.EDGES and p.width > 0 and p.height > 0
        assert 0 <= p.center - p.width / 2 and p.center + p.width / 2 <= extent + 1e-6, (bid, p.id)
    assert len({p.id for p in b.ports}) == len(b.ports)


def test_board_lookup_is_forgiving():
    assert B.get_board("RPi-4B").id == "rpi4b" and B.get_board("uno r3").id == "uno-r3" and B.get_board("nope") is None
    assert len(ALL) == 21 and len(set(ALL)) == 21


# ---------------------------------------------------------------- every board resolves

@pytest.mark.parametrize("bid", ALL)
@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_every_board_every_rotation_resolves_with_sane_geometry(bid, rot):
    lay = L.resolve({"board": bid, "board_rotation_deg": rot, "ports": "all", "vent_walls": ["N", "S", "lid"]})
    o, w = lay.outer, lay.wall
    ox, oy = lay.board_origin["x"], lay.board_origin["y"]
    bs = lay.board_size
    # the board sits inside the cavity
    assert ox >= w - 1e-6 and oy >= w - 1e-6
    assert ox + bs["L"] <= w + lay.inner["L"] + 1e-6 and oy + bs["W"] <= w + lay.inner["W"] + 1e-6
    for c in lay.wall_cutouts:
        extent = o["L"] if c.wall in ("N", "S") else o["W"]
        assert c.along0 >= -1e-6 and c.along0 + c.width <= extent + 1e-6, (bid, rot, c.name)
        x0, y0, z0, x1, y1, z1 = L.wall_cut_box(lay, c)
        assert z1 > z0 and x1 > x0 and y1 > y0
    for s in lay.standoffs:
        assert s.id < s.od and ox <= s.x <= ox + bs["L"] and oy <= s.y <= oy + bs["W"]
    assert not any("does not fit" in m for m in lay.warnings), lay.warnings


# ---------------------------------------------------------------- rotation maths

def test_rotation_180_mirrors_holes_and_ports():
    b = B.get_board("rpi4b")
    l0, w0, h0, p0 = L.rotate_board(b, 0)
    l2, w2, h2, p2 = L.rotate_board(b, 180)
    assert (l2, w2) == (l0, w0)
    for (x, y, d), (x2, y2, d2) in zip(h0, h2):
        assert math.isclose(x2, l0 - x) and math.isclose(y2, w0 - y) and d == d2
    flip = {"S": "N", "N": "S", "E": "W", "W": "E"}
    for a, c in zip(p0, p2):
        assert c["edge"] == flip[a["edge"]]
        extent = l0 if a["edge"] in ("S", "N") else w0
        assert math.isclose(c["center"], extent - a["center"], abs_tol=1e-9)


def test_rotation_90_swaps_dimensions_and_turns_edges():
    b = B.get_board("rpi4b")
    l1, w1, holes, ports = L.rotate_board(b, 90)
    assert (l1, w1) == (b.width, b.length)
    assert all(0 < x < l1 and 0 < y < w1 for x, y, _ in holes)
    turn = {"S": "W", "W": "N", "N": "E", "E": "S"}
    for orig, new in zip(b.ports, ports):
        assert new["edge"] == turn[orig.edge]


def test_four_quarter_turns_return_to_start():
    b = B.get_board("mega2560")
    one = L.rotate_board(b, 90)
    # apply 90 degrees four times through a stand-in board built from the previous result
    cur = b
    for _ in range(4):
        Lr, Wr, holes, ports = L.rotate_board(cur, 90)
        cur = B.Board(cur.id, cur.name, cur.maker, Lr, Wr, cur.pcb_thickness, tuple(B.Hole(*h) for h in holes),
                      tuple(B.Port(p["id"], p["label"], p["edge"], p["center"], p["width"], p["height"], p["bottom_z"], True) for p in ports),
                      cur.height_above, cur.height_below)
    assert (cur.length, cur.width) == (b.length, b.width)
    for h0, h4 in zip(b.holes, cur.holes):
        assert math.isclose(h0.x, h4.x, abs_tol=1e-9) and math.isclose(h0.y, h4.y, abs_tol=1e-9)
    for p0, p4 in zip(b.ports, cur.ports):
        assert p0.edge == p4.edge and math.isclose(p0.center, p4.center, abs_tol=1e-9)
    assert one[0] == b.width


# ---------------------------------------------------------------- sizing and placement

def test_auto_size_wraps_the_board_and_centres_it():
    lay = L.resolve({"board": "rpi4b", "lid_style": "slip", "side_clearance_mm": 3, "top_clearance_mm": 4, "standoff_height_mm": 4})
    b = B.get_board("rpi4b")
    assert lay.inner["L"] == pytest.approx(b.length + 6) and lay.inner["W"] == pytest.approx(b.width + 6)
    assert lay.inner["H"] == pytest.approx(4 + b.pcb_thickness + b.height_above + 4)
    assert lay.board_origin == {"x": pytest.approx(lay.wall + 3), "y": pytest.approx(lay.wall + 3)}
    assert lay.outer["L"] == pytest.approx(lay.inner["L"] + 2 * lay.wall) and lay.outer["H"] == pytest.approx(lay.inner["H"] + lay.floor)
    assert not lay.bosses and not lay.lid.screw_holes


def test_screw_lid_widens_clearance_for_the_bosses_and_says_so():
    lay = L.resolve({"board": "rpi4b", "lid_style": "screw", "lid_screw_diameter_mm": 3})
    assert lay.inner["L"] == pytest.approx(85 + 2 * (3 * 2.4 - 1))
    assert any("Side clearance increased" in n for n in lay.notes) and not lay.warnings
    assert len(lay.bosses) == 4 and not any("intrudes" in w for w in lay.warnings)


def test_standoffs_sit_on_the_board_holes():
    lay = L.resolve({"board": "rpi4b"})
    b = B.get_board("rpi4b")
    got = sorted((s.x, s.y) for s in lay.standoffs)
    want = sorted((round(lay.board_origin["x"] + h.x, 3), round(lay.board_origin["y"] + h.y, 3)) for h in b.holes)
    assert got == pytest.approx(want) if False else all(math.isclose(g[0], w[0], abs_tol=1e-3) and math.isclose(g[1], w[1], abs_tol=1e-3) for g, w in zip(got, want))
    assert all(s.z0 < lay.floor and s.z0 + s.h > lay.floor + 4 - 1e-9 for s in lay.standoffs)       # embedded in the floor, reaches the PCB
    assert lay.standoffs[0].id == pytest.approx(2.5 * 0.85)                                          # M2.5 pilot for the Pi's 2.75 mm holes


def test_board_without_holes_gets_corner_retainers():
    lay = L.resolve({"board": "esp32-devkitc"})
    assert len(lay.tray_posts) == 4 and len(lay.tray_pads) == 4 and not lay.standoffs
    assert any("no mounting holes" in n for n in lay.notes) and not lay.warnings
    for p in lay.tray_posts:
        area = sum(p.points[i][0] * p.points[(i + 1) % 6][1] - p.points[(i + 1) % 6][0] * p.points[i][1] for i in range(6))
        assert area > 0                                                                               # counter-clockwise


def test_empty_case_uses_the_given_inner_size():
    lay = L.resolve({"board": "none", "inner_length_mm": 80, "inner_width_mm": 50, "inner_height_mm": 30, "lid_style": "slip"})
    assert lay.inner == {"L": 80, "W": 50, "H": 30} and lay.board_origin is None and not lay.standoffs and not lay.wall_cutouts


# ---------------------------------------------------------------- cutouts

def test_port_cutout_is_centred_on_the_connector_with_margin():
    lay = L.resolve({"board": "rpi4b", "port_margin_mm": 2.0, "ports": ["eth"]})
    b = B.get_board("rpi4b")
    p = next(p for p in b.ports if p.id == "eth")
    (c,) = lay.wall_cutouts
    assert c.wall == p.edge and c.width == pytest.approx(p.width + 4)
    base = lay.board_origin["x"] if p.edge in ("S", "N") else lay.board_origin["y"]
    assert c.along0 + c.width / 2 == pytest.approx(base + p.center)
    pcb_top = lay.floor + 4 + b.pcb_thickness
    assert c.z0 == pytest.approx(pcb_top + p.bottom_z - 2.0) and c.height == pytest.approx(p.height + 4)


def test_port_selection_modes_and_errors():
    assert not L.resolve({"board": "rpi4b", "ports": "none"}).wall_cutouts
    assert len(L.resolve({"board": "rpi4b", "ports": "all"}).wall_cutouts) == len(B.get_board("rpi4b").ports)
    default = L.resolve({"board": "rpi4b"}).wall_cutouts
    assert {c.name[4:].lower() for c in default} <= {p.id.replace("-", "").replace("_", "") for p in B.get_board("rpi4b").ports}
    with pytest.raises(L.EnclosureInputError, match="Unknown port"):
        L.resolve({"board": "rpi4b", "ports": ["warp-drive"]})


def test_wall_cut_box_pierces_exactly_its_wall():
    lay = L.resolve({"board": "rpi4b", "ports": "all", "lid_style": "slip"})
    o, w = lay.outer, lay.wall
    for c in lay.wall_cutouts:
        x0, y0, z0, x1, y1, z1 = L.wall_cut_box(lay, c)
        if c.wall == "S":
            assert y0 < 0 and y1 == pytest.approx(w + 1)
        if c.wall == "N":
            assert y1 > o["W"] and y0 == pytest.approx(o["W"] - w - 1)
        if c.wall == "W":
            assert x0 < 0 and x1 == pytest.approx(w + 1)
        if c.wall == "E":
            assert x1 > o["L"] and x0 == pytest.approx(o["L"] - w - 1)


def test_custom_cutouts_on_every_wall_and_the_lid():
    cuts = [{"id": "a", "wall": "S", "shape": "rect", "cx": 10, "z": 3, "w": 12, "h": 6},
            {"id": "b", "wall": "N", "shape": "rect", "cx": 10, "z": 3, "w": 12, "h": 6},
            {"id": "c", "wall": "E", "shape": "circle", "cx": 20, "z": 8, "d": 7},
            {"id": "d", "wall": "W", "shape": "circle", "cx": 20, "z": 8, "d": 7},
            {"id": "e", "wall": "lid", "shape": "circle", "cx": 30, "z": 20, "d": 5}]
    lay = L.resolve({"board": "none", "inner_length_mm": 80, "inner_width_mm": 50, "inner_height_mm": 30, "cutouts": cuts, "lid_style": "slip"})
    by = {c.name: c for c in lay.wall_cutouts}
    w, f = lay.wall, lay.floor
    assert by["customA"].along0 == pytest.approx(w + 10)                        # S wall: measured from the low-x end
    assert by["customB"].along0 == pytest.approx(w + 80 - 10 - 12)              # N wall: viewed from outside, left is high x
    assert by["customC"].along0 + by["customC"].width / 2 == pytest.approx(w + 20)      # E wall: from the low-y end
    assert by["customD"].along0 + by["customD"].width / 2 == pytest.approx(w + 50 - 20)  # W wall: from the high-y end
    assert by["customA"].z0 == pytest.approx(f + 3) and by["customC"].z0 == pytest.approx(f + 8 - 3.5)
    (lc,) = lay.lid.cutouts
    assert lc.shape == "circle" and lc.x0 + lc.w / 2 == pytest.approx(w + 30)
    assert lc.y0 + lc.h / 2 == pytest.approx(lay.outer["W"] - (w + 20))         # lid is mirrored in Y


@pytest.mark.parametrize("bad", [
    {"wall": "Q", "shape": "rect", "w": 1, "h": 1}, {"wall": "N", "shape": "hex"}, {"wall": "N", "shape": "rect", "w": 0, "h": 5},
    {"wall": "N", "shape": "circle", "d": 0}, "nope", {"wall": "N", "shape": "rect", "w": float("nan"), "h": 1},
])
def test_malformed_cutouts_are_rejected(bad):
    with pytest.raises(L.EnclosureInputError):
        L.resolve({"board": "none", "cutouts": [bad]})


# ---------------------------------------------------------------- vents

def test_vents_dodge_ports_and_never_overlap_cutouts():
    lay = L.resolve({"board": "rpi4b", "ports": "all", "vent_walls": ["S", "N", "E", "W"]})
    for wall in "NESW":
        spans = sorted((c.along0, c.along0 + c.width, c.name) for c in lay.wall_cutouts if c.wall == wall)
        for (a0, a1, n1), (b0, b1, n2) in zip(spans, spans[1:]):
            assert a1 <= b0 + 1e-6, (wall, n1, n2)
    assert any("vent slot" in n and "skipped" in n for n in lay.notes)


def test_vent_counts_and_lid_vents():
    lay = L.resolve({"board": "none", "inner_length_mm": 80, "inner_width_mm": 50, "inner_height_mm": 30,
                     "vent_walls": ["N", "lid"], "vent_slot_width_mm": 2, "vent_gap_mm": 3})
    n_wall = sum(1 for c in lay.wall_cutouts if c.name.startswith("ventN"))
    assert n_wall == math.floor((80 - 14) / 5)
    assert sum(1 for c in lay.lid.cutouts if c.name.startswith("ventLid")) == math.floor((80 - 16) / 5)
    with pytest.raises(L.EnclosureInputError):
        L.resolve({"board": "none", "vent_walls": ["up"]})


# ---------------------------------------------------------------- lid

def test_lid_is_mirrored_in_y_and_lip_clears_the_cavity():
    lay = L.resolve({"board": "rpi4b", "lid_style": "screw", "lip_clearance_mm": 0.3, "lip_height_mm": 2.5})
    lip = lay.lid.lip
    assert lip["out_l"] == pytest.approx(lay.inner["L"] - 0.6) and lip["in_l"] == pytest.approx(lip["out_l"] - 2 * L.LIP_W)
    assert lip["out_x0"] == pytest.approx(lay.wall + 0.3)
    for b, hole, notch in zip(lay.bosses, lay.lid.screw_holes, lay.lid.boss_notches):
        assert hole["x"] == pytest.approx(b.x) and hole["y"] == pytest.approx(lay.outer["W"] - b.y)
        assert hole["d"] == pytest.approx(3 + 0.5) and notch["d"] == pytest.approx(b.od + 0.8)
    assert lay.lid_offset_x == pytest.approx(lay.outer["L"] + 12)


def test_no_lip_when_the_cavity_is_too_small_or_lip_is_zero():
    assert L.make_lip(2.4, 4.0, 4.0, 2.5, 0.25, 1.0) is None            # ring would have no room (not reachable through the clamped inputs)
    assert L.make_lip(2.4, 90.0, 60.0, 0.3, 0.25, 1.0) is None          # a lip under 0.4 mm is not printable
    assert L.resolve({"board": "rpi4b", "lip_height_mm": 0}).lid.lip is None


# ---------------------------------------------------------------- validation and clamping

@pytest.mark.parametrize("bad", [{"board": "warp9"}, {"board_rotation_deg": 45}, {"lid_style": "glue"}, {"wall_mm": "thick"},
                                 {"wall_mm": float("inf")}, {"ports": 7}, {"cutouts": "x"}])
def test_bad_parameters_raise(bad):
    with pytest.raises(L.EnclosureInputError):
        L.resolve({"board": "rpi4b", **bad})


def test_out_of_range_values_are_clamped_with_a_warning():
    lay = L.resolve({"board": "rpi4b", "wall_mm": 0.4, "standoff_height_mm": 99})
    assert lay.wall == 1.2 and lay.standoffs[0].h == pytest.approx(15 + 0.5)
    assert any("wall_mm" in w for w in lay.warnings) and any("standoff_height_mm" in w for w in lay.warnings)


def test_manual_size_too_small_for_the_board_is_reported_not_hidden():
    lay = L.resolve({"board": "rpi4b", "auto_size": False, "inner_length_mm": 60, "inner_width_mm": 40, "inner_height_mm": 12})
    assert any("does not fit" in w for w in lay.warnings) and any("tall" in w for w in lay.warnings)


def test_hardware_summary_and_json_view():
    lay = L.resolve({"board": "rpi4b", "lid_style": "screw"})
    assert "4 x M2.5" in lay.hardware and "4 x M3" in lay.hardware
    d = L.to_dict(lay)
    import json
    json.dumps(d)                                                                                     # fully serialisable
    assert d["board"]["id"] == "rpi4b" and "params" not in d
