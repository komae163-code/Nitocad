"""The interface-based (mated) route and the coupled route share one data form. Pure Python, real domain packs."""
import math

import pytest

import assembly_spec as AS
import assembly_templates as AT
import coupling
import domain_packs
from coupling import couple_parts, explode_plan, placed_parts_from_resolved

KNOWN = AS._default_known_types()

# the wheel corner's placement tree: each part, the part it is mated to, this part's interface, the other's
EDGES = {
    "arm": ("subframe", "pivot_front", "left_pivot_front"),
    "ball_joint": ("arm", "housing", "ball_joint_socket"),
    "knuckle": ("ball_joint", "ball_joint_seat", "stud"),
    "hub": ("knuckle", "bearing_journal", "bearing_bore"),
    "rotor": ("hub", "hub_face", "rotor_face"),
}


def corner():
    return AS.resolve_assembly(AT.corner_module())


def coupled_corner():
    res = corner()
    parts = []
    for pid, rp in res.parts.items():
        d = {"name": pid, "part_type": rp.part_type, "parameters": dict(rp.parameters)}
        if pid in EDGES:
            to, this, other = EDGES[pid]
            d["mate"] = {"type": "interface", "to": to, "this": this, "other": other}
        parts.append(d)
    return res, couple_parts(parts, bbox_of=lambda t, p: (-50, 50, -50, 50, -50, 50), known_types=KNOWN,
                             interfaces_of=lambda t, p: {i.name: i for i in domain_packs.part_interfaces(t, p)})


def test_interface_mates_place_parts_exactly_where_the_mated_route_does():
    res, out = coupled_corner()
    base = next(p for p in out if p["name"] == "subframe")["position"]
    for p in out:
        want = res.parts[p["name"]].placement.t
        got = tuple(p["position"][i] - base[i] for i in range(3))
        assert list(got) == pytest.approx(list(want), abs=2e-3), p["name"]


def test_an_interface_mate_keeps_the_rule_checks():
    res = corner()
    parts = [{"name": "subframe", "part_type": "subframe", "parameters": dict(res.parts["subframe"].parameters)},
             {"name": "rotor", "part_type": "brake_rotor", "parameters": dict(res.parts["rotor"].parameters),
              "mate": {"type": "interface", "to": "subframe", "this": "hub_face", "other": "left_pivot_front"}}]
    with pytest.raises(ValueError) as e:
        couple_parts(parts, bbox_of=lambda t, p: (-50, 50, -50, 50, -50, 50), known_types=KNOWN,
                     interfaces_of=lambda t, p: {i.name: i for i in domain_packs.part_interfaces(t, p)})
    assert "does not fit subframe" in str(e.value)


def test_an_unknown_interface_names_the_ones_that_exist():
    res = corner()
    parts = [{"name": "subframe", "part_type": "subframe", "parameters": dict(res.parts["subframe"].parameters)},
             {"name": "arm", "part_type": "control_arm", "parameters": dict(res.parts["arm"].parameters),
              "mate": {"type": "interface", "to": "subframe", "this": "pivot_front", "other": "nonsense"}}]
    with pytest.raises(ValueError) as e:
        couple_parts(parts, bbox_of=lambda t, p: (-50, 50, -50, 50, -50, 50), known_types=KNOWN,
                     interfaces_of=lambda t, p: {i.name: i for i in domain_packs.part_interfaces(t, p)})
    assert "has no interface 'nonsense'" in str(e.value) and "left_pivot_front" in str(e.value)


def test_interface_mates_need_the_domain_packs():
    res = corner()
    parts = [{"name": "subframe", "part_type": "subframe", "parameters": {}},
             {"name": "arm", "part_type": "control_arm", "parameters": {},
              "mate": {"type": "interface", "to": "subframe", "this": "pivot_front", "other": "left_pivot_front"}}]
    with pytest.raises(ValueError) as e:
        couple_parts(parts, bbox_of=lambda t, p: (-50, 50, -50, 50, -50, 50), known_types=KNOWN)
    assert "domain packs" in str(e.value)


