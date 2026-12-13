"""
Whole-system building from automation: CODEGEN_BUILD (AI writes CAD code, run in the sandbox) and SYSTEM_MEASURE (the whole, measured).

The model is a fake that returns fixed code. The CAD kernel and the code sandbox are REAL, so these tests build real solids
and skip themselves where CadQuery is not installed. `db` and `config` are small fakes.
"""
import json
import sys
import types
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

cq = pytest.importorskip("cadquery")

from automation import Registry, TaskContext, TaskFailure  # noqa: E402
from automation.builtins import register_builtins  # noqa: E402
from automation.planner import PlanError, plan_workflow  # noqa: E402
from automation import system_build as SB  # noqa: E402


class FakeDB:
    def __init__(self):
        self.jobs, self.charged, self.refunded, self.has_credit = {}, [], [], True

    def create_job_reserved(self, *, description, user_id="default"):
        jid = str(uuid.uuid4()); self.jobs[jid] = {"user_id": user_id, "state": "reserved", "description": description}; return jid
    def find_job_owner(self, name):
        stem = Path(name).stem.rsplit("_", 1)[0]
        j = self.jobs.get(stem); return j["user_id"] if j else None
    def get_job(self, jid): return self.jobs.get(jid)
    def charge_generation(self, who):
        if not self.has_credit: return None
        self.charged.append(who); return "pool"
    def refund_generation(self, who, pool): self.refunded.append((who, pool))
    def transition_job_state(self, jid, state): self.jobs[jid]["state"] = state


@pytest.fixture
def world(tmp_path, monkeypatch):
    db = FakeDB()
    monkeypatch.setitem(sys.modules, "db", db)
    gen = types.SimpleNamespace(output_dir=tmp_path / "out"); gen.output_dir.mkdir()
    return types.SimpleNamespace(db=db, gen=gen)


def ctx(params, owner="u"):
    return TaskContext("e", "t", owner, "X", params, {}, {}, "r1", 1, lambda: False)


def reply(code, summary="built"):
    return json.dumps({"summary": summary, "code": code})


def llm_returning(*replies):
    calls = []
    def llm(messages):
        calls.append(list(messages))                                   # a copy: the caller keeps appending to its own list
        return replies[min(len(calls), len(replies)) - 1]
    llm.calls = calls
    return llm


# One axle-and-two-wheels subsystem written in GLOBAL coordinates, inside x 0..2000, y 0..1500, z 0..600.
WHEELS = '''import cadquery as cq
import math

PARAMS = {
    "wheel_d": {"default": 600, "min": 400, "max": 700, "label": "Wheel diameter", "unit": "mm"},
}

def build(p):
    r = p["wheel_d"] / 2
    out = []
    for x in (300, 1700):
        for y in (100, 1400):
            out.append(cq.Workplane("XZ").center(x, r).circle(r).extrude(-200).translate((0, y - 100, 0)))
    return out
'''
BODY = '''import cadquery as cq
import math

PARAMS = {
    "length": {"default": 2000, "min": 1500, "max": 2500, "label": "Length", "unit": "mm"},
}

def build(p):
    return cq.Workplane("XY").box(p["length"], 1500, 400, centered=False).translate((0, 0, 400))
'''
BROKEN = "import cadquery as cq\nPARAMS = {}\ndef build(p):\n    return undefined_name\n"


def test_frame_checks_and_prompt():
    assert SB.frame_problem(None) is None
    assert SB.frame_problem({"x": [0, 10], "y": [0, 10], "z": [0, 10]}) is None
    assert "frame.y" in SB.frame_problem({"x": [0, 10], "y": [5, 5], "z": [0, 10]})
    assert SB.frame_problem("a box") is not None
    p = SB.build_prompt("a chassis", name="Chassis", frame={"x": [0, 4000], "y": [0, 1800], "z": [100, 500]}, notes="axle at x=1000")
    assert "GLOBAL coordinates" in p and "X from 0 to 4000" in p and "axle at x=1000" in p and p.startswith("Subsystem: Chassis.")


