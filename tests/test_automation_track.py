"""
Track from data: the line model, TRACK_BUILD (real CadQuery solids) and TRACK_CLEARANCE (the vehicle run along the line).
Expected numbers are worked out by hand from the geometry, not copied from the code's output.
"""
import json
import math
import sys
import types
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import Registry, TaskContext, TaskFailure  # noqa: E402
from automation import rail, track as T  # noqa: E402
from automation.builtins import register_builtins  # noqa: E402
from automation.planner import PlanError, plan_workflow  # noqa: E402


def ctx(params, owner="u"):
    return TaskContext("e", "t", owner, "X", params, {}, {}, "r1", 1, lambda: False)


STRAIGHT = [{"type": "straight", "length_m": 100}]
VEH = {"bogie_spacing_m": 14, "end_overhang_m": 3, "width_m": 3.0, "height_m": 4.0}


def curve_line(turn="left", cant=0.0):
    return [{"type": "straight", "length_m": 60}, {"type": "curve", "length_m": 200, "radius_m": 300, "turn": turn, "cant_mm": cant}, {"type": "straight", "length_m": 60}]


def platform(side, to=320, face=1700, top=920):
    return [{"name": "P", "kind": "platform", "side": side, "from_m": 0, "to_m": to, "face_offset_mm": face, "height_mm": top}]


def clearance(params):
    return T.make_track_clearance()(ctx(params)).outputs["result"]


# ---------------------------------------------------------------------------------------------------------------------- the line
def test_a_quarter_circle_ends_where_geometry_says():
    R = 300.0
    for turn, sign in (("left", 1), ("right", -1)):
        tr, used = T.parse_track([] or {"alignment": [{"type": "straight", "length_m": 100}, {"type": "curve", "length_m": math.pi / 2 * R, "radius_m": R, "turn": turn}]})
        f = tr.frame_at(tr.total)
        assert f["x"] == pytest.approx(100000 + R * 1000, abs=0.01) and f["y"] == pytest.approx(sign * R * 1000, abs=0.01)
        assert f["heading_deg"] == pytest.approx(sign * 90, abs=1e-6) and used == {}


def test_gradient_rises_and_cant_tilts_the_outer_rail_up():
    tr, _ = T.parse_track({"alignment": [{"type": "straight", "length_m": 100, "gradient_permille": 10}, {"type": "curve", "length_m": 100, "radius_m": 300, "turn": "left", "cant_mm": 100}]})
    assert tr.frame_at(99000)["z"] == pytest.approx(990, abs=1e-6) and tr.frame_at(99000)["pitch_deg"] == pytest.approx(math.degrees(math.atan(0.01)))
    f = tr.frame_at(150000)
    right_rail_height = f["z"] + f["left"][2] * (-717.5)                     # a point 717.5 mm to the right of the middle
    left_rail_height = f["z"] + f["left"][2] * 717.5
    assert right_rail_height - left_rail_height == pytest.approx(100, abs=0.01)               # on a left curve the right rail is the outer one
    assert f["z"] == pytest.approx(1000 + 50 * math.cos(math.asin(100 / 1435)), abs=1e-6)     # the middle line sits half the cant above the inner rail, which is at design height


def test_the_nearest_point_on_the_line_is_found_on_both_kinds_of_curve():
    for turn in ("left", "right"):
        tr, _ = T.parse_track({"alignment": curve_line(turn)})
        f = tr.frame_at(160000)
        s, lat = tr.locate(f["x"] + f["left"][0] * 1000, f["y"] + f["left"][1] * 1000, 160000, 20000)
        assert s == pytest.approx(160000, abs=0.01) and lat == pytest.approx(1000, abs=0.01)