def test_a_mated_assembly_becomes_a_placed_parts_list():
    res = corner()
    placed = placed_parts_from_resolved(res)
    assert [p["name"] for p in placed] == res.order
    root = placed[0]
    assert "mate" not in root
    hub = next(p for p in placed if p["name"] == "hub")
    assert hub["mate"] == {"type": "interface", "to": "knuckle", "this": "bearing_journal", "other": "bearing_bore"}
    assert sum(c * c for c in hub["pull"]) == pytest.approx(1.0, abs=1e-6)


def test_the_placed_list_explodes_like_any_coupled_assembly():
    placed = placed_parts_from_resolved(corner())
    plan = explode_plan(placed)
    assert plan["fixed"] == "subframe" and plan["sequence"][0] == "subframe"
    assert plan["tree"]["rotor"] == "hub" and plan["tree"]["hub"] == "knuckle"
    assert all(plan["scales"][n] > 0 for n in ("arm", "ball_joint", "knuckle", "hub", "rotor"))
    one = explode_plan(placed, group="hub")
    assert one["scales"]["rotor"] > 0 and one["scales"]["arm"] == 0.0


def test_a_part_with_no_pull_direction_is_left_to_the_radial_default():
    placed = placed_parts_from_resolved(corner())
    for p in placed:
        p.pop("pull", None)
    plan = explode_plan(placed)
    assert "rotor" not in plan["directions"]          # nothing to pull it along, so the engine's radial default takes it


# ------------------------------------------------------------------ joints on interface-placed parts
import mating as M


def corner_parts(joints=None, also=False):
    res = corner()
    placed = placed_parts_from_resolved(res)
    parts = []
    for p in placed:
        d = {"name": p["name"], "part_type": p["part_type"], "parameters": dict(p["parameters"])}
        if "mate" in p:
            d["mate"] = dict(p["mate"])
        if also and "also" in p:
            d["also"] = [dict(a) for a in p["also"]]
        if joints and p["name"] in joints:
            d["joint"] = joints[p["name"]]
        parts.append(d)
    return parts


def coupled(parts):
    return couple_parts(parts, bbox_of=lambda t, p: (-50, 50, -50, 50, -50, 50), known_types=KNOWN,
                        interfaces_of=lambda t, p: {i.name: i for i in domain_packs.part_interfaces(t, p)})


def flat(m):
    return [v for row in m for v in row]


def tf(item):
    return M.transform_from_pose(item["position"], item["rotation"])


def by(out, name):
    return next(p for p in out if p["name"] == name)


def relative(a, b):
    """b's transform in a's frame: unchanged when both move together as one body."""
    ta, tb = tf(a), tf(b)
    inv = M.Transform(tuple(zip(*ta.R)), (0, 0, 0))
    r = M.mat_mul(inv.R, tb.R)
    t = M.mat_vec(inv.R, M.sub(tb.t, ta.t))
    return r, t


def test_a_revolute_joint_on_an_interface_placed_part_turns_its_whole_body():
    rest = coupled(corner_parts())
    spun = coupled(corner_parts({"hub": {"type": "revolute", "value": 90}}))
    hub = by(spun, "hub")
    assert list(hub["joint"]["axis_vector"]) == pytest.approx(list(by(rest, "hub")["pull"]), abs=1e-6)
    for name in ("subframe", "arm", "ball_joint", "knuckle"):        # nothing upstream moves
        assert by(spun, name)["position"] == by(rest, name)["position"]
    assert flat(tf(by(spun, "rotor")).R) != flat(tf(by(rest, "rotor")).R)          # the rotor, mated onto the hub, goes with it
    r0, t0 = relative(by(rest, "hub"), by(rest, "rotor"))
    r1, t1 = relative(by(spun, "hub"), by(spun, "rotor"))
    assert flat(r1) == pytest.approx(flat(r0), abs=1e-6) and list(t1) == pytest.approx(list(t0), abs=2e-3)       # hub and rotor move as one body


def test_the_turn_is_the_requested_angle_about_the_hub_axis():
    rest = coupled(corner_parts())
    spun = coupled(corner_parts({"hub": {"type": "revolute", "value": 37}}))
    axis = M.unit(tuple(by(rest, "hub")["pull"]))
    a, b = tf(by(rest, "hub")), tf(by(spun, "hub"))
    q = M.mat_mul(b.R, tuple(zip(*a.R)))                           # the turn between the two poses
    trace = q[0][0] + q[1][1] + q[2][2]
    assert math.degrees(math.acos(max(-1, min(1, (trace - 1) / 2)))) == pytest.approx(37.0, abs=1e-4)
    turned_axis = M.mat_vec(q, axis)
    assert list(turned_axis) == pytest.approx(list(axis), abs=1e-6)             # the axis itself does not move