def test_a_subsystem_is_written_built_exported_and_owned(world):
    llm = llm_returning(reply(WHEELS))
    fn = SB.make_codegen_build(world.gen, llm_for=lambda owner: llm)
    r = fn(ctx({"description": "four wheels on a car, 600 mm diameter", "name": "Wheels", "frame": {"x": [0, 2000], "y": [0, 1500], "z": [0, 600]}})).outputs["result"]
    assert r["solids"] == 4 and r["valid"] is True and r["attempts"] == 1
    assert r["size_mm"]["z"] == pytest.approx(600, abs=1) and r["size_mm"]["x"] == pytest.approx(2000, abs=1)
    for key in ("step_file", "stl_file"):
        assert (world.gen.output_dir / r[key]).stat().st_size > 100
        assert world.db.find_job_owner(r[key]) == "u"                    # FILE_CHECK, FEA and SYSTEM_MEASURE accept it as this person's file
    assert "GLOBAL coordinates" in llm.calls[0][1]["content"]
    assert world.db.charged == ["u"] and world.db.refunded == []
    assert len(r["code_sha256"]) == 64 and "def build" in r["code"]


def test_broken_code_is_repaired_from_the_error_and_charged_once(world):
    llm = llm_returning(reply(BROKEN), reply(WHEELS))
    r = SB.make_codegen_build(world.gen, llm_for=lambda o: llm)(ctx({"description": "four wheels, 600 mm diameter"})).outputs["result"]
    assert r["attempts"] == 2 and "That code failed" in llm.calls[1][-1]["content"] and "undefined_name" in llm.calls[1][-1]["content"]
    assert world.db.charged == ["u"] and world.db.refunded == []


def test_a_build_that_never_works_is_refunded(world):
    llm = llm_returning(reply(BROKEN))
    with pytest.raises(TaskFailure) as e:
        SB.make_codegen_build(world.gen, llm_for=lambda o: llm)(ctx({"description": "four wheels, 600 mm diameter", "max_attempts": 2}))
    assert e.value.code == "BUILD_FAILED" and "not charged" in e.value.message
    assert world.db.refunded == [("u", "pool")]
    assert list(world.gen.output_dir.iterdir()) == []


def test_bad_params_and_no_credit_fail_before_any_ai_call(world):
    llm = llm_returning(reply(WHEELS))
    fn = SB.make_codegen_build(world.gen, llm_for=lambda o: llm)
    for bad in ({"description": "x"}, {"description": "four wheels, 600 mm diameter", "api_key": "k"},
                {"description": "four wheels, 600 mm diameter", "frame": {"x": [5, 1]}}, {"description": "four wheels, 600 mm diameter", "formats": ["obj"]}):
        with pytest.raises(TaskFailure) as e:
            fn(ctx(bad))
        assert e.value.code == "BAD_PARAMS"
    world.db.has_credit = False
    with pytest.raises(TaskFailure) as e:
        fn(ctx({"description": "four wheels, 600 mm diameter"}))
    assert e.value.code == "INSUFFICIENT_CREDITS" and llm.calls == []


def test_the_whole_is_measured_and_a_collision_is_reported(world):
    reg_fn = SB.make_codegen_build(world.gen, llm_for=lambda o: llm_returning(reply(WHEELS)))
    wheels = reg_fn(ctx({"description": "four wheels, 600 mm diameter"})).outputs["result"]
    body = SB.make_codegen_build(world.gen, llm_for=lambda o: llm_returning(reply(BODY)))(ctx({"description": "a car body 2000 x 1500 x 400 mm"})).outputs["result"]
    out = SB.make_system_measure(world.gen)(ctx({"parts": [{"name": "wheels", "step_file": wheels["step_file"]}, {"name": "body", "step_file": body["step_file"]}]})).outputs["result"]
    assert out["part_count"] == 2 and out["overall_size_mm"]["x"] == pytest.approx(2000, abs=1) and out["overall_size_mm"]["z"] == pytest.approx(800, abs=1)
    assert out["interference_count"] == 1 and out["interferences"][0]["volume_mm3"] > 1000          # the 600 mm wheels poke into the body from z=400
    assert (world.gen.output_dir / out["system_step_file"]).stat().st_size > 100 and world.db.find_job_owner(out["system_step_file"]) == "u"