def test_bad_lines_are_refused_with_a_reason():
    for bad, msg in (({}, "alignment"), ({"alignment": [{"type": "curve", "length_m": 10}]}, "radius_m"), ({"alignment": [{"type": "curve", "length_m": 10, "radius_m": 100, "turn": "up"}]}, "turn"),
                     ({"alignment": STRAIGHT, "furniture": [{"name": "p", "kind": "platform", "side": "left", "from_m": 0, "to_m": 500, "face_offset_mm": 1700, "height_mm": 900}]}, "to_m"),
                     ({"alignment": STRAIGHT, "furniture": [{"name": "m", "kind": "mast", "side": "left", "s_m": 10, "offset_mm": 100}]}, "offset_mm")):
        with pytest.raises(TaskFailure) as e:
            T.validate_track_spec(bad)
        assert msg in e.value.message
    _, used = T.parse_track({"alignment": curve_line()})
    assert used == {"alignment[1].turn": "left"} or used == {}


# ---------------------------------------------------------------------------------------------------------------- TRACK_CLEARANCE
def test_on_straight_track_the_gap_is_the_platform_face_less_half_the_vehicle():
    assert clearance({"alignment": STRAIGHT, "furniture": platform("left", 100), "vehicle": VEH})["min_gap_mm"] == pytest.approx(200, abs=0.01)


def test_the_body_swings_in_at_mid_length_and_out_at_the_ends():
    R = 300000.0
    inside = clearance({"alignment": curve_line(), "furniture": platform("left"), "vehicle": VEH})
    outside = clearance({"alignment": curve_line(), "furniture": platform("right"), "vehicle": VEH})
    mid = R * (1 - math.cos(7000 / R))                                         # exact centre throw: the middle of a 14 m chord on a 300 m circle is this far inside the arc
    assert inside["min_gap_mm"] == pytest.approx(200 - mid, abs=0.05) and inside["obstacles"][0]["point"] == "middle left"
    a, hw = 3000.0, 1500.0
    d = math.sqrt((R * math.cos(7000 / R) + hw) ** 2 + (R * math.sin(7000 / R) + a) ** 2)  # the outer corner of the body end, measured from the centre of the curve
    assert outside["min_gap_mm"] == pytest.approx(1700 - (d - R), abs=0.06) and outside["obstacles"][0]["point"].startswith(("front", "rear"))
    c, e = rail.throws_mm(300, 14, 3)
    assert inside["min_gap_mm"] == pytest.approx(200 - c, abs=0.2) and outside["min_gap_mm"] > 200 - e - 1     # the simple formulas are close and a little cautious


def test_the_vehicle_leans_with_the_cant_toward_a_platform_on_the_inside_only():
    R = 300000.0
    mid = R * (1 - math.cos(7000 / R))
    th = math.asin(100 / 1435)
    c0 = 50 * math.cos(th)                                                     # the vehicle's origin sits half the cant above the design rail level
    lean = 1500 * (1 / math.cos(th) - 1) + (920 - c0) * math.tan(th)           # a body banked by th: its inside face at platform height (920 mm) is this much farther out
    canted_in = clearance({"alignment": curve_line("left", 100), "furniture": platform("left"), "vehicle": VEH})
    canted_out = clearance({"alignment": curve_line("left", 100), "furniture": platform("right"), "vehicle": VEH})
    flat_out = clearance({"alignment": curve_line("left", 0), "furniture": platform("right"), "vehicle": VEH})
    assert canted_in["min_gap_mm"] == pytest.approx(200 - mid - lean, abs=0.05)
    assert canted_out["min_gap_mm"] == pytest.approx(flat_out["min_gap_mm"] + 1500 * (1 - math.cos(th)), abs=0.1)     # the outside face is raised and tilted away: its nearest edge is the underframe, 3.7 mm farther in


