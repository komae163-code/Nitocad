"""Coupled assemblies: positions come from mates, never from the AI's arithmetic. Pure Python, no CAD kernel."""
import pytest

from coupling import couple_parts

KNOWN = {"box", "cyl"}


def bbox_of(ptype, p):
    # built at the origin: boxes and cylinders centred on X and Y, standing on z = 0
    if ptype == "box":
        l, w, h = p["l"], p["w"], p["h"]
        return (-l / 2, l / 2, -w / 2, w / 2, 0.0, h)
    d, h = p["d"], p["h"]
    return (-d / 2, d / 2, -d / 2, d / 2, 0.0, h)


def couple(parts):
    return couple_parts(parts, bbox_of=bbox_of, known_types=KNOWN)


def pos(out, name):
    return next(p for p in out if p["name"] == name)["position"]


def blender(base_h=120):
    return [
        {"name": "motor_base", "part_type": "box", "parameters": {"l": 180, "w": 180, "h": base_h}},
        {"name": "jar", "part_type": "cyl", "parameters": {"d": 150, "h": 200},
         "mate": {"type": "face", "to": "motor_base", "face": "+Z"}},
        {"name": "lid", "part_type": "cyl", "parameters": {"d": 150, "h": 8},
         "mate": {"type": "face", "to": "jar", "face": "+Z"}},
        {"name": "blade", "part_type": "cyl", "parameters": {"d": 100, "h": 4},
         "mate": {"type": "coaxial", "to": "jar", "axis": "Z", "along": "min", "offset": 10}},
    ]


def test_parts_sit_on_each_other():
    out = couple(blender())
    assert pos(out, "motor_base") == (0.0, 0.0, 0.0)
    assert pos(out, "jar") == (0.0, 0.0, 120.0)
    assert pos(out, "lid") == (0.0, 0.0, 320.0)
    assert pos(out, "blade") == (0.0, 0.0, 130.0)        # 10 mm up from the jar's underside, on its axis


def test_listing_order_does_not_matter():
    parts = blender()
    out = couple([parts[2], parts[3], parts[1], parts[0]])
    assert [p["name"] for p in out][0] == "motor_base"
    assert pos(out, "lid") == (0.0, 0.0, 320.0)


def test_a_bigger_base_moves_everything_on_it():
    out = couple(blender(base_h=150))
    assert pos(out, "jar")[2] == 150.0 and pos(out, "lid")[2] == 350.0


def test_result_can_be_coupled_again_unchanged():
    first = couple(blender())
    again = couple(first)
    assert [(p["name"], p["position"]) for p in first] == [(p["name"], p["position"]) for p in again]


def test_mates_are_kept_for_later_edits_and_exploding():
    out = couple(blender())
    assert "mate" not in out[0] and all(p["mate"]["to"] for p in out[1:])


def test_names_are_matched_loosely():
    parts = blender()
    parts[0]["name"] = "Motor Base"
    parts[1]["mate"]["to"] = "motor-base"
    assert pos(couple(parts), "jar")[2] == 120.0


def test_x_alignment_and_offset():
    parts = [
        {"name": "plate", "part_type": "box", "parameters": {"l": 100, "w": 60, "h": 10}},
        {"name": "block", "part_type": "box", "parameters": {"l": 20, "w": 20, "h": 10},
         "mate": {"type": "face", "to": "plate", "face": "+Z", "align": {"x": "min", "y": "center"}, "offset": [5, 0, 0]}},
    ]
    out = couple(parts)
    assert pos(out, "block") == (-50 + 10 + 5, 0.0, 10.0)   # block's left edge 5 mm in from the plate's left edge


@pytest.mark.parametrize("mutate,text", [
    (lambda p: p[1].pop("mate"), "no mate"),
    (lambda p: p[1]["mate"].update(to="lid"), "mated only to each other"),
    (lambda p: p[1]["mate"].update(to="nothing"), "not in the assembly"),
    (lambda p: p[1]["mate"].update(to="jar"), "itself"),
    (lambda p: p[1].update(count=4), "count"),
    (lambda p: p[2].update(name="jar"), "both called"),
    (lambda p: p[1].update(part_type="teapot"), "unknown type"),
    (lambda p: p[1].update(rotation=[0, 0, 45]), "multiples of 90"),
    (lambda p: p[1]["mate"].update(face="+Q"), "face must be"),
])
def test_bad_plans_say_what_is_wrong(mutate, text):
    parts = blender()
    mutate(parts)
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert text in str(e.value)


