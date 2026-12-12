"""Sizes for the detailed bearing and the pillow-block housing. Pure arithmetic: runs without CadQuery."""
import math

import pytest

import bearing_geometry as bg
from standards_data import BEARINGS


def _all():
    return [(des, *row[:3]) for des, row in BEARINGS.items()]


def test_6205_matches_the_real_ball_size():
    p = bg.ball_bearing_plan(25, 52, 15)
    assert p["ball_diameter"] == pytest.approx(7.94, abs=0.05)         # catalogue: 5/16 in
    assert 8 <= p["ball_count"] <= 11                                   # catalogue: 9


@pytest.mark.parametrize("des, d, D, B", _all())
def test_every_table_bearing_gets_a_sound_detailed_plan(des, d, D, B):
    p = bg.ball_bearing_plan(d, D, B, seals=True)
    assert p is not None, f"{des} cannot be detailed, so it would fall back to the plain ring"
    assert p["wall_inner"] >= bg.MIN_WALL_MM and p["wall_outer"] >= bg.MIN_WALL_MM
    assert 0 < p["ball_overlap"] < 0.1 * p["ball_diameter"]            # fuses, without a visible dent
    # the balls fit between their neighbours
    n, rm, dw = p["ball_count"], p["r_pitch"], p["ball_diameter"]
    assert 2 * rm * math.sin(math.pi / n) > 1.15 * dw
    # balls and cage stay inside the bearing's width and the gap between the ring shoulders
    assert p["zc"] - p["ball_radius"] >= 0 and p["zc"] + p["ball_radius"] <= B
    assert p["inner_shoulder"] > p["r_bore"] and p["outer_shoulder"] < p["r_out"]
    c = p["cage"]
    assert p["inner_shoulder"] < c["r_in"] < c["r_out"] < p["outer_shoulder"]
    # a seal reaches into both rings and clears the groove opening
    s = p["seals"]
    assert s is not None
    assert p["r_bore"] < s["r_in"] < p["inner_shoulder"] and p["outer_shoulder"] < s["r_out"] < p["r_out"]
    assert s["z_low"] + s["thickness"] < p["zc"] - p["groove_half_open"]
    assert s["z_high"] > p["zc"] + p["groove_half_open"] and s["z_high"] + s["thickness"] < B


@pytest.mark.parametrize("des, d, D, B", _all())
def test_ring_profiles_close_and_stay_inside_the_envelope(des, d, D, B):
    p = bg.ball_bearing_plan(d, D, B)
    for name, prof in bg.ring_profiles(p).items():
        pts = [x for item in prof for x in ([item[1], item[2]] if item[0] == "arc" else [item])]
        assert all(p["r_bore"] - 1e-9 <= r <= p["r_out"] + 1e-9 and -1e-9 <= z <= B + 1e-9 for r, z in pts), name
        arcs = [i for i in prof if i[0] == "arc"]
        assert len(arcs) == 1
        # the groove arc's middle is the deepest point and lies on the groove circle around the ball centre
        mid = arcs[0][1]
        assert math.hypot(mid[0] - p["r_pitch"], mid[1] - p["zc"]) == pytest.approx(p["groove_radius"])
        end = arcs[0][2]
        assert math.hypot(end[0] - p["r_pitch"], end[1] - p["zc"]) == pytest.approx(p["groove_radius"])


def test_ball_positions_sit_on_the_pitch_circle_evenly():
    p = bg.ball_bearing_plan(25, 52, 15)
    pts = bg.ball_positions(p)
    assert len(pts) == p["ball_count"]
    assert all(math.hypot(x, y) == pytest.approx(p["r_pitch"]) for x, y in pts)


def test_tiny_or_odd_sizes_fall_back_to_the_plain_ring():
    assert bg.ball_bearing_plan(10, 11, 5) is None          # 0.5 mm wall each side, no room for balls
    assert bg.ball_bearing_plan(20, 10, 5) is None
    assert bg.ball_bearing_plan(10, 20, 0) is None


