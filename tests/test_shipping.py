"""
Tests for the shipping-crate pack (shipping/). Pure Python (numpy only).

The scenarios in the second half are ported from AutoCrate's own test suite (src/moteur/moteur.test.ts and
src/geometrie/emprise.test.ts), so this port has to reproduce the behaviour the original asserts, not just run.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):           # tests/ has no __init__.py: import the project root by path
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import math

import numpy as np
import pytest

from shipping import footprint as F
from shipping import gauges as G
from shipping.assumptions import skid_count, stud_spacing_mm
from shipping.crate import Box, boxes_envelope, build_crate, crate_boxes, is_stackable
from shipping.footprint import PoseInput, Triplet
from shipping.study import savings, study, to_dict
from shipping.units import resolve_unit


def gauge(gid):
    return next(g for g in G.DEFAULT_GRID.gauges if g.id == gid)


def machine_for_crate_height(h, mass):
    probe = build_crate(Triplet(2000, 1500, 1000), mass)
    return h - (probe.outer.height_mm - 1000)


def machine_for_crate_width(w, mass):
    probe = build_crate(Triplet(2000, 1500, 1000), mass)
    return w - (probe.outer.width_mm - 1500)


def P(pose, t, lying=False, label=None):
    return PoseInput(pose, label or f"Pose {pose}", t, lying)


# ======================================================================= crate (AutoCrate: moteur.test.ts)

def test_crate_is_bigger_than_the_machine_in_all_three_dimensions():
    m = Triplet(2000, 1500, 1800)
    c = build_crate(m, 2000)
    assert c.outer.length_mm > m.length_mm and c.outer.width_mm > m.width_mm and c.outer.height_mm > m.height_mm


def test_overall_height_is_the_explicit_sum_of_its_members():
    c = build_crate(Triplet(2000, 1500, 1800), 2000)
    assert c.outer.height_mm == c.skid_height_mm + c.floor_thickness_mm + c.inner.height_mm + c.panel_thickness_mm


def test_skids_grow_with_mass_and_the_crate_rises_with_them():
    m = Triplet(2000, 1500, 1800)
    light, heavy = build_crate(m, 800), build_crate(m, 20_000)
    assert heavy.skid_height_mm > light.skid_height_mm and heavy.outer.height_mm > light.outer.height_mm


def test_absurd_mass_or_footprint_is_refused():
    with pytest.raises(ValueError, match="footprint"):
        build_crate(Triplet(0, 1, 1), 100)
    with pytest.raises(ValueError, match="mass"):
        build_crate(Triplet(1, 1, 1), 0)
    with pytest.raises(ValueError, match="mass"):
        build_crate(Triplet(1000, 1000, 1000), float("nan"))


def test_crate_boxes_have_exactly_the_envelope_that_was_checked_against_the_gauge():
    for m, kg in ((Triplet(1130, 530, 1170), 52), (Triplet(2000, 1500, 1800), 2000), (Triplet(6000, 2500, 2400), 14_000)):
        c = build_crate(m, kg)
        lo, hi, size = boxes_envelope(crate_boxes(c))
        for got, want in zip(size, (c.outer.length_mm, c.outer.width_mm, c.outer.height_mm)):
            assert got == pytest.approx(want, abs=1e-6)
        assert lo[2] == 0 and lo[0] == pytest.approx(-c.outer.length_mm / 2) and lo[1] == pytest.approx(-c.outer.width_mm / 2)


def test_crate_boxes_stack_without_overlapping_the_machine_space():
    c = build_crate(Triplet(2000, 1500, 1800), 2000)
    boxes = crate_boxes(c)
    names = [b.name for b in boxes]
    assert len(names) == len(set(names)) and "roof" in names and "floor" in names
    z_floor_top = c.skid_height_mm + c.floor_thickness_mm
    z_roof = z_floor_top + c.inner.height_mm
    cavity = Box("cavity", -c.inner.length_mm / 2, -c.inner.width_mm / 2, z_floor_top, c.inner.length_mm, c.inner.width_mm, c.inner.height_mm)
    for b in boxes:                                              # nothing is built inside the free inner volume except the studs' share of it
        if b.name.startswith(("stud", "panel", "skid", "floor", "roof")):
            overlap_x = min(b.x + b.width, cavity.x + cavity.width) - max(b.x, cavity.x)
            overlap_y = min(b.y + b.depth, cavity.y + cavity.depth) - max(b.y, cavity.y)
            overlap_z = min(b.z + b.height, cavity.z + cavity.height) - max(b.z, cavity.z)
            if b.name.startswith(("panel", "skid", "floor", "roof")):
                assert not (overlap_x > 1e-6 and overlap_y > 1e-6 and overlap_z > 1e-6), b.name
    assert max(b.z + b.height for b in boxes) == pytest.approx(z_roof + c.panel_thickness_mm)


# ======================================================================= verdicts

def test_it_is_the_crate_that_is_checked_against_the_gauge_not_the_machine():
    m = Triplet(3000, 1800, 2300)
    c = build_crate(m, 4000)
    assert m.height_mm < gauge("40-std").max_height_mm and c.outer.height_mm > gauge("40-std").max_height_mm
    assert G.check_gauge(c, gauge("40-std")).fits is False


def test_the_door_is_checked_separately_from_the_inner_volume():
    hc = gauge("40-hc")
    c = build_crate(Triplet(3000, 1600, 2388), 2000)
    assert hc.door_height_mm < c.outer.height_mm < hc.max_height_mm
    check = G.check_gauge(c, hc)
    assert check.fits is False and check.reasons == ("door-height",)


def test_payload_is_a_rejection_reason_in_its_own_right():
    c = build_crate(Triplet(3000, 1600, 1500), 30_000)
    assert "payload" in G.check_gauge(c, gauge("40-std")).reasons


def test_the_tightest_margin_is_returned_including_when_it_fits():
    check = G.check_gauge(build_crate(Triplet(3000, 1600, 1200), 2000), gauge("40-std"))
    assert check.fits and check.tightest_margin_mm > 0


def test_a_small_margin_is_announced_as_tight_not_a_plain_fits():
    width = machine_for_crate_width(gauge("40-std").door_width_mm - 20, 2000)
    tight = G.check_gauge(build_crate(Triplet(3000, width, 1200), 2000), gauge("40-std"))
    assert tight.fits and tight.confidence == "tight" and tight.tightest_margin_mm < 50
    import re
    assert re.search(r"just fits.*crate maker", G.explain(tight))
    assert G.check_gauge(build_crate(Triplet(3000, 1200, 1200), 2000), gauge("40-std")).confidence == "comfortable"


def test_rejection_explanations_are_plain_language():
    c = build_crate(Triplet(3000, 1600, 2388), 2000)
    assert G.explain(G.check_gauge(c, gauge("40-hc"))) == "rejected: too tall for the doors"


# ======================================================================= the threshold (the project's thesis)

def test_three_centimetres_flip_the_verdict_and_multiply_the_bill():
    base = (2000, 1500)
    just = machine_for_crate_height(gauge("semi").max_height_mm, 2000)
    below = build_crate(Triplet(*base, just), 2000)
    above = build_crate(Triplet(*base, just + 30), 2000)
    assert above.outer.height_mm - below.outer.height_mm == 30
    ok = G.cheapest_fit(below, G.check_all(below))
    assert ok is not None and ok.gauge.id == "semi"
    assert G.cheapest_fit(above, G.check_all(above)) is None


def test_crossing_a_threshold_costs_a_factor_not_a_percentage():
    just = machine_for_crate_height(gauge("semi").max_height_mm, 2000)
    below = study([P("A", Triplet(2000, 1500, just))], 2000, mode="route")
    above = study([P("A", Triplet(2000, 1500, just + 30))], 2000, mode="route")
    assert below.best is not None and above.best is None and above.fallbacks is not None
    before, after = below.best.costing.total_eur, above.fallbacks["oversize"].total_eur
    assert after > 2 * before, (before, after)
    assert above.fallbacks["oversize"].lead_time_days > 3 * below.best.costing.lead_time_days


# ======================================================================= study

def test_both_outcomes_are_priced_when_no_pose_fits():
    huge = Triplet(6000, 3200, 3400)
    r = study([P("A", huge)], 12_000)
    assert r.best is None and r.fallbacks and r.fallbacks["oversize"].total_eur > 0 and r.fallbacks["split"].total_eur > 0
    assert r.fallbacks["split"].assumed_halves.length_mm < huge.length_mm


def test_beyond_the_legal_width_it_is_an_oversize_convoy():
    wide, narrow = Triplet(6000, 3200, 3400), Triplet(6000, 1500, 3400)
    a = study([P("A", wide)], 12_000)
    b = study([P("A", narrow)], 12_000)
    assert "convoy" in a.fallbacks["oversize"].label.lower()
    assert a.fallbacks["oversize"].lead_time_days > b.fallbacks["oversize"].lead_time_days


def test_when_no_container_fits_a_road_solution_is_offered_before_the_convoy():
    r = study([P("C", Triplet(3000, 1300, 2517), True)], 2350)
    assert r.best is None and r.other_mode is not None
    pose = r.poses[0]
    assert pose.other_mode and pose.other_mode["gauge"].gauge.id == "semi"
    assert pose.other_mode["costing"].total_eur < pose.costing.total_eur
    assert r.other_mode["mode"] == "route" and r.other_mode["gauge_label"] == "Road trailer" and r.other_mode["margin_mm"] > 0
    assert r.other_mode["costing"].total_eur < r.fallbacks["oversize"].total_eur / 2


def test_the_naive_reference_cannot_be_retained_as_the_best_pose():
    small = Triplet(1500, 1200, 1000)
    r = study([P("reference", small), P("A", Triplet(1500, 1200, 1100))], 1500)
    assert r.best and r.best.pose == "A"


def test_lying_down_forbidden_the_pose_is_ruled_out_but_still_computed_and_shown():
    upright, laid = Triplet(1500, 1200, 2300), Triplet(2300, 1500, 1200)
    poses = [P("A", upright, False, "Upright"), P("B", laid, True, "Laid down")]
    free, bridled = study(poses, 1500), study(poses, 1500, forbid_lying=True)
    assert free.best.pose == "B" and free.best.retained.gauge.id == "lcl"
    assert bridled.best.pose == "A" and bridled.best.retained.gauge.id == "40-hc"
    assert bridled.best.costing.total_eur > free.best.costing.total_eur * 2
    struck = next(p for p in bridled.poses if p.pose == "B")
    assert struck.forbidden and struck.crate.outer.height_mm > 0


def test_the_reference_to_best_pose_delta_is_the_output_that_matters():
    r = study([P("reference", Triplet(2400, 2000, 2600)), P("B", Triplet(2600, 1500, 1200), True)], 2000)
    d = savings(r)
    assert d and d["eur"] > 0 and d["days"] >= 0


def test_kuka_kr600_laying_down_moves_the_binding_constraint_from_height_to_width():
    m = (2517, 1303, 2941)
    r = study([P("reference", Triplet(*m), False, "CAD frame (naive)"), P("B", Triplet(m[2], m[0], m[1]), True, "Pose B")], 2350)
    ref = next(p for p in r.poses if p.pose == "reference")
    laid = next(p for p in r.poses if p.pose == "B")
    assert ref.retained is None and ref.crate.outer.height_mm > 3100
    assert next(c for c in ref.checks if c.gauge.id == "40-hc").tightest_on == "door-height"
    assert laid.crate.outer.height_mm < 1600 and laid.retained is None
    assert "width" in next(c for c in laid.checks if c.gauge.id == "40-std").tightest_on
    assert laid.crate.outer.width_mm > 2350
    assert r.best is None and r.fallbacks and savings(r) is None


def test_a_tall_heavy_crate_is_not_declared_stackable():
    assert is_stackable(build_crate(Triplet(3000, 2000, 900), 2000)) is True
    assert is_stackable(build_crate(Triplet(1200, 1000, 2400), 12_000)) is False


def test_the_mandatory_notices_are_in_the_output_not_only_in_the_pitch():
    r = study([P("A", Triplet(1500, 1200, 1000))], 1000)
    assert any("ISPM-15" in n for n in r.notices) and any("lifting plan" in n for n in r.notices) and r.assumptions


def test_a_payload_rejection_is_invariant_under_orientation_and_says_so():
    small = Triplet(1200, 900, 800)
    r = study([P("reference", small), P("A", small)], 45_000)
    assert r.best is None and r.overloaded and r.overloaded["gross_kg"] > r.overloaded["max_payload_kg"] and r.fallbacks is None
    assert "mass problem" in to_dict(r)["headline"]


def test_nothing_to_arbitrate_when_every_pose_falls_in_the_same_gauge():
    r = study([P("reference", Triplet(1130, 530, 1170)), P("A", Triplet(1120, 530, 1170)), P("B", Triplet(1210, 530, 1080), True),
               P("C", Triplet(1450, 850, 480), True)], 52)
    assert r.best is not None and r.arbitrage == "none" and savings(r) is None
    assert "nothing to arbitrate" in to_dict(r)["headline"]


# ======================================================================= price grid overrides

def test_overrides_replace_prices_and_reject_typos():
    g = G.grid_with_overrides({"currency": "usd", "tariffs": {"40-std": {"thresholdEur": 5200, "leadTimeDays": 6}},
                               "rates": {"crateFixedEur": 500}, "oversize": {"thresholdEur": 14000}})
    assert g.currency == "USD" and g.tariffs["40-std"].threshold_eur == 5200 and g.tariffs["40-std"].lead_time_days == 6
    assert g.tariffs["40-std"].volume_eur_per_m3 is None and g.crate_fixed_eur == 500 and g.oversize.threshold_eur == 14000
    assert G.DEFAULT_GRID.tariffs["40-std"].threshold_eur == 4300                      # the default is untouched
    for bad in ({"tariffs": {"40-sdt": {"thresholdEur": 1}}}, {"rates": {"volumeEurPerM4": 1}}, {"tariffs": {"lcl": {"thresholdEur": -1}}},
                {"colour": 1}, {"gauges": {"semi": {"maxWidthMm": 0}}}, {"currency": "E1"}, "x"):
        with pytest.raises(ValueError):
            G.grid_with_overrides(bad)
    cheaper = G.grid_with_overrides({"tariffs": {"lcl": {"thresholdEur": 1, "volumeEurPerM3": 1}}})
    c = build_crate(Triplet(1500, 1200, 1000), 1000)
    assert G.cost_for_gauge(c, G.check_gauge(c, gauge("lcl")), cheaper).total_eur < G.cost_for_gauge(c, G.check_gauge(c, gauge("lcl"))).total_eur


def test_a_gauge_override_changes_the_verdict():
    c = build_crate(Triplet(2000, 1500, 2200), 2000)                    # crate about 2.43 m high
    wide_open = G.grid_with_overrides({"gauges": {"lcl": {"maxHeightMm": 5000, "doorHeightMm": 5000}}})
    assert not G.check_gauge(c, gauge("lcl")).fits                      # LCL takes 2200 mm: this crate is taller
    assert G.check_all(c, wide_open)[0].fits


# ======================================================================= footprint (AutoCrate: emprise.test.ts)

def rotated_box(l, w, h, deg):
    r = math.radians(deg)
    pts = [[x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r), z]
           for x in (-l / 2, l / 2) for y in (-w / 2, w / 2) for z in (0, h)]
    return np.array(pts)


def tilted_box(l, w, h, deg_z, deg_x):
    rz, rx = math.radians(deg_z), math.radians(deg_x)
    pts = []
    for x in (-l / 2, l / 2):
        for y in (-w / 2, w / 2):
            for z in (0, h):
                x1 = x * math.cos(rz) - y * math.sin(rz)
                y1 = x * math.sin(rz) + y * math.cos(rz)
                pts.append([x1, y1 * math.cos(rx) - z * math.sin(rx), y1 * math.sin(rx) + z * math.cos(rx)])
    return np.array(pts)


def test_the_convex_hull_ignores_interior_points():
    hull = F.convex_hull_2d(np.array([[0, 0], [10, 0], [10, 10], [0, 10], [5, 5], [3, 7]], float))
    assert len(hull) == 4
    assert len(F.convex_hull_2d(np.array([[0, 0], [5, 0], [10, 0]], float))) <= 3


def test_the_hull_of_a_large_cloud_matches_the_brute_force_extremes():
    rng = np.random.default_rng(7)
    pts = rng.normal(size=(5000, 2)) * [300, 120]
    hull = F.convex_hull_2d(pts)
    # every input point lies inside or on the hull, and every hull point is an input point
    for i in range(len(hull)):
        a, b = hull[i], hull[(i + 1) % len(hull)]
        cr = (b[0] - a[0]) * (pts[:, 1] - a[1]) - (b[1] - a[1]) * (pts[:, 0] - a[0])
        assert np.all(cr >= -1e-6)
    input_set = {tuple(p) for p in pts.tolist()}
    assert all(tuple(h) in input_set for h in hull.tolist())            # a hull vertex is always one of the input points


def test_the_sweep_recovers_the_dimensions_of_a_rotated_box():
    o = F.oriented_footprint(rotated_box(2000, 800, 1000, 37), "z")
    assert abs(o.length_mm - 2000) < 20 and abs(o.width_mm - 800) < 20


def test_the_oriented_footprint_is_smaller_than_the_naive_box_on_a_skewed_machine():
    box = rotated_box(2000, 800, 1000, 37)
    naive = F.naive_footprint(box, "z")
    assert F.oriented_footprint(box, "z").area_mm2 < naive.length_mm * naive.width_mm * 0.75


def test_the_sweep_minimises_width_not_area():
    hull = np.array([[0, 0], [3000, 0], [3200, 700], [2600, 1500], [400, 1400]], float)
    kept = F.minimal_width_rectangle(hull)
    min_area = min(F.sweep_rectangles(hull), key=lambda r: r.area_mm2)
    assert kept.width_mm <= min_area.width_mm


def test_a_width_gained_at_the_price_of_an_untransportable_length_is_refused():
    hull = np.array([[0, 0], [11_900, 0], [11_900, 2_000], [0, 2_000]], float)
    r = F.minimal_width_rectangle(hull)
    assert r.length_mm <= 11_700 + 1e-6 or r.length_mm == pytest.approx(11_900)


def test_an_already_aligned_machine_loses_nothing_by_being_oriented():
    box = rotated_box(2000, 800, 1000, 0)
    naive, o = F.naive_footprint(box, "z"), F.oriented_footprint(box, "z")
    assert abs(o.length_mm - naive.length_mm) < 1 and abs(o.width_mm - naive.width_mm) < 1


def test_height_does_not_depend_on_yaw_it_is_free():
    for deg in (0, 13, 45, 71):
        assert F.oriented_footprint(rotated_box(2000, 800, 1234, deg), "z").height_mm == pytest.approx(1234)


def test_an_empty_cloud_fails_instead_of_returning_a_null_footprint():
    with pytest.raises(ValueError):
        F.build_poses(np.zeros((0, 3)))
    with pytest.raises(ValueError, match="Empty"):
        F.sweep_rectangles(np.zeros((0, 2)))
    with pytest.raises(ValueError):
        F.as_cloud([[1, 2, float("nan")]])


def test_changing_the_vertical_axis_changes_the_footprint_and_the_height():
    box = rotated_box(2000, 800, 1200, 0)
    assert F.oriented_footprint(box, "z").height_mm == pytest.approx(1200)
    assert F.oriented_footprint(box, "y").height_mm == pytest.approx(800)


def test_units_millimetre_is_believed_when_plausible_then_metre_then_inch():
    assert resolve_unit("auto", 2517).unit == "mm"
    r = resolve_unit("auto", 2.517)
    assert r.unit == "m" and round(r.largest_mm) == 2517
    r = resolve_unit("auto", 99)
    assert r.unit == "in" and r.plausible
    r = resolve_unit("mm", 2.5)
    assert r.unit == "mm" and not r.plausible and "Check the file unit" in r.note
    r = resolve_unit("auto", 0.0001)
    assert not r.plausible and "by hand" in r.note
    with pytest.raises(ValueError):
        resolve_unit("furlong", 5)


def test_three_poses_and_one_reference_never_six():
    r = F.build_poses(rotated_box(2000, 800, 1200, 20), "z")
    assert [p.pose for p in r.poses] == ["reference", "A", "B", "C"]


def test_pose_a_is_always_the_machine_upright_even_in_y_up():
    r = F.build_poses(rotated_box(2000, 800, 1200, 20), "y")
    a = next(p for p in r.poses if p.pose == "A")
    assert a.lying is False and "upright" in a.label and sum(p.lying for p in r.poses) == 2


def test_the_footprint_area_gain_is_measured_and_positive_on_a_skewed_machine_and_zero_when_aligned():
    assert F.build_poses(rotated_box(2000, 800, 1200, 37), "z").area_gain_pct > 20
    assert abs(F.build_poses(rotated_box(2000, 800, 1200, 0), "z").area_gain_pct) < 1


def test_the_placement_reproduces_exactly_the_announced_footprint_for_every_up_axis():
    """The regression that produced a 2986 x 2832 mm machine where the footprint announced 3168 x 2201: a box that is only turned about
    Z projects to an axis-aligned rectangle in the other planes, so a wrong yaw sign or a mirrored projection goes unnoticed. This one is
    turned about Z and then tipped about X, so no projection is degenerate."""
    box = tilted_box(2000, 800, 1200, 37, 23)
    for up in "xyz":
        fp = F.oriented_footprint(box, up)
        _, size = F.place_cloud(box, up, fp.yaw_deg)
        assert abs(size[2] - fp.height_mm) < 1, (up, size, fp)
        assert abs(size[0] - fp.length_mm) < 1, f"length must land on X for {up}: {size[0]} against {fp.length_mm}"
        assert abs(size[1] - fp.width_mm) < 1, f"width must land on Y for {up}: {size[1]} against {fp.width_mm}"


def test_a_dense_cloud_gives_the_same_footprint_as_its_corners():
    rng = np.random.default_rng(3)
    box = tilted_box(2000, 800, 1200, 37, 23)
    # 20 000 random points INSIDE the (convex) box, plus its 8 corners: interior points cannot change the hull, so the footprint is identical
    w = rng.random((20000, 8))
    w /= w.sum(axis=1, keepdims=True)
    dense = np.vstack([box, w @ box])
    a, b = F.oriented_footprint(box, "z"), F.oriented_footprint(dense, "z")
    for x, y in ((a.length_mm, b.length_mm), (a.width_mm, b.width_mm), (a.height_mm, b.height_mm)):
        assert x == pytest.approx(y, abs=1e-6)


# ======================================================================= end to end from a point cloud

def test_a_skewed_machine_end_to_end_beats_the_cad_frame_and_reports_the_gain():
    # 2200 x 900 x 1900 machine drawn at 33 degrees: the file-aligned box is much wider than the machine
    box = rotated_box(2200, 900, 1900, 33)
    poses = F.build_poses(box, "z")
    ref, a = poses.poses[0], poses.poses[1]
    assert ref.footprint.width_mm > a.footprint.width_mm + 400
    s = study(poses.poses, 1800)
    d = to_dict(s)
    assert d["kind"] == "shippingStudy" and len(d["poses"]) == 4 and d["poses"][0]["pose"] == "reference"
    import json
    json.dumps(d)                                                                       # fully serialisable


def test_dimension_only_poses_give_the_three_ways_to_stand_a_box():
    p = F.poses_from_dimensions(1000, 500, 800)
    assert [x.pose for x in p.poses] == ["reference", "A", "B", "C"]
    heights = sorted(x.footprint.height_mm for x in p.poses[1:])
    assert heights == [500, 800, 1000]
    with pytest.raises(ValueError):
        F.poses_from_dimensions(0, 5, 5)


def test_stud_and_skid_rules():
    assert skid_count(2400) == 2 and skid_count(2401) == 3 and skid_count(3900) == 3 and skid_count(3901) == 4
    assert stud_spacing_mm(2000, 1000) == 600 and stud_spacing_mm(2600, 1000) == 500 and stud_spacing_mm(1000, 11_000) == 400


def test_headline_never_crashes_whatever_the_study_found():
    """Found by the template's describe call: a study with a single pose and no CAD-frame reference has no delta to report."""
    cases = [
        ([P("A", Triplet(2000, 1500, 1800))], 2000),                                 # fits, no reference
        ([P("A", Triplet(6000, 3200, 3400))], 12_000),                               # nothing fits
        ([P("A", Triplet(1200, 900, 800))], 45_000),                                 # overloaded
        ([P("C", Triplet(3000, 1300, 2517), True)], 2350),                           # only road works
        ([P("reference", Triplet(2400, 2000, 2600)), P("B", Triplet(2600, 1500, 1200), True)], 2000),
    ]
    for poses, kg in cases:
        text = to_dict(study(poses, kg))["headline"]
        assert isinstance(text, str) and text.strip() and "None" not in text, (poses, text)
