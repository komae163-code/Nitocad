"""
Mechanical assembly workflow: ASSEMBLY_PLAN, ASSEMBLY_GATE, ASSEMBLY_BUILD and the mechanical_assembly_v1 template.

CadQuery, the AI and the database are NOT needed: the planner model is a fake that returns fixed JSON, the generator is a
stand-in that writes real (structurally valid) files and returns the checks a real build would, and `db` is a small fake.
assembly_planner and assembly_gate are the REAL ones, so a plan that reaches the build has really passed them.
What this does not prove is that CadQuery builds the planned parts: that needs a run on a machine that has it.
"""
import copy
import sys
import time
import types
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import Engine, Registry, Store, TaskContext, TaskFailure  # noqa: E402
from automation import mech_assembly as MA  # noqa: E402
from automation.builtins import register_builtins  # noqa: E402
from automation.templates import get_template  # noqa: E402

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
STEP = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
DXF = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
STL = (b"\0" * 80) + (1).to_bytes(4, "little") + (b"\0" * 50)      # a binary STL with one triangle

DESCRIPTION = "A 20 mm shaft carried by two 6004-style bearings inside a tube housing, on a mounting bracket."


def part(name, ptype, params, position=None, **extra):
    p = {"name": name, "part_type": ptype, "parameters": params}
    if position is not None:
        p["position"] = position
    p.update(extra)
    return p


def good_parts():
    return [
        part("shaft", "shaft", {"diameter_mm": 20.0, "length_mm": 120.0}, [0, 0, 0]),
        part("bearing_left", "bearing", {"inner_diameter_mm": 20.0, "outer_diameter_mm": 42.0, "width_mm": 12.0}, [0, 0, 20]),
        part("bearing_right", "bearing", {"inner_diameter_mm": 20.0, "outer_diameter_mm": 42.0, "width_mm": 12.0}, [0, 0, 88]),
        part("housing", "tube", {"outer_diameter_mm": 60.0, "wall_thickness_mm": 9.0, "length_mm": 100.0}, [0, 0, 10]),
        part("bracket", "l_bracket", {"width_mm": 50.0, "height_mm": 60.0, "depth_mm": 40.0}, [90, 0, 0]),
    ]


def overlapping_parts():
    ps = good_parts()
    ps[2]["position"] = [0, 0, 15]                     # the right bearing now sits inside the left one
    return ps


def unplaced_parts():
    ps = good_parts()
    del ps[4]["position"]                               # nothing places the bracket
    return ps


class FakeLLM:
    """call(system, user) -> dict. Replies are consumed in order; the last one repeats."""
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, system, user):
        self.calls.append(user)
        r = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if isinstance(r, Exception):
            raise r
        return {"parts": copy.deepcopy(r)}


class FakeDB:
    def __init__(self):
        self.owners, self.charged, self.refunded, self.states, self.jobs, self.has_credit = {}, [], [], [], {}, True

    def find_job_owner(self, name): return self.owners.get(name)
    def charge_generation(self, who):
        if not self.has_credit:
            return None
        self.charged.append(who)
        return "pool"
    def refund_generation(self, who, pool): self.refunded.append((who, pool))
    def get_job(self, jid): return self.jobs.get(jid)
    def transition_job_state(self, jid, state): self.states.append((jid, state))


class FakeParsed:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeGenerator:
    """Stands in for CADGenerator: records what it was asked to build, writes real files, returns what a build returns."""
    def __init__(self, out_dir, db, checks=None, success=True, error=None):
        self.output_dir = out_dir
        self.db, self.checks, self.success, self.error = db, checks, success, error
        self.calls = []

    def generate_from_text(self, description, **kw):
        self.calls.append((description, kw))
        jid = uuid.uuid4().hex
        if not self.success:
            self.db.jobs[jid] = {"state": "failed"}
            return {"success": False, "job_id": jid, "error": self.error or "Assembly construction failed: boom"}
        res = {"success": True, "job_id": jid, "assembly_checks": self.checks if self.checks is not None else clean_checks()}
        for fmt, data in (("step", STEP), ("stl", STL), ("pdf", PDF), ("dxf", DXF)):
            if fmt in kw["formats"]:
                name = f"{jid}_asm.{fmt}"
                (self.output_dir / name).write_bytes(data)
                self.db.owners[name] = kw["user_id"]
                res[f"{fmt}_file"] = str(self.output_dir / name)
        return res


