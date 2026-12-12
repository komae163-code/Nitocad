"""Detailed bearing and pillow-block housing geometry. Needs the CadQuery kernel (skipped where it is not installed).

These are the checks that could not be run when the templates were written, so if one fails the likely cause is
a boolean in cad_templates/bearings.py. The templates fall back to the plain ring, so a failure here shows up as
a bearing that is a ring, not as a crash: test_detailed_bearing_is_not_the_fallback catches that."""
import math

import pytest

cq = pytest.importorskip("cadquery")

import bearing_geometry as bg  # noqa: E402
from assembly import check_interference  # noqa: E402
from cad_templates import TEMPLATES  # noqa: E402


def solid(part_type, **params):
    return TEMPLATES[part_type](params).val()


def ring_volume(d, D, B):
    return bg.bearing_ring_volume(d, D, B)


def test_detailed_bearing_is_not_the_fallback():
    s = solid("std_bearing", designation="6205")
    assert s.isValid()
    assert s.Volume() < 0.9 * ring_volume(25, 52, 15)        # grooves, gaps between balls: clearly less than a solid ring
    assert s.Volume() > 0.4 * ring_volume(25, 52, 15)


def test_detailed_bearing_is_one_solid_with_the_catalogue_envelope():
    wp = TEMPLATES["std_bearing"]({"designation": "6205"})
    assert len(wp.solids().vals()) == 1                       # rings, balls and cage fused
    bb = wp.val().BoundingBox()
    assert bb.xlen == pytest.approx(52.0, abs=0.01) and bb.ylen == pytest.approx(52.0, abs=0.01)
    assert bb.zmin == pytest.approx(0.0, abs=0.01) and bb.zlen == pytest.approx(15.0, abs=0.01)


def test_envelope_option_is_the_plain_ring():
    s = solid("std_bearing", designation="6205", detail="envelope")
    assert s.Volume() == pytest.approx(ring_volume(25, 52, 15), rel=1e-3)


def test_bearing_template_takes_the_same_options():
    s = solid("bearing", inner_diameter_mm=8, outer_diameter_mm=22, width_mm=7)
    assert s.isValid() and s.Volume() < 0.9 * ring_volume(8, 22, 7)
    plain = solid("bearing", inner_diameter_mm=8, outer_diameter_mm=22, width_mm=7, detail="envelope")
    assert plain.Volume() == pytest.approx(ring_volume(8, 22, 7), rel=1e-3)


def test_seals_add_material_and_keep_the_envelope():
    open_b = solid("std_bearing", designation="6205")
    sealed = solid("std_bearing", designation="6205", seals=True)
    assert sealed.isValid() and sealed.Volume() > open_b.Volume()
    assert sealed.BoundingBox().zlen == pytest.approx(15.0, abs=0.01)
    assert solid("std_bearing", designation="6205-2RS").Volume() == pytest.approx(sealed.Volume(), rel=1e-6)


def test_every_table_bearing_builds_detailed():
    from standards_data import BEARINGS
    for des in BEARINGS:
        s = solid("std_bearing", designation=des)
        d, D, B = BEARINGS[des][:3]
        assert s.isValid() and s.Volume() < 0.95 * ring_volume(d, D, B), des


def test_shaft_in_a_detailed_bearing_bore_is_a_clean_fit():
    shaft = TEMPLATES["shaft"]({"diameter_mm": 25, "length_mm": 60}).val()
    bearing = TEMPLATES["std_bearing"]({"designation": "6205"}).val().moved(cq.Location(cq.Vector(0, 0, 20)))
    overlaps, failures = check_interference([("shaft", shaft), ("bearing", bearing)])
    assert overlaps == [] and failures == []


# ------------------------------------------------------------------ housing ---

def test_pillow_block_is_one_valid_solid_with_the_planned_envelope():
    wp = TEMPLATES["pillow_block"]({"designation": "6205"})
    s = wp.val()
    assert s.isValid() and len(wp.solids().vals()) == 1
    h = bg.pillow_block_plan(52, 15, 25)
    bb = s.BoundingBox()
    assert bb.zmin == pytest.approx(0.0, abs=0.01) and bb.zlen == pytest.approx(h["length"], abs=0.01)
    assert bb.xlen == pytest.approx(h["foot_width"], abs=0.01)
    assert bb.ymax == pytest.approx(h["outer_radius"], abs=0.01) and bb.ymin == pytest.approx(-h["outer_radius"], abs=0.01)


def test_bearing_sits_in_the_seat_and_shaft_passes_through_with_no_interference():
    h = bg.pillow_block_plan(52, 15, 25)
    housing = TEMPLATES["pillow_block"]({"designation": "6205"}).val()
    bearing = TEMPLATES["std_bearing"]({"designation": "6205"}).val().moved(cq.Location(cq.Vector(0, 0, h["seat_starts"][0])))
    shaft = TEMPLATES["shaft"]({"diameter_mm": 25, "length_mm": 60}).val().moved(cq.Location(cq.Vector(0, 0, -6)))
    overlaps, failures = check_interference([("housing", housing), ("bearing", bearing), ("shaft", shaft)])
    assert overlaps == [] and failures == []


def test_two_seat_housing_takes_two_bearings():
    h = bg.pillow_block_plan(52, 15, 25, 2)
    housing = TEMPLATES["pillow_block"]({"designation": "6205", "seats": 2}).val()
    parts = [("housing", housing)] + [
        (f"bearing_{i}", TEMPLATES["std_bearing"]({"designation": "6205"}).val().moved(cq.Location(cq.Vector(0, 0, z))))
        for i, z in enumerate(h["seat_starts"])]
    overlaps, failures = check_interference(parts)
    assert overlaps == [] and failures == []


def test_cap_bolt_passes_through_its_hole():
    h = bg.pillow_block_plan(52, 15, 25)
    housing = TEMPLATES["pillow_block"]({"designation": "6205"}).val()
    bolt = TEMPLATES["fastener"]({"standard": "ISO_4017", "size": "M8", "length_mm": 60}).val()
    # stand the bolt upright (shank along -Y, head on top) in the cap-bolt hole
    bolt = bolt.rotate(cq.Vector(0, 0, 0), cq.Vector(1, 0, 0), 90).moved(
        cq.Location(cq.Vector(h["cap_x"], h["outer_radius"] + 8, h["cap_z"][0])))
    overlaps, failures = check_interference([("housing", housing), ("bolt", bolt)])
    assert overlaps == [] and failures == []


def test_housing_is_lighter_than_a_solid_block():
    h = bg.pillow_block_plan(52, 15, 25)
    s = solid("pillow_block", designation="6205")
    block = h["foot_width"] * 2 * h["outer_radius"] * h["length"]
    assert 0.1 * block < s.Volume() < 0.7 * block
