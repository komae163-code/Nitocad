"""A coupled assembly comes apart along its mates. Pure Python plus numpy, no CAD kernel: parts are boxes."""
import pytest

np = pytest.importorskip("numpy") if hasattr(pytest, "importorskip") else __import__("numpy")

import coupling
import explode_mesh
from test_coupling import KNOWN, bbox_of, blender


def box_mesh(xmin, xmax, ymin, ymax, zmin, zmax):
    v = [(x, y, z) for x in (xmin, xmax) for y in (ymin, ymax) for z in (zmin, zmax)]
    t = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    return v, t


def meshes_of(parts):
    out = {}
    for p in parts:
        x0, x1, y0, y1, z0, z1 = bbox_of(p["part_type"], p["parameters"])
        px, py, pz = p["position"]
        out[p["name"]] = box_mesh(x0 + px, x1 + px, y0 + py, y1 + py, z0 + pz, z1 + pz)
    return out


def explode(parts, group=None):
    plan = coupling.explode_plan(parts, group=group)
    out = explode_mesh.build(meshes_of(parts), directions=plan["directions"], fixed=plan["fixed"], intended_contact=[],
                             scales=plan["scales"], sequence=plan["sequence"])
    return plan, out, {p["name"]: p["off"] for p in out["parts"]}


def coupled():
    return coupling.couple_parts(blender(), bbox_of=bbox_of, known_types=KNOWN)


def test_every_part_separates_and_the_base_stays():
    plan, out, off = explode(coupled())
    assert out["ok"] and not [w for w in out["warnings"] if "overlapping" in w]
    assert off["motor_base"] == [0.0, 0.0, 0.0]
    assert 0 < off["jar"][2] < off["lid"][2]                  # the lid lifts clear of the jar
    assert off["jar"][0] == off["jar"][1] == 0.0               # straight up, no sideways drift


def test_the_blade_comes_out_of_the_jar():
    _plan, _out, off = explode(coupled())
    jar_top_now = 120 + 200 + off["jar"][2]          # the jar is 120 up on its base and 200 tall
    blade_bottom_now = 130 + off["blade"][2]          # the blade starts 10 above the jar's underside
    assert blade_bottom_now >= jar_top_now - 1e-6


def test_collapsing_is_the_slider_at_zero_and_never_touches_the_placement():
    parts = coupled()
    before = [p["position"] for p in parts]
    explode(parts)
    assert [p["position"] for p in parts] == before


def test_only_the_chosen_subassembly_moves():
    parts = coupling.couple_parts(blender() + [{"name": "knob", "part_type": "cyl", "parameters": {"d": 20, "h": 10},
                                                 "mate": {"type": "face", "to": "motor_base", "face": "+X"}}],
                                  bbox_of=bbox_of, known_types=KNOWN)
    _plan, out, off = explode(parts, group="jar")
    assert off["knob"] == [0.0, 0.0, 0.0] and off["motor_base"] == [0.0, 0.0, 0.0]
    assert off["jar"][2] > 0 and off["lid"][2] > off["jar"][2]


def test_the_assembly_order_comes_from_the_mates():
    _plan, out, _off = explode(coupled())
    assert out["sequence"][0] == "motor_base" and out["sequence"].index("jar") < out["sequence"].index("lid")