def test_measurement_separates_overlap_touch_and_gap():
    box = lambda x: cq.Workplane("XY").box(10, 10, 10, centered=False).translate((x, 0, 0)).val()
    m = SB.measure_shapes([("a", box(0)), ("b", box(5)), ("c", box(10)), ("d", box(30))])
    pairs = {(i["a"], i["b"]) for i in m["interferences"]}
    assert ("a", "b") in pairs and ("b", "c") in pairs and ("a", "c") not in pairs        # a and c only touch along a face
    assert m["contact_pairs"] == 1 and m["min_gap_mm"] == pytest.approx(10, abs=0.01)       # c to d is the smallest real gap
    assert m["overall_size_mm"]["x"] == 40


def test_another_persons_file_and_missing_files_are_refused(world):
    other = SB.make_codegen_build(world.gen, llm_for=lambda o: llm_returning(reply(BODY)))(ctx({"description": "a car body 2000 x 1500 x 400 mm"}, owner="someone_else")).outputs["result"]
    with pytest.raises(TaskFailure) as e:
        SB.make_system_measure(world.gen)(ctx({"parts": [{"name": "body", "step_file": other["step_file"]}]}, owner="u"))
    assert e.value.code == "NOT_YOUR_FILE"
    with pytest.raises(TaskFailure) as e:
        SB.make_system_measure(world.gen)(ctx({"parts": [{"name": "body", "step_file": None}]}))
    assert e.value.code == "MISSING_INPUT"


# ------------------------------------------------------------------------------------------------------------------- the planner
def system_plan():
    frame = lambda x0, x1: {"x": [x0, x1], "y": [0, 1500], "z": [0, 800]}
    return {"name": "Car concept", "definition": {"id": "car", "version": 1, "name": "Car concept", "requirements": [{"id": "R-LEN", "text": "overall length at most 4200 mm"}, {"id": "R-COL", "text": "no part collides"}],
            "tasks": [
                {"id": "body", "type": "CODEGEN_BUILD", "title": "Body", "params": {"description": "a car body shell 2000 x 1500 x 400 mm, three box panels", "frame": frame(0, 2000)}},
                {"id": "wheels", "type": "CODEGEN_BUILD", "title": "Wheels", "params": {"description": "four wheels 600 mm diameter, 200 mm wide", "frame": frame(0, 2000)}},
                {"id": "whole", "type": "SYSTEM_MEASURE", "title": "Measure the car", "depends_on": ["body", "wheels"],
                 "params": {"parts": [{"name": "body", "step_file": "${tasks.body.outputs.result.step_file}"}, {"name": "wheels", "step_file": "${tasks.wheels.outputs.result.step_file}"}]}},
                {"id": "verify", "type": "ASSERT", "title": "Test", "depends_on": ["whole"],
                 "params": {"source": "${tasks.whole.outputs.result}", "checks": [{"requirement": "R-LEN", "path": "overall_size_mm.x", "op": "le", "value": 4200}, {"requirement": "R-COL", "path": "interference_count", "op": "eq", "value": 0}]}},
                {"id": "review", "type": "APPROVAL_GATE", "title": "Engineer review", "depends_on": ["verify"]}]},
            "inputs": {}, "assumptions": ["nominal sizes chosen"], "questions": []}


@pytest.fixture
def reg(world):
    return register_builtins(Registry(), generator=world.gen)


def test_the_planner_can_plan_a_whole_system_from_subsystems(reg):
    class L:
        def __init__(self): self.calls = []
        def __call__(self, s, u): self.calls.append((s, u)); return json.dumps(system_plan())
    llm = L()
    plan = plan_workflow("build a car", llm, reg)
    tasks = {t["id"]: t for t in plan["definition"]["tasks"]}
    assert plan["spendsCredits"] == ["CODEGEN_BUILD"] and tasks["body"]["timeout_seconds"] == 600 and tasks["body"]["max_attempts"] == 1
    assert "CODEGEN_BUILD" in llm.calls[0][0] and "SYSTEM_MEASURE" in llm.calls[0][0] and "whole system" in llm.calls[0][0]


