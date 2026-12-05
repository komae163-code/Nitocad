"""
FEA and drawing/model-file steps. CadQuery, gmsh, CalculiX and the database are not needed: `db` and `config` are small fakes,
the generator is a stand-in that writes real files into a temp folder, and the solver is stubbed where it would run. The
tools-missing path uses the real fea.service.availability().
"""
import hashlib
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import DefinitionError, Engine, Registry, Store, TaskContext, TaskFailure, TaskResult  # noqa: E402
from automation.builtins import make_cad_generate, make_fea_static, make_file_check, register_builtins  # noqa: E402
from automation.templates import get_template  # noqa: E402

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
STEP = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
DXF = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
STL = b"solid p\nendsolid p\n"


class FakeDB:
    def __init__(self):
        self.owners, self.charged, self.refunded, self.states, self.jobs, self.has_credit = {}, [], [], [], {}, True

    def find_job_owner(self, name): return self.owners.get(name)
    def charge_generation(self, who):
        if not self.has_credit:
            return None
        self.charged.append(who); return "pool"
    def refund_generation(self, who, pool): self.refunded.append((who, pool))
    def get_job(self, jid): return self.jobs.get(jid)
    def transition_job_state(self, jid, state): self.states.append((jid, state))


@pytest.fixture
def world(tmp_path, monkeypatch):
    fake_db = FakeDB()
    settings = types.SimpleNamespace(DEEPSEEK_API_KEY="k", FEA_MAX_STEP_BYTES=1024 * 1024, FEA_SOLVE_TIMEOUT_SECONDS=30, FEA_MAX_CONCURRENT=1)
    monkeypatch.setitem(sys.modules, "db", fake_db)
    monkeypatch.setitem(sys.modules, "config", types.SimpleNamespace(settings=settings))
    gen = types.SimpleNamespace(output_dir=tmp_path / "out")
    gen.output_dir.mkdir()
    yield types.SimpleNamespace(db=fake_db, settings=settings, gen=gen, tmp=tmp_path)


def put(w, name, data, owner="u"):
    (w.gen.output_dir / name).write_bytes(data)
    w.db.owners[name] = owner
    return str(w.gen.output_dir / name)


def ctx(params, owner="u", cancelled=lambda: False):
    return TaskContext("e", "t", owner, "X", params, {}, {}, "r1", 1, cancelled)


# ------------------------------------------------------------------ FILE_CHECK
def test_good_files_pass_with_size_and_hash(world):
    f = {"pdf": put(world, "a.pdf", PDF), "step": put(world, "a.step", STEP), "dxf": put(world, "a.dxf", DXF), "stl": put(world, "a.stl", STL)}
    r = make_file_check(world.gen)(ctx({"files": [{"requirement": f"R-{k}", "kind": k, "path": v} for k, v in f.items()]}))
    assert [e["status"] for e in r.evidence] == ["PASS"] * 4
    pdf = r.evidence[0]["detail"]
    assert pdf["measured"] == {"exists": True, "bytes": len(PDF), "sha256": hashlib.sha256(PDF).hexdigest()} and pdf["method"] == "file_check:pdf"


def test_empty_truncated_missing_and_not_produced(world):
    paths = {"empty": put(world, "e.pdf", b""), "cut": put(world, "c.pdf", PDF[:-8]), "bad": put(world, "b.step", b"hello world"),
             "gone": str(world.gen.output_dir / "gone.pdf")}
    world.db.owners["gone.pdf"] = "u"
    r = make_file_check(world.gen)(ctx({"files": [
        {"requirement": "R1", "kind": "pdf", "path": paths["empty"]}, {"requirement": "R2", "kind": "pdf", "path": paths["cut"]},
        {"requirement": "R3", "kind": "step", "path": paths["bad"]}, {"requirement": "R4", "kind": "pdf", "path": paths["gone"]},
        {"requirement": "R5", "kind": "dxf", "path": None}]}))
    assert [e["status"] for e in r.evidence] == ["FAIL", "FAIL", "FAIL", "FAIL", "UNKNOWN"]
    assert r.evidence[3]["detail"]["measured"] == {"exists": False} and "not produced" in r.evidence[4]["detail"]["reason"]
    assert "empty" in r.evidence[0]["detail"]["reason"]