def clean_checks(**over):
    c = {"interferences": [], "unchecked_pairs": [], "disconnected_groups": [], "notes": [], "clean": True,
         "bom": {"rows": [], "part_count": 5, "line_count": 4, "total_mass_g": 0.0, "mass_is_complete": False},
         "overall_size_mm": [130.0, 60.0, 120.0]}
    c.update(over)
    return c


@pytest.fixture
def world(tmp_path, monkeypatch):
    db = FakeDB()
    monkeypatch.setitem(sys.modules, "db", db)
    monkeypatch.setitem(sys.modules, "config", types.SimpleNamespace(settings=types.SimpleNamespace(DEEPSEEK_API_KEY="k")))
    monkeypatch.setitem(sys.modules, "smart_parser", types.SimpleNamespace(ParsedParameters=FakeParsed))
    out = tmp_path / "out"
    out.mkdir()
    return types.SimpleNamespace(db=db, out=out, tmp=tmp_path)


def ctx(params, owner="u"):
    return TaskContext("e", "t", owner, "X", params, {}, {}, "r1", 1, lambda: False)


def plan_task(*replies):
    llm = FakeLLM(*replies)
    return MA.make_assembly_plan(call_llm=llm), llm


# ------------------------------------------------------------------ ASSEMBLY_PLAN
def test_a_good_plan_passes_the_gate_and_is_evidence(world):
    fn, llm = plan_task(good_parts())
    r = fn(ctx({"description": DESCRIPTION, "name": "Shaft unit", "requirement": "R-PLAN"}))
    res = r.outputs["result"]
    assert res["layout"] == "custom" and res["part_count"] == 5 and res["name"] == "Shaft unit"
    assert res["spec"] == {"part_type": "assembly", "parameters": {"parts": res["parts"], "layout": "custom"}}
    assert res["gate"]["ok"] and "shaft" in res["gate"]["checked"] and "bracket" in res["gate"]["unchecked"]   # said, not hidden
    assert r.evidence[0]["status"] == "PASS" and r.evidence[0]["detail"]["measured"]["parts"] == 5
    assert len(llm.calls) == 1


def test_without_a_name_the_first_words_of_the_request_are_used(world):
    fn, _ = plan_task(good_parts())
    assert fn(ctx({"description": DESCRIPTION})).outputs["result"]["name"] == "A 20 mm shaft carried by"


def test_an_overlapping_plan_goes_back_to_the_model_with_the_exact_reason(world):
    fn, llm = plan_task(overlapping_parts(), good_parts())
    r = fn(ctx({"description": DESCRIPTION}))
    assert len(llm.calls) == 2 and r.outputs["result"]["gate"]["ok"]
    assert "bearing_left and bearing_right overlap" in llm.calls[1] and "rejected by deterministic checks" in llm.calls[1]


def test_a_plan_that_keeps_overlapping_is_rejected_not_built(world):
    fn, llm = plan_task(overlapping_parts())
    with pytest.raises(TaskFailure) as e:
        fn(ctx({"description": DESCRIPTION}))
    assert e.value.code == "PLAN_REJECTED" and "overlap" in e.value.message and len(llm.calls) == MA.MAX_REPLANS + 1


def test_a_part_that_nothing_places_is_never_guessed_at(world):
    fn, llm = plan_task(unplaced_parts())
    with pytest.raises(TaskFailure) as e:
        fn(ctx({"description": DESCRIPTION}))
    assert e.value.code == "PLAN_REJECTED" and "bracket has neither a position nor a mate" in e.value.message
    assert "bracket has neither a position nor a mate" in llm.calls[1]      # the model is told exactly which part