def test_a_slider_on_an_interface_placed_part_slides_along_its_interface_axis():
    rest = coupled(corner_parts())
    slid = coupled(corner_parts({"knuckle": {"type": "slider", "value": 12}}))
    d = M.sub(tuple(by(slid, "knuckle")["position"]), tuple(by(rest, "knuckle")["position"]))
    pull = M.unit(tuple(by(rest, "knuckle")["pull"]))
    assert M.norm(d) == pytest.approx(12.0, abs=2e-3) and abs(M.dot(M.unit(d), pull)) == pytest.approx(1.0, abs=1e-6)
    for name in ("hub", "rotor"):
        assert M.norm(M.sub(tuple(by(slid, name)["position"]), tuple(by(rest, name)["position"]))) == pytest.approx(12.0, abs=2e-3)
    assert by(slid, "arm")["position"] == by(rest, "arm")["position"]


def test_a_posed_interface_assembly_couples_again_to_the_same_place():
    out = coupled(corner_parts({"hub": {"type": "revolute", "value": 55}}))
    again = coupled([{k: v for k, v in p.items() if k not in ("position", "pull")} for p in out])
    for a, b in zip(out, again):
        assert a["name"] == b["name"] and a["position"] == pytest.approx(b["position"], abs=2e-3)
        assert flat(tf(a).R) == pytest.approx(flat(tf(b).R), abs=1e-5)


def test_a_pivot_on_an_interface_placed_part_keeps_the_pivot_point_fixed():
    rest = coupled(corner_parts())
    hinged = coupled(corner_parts({"rotor": {"type": "revolute", "value": 20, "pivot": {"x": "min", "y": "min", "z": "min"}}}))
    assert by(hinged, "rotor")["position"] != by(rest, "rotor")["position"]
    assert by(hinged, "hub")["position"] == by(rest, "hub")["position"]


def test_a_joint_outside_its_limits_is_refused_on_an_interface_part_too():
    with pytest.raises(ValueError) as e:
        coupled(corner_parts({"hub": {"type": "revolute", "value": 200, "limits": [0, 90]}}))
    assert "outside its limits" in str(e.value)


# ------------------------------------------------------------------ a part mated in two places
def test_the_mated_routes_closing_mates_come_with_the_placed_list():
    placed = placed_parts_from_resolved(corner())
    assert by(placed, "arm")["also"] == [{"type": "interface", "to": "subframe", "this": "pivot_rear", "other": "left_pivot_rear"}]
    assert {a["this"] for a in by(placed, "rotor")["also"]} == {"hub_bore", "bolt_pattern"}


def test_closing_mates_hold_on_the_real_wheel_corner():
    notes = []
    out = couple_parts(corner_parts(also=True), bbox_of=lambda t, p: (-50, 50, -50, 50, -50, 50), known_types=KNOWN,
                       interfaces_of=lambda t, p: {i.name: i for i in domain_packs.part_interfaces(t, p)}, notes=notes)
    assert by(out, "arm")["also"] and by(out, "rotor")["also"]


def test_a_closing_mate_that_does_not_line_up_is_refused():
    parts = corner_parts(also=True)
    next(p for p in parts if p["name"] == "arm")["also"] = [
        {"type": "interface", "to": "subframe", "this": "pivot_rear", "other": "left_pivot_rear", "gap_mm": 40}]
    with pytest.raises(ValueError) as e:
        coupled(parts)
    assert "extra mate 1" in str(e.value) and "does not hold" in str(e.value)


def test_an_extra_box_mate_on_an_interface_placed_part_is_refused_plainly():
    parts = corner_parts()
    next(p for p in parts if p["name"] == "arm")["also"] = [{"type": "face", "to": "subframe", "face": "+Z"}]
    with pytest.raises(ValueError) as e:
        coupled(parts)
    assert "only have interface mates as extras" in str(e.value)
