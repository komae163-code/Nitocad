"""A part with more than one mate, and mates at any rotation. Pure Python."""
import math

import pytest

import mating as M
from coupling import couple_parts
from test_coupling import KNOWN, bbox_of


def aabb_of(ptype, p, rot):
    """True box of a box or cylinder turned about Z by rot[2] (all this test needs), at the origin."""
    if rot[0] or rot[1]:
        raise RuntimeError("test fake only turns about Z")
    t = math.radians(rot[2])
    c, s = abs(math.cos(t)), abs(math.sin(t))
    if ptype == "box":
        hx, hy = (p["l"] * c + p["w"] * s) / 2, (p["l"] * s + p["w"] * c) / 2
    else:
        hx = hy = p["d"] / 2                       # a cylinder about Z looks the same at any angle
    z0, z1 = (0.0, p["h"])
    return (-hx, -hy, z0, hx, hy, z1)


def couple(parts, **kw):
    return couple_parts(parts, bbox_of=bbox_of, known_types=KNOWN, **kw)


def pos(out, name):
    return next(p for p in out if p["name"] == name)["position"]


# ------------------------------------------------------------------ more than one mate
def room():
    return [
        {"name": "floor", "part_type": "box", "parameters": {"l": 400, "w": 300, "h": 10}},
        {"name": "wall", "part_type": "box", "parameters": {"l": 10, "w": 300, "h": 200},
         "mate": {"type": "face", "to": "floor", "face": "+Z", "align": {"x": "min", "y": "center"}}},
        {"name": "shelf", "part_type": "box", "parameters": {"l": 100, "w": 80, "h": 6},
         "mate": {"type": "face", "to": "floor", "face": "+Z", "align": {"x": "none", "y": "center"}},
         "also": [{"type": "face", "to": "wall", "face": "+X", "align": {"y": "center", "z": "none"}}]},
    ]


def test_a_second_mate_decides_the_direction_the_first_leaves_free():
    out = couple(room())
    assert pos(out, "wall")[0] == -195.0                    # wall's left edge on the floor's left edge (x = -200)
    # the shelf's left edge sits on the wall's right face (x = -190): centre = -190 + 50
    assert pos(out, "shelf")[0] == -140.0
    assert pos(out, "shelf")[2] == 10.0                     # and it rests on the floor, from the first mate


def test_mates_that_agree_are_a_check_and_ones_that_disagree_are_an_error():
    parts = [
        {"name": "base", "part_type": "box", "parameters": {"l": 300, "w": 40, "h": 10}},
        {"name": "post_a", "part_type": "box", "parameters": {"l": 20, "w": 20, "h": 100},
         "mate": {"type": "face", "to": "base", "face": "+Z", "align": {"x": "min"}}},
        {"name": "post_b", "part_type": "box", "parameters": {"l": 20, "w": 20, "h": 100},
         "mate": {"type": "face", "to": "base", "face": "+Z", "align": {"x": "max"}}},
        {"name": "bar", "part_type": "box", "parameters": {"l": 300, "w": 20, "h": 6},
         "mate": {"type": "face", "to": "post_a", "face": "+Z", "align": {"x": "none", "y": "center"}},
         "also": [{"type": "face", "to": "post_b", "face": "+Z", "align": {"x": "none", "y": "center"}}]},
    ]
    assert pos(couple(parts), "bar")[2] == 110.0
    parts[2]["parameters"]["h"] = 120                        # one post taller: the bar cannot rest on both
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert "extra mate 1 (to 'post_b')" in str(e.value) and "along Z" in str(e.value)


def test_the_error_says_how_to_let_the_second_mate_decide():
    parts = room()
    parts[2]["mate"] = {"type": "face", "to": "floor", "face": "+Z"}          # centred on x by default
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert '"align": {"x": "none"}' in str(e.value)


def test_a_part_waits_until_everything_it_is_mated_to_is_placed():
    parts = room()
    parts[1], parts[2] = parts[2], parts[1]                  # the shelf now comes before the wall it also rests against
    out = couple(parts)
    names = [p["name"] for p in out]
    assert names.index("wall") < names.index("shelf") and pos(out, "shelf")[0] == -140.0


def test_extra_mates_are_kept_and_couple_again_unchanged():
    out = couple(room())
    assert out[-1]["also"] and [p["position"] for p in couple(out)] == [p["position"] for p in out]