def test_a_bad_envelope_is_sent_back_to_the_planner(reg):
    p = system_plan(); p["definition"]["tasks"][0]["params"]["frame"] = {"x": [100, 0], "y": [0, 1], "z": [0, 1]}
    with pytest.raises(PlanError) as e:
        plan_workflow("build a car", type("L", (), {"__call__": lambda self, s, u: json.dumps(p)})(), reg)
    assert any("frame.x" in m for m in e.value.messages)


# ------------------------------------------------------------------------------------------------------- template first, code second
def part_build(world, template, llm):
    code = SB.make_codegen_build(world.gen, llm_for=lambda o: llm)
    return SB.make_part_build(template, code)


def test_a_part_the_template_can_make_never_calls_the_ai(world):
    seen = []
    def template(c):
        seen.append(c.params); return SB.TaskResult(outputs={"result": {"job_id": "j", "step_file": "j_step.step"}})
    llm = llm_returning(reply(BODY))
    out = part_build(world, template, llm)(ctx({"description": "L bracket 60 x 40 x 3 mm", "name": "ignored by templates", "max_attempts": 2})).outputs["result"]
    assert out["route"] == "template" and out["step_file"] == "j_step.step" and llm.calls == [] and world.db.charged == []
    assert seen == [{"description": "L bracket 60 x 40 x 3 mm", "formats": ["step", "stl"]}]


def test_when_no_template_fits_the_same_description_goes_to_code(world):
    def template(c):
        raise TaskFailure("GENERATION_FAILED", "Could not determine part type from description You were not charged.")
    llm = llm_returning(reply(BODY))
    out = part_build(world, template, llm)(ctx({"description": "a car body 2000 x 1500 x 400 mm", "formats": ["step", "dxf"]})).outputs["result"]
    assert out["route"] == "code" and out["step_file"] and out["stl_file"] is None
    assert out["template_note"] == "Could not determine part type from description" and out["not_produced"] == ["dxf"]
    assert world.db.charged == ["u"] and world.db.refunded == []


def test_only_a_failed_generation_falls_through(world):
    llm = llm_returning(reply(BODY))
    for code in ("INSUFFICIENT_CREDITS", "BAD_PARAMS", "POLICY"):
        def template(c, code=code):
            raise TaskFailure(code, "nope")
        with pytest.raises(TaskFailure) as e:
            part_build(world, template, llm)(ctx({"description": "a car body 2000 x 1500 x 400 mm"}))
        assert e.value.code == code
    assert llm.calls == []


def test_a_part_with_a_frame_skips_the_template(world):
    def template(c):
        raise AssertionError("templates build at the origin, so a framed part must not use them")
    llm = llm_returning(reply(BODY))
    out = part_build(world, template, llm)(ctx({"description": "a car body 2000 x 1500 x 400 mm", "frame": {"x": [0, 2000], "y": [0, 1500], "z": [400, 800]}})).outputs["result"]
    assert out["route"] == "code" and "shared frame" in out["template_note"]


def test_part_build_is_registered_and_planned(reg):
    assert reg.knows("PART_BUILD") and "PART_BUILD" in reg.not_repeatable
    p = system_plan()
    for t in p["definition"]["tasks"]:
        if t["type"] == "CODEGEN_BUILD":
            t["type"] = "PART_BUILD"
    plan = plan_workflow("build a car", type("L", (), {"__call__": lambda self, s, u: json.dumps(p)})(), reg)
    assert plan["spendsCredits"] == ["PART_BUILD"]


# ------------------------------------------------------------------------------------------------------------------- SYSTEM_MOTION
def put_step(world, shape, owner="u"):
    jid = str(uuid.uuid4())
    world.db.jobs[jid] = {"user_id": owner, "state": "built"}
    name = f"{jid}_step.step"
    cq.exporters.export(cq.Workplane("XY").newObject([shape]), str(world.gen.output_dir / name), exportType="STEP")
    return name