def test_walls_overhead_structures_and_things_it_never_meets():
    r = clearance({"alignment": STRAIGHT, "vehicle": VEH, "obstacles": [
        {"name": "bridge", "kind": "overhead", "from_m": 40, "to_m": 50, "clear_height_mm": 4300},
        {"name": "wall", "kind": "wall", "side": "right", "from_m": 0, "to_m": 10, "face_offset_mm": 1600, "height_mm": 2000},
        {"name": "low wall", "kind": "wall", "side": "right", "from_m": 20, "to_m": 30, "face_offset_mm": 1600, "height_mm": 50},
        {"name": "far", "kind": "wall", "side": "left", "from_m": 98, "to_m": 100, "face_offset_mm": 1600, "height_mm": 2000}]})
    rows = {o["name"]: o["min_gap_mm"] for o in r["obstacles"]}
    assert rows["bridge"] == 300 and rows["wall"] == 100 and rows["low wall"] == 100
    assert r["min_gap_mm"] == 100 and r["collisions"] == 0
    r = clearance({"alignment": STRAIGHT, "vehicle": {**VEH, "underframe_height_mm": 300}, "obstacles": [{"name": "kerb", "kind": "wall", "side": "right", "from_m": 20, "to_m": 30, "face_offset_mm": 1600, "height_mm": 150}]})
    assert r["obstacles"][0]["min_gap_mm"] is None and r["min_gap_mm"] is None                  # a kerb below the underframe is never met
    r = clearance({"alignment": STRAIGHT, "vehicle": {**VEH, "width_m": 3.4}, "furniture": platform("left", 100)})
    assert r["min_gap_mm"] == pytest.approx(0, abs=0.01) and r["collisions"] == 0
    assert clearance({"alignment": STRAIGHT, "vehicle": {**VEH, "width_m": 3.5}, "furniture": platform("left", 100)})["collisions"] == 1


def test_masts_are_obstacles_too():
    r = clearance({"alignment": STRAIGHT, "vehicle": VEH, "furniture": [{"name": "OHL1", "kind": "mast", "side": "right", "s_m": 50, "offset_mm": 2000}]})
    assert r["obstacles"][0]["min_gap_mm"] == pytest.approx(2000 - 150 - 1500, abs=0.01)


def test_clearance_needs_something_to_check_against():
    with pytest.raises(TaskFailure) as e:
        clearance({"alignment": STRAIGHT, "vehicle": VEH})
    assert e.value.code == "BAD_PARAMS" and "furniture" in e.value.message


# --------------------------------------------------------------------------------------------------------------------- TRACK_BUILD
cq = pytest.importorskip("cadquery")


class FakeDB:
    def __init__(self):
        self.jobs = {}

    def create_job_reserved(self, *, description, user_id="default"):
        jid = str(uuid.uuid4()); self.jobs[jid] = {"user_id": user_id, "state": "reserved"}; return jid
    def find_job_owner(self, name):
        j = self.jobs.get(Path(name).stem.rsplit("_", 1)[0]); return j["user_id"] if j else None
    def transition_job_state(self, jid, state): self.jobs[jid]["state"] = state


@pytest.fixture
def world(tmp_path, monkeypatch):
    db = FakeDB()
    monkeypatch.setitem(sys.modules, "db", db)
    gen = types.SimpleNamespace(output_dir=tmp_path / "out"); gen.output_dir.mkdir()
    return types.SimpleNamespace(db=db, gen=gen)


def build(world, params):
    return T.make_track_build(world.gen)(ctx(params)).outputs["result"]


def solids_of(world, r):
    return cq.importers.importStep(str(world.gen.output_dir / r["step_file"])).vals()[0].Solids()


def test_straight_track_has_the_right_rails_sleepers_and_ballast(world):
    r = build(world, {"alignment": [{"type": "straight", "length_m": 24}]})
    assert r["counts"] == {"rails": 8, "sleepers": 40, "ballast": 4, "platforms": 0, "signals": 0, "masts": 0} and r["solids"] == 52 and r["truncated"] is False   # 4 pieces of 6 m, a sleeper every 600 mm
    assert world.db.find_job_owner(r["step_file"]) == "u" and (world.gen.output_dir / r["stl_file"]).stat().st_size > 1000
    assert r["size_mm"]["x"] == pytest.approx(24000, abs=1) and r["size_mm"]["y"] == pytest.approx(4500, abs=1)     # ballast bottom width 3600 + 2 x 1.5 x 300
    rails = [s for s in solids_of(world, r) if abs(s.BoundingBox().zlen - 172) < 0.5 and abs(s.BoundingBox().ylen - 150) < 0.5]
    centres = sorted({round((s.BoundingBox().ymin + s.BoundingBox().ymax) / 2, 1) for s in rails})
    assert centres == [-753.5, 753.5]                                         # the heads' inner faces are exactly 1435 mm apart: 2 x (753.5 - 36)
    assert max(s.BoundingBox().zmax for s in rails) == pytest.approx(0, abs=0.01)


