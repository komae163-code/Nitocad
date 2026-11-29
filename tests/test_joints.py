"""Joints: which parts move, and the body they carry with them. Pure Python."""
import math
import random

import pytest

import joints as J
import mating as M
from coupling import couple_parts, explode_plan
from test_coupling import KNOWN, bbox_of, blender, pos


def couple(parts):
    return couple_parts(parts, bbox_of=bbox_of, known_types=KNOWN)


def pose_of(item):
    return M.transform_from_pose(item["position"], item["rotation"])


def item(out, name):
    return next(p for p in out if p["name"] == name)


def with_joint(name, joint, parts=None):
    parts = parts or blender()
    for p in parts:
        if p["name"] == name:
            p["joint"] = joint
    return parts


def test_euler_survives_a_round_trip():
    random.seed(7)
    for _ in range(300):
        r = [random.uniform(-180, 180) for _ in range(3)]
        T = M.transform_from_pose((0, 0, 0), r)
        assert T.close_to(M.transform_from_pose((0, 0, 0), J.euler_from_matrix(T.R)), 1e-6)


def test_a_joint_at_zero_changes_nothing():
    plain = couple(blender())
    jointed = couple(with_joint("blade", {"type": "revolute", "value": 0}))
    assert [p["position"] for p in plain] == [p["position"] for p in jointed]
    assert item(jointed, "blade")["joint"]["axis_vector"] == [0.0, 0.0, 1.0]


def test_a_revolute_blade_turns_about_the_shared_axis():
    out = couple(with_joint("blade", {"type": "revolute", "value": 90}))
    b = item(out, "blade")
    assert b["position"] == (0.0, 0.0, 130.0)                 # centred on the axis, so it spins in place
    assert pose_of(b).direction((1, 0, 0)) == pytest.approx((0, 1, 0), abs=1e-9)
    assert b["base_rotation"] == (0.0, 0.0, 0.0)


def test_what_is_mated_onto_a_jointed_part_goes_with_it():
    parts = with_joint("jar", {"type": "slider", "value": 25})
    parts[1]["mate"] = {"type": "coaxial", "to": "motor_base", "axis": "Z", "along": "min", "offset": 120}
    out = couple(parts)
    assert item(out, "jar")["position"][2] == 145.0            # 120 up on the base, plus the 25 mm slide
    assert item(out, "lid")["position"][2] == 345.0            # the lid rides along: it sits on the jar
    assert item(out, "blade")["position"][2] == 155.0


def test_a_turntable_turns_what_is_on_it():
    parts = [
        {"name": "base", "part_type": "box", "parameters": {"l": 100, "w": 100, "h": 10}},
        {"name": "plate", "part_type": "box", "parameters": {"l": 60, "w": 60, "h": 4},
         "mate": {"type": "face", "to": "base", "face": "+Z"}, "joint": {"type": "revolute", "value": 90}},
        {"name": "knob", "part_type": "box", "parameters": {"l": 10, "w": 10, "h": 10},
         "mate": {"type": "face", "to": "plate", "face": "+Z", "align": {"x": "min", "y": "center"}}},
    ]
    out = couple(parts)
    knob0 = couple([dict(p, joint=None) if p["name"] == "plate" else p for p in parts])
    c0 = pose_of(item(knob0, "knob")).point((0, 0, 5))         # its centre before the turn
    c1 = pose_of(item(out, "knob")).point((0, 0, 5))
    assert c0 == pytest.approx((-25.0, 0.0, 19.0), abs=1e-6)
    assert c1 == pytest.approx((0.0, -25.0, 19.0), abs=1e-6)  # swung a quarter turn about the plate's centre


def test_a_pivot_makes_a_hinge():
    parts = [
        {"name": "frame", "part_type": "box", "parameters": {"l": 100, "w": 20, "h": 100}},
        {"name": "door", "part_type": "box", "parameters": {"l": 100, "w": 4, "h": 100},
         "mate": {"type": "coaxial", "to": "frame", "axis": "X", "along": "center"},
         "joint": {"type": "revolute", "value": 90, "pivot": {"y": "min", "z": "min"}}},
    ]
    closed = couple([parts[0], dict(parts[1], joint=None)])
    opened = couple(parts)
    c0 = pose_of(item(closed, "door")).point((0, 2 * 0, 50))
    c1 = pose_of(item(opened, "door")).point((0, 0, 50))
    hinge = pose_of(item(closed, "door"))
    # the door's own edge (y min, z min) stays where it was, the rest swings about it
    edge0 = hinge.point((0, -2, 0))
    edge1 = pose_of(item(opened, "door")).point((0, -2, 0))
    assert edge1 == pytest.approx(edge0, abs=1e-6)
    assert c1 != pytest.approx(c0, abs=1e-3)


def test_a_posed_assembly_couples_again_to_the_same_place():
    out = couple(with_joint("blade", {"type": "revolute", "value": 40}))
    again = couple(out)
    assert [p["position"] for p in again] == [p["position"] for p in out]
    assert [p["rotation"] for p in again] == [p["rotation"] for p in out]


@pytest.mark.parametrize("joint,text", [
    ({"type": "swing"}, "revolute or slider"),
    ({"type": "revolute", "value": "a lot"}, "must be a number"),
    ({"type": "revolute", "value": 120, "limits": [0, 90]}, "outside its limits"),
    ({"type": "revolute", "value": 0, "limits": [90, 0]}, "limits must be"),
    ({"type": "slider", "pivot": {"x": "min"}}, "only a revolute joint has a pivot"),
    ({"type": "revolute", "pivot": {"x": "middle"}}, "pivot must look like"),
])
def test_bad_joints_say_what_is_wrong(joint, text):
    with pytest.raises(ValueError) as e:
        couple(with_joint("blade", joint))
    assert text in str(e.value)


def test_a_slider_on_a_face_must_say_which_way_it_slides():
    parts = with_joint("lid", {"type": "slider", "value": 10})
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert "Give \"axis\"" in str(e.value)
    parts = with_joint("lid", {"type": "slider", "value": 10, "axis": "X"})
    assert item(couple(parts), "lid")["position"][0] == 10.0
    parts = with_joint("lid", {"type": "slider", "value": 10, "axis": "Z"})
    with pytest.raises(ValueError):
        couple(parts)


def test_the_base_cannot_have_a_joint():
    parts = blender()
    parts[0]["joint"] = {"type": "revolute", "value": 5}
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert "base" in str(e.value)


def test_moving_parts_are_listed_and_a_slider_comes_off_along_its_slide():
    parts = with_joint("lid", {"type": "slider", "value": 0, "axis": "X"})
    plan = explode_plan(couple(parts))
    assert set(plan["joints"]) == {"lid"}
    assert plan["directions"]["lid"][0] > 0.5          # it comes off along its slide, not straight up