def test_no_base_is_an_error():
    parts = blender()
    parts[0]["mate"] = {"type": "face", "to": "lid", "face": "+Z"}
    with pytest.raises(ValueError):
        couple(parts)


def test_a_part_the_kernel_cannot_build_is_named():
    def boom(ptype, p):
        raise RuntimeError("no solid")
    with pytest.raises(ValueError) as e:
        couple_parts(blender(), bbox_of=boom, known_types=KNOWN)
    assert "could not build 'motor_base'" in str(e.value)


# ------------------------------------------------------------------ repeated parts (one definition, several instances)
def test_a_repeated_part_becomes_numbered_copies_spaced_out():
    parts = [
        {"name": "rail", "part_type": "box", "parameters": {"l": 200, "w": 20, "h": 10}},
        {"name": "bolt", "part_type": "cyl", "parameters": {"d": 8, "h": 12}, "count": 4, "spacing": [40, 0, 0],
         "mate": {"type": "face", "to": "rail", "face": "+Z", "align": {"x": "min"}, "offset": [10, 0, 0]}},
    ]
    out = couple(parts)
    names = [p["name"] for p in out]
    assert names == ["rail", "bolt_1", "bolt_2", "bolt_3", "bolt_4"]
    xs = [pos(out, n)[0] for n in names[1:]]
    assert [round(b - a, 3) for a, b in zip(xs, xs[1:])] == [40.0, 40.0, 40.0]
    assert [p["position"] for p in couple(out)] == [p["position"] for p in out]   # coupled again unchanged


def test_a_repeated_part_needs_a_spacing_and_a_mate():
    base = {"name": "rail", "part_type": "box", "parameters": {"l": 200, "w": 20, "h": 10}}
    bolt = {"name": "bolt", "part_type": "cyl", "parameters": {"d": 8, "h": 12}, "count": 3,
            "mate": {"type": "face", "to": "rail", "face": "+Z"}}
    with pytest.raises(ValueError) as e:
        couple([base, bolt])
    assert "spacing" in str(e.value)
    with pytest.raises(ValueError) as e:
        couple([dict(base, count=2, spacing=[10, 0, 0]), dict(bolt, spacing=[10, 0, 0])])
    assert "base part cannot be repeated" in str(e.value)