def test_a_curve_goes_where_the_alignment_says_and_the_pieces_follow_it(world):
    R = 100.0
    r = build(world, {"alignment": [{"type": "curve", "length_m": math.pi / 2 * R, "radius_m": R, "turn": "left"}], "detail": "light"})
    assert r["end_frame"]["heading_deg"] == pytest.approx(90, abs=0.01) and r["counts"]["sleepers"] == 0
    assert r["end_frame"]["x"] == pytest.approx(R * 1000, abs=0.5) and r["end_frame"]["y"] == pytest.approx(R * 1000, abs=0.5)
    assert r["counts"]["rails"] == 2 * r["counts"]["ballast"] and r["counts"]["ballast"] > 20                 # 5 mm sagitta on a 100 m curve means pieces of about 2 m
    assert r["size_mm"]["x"] > 100000 and r["size_mm"]["y"] > 100000


def test_gradient_and_cant_show_in_the_model(world):
    r = build(world, {"alignment": [{"type": "straight", "length_m": 30, "gradient_permille": 20}], "detail": "light"})
    assert r["end_frame"]["z"] == pytest.approx(600, abs=0.01) and r["size_mm"]["z"] > 600
    flat = build(world, {"alignment": [{"type": "curve", "length_m": 30, "radius_m": 300, "turn": "left", "cant_mm": 0}], "detail": "light"})
    tilt = build(world, {"alignment": [{"type": "curve", "length_m": 30, "radius_m": 300, "turn": "left", "cant_mm": 150}], "detail": "light"})
    assert tilt["size_mm"]["z"] > flat["size_mm"]["z"] + 100


def test_platforms_and_masts_stand_where_they_are_told_and_do_not_tilt(world):
    fur = [{"name": "P1", "kind": "platform", "side": "left", "from_m": 4, "to_m": 20, "face_offset_mm": 1700, "height_mm": 920},
           {"name": "S1", "kind": "signal", "side": "right", "s_m": 10, "offset_mm": 2500}, {"name": "M1", "kind": "mast", "side": "left", "s_m": 16, "offset_mm": 3200}]
    r = build(world, {"alignment": [{"type": "straight", "length_m": 24}], "furniture": fur, "detail": "light"})
    assert r["counts"]["platforms"] == 3 and r["counts"]["signals"] == 2 and r["counts"]["masts"] == 1       # 16 m of platform in 6 m pieces, a pole and a head, a pole
    parts = {s.BoundingBox().zmax: s.BoundingBox() for s in solids_of(world, r)}
    plat = [s.BoundingBox() for s in solids_of(world, r) if abs(s.BoundingBox().zmax - 920) < 0.01]
    assert plat and min(b.ymin for b in plat) == pytest.approx(1700, abs=0.01) and max(b.ymax for b in plat) == pytest.approx(4700, abs=0.01)
    assert min(b.xmin for b in plat) == pytest.approx(4000, abs=0.5) and max(b.xmax for b in plat) == pytest.approx(20000, abs=0.5)
    pole = [s.BoundingBox() for s in solids_of(world, r) if abs(s.BoundingBox().zmax - 4500) < 0.01 and s.BoundingBox().ylen < 250]
    assert pole and pole[0].ymin == pytest.approx(-2600, abs=0.01) and (pole[0].xmin + pole[0].xmax) / 2 == pytest.approx(10000, abs=0.01)