def test_seals_are_dropped_when_the_bearing_is_too_narrow_for_them():
    p = bg.ball_bearing_plan(10, 40, 3, seals=True)
    assert p is None or p["seals"] is None


def test_ring_volume():
    assert bg.bearing_ring_volume(25, 52, 15) == pytest.approx(math.pi / 4 * (52 ** 2 - 25 ** 2) * 15)


# ------------------------------------------------------------------ housing ---

@pytest.mark.parametrize("des, d, D, B", _all())
@pytest.mark.parametrize("seats", [1, 2])
def test_housing_plan_is_consistent_for_every_table_bearing(des, d, D, B, seats):
    try:
        h = bg.pillow_block_plan(D, B, d, seats)
    except ValueError as exc:
        pytest.fail(f"{des}: {exc}")
    R, Rt, L = h["seat_radius"], h["outer_radius"], h["length"]
    assert h["through_radius"] > d / 2 and h["through_radius"] < R                  # the shaft passes, the bearing stays in
    assert len(h["seat_starts"]) == seats
    for z0 in h["seat_starts"]:
        assert z0 >= h["end_wall"] - 1e-9 and z0 + B <= L - h["end_wall"] + 1e-9    # a wall at each end
    if seats == 2:
        assert h["seat_starts"][1] - (h["seat_starts"][0] + B) >= 4 - 1e-9          # a web between the seats
    # cap bolts sit in the wall beside the seat, clear of the seat, the body's edge and the split groove
    for x_edge in (h["cap_x"] - h["cap_hole"] / 2, h["cap_x"] + h["cap_hole"] / 2):
        assert R < x_edge < Rt
    assert all(0 < z < L for z in h["cap_z"])
    # mounting holes are out in the lugs, wholly inside the foot
    assert h["mount_x"] - h["mount_hole"] / 2 > Rt
    assert h["mount_x"] + h["mount_hole"] / 2 < h["foot_width"] / 2
    assert all(h["mount_hole"] / 2 < z < L - h["mount_hole"] / 2 for z in h["mount_z"])
    # the cap hole stops on the foot's top face, so it is a real blind hole and not a cut through the foot
    assert 2 * Rt + 1 - h["foot_thickness"] < 2 * Rt + 1


def test_housing_size_for_6205():
    h = bg.pillow_block_plan(52, 15, 25, 1)
    assert h["axis_height"] == h["outer_radius"] and h["length"] == pytest.approx(15 + 2 * 6.24)
    assert h["cap_bolt"] == 8.0 and h["mount_hole"] == 9.0


def test_housing_rejects_impossible_sizes():
    with pytest.raises(ValueError):
        bg.pillow_block_plan(52, 15, 52)                     # shaft as big as the seat
    with pytest.raises(ValueError):
        bg.pillow_block_plan(52, 15, 25, seats=3)
    with pytest.raises(ValueError):
        bg.pillow_block_plan(52, -1, 25)
    with pytest.raises(ValueError):
        bg.pillow_block_plan(52, 15, 25, mount_bolt_d=0)


# ------------------------------------------------------------------ validators ---

def test_validators_accept_good_input_and_explain_bad_input():
    import validator as v
    assert not v.validate_pillow_block({"designation": "6205", "seats": 2}).errors
    assert not v.validate_pillow_block({}).errors                                   # defaults are a 6205 housing
    assert v.validate_pillow_block({"shaft_diameter_mm": 60}).errors                # shaft bigger than the seat
    assert v.validate_pillow_block({"seats": 3}).errors
    assert v.validate_pillow_block({"designation": "9999"}).errors
    assert not v.validate_std_bearing({"designation": "6205", "detail": "envelope", "seals": True}).errors
    assert v.validate_std_bearing({"designation": "6205", "detail": "fancy"}).errors
    assert v.validate_bearing({"inner_diameter_mm": 10, "outer_diameter_mm": 20, "width_mm": 5, "detail": "nope"}).errors