def test_binary_stl_length_is_checked(world):
    good = b"\0" * 80 + (2).to_bytes(4, "little") + b"\0" * 100
    r = make_file_check(world.gen)(ctx({"files": [{"requirement": "R1", "kind": "stl", "path": put(world, "g.stl", good)},
                                                  {"requirement": "R2", "kind": "stl", "path": put(world, "h.stl", good[:-1])}]}))
    assert [e["status"] for e in r.evidence] == ["PASS", "FAIL"]


def test_someone_elses_file_or_a_path_trick_fails_the_task_not_the_check(world):
    other = put(world, "theirs.pdf", PDF, owner="someone-else")
    for bad in (other, "../../etc/passwd", "/etc/hosts", str(world.gen.output_dir / "unowned.pdf")):
        (world.gen.output_dir / "unowned.pdf").write_bytes(PDF)                      # on disk, but no job owns it
        with pytest.raises(TaskFailure) as e:
            make_file_check(world.gen)(ctx({"files": [{"requirement": "R1", "kind": "pdf", "path": bad}]}))
        assert e.value.code == "NOT_YOUR_FILE"
        assert "etc" not in e.value.message and "someone" not in e.value.message           # no hint about whose or where


def test_bad_file_params(world):
    for params in ({}, {"files": []}, {"files": [{"kind": "pdf", "path": "x"}]}, {"files": [{"requirement": "R", "kind": "exe", "path": "x"}]}):
        with pytest.raises(TaskFailure) as e:
            make_file_check(world.gen)(ctx(params))
        assert e.value.code == "BAD_PARAMS"