def test_what_is_built_is_what_is_checked(world):
    fur = [{"name": "P1", "kind": "platform", "side": "left", "from_m": 0, "to_m": 100, "face_offset_mm": 1700, "height_mm": 920}]
    r = build(world, {"alignment": STRAIGHT, "furniture": fur, "detail": "light", "to_m": 30})
    assert r["truncated"] is True and r["window"] == {"from_m": 0.0, "to_m": 30.0}
    face = min(s.BoundingBox().ymin for s in solids_of(world, r) if abs(s.BoundingBox().zmax - 920) < 0.01)
    gap = clearance({"alignment": STRAIGHT, "furniture": fur, "vehicle": VEH})["min_gap_mm"]
    assert gap == pytest.approx(face - VEH["width_m"] * 500, abs=0.01)


def test_long_lines_are_built_in_windows_and_oversize_requests_are_refused(world):
    r = build(world, {"alignment": [{"type": "straight", "length_m": 1000}], "detail": "light"})
    assert r["window"]["to_m"] == 300 and r["truncated"] is True and r["total_length_m"] == 1000
    for bad in ({"from_m": 0, "to_m": 400}, {"detail": "bumpy"}, {"formats": ["obj"]}, {"rail": {"colour": 3}}, {"sleeper": {"spacing_mm": -4}}):
        with pytest.raises(TaskFailure) as e:
            build(world, {"alignment": [{"type": "straight", "length_m": 1000}], **bad})
        assert e.value.code == "BAD_PARAMS"
    with pytest.raises(TaskFailure) as e:
        build(world, {"alignment": [{"type": "straight", "length_m": 1000}], "sleeper": {"spacing_mm": 20}, "to_m": 300})
    assert e.value.code == "TOO_LARGE"


# --------------------------------------------------------------------------------------------------------------------- the planner
@pytest.fixture
def reg(world):
    return register_builtins(Registry(), generator=world.gen)


def railway_plan(alignment=None):
    line = alignment or curve_line("left", 100)
    fur = platform("left", 120)
    return {"name": "Line", "definition": {"id": "line", "version": 1, "name": "Line", "requirements": [{"id": "R-GAP", "text": "at least 50 mm between vehicle and platform"}],
            "tasks": [
                {"id": "track", "type": "TRACK_BUILD", "title": "Build the track", "params": {"alignment": line, "furniture": fur, "to_m": 120}},
                {"id": "gap", "type": "TRACK_CLEARANCE", "title": "Vehicle against platforms", "params": {"alignment": line, "furniture": fur, "vehicle": VEH}},
                {"id": "test", "type": "ASSERT", "title": "Test", "depends_on": ["gap"], "params": {"source": "${tasks.gap.outputs.result}", "checks": [{"requirement": "R-GAP", "path": "min_gap_mm", "op": "ge", "value": 50}]}},
                {"id": "review", "type": "APPROVAL_GATE", "title": "Review", "depends_on": ["test", "track"]}]},
            "inputs": {}, "assumptions": [], "questions": []}


class FixedLLM:
    def __init__(self, plan): self.plan, self.calls = plan, []
    def __call__(self, system, user): self.calls.append((system, user)); return json.dumps(self.plan)


def test_the_planner_plans_a_railway_from_the_track_steps(reg):
    llm = FixedLLM(railway_plan())
    plan = plan_workflow("build a railway line with a platform", llm, reg)
    assert plan["spendsCredits"] == [] and {t["type"] for t in plan["definition"]["tasks"]} >= {"TRACK_BUILD", "TRACK_CLEARANCE"}
    assert "TRACK_BUILD" in llm.calls[0][0] and "TRACK_CLEARANCE" in llm.calls[0][0] and "300 m" in llm.calls[0][0]


def test_a_broken_line_is_sent_back_before_the_person_sees_it(reg):
    bad = railway_plan([{"type": "curve", "length_m": 100}])
    with pytest.raises(PlanError) as e:
        plan_workflow("build a railway line", FixedLLM(bad), reg)
    assert any("radius_m" in m for m in e.value.messages)


# --------------------------------------------------------------------------------------------------------- TRACK_VEHICLE_CHECK
def put_step(world, shape, owner="u"):
    jid = str(uuid.uuid4())
    world.db.jobs[jid] = {"user_id": owner, "state": "built"}
    name = f"{jid}_step.step"
    cq.exporters.export(cq.Workplane("XY").newObject([shape]), str(world.gen.output_dir / name), exportType="STEP")
    return name