def test_mated_parts_make_a_coupled_plan(world):
    ps = good_parts()
    for p in ps:
        p.pop("position")
    ps[1]["mate"] = {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": 20}
    ps[2]["mate"] = {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": 88}
    ps[3]["mate"] = {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": 10}
    ps[0]["position"] = [0, 0, 0]
    ps[4]["mate"] = {"type": "face", "to": "housing", "face": "+X", "gap": 0}
    fn, _ = plan_task(ps)
    r = fn(ctx({"description": DESCRIPTION}))
    assert r.outputs["result"]["layout"] == "coupled"


def test_an_unreachable_model_is_a_retryable_failure_and_an_unsupported_request_is_not(world):
    fn, _ = plan_task(RuntimeError("connection reset"))
    with pytest.raises(TaskFailure) as e:
        fn(ctx({"description": DESCRIPTION}))
    assert e.value.code == "MODEL_UNAVAILABLE" and e.value.retryable is True

    llm = lambda system, user: {"parts": [], "unsupported": "a nuclear reactor is not in the catalogue"}  # noqa: E731
    with pytest.raises(TaskFailure) as e2:
        MA.make_assembly_plan(call_llm=llm)(ctx({"description": DESCRIPTION}))
    assert e2.value.code == "PLAN_REJECTED" and e2.value.retryable is False and "nuclear" in e2.value.message


def test_plan_refuses_a_key_and_a_bad_description(world):
    fn, _ = plan_task(good_parts())
    for params in ({"description": DESCRIPTION, "api_key": "sk-x"}, {"description": "short"}, {}):
        with pytest.raises(TaskFailure) as e:
            fn(ctx(params))
        assert e.value.code == "BAD_PARAMS"


def test_model_text_with_fences_is_read_as_json():
    assert MA._json_from('```json\n{"parts": []}\n```') == {"parts": []}
    assert MA._json_from('Here you go: {"parts": [1]} done') == {"parts": [1]}
    with pytest.raises(ValueError):
        MA._json_from("no json here")


# ------------------------------------------------------------------ ASSEMBLY_GATE
def spec_of(parts, layout="custom"):
    return {"part_type": "assembly", "parameters": {"parts": parts, "layout": layout}}


def test_gate_fails_the_task_on_overlap_before_anything_is_built(world):
    with pytest.raises(TaskFailure) as e:
        MA.assembly_gate_task(ctx({"spec": spec_of(overlapping_parts())}))
    assert e.value.code == "PLAN_OVERLAPS" and "overlap" in e.value.message


def test_gate_pass_is_evidence_only_for_what_it_modelled(world):
    r = MA.assembly_gate_task(ctx({"spec": spec_of(good_parts()), "requirement": "R-GATE"}))
    assert r.evidence[0]["status"] == "PASS" and r.outputs["result"]["ok"]
    mated = good_parts()
    for p in mated:
        p.pop("position")
    mated[0]["position"] = [0, 0, 0]
    for i, off in ((1, 20), (2, 88), (3, 10)):
        mated[i]["mate"] = {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": off}
    mated[4]["mate"] = {"type": "face", "to": "housing", "face": "+X", "gap": 0}
    r2 = MA.assembly_gate_task(ctx({"spec": spec_of(mated, "coupled"), "requirement": "R-GATE"}))
    assert r2.evidence[0]["status"] == "UNKNOWN" and "built solids" in r2.evidence[0]["detail"]["reason"]


def test_gate_needs_parts(world):
    with pytest.raises(TaskFailure) as e:
        MA.assembly_gate_task(ctx({"spec": {"part_type": "assembly", "parameters": {"parts": []}}}))
    assert e.value.code == "BAD_PARAMS"


# ------------------------------------------------------------------ ASSEMBLY_BUILD
def build_ctx(parts=None, **extra):
    return ctx({"spec": spec_of(parts or good_parts()), "name": "Shaft unit", **extra})


def test_build_charges_once_builds_the_planned_parts_and_reports_measured_numbers(world):
    gen = FakeGenerator(world.out, world.db)
    r = MA.make_assembly_build(gen)(build_ctx())
    assert world.db.charged == ["u"] and world.db.refunded == []
    desc, kw = gen.calls[0]
    assert kw["preparsed"].part_type == "assembly" and kw["preparsed"].parameters["layout"] == "custom"
    assert [p["name"] for p in kw["preparsed"].parameters["parts"]] == ["shaft", "bearing_left", "bearing_right", "housing", "bracket"]
    assert kw["user_id"] == "u" and kw["use_deepseek"] is False and kw["api_key"] is None
    s = r.outputs["result"]["summary"]
    assert s["interference_count"] == 0 and s["unchecked_pairs"] == 0 and s["part_count"] == 5 and s["bom_lines"] == 4
    assert "disconnected_groups" not in s                 # a custom layout does not run that check, so it is not claimed
    assert r.outputs["result"]["step_file"] and r.outputs["result"]["pdf_file"] and r.outputs["result"]["dxf_file"]


def test_a_coupled_layout_reports_floating_parts(world):
    mated = good_parts()
    for p in mated:
        p.pop("position")
    mated[0]["position"] = [0, 0, 0]
    for i, off in ((1, 20), (2, 88), (3, 10)):
        mated[i]["mate"] = {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": off}
    mated[4]["mate"] = {"type": "face", "to": "housing", "face": "+X", "gap": 0}
    gen = FakeGenerator(world.out, world.db, checks=clean_checks(disconnected_groups=[["bracket"]]))
    r = MA.make_assembly_build(gen)(ctx({"spec": spec_of(mated, "coupled")}))
    assert r.outputs["result"]["summary"]["disconnected_groups"] == 1


def test_overlaps_are_counted_and_major_ones_separated(world):
    inter = [{"a": "shaft", "b": "bearing_left", "volume_mm3": 900.0, "severity": "major"},
             {"a": "housing", "b": "bracket", "volume_mm3": 0.5, "severity": "minor"}]
    gen = FakeGenerator(world.out, world.db, checks=clean_checks(interferences=inter))
    s = MA.make_assembly_build(gen)(build_ctx()).outputs["result"]["summary"]
    assert s["interference_count"] == 2 and s["interference_major_count"] == 1


def test_missing_checks_leave_the_numbers_out_instead_of_inventing_zeros(world):
    gen = FakeGenerator(world.out, world.db, checks={})
    gen.checks = {}                                       # a build whose checks could not run (they are advisory)
    s = MA.summarize_checks(None, "custom")
    assert s == {"checks_available": False}
    assert MA.summarize_checks({"interferences": []}, "custom").get("unchecked_pairs") is None


def test_a_failed_build_is_refunded_and_says_so(world):
    gen = FakeGenerator(world.out, world.db, success=False)
    with pytest.raises(TaskFailure) as e:
        MA.make_assembly_build(gen)(build_ctx())
    assert e.value.code == "BUILD_FAILED" and "You were not charged" in e.value.message
    assert world.db.charged == ["u"] and world.db.refunded == [("u", "pool")]


def test_a_crash_in_the_build_is_refunded(world):
    gen = FakeGenerator(world.out, world.db)
    gen.generate_from_text = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("kernel died"))
    with pytest.raises(RuntimeError):
        MA.make_assembly_build(gen)(build_ctx())
    assert world.db.refunded == [("u", "pool")]


def test_no_credit_means_nothing_is_built(world):
    world.db.has_credit = False
    gen = FakeGenerator(world.out, world.db)
    with pytest.raises(TaskFailure) as e:
        MA.make_assembly_build(gen)(build_ctx())
    assert e.value.code == "INSUFFICIENT_CREDITS" and gen.calls == []


def test_build_refuses_a_key_bad_formats_and_unplaced_parts(world):
    gen = FakeGenerator(world.out, world.db)
    fn = MA.make_assembly_build(gen)
    for extra in ({"api_key": "x"}, {"formats": ["obj"]}, {"formats": []}):
        with pytest.raises(TaskFailure) as e:
            fn(build_ctx(**extra))
        assert e.value.code == "BAD_PARAMS"
    with pytest.raises(TaskFailure) as e2:
        fn(ctx({"spec": spec_of(unplaced_parts(), "custom")}))
    assert e2.value.code == "PLAN_NOT_PLACED"
    assert world.db.charged == [] and gen.calls == []      # nothing was charged or built for any of these


# ------------------------------------------------------------------ the template, through the real engine
def make_engine(world, llm, gen):
    reg = register_builtins(Registry(), generator=gen)
    MA.register_mech_assembly(reg, generator=gen, call_llm=llm)          # the same tasks, with the fake model
    eng = Engine(Store(str(world.tmp / "m.db")), reg, max_workers=3, poll_seconds=0.02)
    eng.start()
    return eng


def wait(eng, eid, states=("waiting", "completed", "failed")):
    end = time.time() + 20
    while time.time() < end:
        ex = eng.store.get_execution("u", eid)
        if ex["status"] in states:
            return ex
        time.sleep(0.03)
    raise AssertionError(eng.store.get_execution("u", eid)["status"])


def statuses(eng, eid):
    return {r["id"]: r["status"] for r in eng.validation("u", eid)["requirements"]}


def test_the_template_is_available_with_the_tasks_it_needs(world):
    reg = register_builtins(Registry(), generator=FakeGenerator(world.out, world.db))
    from automation.templates import list_templates
    row = next(t for t in list_templates(set(reg.types())) if t["key"] == "mechanical_assembly_v1")
    assert row["available"] and {"ASSEMBLY_PLAN", "ASSEMBLY_GATE", "ASSEMBLY_BUILD", "FILE_CHECK", "ASSERT", "ASSEMBLY_PACKAGE"} <= set(row["needs"])


def test_one_request_becomes_a_planned_built_measured_packaged_assembly_waiting_for_a_person(world):
    gen = FakeGenerator(world.out, world.db)
    eng = make_engine(world, FakeLLM(good_parts()), gen)
    try:
        eid = eng.submit("u", get_template("mechanical_assembly_v1"), inputs={"description": DESCRIPTION})
        ex = wait(eng, eid)
        tasks = {t["id"]: t for t in ex["tasks"]}
        assert ex["status"] == "waiting" and tasks["review"]["state"] == "waiting_approval"
        assert [tasks[k]["state"] for k in ("plan", "gate", "build", "files", "verify", "package", "package_check")] == ["completed"] * 7
        v = statuses(eng, eid)
        assert v["R-PLAN"] == v["R-NO-INTERFERENCE"] == v["R-FULLY-CHECKED"] == v["R-BOM"] == "PASS"
        assert v["R-STEP"] == v["R-DWG-PDF"] == v["R-DWG-DXF"] == v["R-PACKAGE"] == "PASS"
        assert v["R-CONNECTED"] == "UNKNOWN"          # a custom layout does not measure floating parts, so it is not called connected
        assert eng.validation("u", eid)["validated"] is False
        assert world.db.charged == ["u"] and world.db.refunded == []
    finally:
        eng.stop()


def test_a_coupled_assembly_measures_floating_parts_and_can_validate(world):
    mated = good_parts()
    for p in mated:
        p.pop("position")
    mated[0]["position"] = [0, 0, 0]
    mated[1]["mate"] = {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": 20}
    mated[2]["mate"] = {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": 88}
    mated[3]["mate"] = {"type": "coaxial", "to": "shaft", "axis": "Z", "along": "min", "offset": 10}
    mated[4]["mate"] = {"type": "face", "to": "housing", "face": "+X", "gap": 0}
    gen = FakeGenerator(world.out, world.db)
    eng = make_engine(world, FakeLLM(mated), gen)
    try:
        eid = eng.submit("u", get_template("mechanical_assembly_v1"), inputs={"description": DESCRIPTION})
        wait(eng, eid)
        v = eng.validation("u", eid)
        assert v["validated"] is True and v["requirementCounts"] == {"PASS": 9, "FAIL": 0, "UNKNOWN": 0}
    finally:
        eng.stop()


def test_a_real_overlap_in_the_built_solids_fails_the_requirement_and_blocks_validation(world):
    inter = [{"a": "shaft", "b": "bearing_left", "volume_mm3": 900.0, "severity": "major"}]
    gen = FakeGenerator(world.out, world.db, checks=clean_checks(interferences=inter))
    eng = make_engine(world, FakeLLM(good_parts()), gen)
    try:
        eid = eng.submit("u", get_template("mechanical_assembly_v1"), inputs={"description": DESCRIPTION})
        wait(eng, eid)
        v = statuses(eng, eid)
        assert v["R-NO-INTERFERENCE"] == "FAIL" and v["R-STEP"] == "PASS"
        assert eng.validation("u", eid)["validated"] is False
    finally:
        eng.stop()


def test_a_plan_that_overlaps_stops_the_run_before_a_credit_is_spent(world):
    gen = FakeGenerator(world.out, world.db)
    eng = make_engine(world, FakeLLM(overlapping_parts()), gen)
    try:
        eid = eng.submit("u", get_template("mechanical_assembly_v1"), inputs={"description": DESCRIPTION})
        ex = wait(eng, eid)
        s = {t["id"]: t for t in ex["tasks"]}
        assert ex["status"] == "failed" and s["plan"]["error"]["code"] == "PLAN_REJECTED"
        assert s["build"]["state"] == "blocked" and world.db.charged == [] and gen.calls == []
        assert statuses(eng, eid)["R-PLAN"] == "UNKNOWN"
    finally:
        eng.stop()


def test_a_failed_build_is_refunded_and_every_file_requirement_stays_unknown(world):
    gen = FakeGenerator(world.out, world.db, success=False)
    eng = make_engine(world, FakeLLM(good_parts()), gen)
    try:
        eid = eng.submit("u", get_template("mechanical_assembly_v1"), inputs={"description": DESCRIPTION})
        ex = wait(eng, eid)
        s = {t["id"]: t for t in ex["tasks"]}
        assert ex["status"] == "failed" and s["build"]["error"]["code"] == "BUILD_FAILED"
        assert world.db.refunded == [("u", "pool")]
        v = statuses(eng, eid)
        assert v["R-STEP"] == v["R-NO-INTERFERENCE"] == "UNKNOWN"
    finally:
        eng.stop()
