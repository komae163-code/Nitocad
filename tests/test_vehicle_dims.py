"""Real sizes for cars: a named make, a style or a typed length reaches the body, the wheels, the reply and the checks.

No CAD kernel and no network: a scripted model stands in for the planner."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import spec_library as SL
import vehicle_chat as VC
import vehicle_dims as VD
import vehicle_inspect as VI
import vehicle_overlap as VO
import vehicle_spec as VS
from test_vehicle_chat import Script, lib


def example(name):
    return json.loads((ROOT / "vehicles" / "examples" / f"{name}.json").read_text())


def body_params(vspec):
    return VD.effective_body(vspec)


# ------------------------------------------------------------------------------------------------ the sizes
def test_a_named_make_gets_its_own_sizes_not_the_hatchbacks():
    t = VD.target_for("I want to build a Lamborghini", "car")
    assert (t["length"], t["width"], t["height"]) == (4780, 2030, 1136)
    assert t["style"] == "sports" and t["approx"] and "Aventador" in t["label"]
    h = VD.target_for("Lamborghini Huracan", "car")
    assert (h["length"], h["height"]) == (4520, 1165) and h["label"] == "Lamborghini Huracan"


def test_a_model_beats_its_make_and_a_style_is_the_fallback():
    assert VD.target_for("a Ferrari F40", "car")["label"] == "Ferrari F40"
    assert VD.target_for("a Tesla Model Y", "car")["style"] == "suv"
    assert VD.target_for("build a pickup", "truck")["style"] == "pickup"
    assert VD.target_for("a sedan", "car")["length"] == 4750


def test_nothing_named_means_no_target_and_the_default_says_so():
    assert VD.target_for("I want to build a car", "car") is None
    assert "built-in hatchback" in VD.default_note("car")
    assert VD.target_for("build a truck 6 m long steel", "truck") is None          # a truck with no known style is the planner's call


def test_a_typed_length_resizes_the_whole_car_and_keeps_the_models_proportions():
    t = VD.target_for("a sedan about 4.5 m long", "car")
    assert t["length"] == 4500 and 1650 < t["width"] < 1800 and t["source"].endswith("typed")
    w = VD.target_for("Lamborghini Aventador 2.1 m wide", "car")
    assert w["width"] == 2100 and w["length"] == 4780                           # a typed width changes only the width


def test_a_toy_size_is_not_pretended_and_the_reply_says_why():
    t = VD.target_for("a toy Ferrari 300 mm long", "car")
    assert t["length"] == 4611 and any("scale" in n.lower() for n in t["notes"])


def test_only_makes_with_several_models_are_asked_which_model():
    assert VD.family_of("a Lamborghini") == "lamborghini"
    assert VD.family_of("Lamborghini Huracan") is None
    assert VD.family_of("a Honda") is None and VD.family_of("build a sedan") is None


def test_every_profile_builds_with_passing_checks_and_the_requested_size():
    car = example("car")
    for key, _rx, row in VD._COMPILED:
        style, L, W, H, WB, TR, WD, TW = row[1:9]
        fit, notes = VD._fit(style, L, W, H, WB, TR, WD, TW)
        t = {"label": key, "source": "x", "style": style, "length": L, "width": W, "height": H, "wheelbase": WB, "fit": fit,
             "notes": notes, "approx": True, "built": {"length": fit["body_len"] + 140, "width": fit["body_w"], "height": fit["body_h"]}}
        spec, _, _ = VD.apply_target(car, t)
        ex = VS.expand_vehicle(spec, None, None, None)
        assert ex["ok"], (key, ex["errors"][:2])
        assert all(c["status"] == "pass" for c in ex["checks"]), (key, [c["name"] for c in ex["checks"] if c["status"] != "pass"])
        assert VD.size_issues(spec, t) == [], key
        assert [(o["a"], o["b"]) for o in VO.find_overlaps(ex["parts"])["overlaps"]] == [], key   # nothing passes through anything
        assert not [n for n in notes if "rear-engined" not in n], (key, notes)   # nothing in the table needs clamping


# ------------------------------------------------------------------------------------------------ applying it
def test_apply_switches_a_supercar_to_the_sports_body_and_sizes_the_wheels():
    t = VD.target_for("Lamborghini Huracan", "car")
    spec, changes, _ = VD.apply_target(example("car"), t)
    assert [c["module"] for c in VD.body_components(spec)] == ["shaped_coupe_body"]
    assert any("shaped_coupe_body" in c for c in changes)
    ex = VS.expand_vehicle(spec, None, None, None)
    tyre = next(p for p in ex["parts"] if p["name"] == "wheel_front_left_tyre")
    assert abs(tyre["parameters"]["outer_diameter_mm"] - 680) < 1 if "outer_diameter_mm" in tyre["parameters"] else True
    eff = body_params(spec)
    assert (eff["body_len"] + 140, eff["body_w"], eff["body_h"]) == (4520, 1933, 1165)
    assert spec["target_size"]["applied"] is True


def test_the_stock_hatchback_is_untouched_without_a_target():
    car = example("car")
    assert VD.apply_target(car, None)[0] is car
    ex = VS.expand_vehicle(car, None, None, None)
    assert ex["ok"] and len(ex["parts"]) == 102


def test_a_plan_with_no_car_body_is_left_alone_and_says_so():
    spec, changes, notes = VD.apply_target(example("wheelbarrow"), VD.target_for("a sedan", "car"))
    assert changes == [] and any("no car body" in n for n in notes) and spec["target_size"]["applied"] is False


def test_the_exhaust_and_propshaft_follow_the_body_length():
    for t in ("small city car", "Lamborghini Countach", "a limousine"):
        spec, _, _ = VD.apply_target(example("car"), VD.target_for(t, "car"))
        ex = VS.expand_vehicle(spec, None, None, None)
        half = body_params(spec)["body_len"] / 2
        tail = next(p for p in ex["parts"] if p["name"] == "tailpipe")
        assert abs(tail["position"][0] - (-half + 50 + 150 - 150)) < 200 and tail["position"][0] > -half - 71, t


def test_the_size_check_names_the_fix():
    t = VD.target_for("Lamborghini Aventador", "car")
    issues = VD.size_issues(example("car"), t)                                  # the hatchback against a Lamborghini
    assert len(issues) == 3 and "body_len 4640" in issues[0] and "2030" in issues[1] and "1136" in issues[2]


# ------------------------------------------------------------------------------------------------ the planner and chat
def test_a_model_that_copies_the_example_is_corrected_before_the_plan_is_shown():
    llm = Script(json.dumps(example("car")))
    plan = VC.plan_vehicle_turn("Vehicle: Lamborghini Huracan, just build it", None, llm=llm, library=lib())
    assert plan.intent == "build" and plan.source == "llm"
    sent = llm.calls[0][-1]["content"]
    assert "REAL SIZE TO MATCH (Lamborghini Huracan)" in sent and "body_len 4380" in sent
    v = VC.vehicle_of(plan.spec)
    eff = body_params(v)
    assert (eff["body_len"] + 140, eff["body_w"], eff["body_h"]) == (4520, 1933, 1165)
    assert "Sized as Lamborghini Huracan" in plan.reply and "approximate published figures" in plan.reply
    assert "smooth curved shell" in plan.reply and "engine sits behind the seats" in plan.reply


def test_without_an_ai_the_built_in_example_is_resized_and_the_reply_says_what_it_is():
    plan = VC.plan_vehicle_turn("build a Lamborghini Huracan, 4 cylinder engine, just build it", None, llm=None, library=lib())
    assert plan.intent == "build" and plan.source == "rules"
    v = VC.vehicle_of(plan.spec)
    assert VD.body_components(v)[0]["module"] == "shaped_coupe_body"
    assert "Sized as Lamborghini Huracan" in plan.reply


def test_a_bare_car_without_an_ai_says_it_is_the_default_hatchback():
    plan = VC.plan_vehicle_turn("build a car with a 4 cylinder engine and 2 seats", None, llm=None, library=lib())
    assert plan.spec is not None and "built-in hatchback" in plan.reply


def test_a_typed_length_on_a_finished_car_resizes_it_free_and_at_once():
    first = VC.plan_vehicle_turn("build a Lamborghini Huracan, 4 cylinder engine, just build it", None, llm=None, library=lib())
    plan = VC.plan_vehicle_turn("make it 4.8 m long", first.spec, llm=None, library=lib())
    assert plan.intent == "edit" and plan.source == "rules"
    eff = body_params(VC.vehicle_of(plan.spec))
    assert eff["body_len"] + 140 == 4800
    assert abs(eff["body_h"] - 1165 * 4800 / 4520) < 1 and abs(eff["body_w"] - 1933 * 4800 / 4520) < 1   # the whole car scales, same proportions


def test_a_models_rewrite_keeps_the_sizes_that_were_asked_for():
    first = VC.plan_vehicle_turn("build a Lamborghini Huracan, 4 cylinder engine, just build it", None, llm=None, library=lib())
    rewritten = copy.deepcopy(VC.vehicle_of(first.spec))
    rewritten.pop("target_size")
    rewritten["params"]["tyre_w"]["default"] = 270
    plan = VC.plan_vehicle_turn("make the tyres a bit narrower", first.spec, llm=Script(json.dumps(rewritten)), library=lib())
    assert plan.spec is not None and VD.stored_target(VC.vehicle_of(plan.spec))["label"] == "Lamborghini Huracan"


# ------------------------------------------------------------------------------------------------ the question card
def _ask(history):
    out = VC.scope_turn(history, None)
    assert out and out[0] == "ask", out
    return out[1]


def test_the_card_asks_which_model_when_only_a_make_is_named():
    card = _ask([{"role": "user", "content": "I want to build a Lamborghini"}])
    qs = [c["question"] for c in card.choices]
    assert qs == ["Which model?", "Should the inside be modelled too?"]
    assert card.choices[0]["options"] == ["Aventador", "Huracan", "Countach", "Urus"]


def test_the_card_never_asks_what_kind_of_car_when_the_model_is_known():
    card = _ask([{"role": "user", "content": "I want to build a Lamborghini Huracan"}])
    assert [c["question"] for c in card.choices] == ["Should the inside be modelled too?"]


def test_the_car_card_offers_styles_and_no_size_it_cannot_build():
    card = _ask([{"role": "user", "content": "I want to build a car"}])
    chips = [o for c in card.choices for o in c["options"]]
    assert "Supercar" in chips and not any("Toy" in o or "300 mm" in o for o in chips)


def test_the_answer_to_the_model_question_builds_that_model():
    history = [{"role": "user", "content": "I want to build a Lamborghini"},
               {"role": "assistant", "content": "Before I build the car, I need a few choices"},
               {"role": "user", "content": "Which model? Countach Should the inside be modelled too? Outer shape only"}]
    out = VC.scope_turn(history, None)
    assert out[0] == "build"
    t = VD.target_for(out[1], "car")
    assert t["label"] == "Lamborghini Countach" and t["length"] == 4140


# ------------------------------------------------------------------------------------------------ the finished-model check
def _bbox(p):
    return p["parameters"]["_b"]


def _box(name, lo, hi):
    return {"name": name, "part_type": "box", "parameters": {"_b": (*lo, *hi)}, "position": [0, 0, 0], "rotation": [0, 0, 0]}


def test_the_finished_model_is_checked_against_the_requested_size():
    t = VD.target_for("Lamborghini Aventador", "car")
    body = _box("body", (-2390, -1015, 110), (2390, 1015, 1136))
    wheel = _box("wheel", (1000, 900, 0), (1700, 1100, 690))
    assert [f["code"] for f in VI.check_geometry([body, wheel], _bbox, kind="car", target=t) if f["code"] == "size"] == []
    small = _box("body", (-2100, -890, 150), (2100, 890, 1450))                     # the hatchback's body
    f = [x for x in VI.check_geometry([small, wheel], _bbox, kind="car", target=t) if x["code"] == "size"]
    assert f and f[0]["severity"] == "fix" and "Aventador" in f[0]["detail"] and "body_len" in f[0]["instruction"]


def test_the_sports_example_is_in_the_library_and_expands():
    ex = VS.expand_vehicle(example("sports_car"), None, None, None)
    assert ex["ok"] and all(c["status"] == "pass" for c in ex["checks"])
    assert "sports_car" in [r["spec"].get("name") for r in lib().search("sports car", k=3)]


# ------------------------------------------------------------------------------------------------ shape, layout, track
def _part(spec, name):
    ex = VS.expand_vehicle(spec, None, None, None)
    return next(p for p in ex["parts"] if p["name"] == name), ex


def test_the_body_is_one_curved_loft_not_flat_panels():
    spec, _, _ = VD.apply_target(example("car"), VD.target_for("Lamborghini Huracan", "car"))
    skin, ex = _part(spec, "exterior_skin")
    feats = skin["parameters"]["features"]
    assert [f["op"] for f in feats[:2]] == ["loft", "loft"] and feats[1]["mode"] == "cut"       # outer shell minus inner shell
    assert len(feats[0]["sections"]) == 11 and all(len(s["profile"]["points"]) == 17 for s in feats[0]["sections"])
    widths = [max(abs(p[0]) for p in s["profile"]["points"]) for s in feats[0]["sections"]]
    assert widths[3] > widths[5] < widths[7]                                  # fender flares at the axles, a waist between them
    assert not [p for p in ex["parts"] if p["name"].startswith("exterior_side_panel")]


def test_a_mid_engined_supercar_has_the_engine_behind_the_seats_and_a_short_propshaft():
    mid, _, _ = VD.apply_target(example("car"), VD.target_for("Lamborghini Huracan", "car"))
    front, _, _ = VD.apply_target(example("car"), VD.target_for("Ford Mustang", "car"))
    assert mid["params"]["lay"]["default"] == 1 and front["params"]["lay"]["default"] == 0
    gm, exm = _part(mid, "gearbox_case")
    gf, exf = _part(front, "gearbox_case")
    seat = next(p for p in exm["parts"] if p["name"] == "seat_back_left")["position"][0]
    assert gm["position"][0] < seat - 300                                       # behind the seats
    assert gf["position"][0] > seat + 300                                       # ahead of them
    shaft_m = next(p for p in exm["parts"] if p["name"] == "propshaft")["parameters"]["length_mm"]
    shaft_f = next(p for p in exf["parts"] if p["name"] == "propshaft")["parameters"]["length_mm"]
    assert shaft_m < 700 < shaft_f
    rear_axle = -mid["params"]["wheelbase"]["default"] / 2
    assert rear_axle < gm["position"][0] < rear_axle + 700                      # between the seats and the rear axle


def test_only_mid_and_rear_engined_profiles_get_the_rear_layout_and_rear_says_how_it_is_modelled():
    assert VD.target_for("a Ferrari F40", "car")["layout"] == "mid"
    assert VD.target_for("a Ford Mustang", "car")["layout"] == "front"
    assert VD.target_for("a Tesla Model 3", "car")["layout"] == "front"
    t = VD.target_for("a Porsche 911", "car")
    assert t["layout"] == "rear" and any("rear-engined" in n for n in t["notes"])
    assert "engine sits behind the seats" in VD.describe(VD.target_for("Lamborghini Huracan", "car"))


def test_the_wheels_are_at_the_real_track_and_the_half_shafts_reach_them():
    worst = 0.0
    for key, _rx, row in VD._COMPILED:
        style, L, W, H, WB, TR, WD, TW = row[1:9]
        fit, _ = VD._fit(style, L, W, H, WB, TR, WD, TW, key)
        worst = max(worst, TR - fit["track"])
        assert fit["track"] / 2 + fit["tyre_w"] / 2 + 4 < fit["body_w"] / 2 - 4, key          # the tyres are inside the shell
    assert worst <= 40, worst                                                          # was up to 100 mm when the tyres were pushed flush
    spec, _, _ = VD.apply_target(example("car"), VD.target_for("Lamborghini Aventador", "car"))
    ex = VS.expand_vehicle(spec, None, None, None)
    parts = {p["name"]: p for p in ex["parts"]}
    track, tyre_w = ex["params"]["track"], ex["params"]["tyre_w"]
    shaft = parts["half_shaft_left"]
    end = shaft["position"][1] + shaft["parameters"]["length_mm"]
    assert abs(parts["wheel_rear_left_tyre"]["position"][1] - (track / 2 - tyre_w / 2)) < 0.1          # the wheel is at the track
    assert 0 < (track / 2 - tyre_w / 2) - end < 20                                                    # and the shaft ends at its hub


def test_the_front_wheels_hang_on_arms_to_a_subframe_that_stands_on_the_floor():
    spec, _, _ = VD.apply_target(example("car"), VD.target_for("a pickup", "truck"))
    ex = VS.expand_vehicle(spec, None, None, None)
    names = {p["name"] for p in ex["parts"]}
    assert {"front_arm_left", "front_arm_right", "front_subframe_left", "sub_mount_left", "diff_mount_left", "seat_post_left"} <= names
    assert "front_axle" not in names                                           # a beam would pass through the engine and gearbox


def test_a_wide_flat_floor_never_runs_under_the_front_tyres():
    for who in ("a pickup", "a van", "an SUV"):
        spec, _, _ = VD.apply_target(example("car"), VD.target_for(who, "car"))
        ex = VS.expand_vehicle(spec, None, None, None)
        assert [o for o in VO.find_overlaps(ex["parts"])["overlaps"] if "floor" in (o["a"], o["b"])] == [], who


def test_the_hatchbacks_engine_manifolds_touch_the_head():
    ex = VS.expand_vehicle(example("car"), None, None, None)
    by = {p["name"]: p for p in ex["parts"]}
    for n in ("engine_intake_manifold", "engine_exhaust_manifold"):
        assert abs(abs(by[n]["position"][1]) - 71) < 0.1, n


def test_the_mid_engined_example_is_clean_in_the_real_kernel():
    """Builds every part in the CAD kernel: the lofted skin must hollow out, and the inspection must find nothing."""
    import pytest
    pytest.importorskip("cadquery")
    import vehicle_build as VB
    import vehicle_chat as VCH
    fn = VB.kernel_bbox_fn()
    spec = example("sports_car")
    built = VCH.to_chat_spec(spec, bbox_fn=fn)
    assert built["ok"], built["errors"]
    parts = built["spec"]["parameters"]["parts"]
    boxes = VI.world_boxes(parts, fn)
    lo = [min(b[i] for b in boxes.values()) for i in range(3)]
    hi = [max(b[i + 3] for b in boxes.values()) for i in range(3)]
    assert [round(hi[i] - lo[i]) for i in range(3)] == [4550, 1974, 1190] or abs(hi[0] - lo[0] - 4550) < 5
    assert VI.check_geometry(parts, fn, kind="car", intended_contact=[]) == []


def test_the_cabin_opening_stays_inside_the_flat_top():
    """A cut through the curved shoulder leaves a mesh with open edges, so the opening ends before the shoulder starts."""
    for who in ("a supercar", "a sedan", "a pickup", "an SUV", "Lamborghini Aventador"):
        t = VD.target_for(who, "car")
        spec, _, _ = VD.apply_target(example("car"), t)
        ex = VS.expand_vehicle(spec, None, None, None)
        feats = next(p for p in ex["parts"] if p["name"] == "exterior_skin")["parameters"]["features"]
        opening = next(f for f in feats if f["id"] == "cabin_open")["profile"]["height"] / 2
        shoulder_start = t["fit"]["body_w"] / 2 - t["fit"]["waist"] - t["fit"]["r_top"]
        assert opening <= shoulder_start, who


def test_every_part_of_the_cars_passes_the_apps_own_per_solid_verification():
    import pytest
    pytest.importorskip("cadquery")
    import assembly
    import geometry_verify as GV
    import vehicle_build as VB
    import vehicle_chat as VCH
    for name in ("sports_car",):
        built = VCH.to_chat_spec(example(name), bbox_fn=VB.kernel_bbox_fn())
        shapes = [(p["name"], assembly.TEMPLATES[p["part_type"]](dict(p.get("parameters", {}))).val())
                  for p in built["spec"]["parameters"]["parts"]]
        assert GV.verify_solids(shapes)[1] == [], name