def vehicle_box(length=17000, width=3000, height=4000):
    """Origin in the middle of the bogie centres at the top of the rail, X forward, Y left, Z up."""
    return cq.Workplane("XY").box(length, width, height, centered=(True, True, False)).val()


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(T, "MAX_VEHICLE_DEPTH", 1)                             # these tests are about the gap, not about proving it, and each pose costs about 60 ms


MID = {"from_m": 150, "to_m": 170, "step_m": 5}                                # a stretch in the middle of the 200 m curve, where every position has the same gap


def vcheck(world, vehicle, params, owner="u"):
    return T.make_track_vehicle_check(world.gen)(ctx({"vehicle_step_file": put_step(world, vehicle, owner), "bogie_spacing_m": 14, **params}, owner)).outputs["result"]


def test_a_box_vehicle_agrees_with_the_analytic_check_on_straight_and_curved_track(world, fast):
    r = vcheck(world, vehicle_box(), {"alignment": STRAIGHT, "furniture": platform("left", 100), "from_m": 40, "to_m": 60, "step_m": 2})
    assert r["min_gap_mm"] == pytest.approx(200, abs=0.01) and r["collisions"] == 0
    veh = {**VEH, "end_overhang_m": 1.5}                                       # 17 m body on bogie centres 14 m apart
    for side in ("left", "right"):
        solid = vcheck(world, vehicle_box(), {"alignment": curve_line(), "furniture": platform(side), **MID})
        box = clearance({"alignment": curve_line(), "furniture": platform(side), "vehicle": veh})
        assert solid["min_gap_mm"] == pytest.approx(box["min_gap_mm"], abs=1.5)         # platform pieces stand at most 1 mm off the true arc


def test_the_real_shape_shows_room_the_box_cannot(world, fast):
    stepped = vehicle_box(width=3000).cut(cq.Workplane("XY").box(20000, 600, 1100, centered=(True, True, False)).translate((0, 1200, 0)).val())      # the left side cut back 600 mm below 1100 mm
    r = vcheck(world, stepped, {"alignment": STRAIGHT, "furniture": platform("left", 100)})
    assert r["min_gap_mm"] == pytest.approx(math.hypot(200, 180), abs=0.05)   # the overhanging upper body (face at 1500, bottom at 1100) to the platform's top edge (1700, 920)
    assert clearance({"alignment": STRAIGHT, "furniture": platform("left", 100), "vehicle": VEH})["min_gap_mm"] == pytest.approx(200, abs=0.01)


def test_a_vehicle_too_wide_for_the_platform_collides(world, fast):
    r = vcheck(world, vehicle_box(width=3500), {"alignment": STRAIGHT, "furniture": platform("left", 100)})
    assert r["collisions"] == 1 and r["min_gap_mm"] < 0 and r["proven_clear"] is False
    assert r["collision_list"][0]["obstacle"] == "P" and r["collision_list"][0]["volume_mm3"] > 1e6


def test_other_structures_built_in_the_track_frame_are_checked_too(world, fast):
    wall = lambda y0: cq.Workplane("XY").box(4000, 400, 3000, centered=(True, False, False)).translate((50000, y0, 0)).val()
    near = vcheck(world, vehicle_box(), {"alignment": STRAIGHT, "obstacle_files": [{"name": "shed", "step_file": put_step(world, wall(1400))}]})
    far = vcheck(world, vehicle_box(), {"alignment": STRAIGHT, "obstacle_files": [{"name": "shed", "step_file": put_step(world, wall(1700))}]})
    assert near["collisions"] == 1 and near["collision_list"][0]["obstacle"] == "shed" and 43 <= near["collision_list"][0]["at_m"] <= 57
    assert far["min_gap_mm"] == pytest.approx(200, abs=0.01) and 39 <= far["obstacles"][0]["at_m"] <= 61