# ------------------------------------------------------------------ FEA_STATIC
GOOD_REQ = {"material": {"name": "6061-T6"}, "supports": [{"selector": {"strategy": "minXPlanar"}}],
            "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1000}}]}
RESULT = {"kind": "staticResult", "summary": {"maxVonMisesMpa": 88.0, "maxDisplacementMm": 0.4}, "checks": [{"id": "equilibrium", "status": "pass"}],
          "warnings": ["w"], "scope": "s", "bounds": {}, "forces": {}, "versions": {"gmsh": "4", "CalculiX": "2.21"}, "units": {},
          "mesh": {"nodes": [0.0] * 200_000}}                                                    # the big surface mesh


@pytest.fixture
def fea(world, monkeypatch):
    from fea import service
    monkeypatch.setattr(service, "availability", lambda: {"available": True, "missing": [], "versions": {}})
    calls = []

    def run_static(step, payload, *, cancel, solve_timeout_s):
        calls.append((step, payload, solve_timeout_s))
        return RESULT
    monkeypatch.setattr(service, "run_static", run_static)
    return types.SimpleNamespace(service=service, calls=calls, world=world)


def test_tools_missing_is_a_clear_failure_using_the_real_availability_check(world):
    put(world, "p.step", STEP)
    with pytest.raises(TaskFailure) as e:
        make_fea_static(world.gen)(ctx({**GOOD_REQ, "step_file": str(world.gen.output_dir / "p.step")}))
    assert e.value.code == "TOOLS_MISSING" and "gmsh" in e.value.message and e.value.retryable is False


def test_fea_result_keeps_the_numbers_and_drops_the_mesh(fea):
    w = fea.world
    path = put(w, "p.step", STEP)
    r = make_fea_static(w.gen)(ctx({**GOOD_REQ, "step_file": path, "mesh": {"elementOrder": 2}, "ignored": 1}))
    assert "mesh" not in r.outputs["result"] and r.outputs["result"]["summary"]["maxVonMisesMpa"] == 88.0
    step, payload, timeout = fea.calls[0]
    assert step == STEP and payload["mesh"] == {"elementOrder": 2} and "ignored" not in payload and "step_file" not in payload and timeout == 30.0


def test_fea_input_checks(fea):
    w = fea.world
    path = put(w, "p.step", STEP)
    for missing in ("material", "supports", "loads"):
        with pytest.raises(TaskFailure) as e:
            make_fea_static(w.gen)(ctx({**{k: v for k, v in GOOD_REQ.items() if k != missing}, "step_file": path}))
        assert e.value.code == "BAD_PARAMS"
    with pytest.raises(TaskFailure) as e:
        make_fea_static(w.gen)(ctx({**GOOD_REQ, "step_file": put(w, "x.step", b"not a step file")}))
    assert e.value.code == "BAD_PARAMS"
    w.settings.FEA_MAX_STEP_BYTES = 10
    with pytest.raises(TaskFailure) as e:
        make_fea_static(w.gen)(ctx({**GOOD_REQ, "step_file": path}))
    assert e.value.code == "FILE_TOO_LARGE"
    with pytest.raises(TaskFailure) as e:
        make_fea_static(w.gen)(ctx({**GOOD_REQ, "step_file": str(w.gen.output_dir / "never.step")}))
    assert e.value.code == "NOT_YOUR_FILE"                                                   # no job owns a file that was never made


def test_solver_errors_map_to_clear_codes(fea, monkeypatch):
    from fea.errors import FEAInputError, SolverFailure, SolverTimeout
    path = put(fea.world, "p.step", STEP)
    for exc, code in ((FEAInputError("supports select nothing"), "BAD_PARAMS"), (SolverTimeout("SOLVER_TIMEOUT", "too slow"), "SOLVER_TIMEOUT"),
                      (SolverFailure("NONPOSITIVE_JACOBIAN", "bad mesh"), "SOLVER_FAILED")):
        def boom(*a, **k): raise exc
        monkeypatch.setattr(fea.service, "run_static", boom)
        with pytest.raises(TaskFailure) as e:
            make_fea_static(fea.world.gen)(ctx({**GOOD_REQ, "step_file": path}))
        assert e.value.code == code and e.value.retryable is False
    assert "NONPOSITIVE_JACOBIAN" in e.value.message


def test_cancelling_the_run_stops_the_solver(fea, monkeypatch):
    from fea.errors import SolverCancelled
    path = put(fea.world, "p.step", STEP)
    seen = {}

    def slow(step, payload, *, cancel, solve_timeout_s):
        seen["token"] = cancel
        for _ in range(100):
            cancel.check()
            time.sleep(0.05)
    monkeypatch.setattr(fea.service, "run_static", slow)
    flag = {"c": False}
    threading.Timer(0.3, lambda: flag.update(c=True)).start()
    with pytest.raises(TaskFailure) as e:
        make_fea_static(fea.world.gen)(ctx({**GOOD_REQ, "step_file": path}, cancelled=lambda: flag["c"]))
    assert e.value.code == "CANCELLED" and seen["token"].cancelled


# ------------------------------------------------------------------ through the engine
def make_engine(world, tmp_path, extra=None):
    reg = register_builtins(Registry(), generator=world.gen)

    @reg.register("CAD_GENERATE", repeatable=False)
    def fake_generate(c):                                    # stand-in for the AI + CadQuery step: writes real files
        if c.params.get("broken_pdf"):
            return TaskResult(outputs={"result": {"step_file": put(world, "m.step", STEP), "pdf_file": put(world, "m.pdf", PDF[:-8]), "dxf_file": put(world, "m.dxf", DXF)}})
        return TaskResult(outputs={"result": {"step_file": put(world, "m.step", STEP), "pdf_file": put(world, "m.pdf", PDF), "dxf_file": put(world, "m.dxf", DXF)}})
    eng = Engine(Store(str(tmp_path / "e.db")), reg, max_workers=3, poll_seconds=0.02)
    eng.start()
    return eng


def wait(eng, eid, states=("waiting", "completed", "failed")):
    end = time.time() + 15
    while time.time() < end:
        ex = eng.store.get_execution("u", eid)
        if ex["status"] in states:
            return ex
        time.sleep(0.03)
    raise AssertionError(eng.store.get_execution("u", eid)["status"])


def study_inputs(limit=150, description="a bracket"):
    return {"description": description, **GOOD_REQ, "mesh": {"elementOrder": 2},
            "checks": [{"requirement": "R-STRESS", "path": "summary.maxVonMisesMpa", "op": "le", "value": limit},
                       {"requirement": "R-EQ", "path": "checks.0.status", "op": "eq", "value": "pass"}]}


STRESS_REQS = [{"id": "R-STRESS", "text": "peak von Mises stress within the limit"}, {"id": "R-EQ", "text": "the solver's reactions balance the load"}]


def test_part_study_template_end_to_end_validated(world, fea, tmp_path):
    eng = make_engine(world, tmp_path)
    try:
        eid = eng.submit("u", get_template("part_study_v1"), inputs=study_inputs(150), requirements=STRESS_REQS)
        ex = wait(eng, eid)
        assert ex["status"] == "waiting" and {t["id"]: t["state"] for t in ex["tasks"]}["review"] == "waiting_approval"
        v = eng.validation("u", eid)
        assert v["validated"] is True and v["requirementCounts"] == {"PASS": 5, "FAIL": 0, "UNKNOWN": 0}
        assert len(eng.store.get_execution("u", eid)["tasks"][2]["outputs"]["result"]) <= len(RESULT)    # no mesh stored
        assert "mesh" not in eng.store.get_execution("u", eid)["tasks"][2]["outputs"]["result"]
    finally:
        eng.stop()


def test_stress_over_the_limit_and_a_broken_drawing_are_failures_not_passes(world, fea, tmp_path):
    eng = make_engine(world, tmp_path)
    try:
        d = get_template("part_study_v1")
        d["tasks"][0]["params"]["broken_pdf"] = True
        eid = eng.submit("u", d, inputs=study_inputs(limit=50), requirements=STRESS_REQS)
        wait(eng, eid)
        v = {r["id"]: r["status"] for r in eng.validation("u", eid)["requirements"]}
        assert v["R-STRESS"] == "FAIL" and v["R-DWG-PDF"] == "FAIL" and v["R-STEP"] == "PASS" and v["R-EQ"] == "PASS"
        assert eng.validation("u", eid)["validated"] is False
    finally:
        eng.stop()


def test_tools_missing_blocks_the_review_but_the_files_are_still_checked(world, tmp_path):
    eng = make_engine(world, tmp_path)                    # real availability(): gmsh and ccx are not installed here
    try:
        eid = eng.submit("u", get_template("part_study_v1"), inputs=study_inputs(), requirements=STRESS_REQS)
        ex = wait(eng, eid)
        s = {t["id"]: t for t in ex["tasks"]}
        assert ex["status"] == "failed" and s["stress"]["error"]["code"] == "TOOLS_MISSING"
        assert s["files"]["state"] == "completed" and s["verify"]["state"] == "blocked" and s["review"]["state"] == "blocked"
        v = {r["id"]: r["status"] for r in eng.validation("u", eid)["requirements"]}
        assert v["R-STRESS"] == "UNKNOWN" and v["R-DWG-PDF"] == "PASS"                      # never a pass for what did not run
    finally:
        eng.stop()


def test_change_only_the_stress_limit_reuses_the_generated_part_and_does_not_charge_again(world, fea, tmp_path):
    eng = make_engine(world, tmp_path)
    try:
        eid = eng.submit("u", get_template("part_study_v1"), inputs=study_inputs(150), requirements=STRESS_REQS)
        wait(eng, eid)
        eng.store.cancel("u", eid)
        plan = eng.impact("u", eid, {"checks": study_inputs(50)["checks"]}, "r2")
        assert [t["id"] for t in plan["reuse"]] == ["generate", "files", "stress"] and plan["rerunSpendsCredits"] == []
        new = eng.rerun("u", eid, {"checks": study_inputs(50)["checks"]}, revision="r2")
        ex = wait(eng, new)
        assert len(fea.calls) == 1                                                            # the solver did not run again either
        assert {r["id"]: r["status"] for r in eng.validation("u", new)["requirements"]}["R-STRESS"] == "FAIL"
        assert eng.impact("u", new, {"description": "a longer bracket"}, "r3")["rerunSpendsCredits"] == ["CAD_GENERATE"]
    finally:
        eng.stop()


# ------------------------------------------------------------------ heavy tasks run one at a time
def test_per_type_cap_limits_the_solver_but_not_other_work(tmp_path):
    reg = Registry()
    now, peak, lock = {"heavy": 0, "light": 0}, {"heavy": 0, "light": 0}, threading.Lock()

    def worker(kind):
        def fn(c):
            with lock:
                now[kind] += 1; peak[kind] = max(peak[kind], now[kind])
            time.sleep(0.25)
            with lock:
                now[kind] -= 1
            return TaskResult()
        return fn
    reg.register("HEAVY", worker("heavy"), max_concurrent=1)
    reg.register("LIGHT", worker("light"))
    eng = Engine(Store(str(tmp_path / "c.db")), reg, max_workers=4, poll_seconds=0.02)
    eng.start()
    try:
        d = {"id": "c", "tasks": [{"id": f"h{i}", "type": "HEAVY"} for i in range(3)] + [{"id": f"l{i}", "type": "LIGHT"} for i in range(3)]}
        eid = eng.submit("u", d)
        t0 = time.time()
        wait(eng, eid, ("completed", "failed"))
        assert peak["heavy"] == 1 and peak["light"] >= 2 and time.time() - t0 >= 0.7         # three heavy tasks in turn
    finally:
        eng.stop()


# ------------------------------------------------------------------ CAD_GENERATE (the real adapter, a fake generator)
class FakeGenerator:
    def __init__(self, world, result): self.world, self.result, self.seen = world, result, {}
    output_dir = None
    def generate_from_text(self, desc, **kw): self.seen = {"desc": desc, **kw}; return self.result


def test_generate_validates_formats_before_charging(world):
    g = FakeGenerator(world, {"success": True})
    for bad in (["exe"], "pdf", [], [1]):
        with pytest.raises(TaskFailure) as e:
            make_cad_generate(g)(ctx({"description": "a bracket", "formats": bad}))
        assert e.value.code == "BAD_PARAMS"
    with pytest.raises(TaskFailure) as e:
        make_cad_generate(g)(ctx({"description": "a bracket", "api_key": "sk-secret"}))
    assert e.value.code == "BAD_PARAMS" and world.db.charged == []


def test_generate_charges_once_passes_formats_and_keeps_output_small(world):
    res = {"success": True, "job_id": "j1", "parameters": {"w": 1}, "step_file": "a.step", "pdf_file": "a.pdf", "huge": "x" * 200_000}
    g = FakeGenerator(world, res)
    r = make_cad_generate(g)(ctx({"description": "a bracket", "formats": ["step", "pdf", "step"]}))
    assert world.db.charged == ["u"] and g.seen["formats"] == ["step", "pdf"] and g.seen["api_key"] is None and g.seen["user_id"] == "u"
    assert "huge" not in r.outputs["result"] and r.outputs["result"]["pdf_file"] == "a.pdf"


def test_failed_generation_is_refunded_and_says_so(world):
    world.db.jobs["j2"] = {"state": "failed"}
    g = FakeGenerator(world, {"success": False, "job_id": "j2", "error": "could not build"})
    with pytest.raises(TaskFailure) as e:
        make_cad_generate(g)(ctx({"description": "a bracket"}))
    assert e.value.code == "GENERATION_FAILED" and "not charged" in e.value.message
    assert world.db.refunded == [("u", "pool")] and world.db.states == [("j2", "refunded")]


def test_no_credits_means_no_generation(world):
    world.db.has_credit = False
    g = FakeGenerator(world, {"success": True})
    with pytest.raises(TaskFailure) as e:
        make_cad_generate(g)(ctx({"description": "a bracket"}))
    assert e.value.code == "INSUFFICIENT_CREDITS" and g.seen == {}