def wheel_rig(world, body_z, lug=False):
    """An axle along Y at height 300, a 600 mm wheel on it (a disc with a bore that fits the axle), and a body whose underside is at body_z."""
    axle = cq.Workplane("XZ").center(0, 300).circle(20).extrude(-400).translate((0, -100, 0))
    wheel = cq.Workplane("XZ").center(0, 300).circle(300).circle(20).extrude(-50)
    if lug:                                                   # a 50 mm tab sticking out one side only: it hits the body at one angle
        wheel = wheel.union(cq.Workplane("XZ").center(0, 300 + 325).rect(40, 50).extrude(-50))
    body = cq.Workplane("XY").box(2000, 600, 200, centered=(True, True, False)).translate((0, 100, body_z))
    return [{"name": n, "step_file": put_step(world, sh.val())} for n, sh in (("axle", axle), ("wheel", wheel), ("body", body))]


JOINT = {"name": "wheel_spin", "type": "revolute", "parent": "axle", "child": "wheel", "origin": [0, 0, 300], "axis": [0, 1, 0], "range": [0, 360], "steps": 13}


def test_a_wheel_that_clears_the_body_turns_freely(world):
    parts = wheel_rig(world, body_z=700)
    r = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [JOINT]})).outputs["result"]
    assert r["joints_colliding"] == 0 and r["axis_misses"] == 0 and r["collision_count"] == 0
    assert r["min_clearance_mm"] == pytest.approx(100, abs=1) and r["joints"][0]["moves"] == ["wheel"]
    assert r["max_joint_gap_mm"] == pytest.approx(0, abs=0.1)


def test_a_wheel_too_big_for_the_body_is_a_collision_at_every_angle(world):
    r = SB.make_system_motion(world.gen)(ctx({"parts": wheel_rig(world, body_z=500), "joints": [JOINT]})).outputs["result"]
    assert r["joints_colliding"] == 1 and r["min_clearance_mm"] == 0.0
    assert r["joints"][0]["collisions"][0]["with"] == "body" and r["joints"][0]["collisions"][0]["volume_mm3"] > 1000


def test_a_collision_that_only_happens_at_one_angle_is_found_by_the_sweep(world):
    parts = wheel_rig(world, body_z=620, lug=True)                          # the disc clears the body, the lug does not
    at_rest = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [{**JOINT, "range": [90, 270], "steps": 7}]})).outputs["result"]
    assert at_rest["joints_colliding"] == 0                                 # the lug points down in this half of the turn
    swept = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [JOINT]})).outputs["result"]
    assert swept["joints_colliding"] == 1 and swept["joints"][0]["collisions"][0]["at"] in (0.0, 360.0)


def test_an_axis_that_misses_the_parts_is_reported(world):
    parts = wheel_rig(world, body_z=700)
    r = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [{**JOINT, "origin": [150, 0, 300], "axis": [0, 0, 1]}]})).outputs["result"]
    assert r["axis_misses"] == 1 and r["joints"][0]["axis_ok"] is False


def test_attached_parts_move_with_their_parent_and_a_fixed_joint_only_checks_contact(world):
    parts = wheel_rig(world, body_z=700)
    joints = [{"name": "bolt", "type": "fixed", "parent": "axle", "child": "body", "origin": [0, 0, 0]},
              {"name": "tilt", "type": "revolute", "parent": "axle", "child": "body", "origin": [0, 0, 0], "axis": [0, 1, 0], "range": [0, 10]}]
    assert "already has a parent" in SB.joints_problem(joints)
    r = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": joints[:1]})).outputs["result"]
    assert r["joints"][0]["steps"] == 0 and r["joints_colliding"] == 0 and r["max_joint_gap_mm"] > 100