def test_the_body_banks_with_the_cant_on_a_real_solid(world, fast):
    box = clearance({"alignment": curve_line("left", 100), "furniture": platform("left"), "vehicle": {**VEH, "end_overhang_m": 1.5}})["min_gap_mm"]
    solid = vcheck(world, vehicle_box(), {"alignment": curve_line("left", 100), "furniture": platform("left"), **MID})["min_gap_mm"]
    assert solid == pytest.approx(box, abs=1.5)                                # the platform pieces stand at most 1 mm off the true arc, and a distance to a corner is a shade shorter than a horizontal gap
    flat = vcheck(world, vehicle_box(), {"alignment": curve_line("left", 0), "furniture": platform("left"), **MID})["min_gap_mm"]
    assert solid < flat - 40


def test_gaps_between_poses_are_proven_or_counted(world, monkeypatch):
    run = {"alignment": STRAIGHT, "furniture": platform("left", 100), "from_m": 40, "to_m": 60, "step_m": 10}
    r = vcheck(world, vehicle_box(), run)
    assert r["proven_clear"] is True and r["refined_samples"] > 0 and r["unproven_intervals"] == 0          # 10 m between poses cannot show a 200 mm gap is safe, so it split them
    monkeypatch.setattr(T, "MAX_VEHICLE_DEPTH", 0)
    r = vcheck(world, vehicle_box(), run)
    assert r["collisions"] == 0 and r["unproven_intervals"] == 2 and r["proven_clear"] is False
    monkeypatch.setattr(T, "MAX_VEHICLE_DEPTH", 5)
    monkeypatch.setattr(T, "MAX_VEHICLE_POSES", 6)                              # the budget runs out before the proof does: still honest about it
    r = vcheck(world, vehicle_box(), run)
    assert r["poses_used"] <= 6 + 1 and r["unproven_intervals"] > 0 and r["proven_clear"] is False


def test_vehicle_check_refuses_what_it_cannot_check(world, monkeypatch):
    with pytest.raises(TaskFailure) as e:
        vcheck(world, vehicle_box(), {"alignment": STRAIGHT}, owner="u")
    assert e.value.code == "BAD_PARAMS" and "furniture" in e.value.message
    with pytest.raises(TaskFailure) as e:
        T.make_track_vehicle_check(world.gen)(ctx({"alignment": STRAIGHT, "furniture": platform("left", 100), "bogie_spacing_m": 14, "vehicle_step_file": put_step(world, vehicle_box(), "other")}))
    assert e.value.code == "NOT_YOUR_FILE"
    with pytest.raises(TaskFailure) as e:
        T.make_track_vehicle_check(world.gen)(ctx({"alignment": STRAIGHT, "furniture": platform("left", 100), "bogie_spacing_m": 14}))
    assert e.value.code == "MISSING_INPUT"
    monkeypatch.setattr(T, "MAX_VEHICLE_POSES", 2)
    with pytest.raises(TaskFailure) as e:
        vcheck(world, vehicle_box(), {"alignment": STRAIGHT, "furniture": platform("left", 100)})
    assert e.value.code == "TOO_LARGE"


def test_the_planner_plans_the_real_vehicle_check(reg):
    p = railway_plan()
    p["definition"]["tasks"].insert(0, {"id": "veh", "type": "PART_BUILD", "title": "Vehicle", "params": {"description": "an EMU car 17 m long, 3 m wide, 4 m high, bogie centres 14 m apart",
                                         "frame": {"x": [-8500, 8500], "y": [-1500, 1500], "z": [0, 4000]}}})
    p["definition"]["tasks"][2]["type"] = "TRACK_VEHICLE_CHECK"
    p["definition"]["tasks"][2]["depends_on"] = ["veh"]
    p["definition"]["tasks"][2]["params"] = {**p["definition"]["tasks"][2]["params"], "vehicle_step_file": "${tasks.veh.outputs.result.step_file}", "bogie_spacing_m": 14}
    del p["definition"]["tasks"][2]["params"]["vehicle"]
    plan = plan_workflow("build a railway line", FixedLLM(p), reg)
    assert plan["spendsCredits"] == ["PART_BUILD"]