def test_coaxial_copies_are_spaced_along_the_axis():
    parts = [
        {"name": "shaft", "part_type": "cyl", "parameters": {"d": 20, "h": 100}},
        {"name": "washer", "part_type": "cyl", "parameters": {"d": 30, "h": 2}, "count": 3, "spacing": 10,
         "mate": {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": 5}},
    ]
    out = couple(parts)
    assert [pos(out, f"washer_{k}")[2] for k in (1, 2, 3)] == [5.0, 15.0, 25.0]


# ------------------------------------------------------------------ exploding along the mates
from coupling import explode_plan, mate_tree


def test_each_part_comes_off_the_way_it_was_mated():
    plan = explode_plan(couple(blender()))
    assert plan["fixed"] == "motor_base"
    d = plan["directions"]
    assert d["jar"] == (0.0, 0.0, 1.0) and d["lid"] == (0.0, 0.0, 1.0) and d["blade"] == (0.0, 0.0, 1.0)


def test_parts_ride_up_with_what_they_sit_on():
    s = explode_plan(couple(blender()))["scales"]
    assert 0 < s["jar"] < s["lid"] <= 1.0 and s["blade"] > s["jar"]      # the lid lifts clear of the jar, the blade out of it


def test_a_part_hung_below_goes_down_and_one_beside_goes_sideways():
    parts = blender() + [
        {"name": "handle", "part_type": "box", "parameters": {"l": 20, "w": 20, "h": 60},
         "mate": {"type": "face", "to": "jar", "face": "+X", "align": {"y": "center", "z": "center"}}},
        {"name": "feet", "part_type": "box", "parameters": {"l": 100, "w": 100, "h": 5},
         "mate": {"type": "face", "to": "motor_base", "face": "-Z"}},
    ]
    plan = explode_plan(couple(parts))
    assert plan["directions"]["feet"] == (0.0, 0.0, -1.0)
    hx, hy, hz = plan["directions"]["handle"]
    assert hx > 0 and hz > 0            # sideways, and up with the jar it hangs on


def test_one_subassembly_comes_apart_and_the_rest_stays():
    plan = explode_plan(couple(blender()), group="jar")
    assert plan["scales"]["jar"] > 0
    assert plan["scales"]["lid"] > 0 and plan["scales"]["blade"] > 0
    only_base = explode_plan(couple(blender() + [{"name": "knob", "part_type": "cyl", "parameters": {"d": 20, "h": 10},
                                                   "mate": {"type": "face", "to": "motor_base", "face": "+X"}}]), group="jar")
    assert only_base["scales"]["knob"] == 0.0
    assert only_base["scales"]["jar"] > 0


def test_assembly_order_runs_base_outward_and_the_tree_is_reported():
    plan = explode_plan(couple(blender()))
    assert plan["sequence"][0] == "motor_base" and plan["sequence"].index("jar") < plan["sequence"].index("lid")
    assert plan["tree"] == {"jar": "motor_base", "lid": "jar", "blade": "jar"}


def test_no_mates_means_no_plan_and_an_unknown_group_is_an_error():
    assert explode_plan([{"name": "a"}, {"name": "b"}]) is None
    with pytest.raises(ValueError):
        explode_plan(couple(blender()), group="nothing")


# ------------------------------------------------------------------ nested subassemblies
from coupling import subassembly_tree


def tagged():
    parts = blender() + [
        {"name": "knob", "part_type": "cyl", "parameters": {"d": 20, "h": 10},
         "mate": {"type": "face", "to": "motor_base", "face": "+X"}},
        {"name": "seal", "part_type": "cyl", "parameters": {"d": 100, "h": 2},
         "mate": {"type": "face", "to": "blade", "face": "+Z"}},
    ]
    sub = {"jar": "Jar Group", "lid": "jar_group", "blade": "jar_group/blade unit", "seal": "jar_group/blade unit"}
    for p in parts:
        if p["name"] in sub:
            p["subassembly"] = sub[p["name"]]
    return couple(parts)


def test_subassemblies_are_a_tree_of_paths():
    tree = subassembly_tree(tagged())
    assert set(tree) == {"jar_group", "jar_group/blade_unit"}
    assert sorted(tree["jar_group"]["parts"]) == ["blade", "jar", "lid", "seal"]
    assert tree["jar_group"]["children"] == ["jar_group/blade_unit"] and tree["jar_group/blade_unit"]["parent"] == "jar_group"


def test_exploding_one_subassembly_leaves_the_rest_alone():
    plan = explode_plan(tagged(), group="jar_group")
    assert plan["scales"]["knob"] == 0.0 and all(plan["scales"][n] > 0 for n in ("jar", "lid", "blade", "seal"))
    assert plan["scope"] == "jar_group"


def test_exploding_a_nested_subassembly_moves_only_its_parts():
    plan = explode_plan(tagged(), group="jar_group/blade_unit")
    assert plan["scales"]["jar"] == plan["scales"]["lid"] == plan["scales"]["knob"] == 0.0
    assert plan["scales"]["blade"] > 0 and plan["scales"]["seal"] > 0


def test_a_part_name_and_a_subassembly_name_are_both_accepted():
    assert explode_plan(tagged(), group="jar")["scales"]["knob"] == 0.0
    with pytest.raises(ValueError) as e:
        explode_plan(tagged(), group="engine")
    assert "no part or subassembly called 'engine'" in str(e.value)


def test_by_subassembly_moves_each_group_as_one_block():
    plan = explode_plan(tagged(), by="subassembly")
    inside = ("jar", "lid", "blade", "seal")
    assert len({plan["directions"][n] for n in inside}) == 1 and len({plan["scales"][n] for n in inside}) == 1
    assert plan["scales"]["knob"] > 0                       # a loose part still comes off on its own
    with pytest.raises(ValueError):
        explode_plan(tagged(), by="sideways")


def test_by_subassembly_inside_a_group_pulls_its_child_groups_as_blocks():
    plan = explode_plan(tagged(), group="jar_group", by="subassembly")
    assert plan["directions"]["blade"] == plan["directions"]["seal"] and plan["scales"]["blade"] == plan["scales"]["seal"]
    assert plan["scales"]["knob"] == 0.0 and plan["scales"]["jar"] > 0