def test_joint_checks():
    ok = {"name": "j", "type": "revolute", "parent": "a", "child": "b", "origin": [0, 0, 0], "axis": [0, 0, 1], "range": [-10, 10]}
    assert SB.joints_problem([ok], {"a", "b"}) is None
    assert "not one of the parts" in SB.joints_problem([ok], {"a"})
    assert "axis must not" in SB.joints_problem([{**ok, "axis": [0, 0, 0]}])
    assert "range" in SB.joints_problem([{**ok, "range": [5, 5]}])
    assert "at most 360" in SB.joints_problem([{**ok, "range": [0, 400]}])
    assert "steps" in SB.joints_problem([{**ok, "steps": 100}])
    assert "loop" in SB.joints_problem([ok, {**ok, "name": "k", "parent": "b", "child": "a"}])


def test_the_planner_checks_joints_against_the_parts(reg):
    p = system_plan()
    tasks = p["definition"]["tasks"]
    parts = tasks[2]["params"]["parts"]
    tasks.insert(3, {"id": "moves", "type": "SYSTEM_MOTION", "title": "Joints", "depends_on": ["body", "wheels"], "params": {"parts": parts,
                     "joints": [{"name": "spin", "type": "revolute", "parent": "body", "child": "wheels", "origin": [0, 0, 300], "axis": [0, 1, 0], "range": [0, 360]}]}})
    assert plan_workflow("build a car", type("L", (), {"__call__": lambda self, s, u: json.dumps(p)})(), reg)
    p["definition"]["tasks"][3]["params"]["joints"][0]["child"] = "engine"
    with pytest.raises(PlanError) as e:
        plan_workflow("build a car", type("L", (), {"__call__": lambda self, s, u: json.dumps(p)})(), reg)
    assert any("'engine' is not one of the parts" in m for m in e.value.messages)


# --------------------------------------------------------------------------------- proven clearance and axes found from the geometry
def test_clearance_is_proven_between_samples_by_refining(world):
    parts = wheel_rig(world, body_z=620)                                      # the disc clears the body by only 20 mm
    r = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [{**JOINT, "range": [0, 360], "steps": 7}]})).outputs["result"]
    j = r["joints"][0]
    assert j["collision_free"] and j["proven_collision_free"] and j["unproven_intervals"] == 0
    assert j["refined_samples"] > 0                                           # 60 degree steps cannot be proven at 20 mm clearance, so it refined
    assert r["all_proven_collision_free"] is True and r["joints_unproven"] == 0


def test_a_collision_hiding_between_two_samples_is_found(world):
    parts = wheel_rig(world, body_z=640, lug=True)                            # the lug (tip at z=650) pokes 10 mm into the body, at 0 degrees only
    r = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [{**JOINT, "range": [-20, 20], "steps": 2}]})).outputs["result"]
    j = r["joints"][0]
    assert j["collision_free"] is False and j["proven_collision_free"] is False
    assert abs(j["collisions"][0]["at"]) < 5 and j["collisions"][0]["volume_mm3"] > 100       # the two samples at +-20 are both clear, the middle is not


def test_what_cannot_be_proven_is_never_called_safe(world, monkeypatch):
    monkeypatch.setattr(SB, "MAX_REFINE_DEPTH", 0)
    r = SB.make_system_motion(world.gen)(ctx({"parts": wheel_rig(world, body_z=620), "joints": [{**JOINT, "steps": 3}]})).outputs["result"]
    j = r["joints"][0]
    assert j["collision_free"] is True and j["proven_collision_free"] is False and j["unproven_intervals"] > 0
    assert r["joints_unproven"] == 1 and r["all_proven_collision_free"] is False


def test_the_axis_is_found_from_the_shaft_and_its_bore(world):
    parts = wheel_rig(world, body_z=700)
    r = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [{**JOINT, "origin": "auto", "axis": "auto"}]})).outputs["result"]
    j = r["joints"][0]
    assert j["axis_source"] == "detected" and j["axis_ok"] is True and r["axis_misses"] == 0
    assert abs(j["axis"][0]) < 1e-6 and abs(abs(j["axis"][1]) - 1) < 1e-6 and abs(j["axis"][2]) < 1e-6
    assert j["origin"][0] == pytest.approx(0, abs=0.01) and j["origin"][2] == pytest.approx(300, abs=0.01)