@pytest.mark.parametrize("mutate,text", [
    (lambda p: p[0].update(also=[{"type": "face", "to": "wall", "face": "+X"}]), "base part has no mate"),
    (lambda p: p[2]["also"][0].update(to="ceiling"), "not in the assembly"),
    (lambda p: p[2]["also"][0].update(to="shelf"), "itself"),
    (lambda p: p[2].update(count=2, spacing=[10, 0, 0]), "repeated part cannot have extra mates"),
    (lambda p: p[2].update(also="wall"), "also must be a list"),
    (lambda p: p[2]["also"][0].update(face="+Q"), "face must be"),
])
def test_bad_extra_mates_say_what_is_wrong(mutate, text):
    parts = room()
    mutate(parts)
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert text in str(e.value)


def test_two_parts_that_wait_for_each_other_are_an_error():
    parts = room()
    parts[1]["also"] = [{"type": "face", "to": "shelf", "face": "+X"}]
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert "mated only to each other" in str(e.value)


# ------------------------------------------------------------------ any rotation
def disc(rotation):
    return [
        {"name": "plate", "part_type": "box", "parameters": {"l": 200, "w": 200, "h": 10}},
        {"name": "disc", "part_type": "cyl", "parameters": {"d": 100, "h": 10}, "rotation": rotation,
         "mate": {"type": "face", "to": "plate", "face": "+Z", "align": {"x": "min", "y": "center"}}},
    ]


def test_without_a_measuring_function_only_quarter_turns_are_allowed():
    with pytest.raises(ValueError) as e:
        couple(disc([0, 0, 30]))
    assert "multiples of 90" in str(e.value)


def test_a_turned_part_is_placed_by_its_real_extent_not_its_inflated_box():
    out = couple(disc([0, 0, 30]), aabb_of=aabb_of)
    assert pos(out, "disc")[0] == -50.0              # a round part's edge is 50 from its centre at any angle
    boxy = couple(disc([0, 0, 0]))                   # the old box-corner estimate for 30 degrees would give -31.7
    assert pos(boxy, "disc")[0] == -50.0


def test_a_turned_box_rests_on_its_true_corner():
    parts = [
        {"name": "plate", "part_type": "box", "parameters": {"l": 200, "w": 200, "h": 10}},
        {"name": "bar", "part_type": "box", "parameters": {"l": 100, "w": 20, "h": 10}, "rotation": [0, 0, 45],
         "mate": {"type": "face", "to": "plate", "face": "+Z", "align": {"x": "min", "y": "center"}}},
    ]
    half = (50 + 10) * math.sqrt(0.5)
    assert pos(couple(parts, aabb_of=aabb_of), "bar")[0] == pytest.approx(-100 + half, abs=1e-3)


def test_quarter_turns_are_unchanged_when_a_measuring_function_is_given():
    parts = [
        {"name": "plate", "part_type": "box", "parameters": {"l": 200, "w": 200, "h": 10}},
        {"name": "bar", "part_type": "box", "parameters": {"l": 100, "w": 20, "h": 10}, "rotation": [0, 0, 90],
         "mate": {"type": "face", "to": "plate", "face": "+Z", "align": {"x": "min", "y": "center"}}},
    ]
    assert couple(parts, aabb_of=aabb_of) == couple(parts)


def test_a_part_that_cannot_be_measured_is_named():
    def boom(*a):
        raise RuntimeError("no solid")
    with pytest.raises(ValueError) as e:
        couple(disc([0, 0, 30]), aabb_of=boom)
    assert "could not measure 'disc'" in str(e.value)


def test_a_joint_pivots_on_the_real_edge_of_a_turned_part():
    parts = disc([0, 0, 30])
    parts[1]["joint"] = {"type": "revolute", "value": 10, "pivot": {"x": "min", "y": "center"}}
    out = couple(parts, aabb_of=aabb_of)
    d = next(p for p in out if p["name"] == "disc")
    centre0 = (-50.0, 0.0)                              # before the joint turns it
    pivot = (centre0[0] - 50.0, 0.0)                    # the true left edge, 50 from the centre
    th = math.radians(10)
    want = (pivot[0] + math.cos(th) * 50.0, pivot[1] + math.sin(th) * 50.0)
    got = M.transform_from_pose(d["position"], d["rotation"]).point((0, 0, 0))
    assert (got[0], got[1]) == pytest.approx(want, abs=2e-3)