def test_a_slightly_wrong_axis_is_snapped_to_the_real_one_and_a_far_one_is_not(world):
    parts = wheel_rig(world, body_z=700)
    near = {**JOINT, "origin": [0, 0, 308], "axis": [0.05, 1, 0]}              # 8 mm and about 3 degrees off
    r = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [near]})).outputs["result"]
    j = r["joints"][0]
    assert j["snapped"] is True and j["axis_source"] == "detected" and j["axis_ok"] is True and r["axes_snapped"] == 1
    assert j["declared"]["offset_mm"] == pytest.approx(8, abs=0.5) and j["origin"][2] == pytest.approx(300, abs=0.01)
    far = {**JOINT, "origin": [150, 0, 300], "axis": [0, 0, 1]}
    r = SB.make_system_motion(world.gen)(ctx({"parts": parts, "joints": [far]})).outputs["result"]
    assert r["joints"][0]["snapped"] is False and r["joints"][0]["axis_source"] == "declared" and r["axis_misses"] == 1


def test_auto_with_nothing_to_find_fails_plainly(world):
    box = lambda x: {"name": f"b{x}", "step_file": put_step(world, cq.Workplane("XY").box(10, 10, 10).translate((x, 0, 0)).val())}
    with pytest.raises(TaskFailure) as e:
        SB.make_system_motion(world.gen)(ctx({"parts": [box(0), box(20)], "joints": [{"name": "j", "type": "revolute", "parent": "b0", "child": "b20", "origin": "auto", "axis": "auto", "range": [0, 90]}]}))
    assert e.value.code == "AXIS_NOT_FOUND" and "share no cylindrical axis" in e.value.message


def test_auto_joints_are_accepted_by_the_checker():
    j = {"name": "j", "type": "revolute", "parent": "a", "child": "b", "origin": "auto", "axis": "auto", "range": [0, 360]}
    assert SB.joints_problem([j], {"a", "b"}) is None
    assert "both" in SB.joints_problem([{**j, "axis": [0, 0, 1]}])
    assert SB.joints_problem([{"name": "f", "type": "fixed", "parent": "a", "child": "b"}], {"a", "b"}) is None


def test_without_refinement_that_same_collision_would_have_been_missed(world, monkeypatch):
    monkeypatch.setattr(SB, "MAX_REFINE_DEPTH", 0)                            # sampling only, as before
    r = SB.make_system_motion(world.gen)(ctx({"parts": wheel_rig(world, body_z=640, lug=True), "joints": [{**JOINT, "range": [-20, 20], "steps": 2}]})).outputs["result"]
    assert r["joints"][0]["collision_free"] is True and r["joints"][0]["unproven_intervals"] == 1       # looked clear, but it was honest that it was not proven


def test_one_part_cannot_be_the_child_of_four_wheel_joints_and_the_retry_is_told_how_to_fix_it(reg):
    p = system_plan()
    tasks = p["definition"]["tasks"]
    parts = tasks[2]["params"]["parts"]
    wheel = lambda n: {"name": n, "type": "revolute", "parent": "body", "child": "wheels", "origin": [0, 0, 300], "axis": [0, 1, 0], "range": [0, 360]}
    tasks.insert(3, {"id": "moves", "type": "SYSTEM_MOTION", "title": "Joints", "depends_on": ["body", "wheels"],
                     "params": {"parts": parts, "joints": [wheel("front_left_wheel"), wheel("front_right_wheel")]}})

    class L:
        def __init__(self): self.calls = []
        def __call__(self, s, u): self.calls.append((s, u)); return json.dumps(p)
    llm = L()
    with pytest.raises(PlanError) as e:
        plan_workflow("build a car", llm, reg)
    assert any("already has a parent joint" in m and "its own part" in m for m in e.value.messages)
    assert len(llm.calls) == 3 and "its own part" in llm.calls[1][1]
    assert "One body, one joint" in llm.calls[0][0]
