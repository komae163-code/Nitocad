"""TOPOLOGY_OPT (solver stubbed, formulation checked by your real fea.topology) and ASSEMBLY_PACKAGE (your real package_assembly)."""
import hashlib
import json
import os
import sys
import types
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import TaskContext, TaskFailure  # noqa: E402
from automation.builtins import make_assembly_package, make_topology_opt, package_root  # noqa: E402
from automation.packaging import PackageTooLarge, zip_directory  # noqa: E402

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n"
STEP = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
DXF = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"


class FakeDB:
    def __init__(self): self.owners = {}
    def find_job_owner(self, name): return self.owners.get(name)


@pytest.fixture
def world(tmp_path, monkeypatch):
    db = FakeDB()
    settings = types.SimpleNamespace(FEA_MAX_STEP_BYTES=10 ** 6, FEA_SOLVE_TIMEOUT_SECONDS=30, FEA_MAX_CONCURRENT=1)
    monkeypatch.setitem(sys.modules, "db", db)
    monkeypatch.setitem(sys.modules, "config", types.SimpleNamespace(settings=settings))
    gen = types.SimpleNamespace(output_dir=tmp_path / "out")
    gen.output_dir.mkdir()
    return types.SimpleNamespace(db=db, gen=gen, tmp=tmp_path)


def put(w, name, data, owner="u"):
    (w.gen.output_dir / name).write_bytes(data)
    w.db.owners[name] = owner
    return str(w.gen.output_dir / name)


def ctx(params, task="pkg", execution="e1", owner="u", cancelled=lambda: False):
    return TaskContext(execution, task, owner, "X", params, {}, {}, "r1", 1, cancelled)


PARTS = [{"name": "plate", "part_type": "plate", "parameters": {"w": 10}, "material": "6061-T6"}, {"name": "pin", "part_type": "pin", "parameters": {}, "material": "steel"}]


# ------------------------------------------------------------------ ASSEMBLY_PACKAGE
def package(w, artifacts, requested, **over):
    p = {"name": "demo", "parts": PARTS, "params": {"w": 10}, "artifacts": artifacts, "requested": requested, "requirement": "R-PKG", "volumes": {"plate": 1e-5, "pin": 1e-6}}
    p.update(over)
    return make_assembly_package(w.gen)(ctx(p))


def test_complete_package_passes_and_lists_real_files_with_hashes(world):
    pdf, step = put(world, "a.pdf", PDF), put(world, "a.step", STEP)
    r = package(world, [step, pdf], ["a.pdf", "a.step"])
    out = r.outputs["package"]
    assert out["overall"] == "PASS" and out["missing"] == [] and r.evidence[0]["status"] == "PASS"
    assert r.evidence[0]["detail"]["measured"]["overall"] == "PASS" and r.evidence[0]["detail"]["method"] == "assembly_package"
    root = package_root(world.gen) / out["dir"]
    listed = {f["path"]: f for f in out["files"]}
    assert listed["Drawings/a.pdf"]["sha256"] == hashlib.sha256(PDF).hexdigest() and (root / "manifest.json").is_file()
    assert {"CAD/a.step", "BOM/bom.csv", "Parameters/params.json", "Validation/validation_report.json"} <= set(listed)


def test_a_requested_file_that_was_not_delivered_is_a_failure(world):
    r = package(world, [put(world, "a.pdf", PDF)], ["a.pdf", "b.pdf"])
    assert r.outputs["package"]["overall"] == "FAIL" and r.outputs["package"]["missing"] == ["b.pdf"]
    assert r.evidence[0]["status"] == "FAIL" and "requested:b.pdf" in r.evidence[0]["detail"]["not_passing"]


def test_something_the_packager_cannot_check_is_unknown_never_a_pass(world):
    r = package(world, [put(world, "a.pdf", PDF), put(world, "a.dxf", DXF)], ["a.pdf", "a.dxf"])          # no structural DXF check exists
    assert r.outputs["package"]["overall"] == "INCOMPLETE" and r.evidence[0]["status"] == "UNKNOWN"
    assert "file:a.dxf" in r.evidence[0]["detail"]["not_passing"]


def test_a_cut_off_file_fails_the_package(world):
    r = package(world, [put(world, "a.step", STEP[:-30])], ["a.step"])
    assert r.outputs["package"]["overall"] == "FAIL" and r.evidence[0]["status"] == "FAIL"


def test_a_retry_starts_clean_and_never_mixes_attempts(world):
    put(world, "a.pdf", PDF)
    package(world, [str(world.gen.output_dir / "a.pdf")], ["a.pdf"])
    stale = package_root(world.gen) / "e1_pkg" / "Drawings" / "stale.pdf"
    stale.write_bytes(b"old")
    r = package(world, [str(world.gen.output_dir / "a.pdf")], ["a.pdf"])
    assert not stale.exists() and "Drawings/stale.pdf" not in {f["path"] for f in r.outputs["package"]["files"]}


def test_someone_elses_artifact_and_bad_params_are_refused(world):
    other = put(world, "theirs.pdf", PDF, owner="someone-else")
    with pytest.raises(TaskFailure) as e:
        package(world, [other], [])
    assert e.value.code == "NOT_YOUR_FILE" and not (package_root(world.gen) / "e1_pkg").exists()
    for over in ({"name": ""}, {"parts": []}, {"parts": ["x"]}, {"artifacts": "a.pdf"}, {"requested": [1]}):
        with pytest.raises(TaskFailure) as e:
            make_assembly_package(world.gen)(ctx({"name": "demo", "parts": PARTS, "artifacts": [], "requested": [], **over}))
        assert e.value.code == "BAD_PARAMS"


def test_packages_of_different_runs_do_not_collide(world):
    pdf = put(world, "a.pdf", PDF)
    a = make_assembly_package(world.gen)(ctx({"name": "n", "parts": PARTS, "artifacts": [pdf]}, execution="eA"))
    b = make_assembly_package(world.gen)(ctx({"name": "n", "parts": PARTS, "artifacts": [pdf]}, execution="eB"))
    assert a.outputs["package"]["dir"] != b.outputs["package"]["dir"]


def test_zip_contains_the_package_and_respects_limits(world, tmp_path):
    r = package(world, [put(world, "a.pdf", PDF)], ["a.pdf"])
    root = package_root(world.gen) / r.outputs["package"]["dir"]
    with zipfile.ZipFile(__import__("io").BytesIO(zip_directory(root))) as z:
        names = set(z.namelist())
        assert "manifest.json" in names and "Drawings/a.pdf" in names and json.loads(z.read("manifest.json"))["assembly"] == "demo"
    with pytest.raises(PackageTooLarge):
        zip_directory(root, max_bytes=10)
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    if hasattr(os, "symlink"):
        os.symlink(outside, root / "link.txt")
        with zipfile.ZipFile(__import__("io").BytesIO(zip_directory(root))) as z:
            assert "link.txt" not in z.namelist()


# ------------------------------------------------------------------ TOPOLOGY_OPT
GOOD = {"material": {"name": "6061-T6"}, "supports": [{"selector": {"strategy": "minXPlanar"}}],
        "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1000}}],
        "objective": {"objective": "minimizeCompliance"}, "constraints": [{"constraint": "volumeFraction", "value": 0.4}], "config": {"maxIterations": 30}}
RESULT = {"kind": "topologyResult", "resultVersion": 1, "metrics": {"converged": True, "volumeFraction": 0.39, "constraint": 0.97, "finalMassKg": 0.8},
          "checks": [{"id": "equilibrium", "status": "pass"}], "warnings": ["concept layout"], "bounds": {}, "versions": {"BESO": "1"}, "units": {},
          "iterationHistory": [{"iteration": i} for i in range(45)], "baselineMesh": {"positions": [0.0] * 100_000}, "optimizedMesh": {"positions": [0.0] * 100_000}}


@pytest.fixture
def topo(world, monkeypatch):
    from fea import service
    monkeypatch.setattr(service, "availability", lambda: {"available": True, "missing": [], "versions": {}})
    calls = []
    monkeypatch.setattr(service, "run_topology", lambda step, payload, *, cancel, solve_timeout_s: (calls.append(payload), RESULT)[1])
    return types.SimpleNamespace(world=world, calls=calls)


def test_topology_keeps_the_metrics_and_drops_the_meshes(topo):
    w = topo.world
    r = make_topology_opt(w.gen)(ctx({**GOOD, "step_file": put(w, "p.step", STEP)}))
    res = r.outputs["result"]
    assert "baselineMesh" not in res and "optimizedMesh" not in res and res["metrics"]["volumeFraction"] == 0.39
    assert len(res["iterationHistory"]) == 20 and res["iterations"] == 45 and res["iterationHistory"][-1] == {"iteration": 44}
    assert topo.calls[0]["objective"] == {"objective": "minimizeCompliance"} and "step_file" not in topo.calls[0]


def test_topology_formulation_mistakes_fail_before_the_queue_or_the_file(topo):
    w = topo.world
    path = put(w, "p.step", STEP)
    for over, frag in (({"objective": {"objective": "maximizeFun"}}, "objective"), ({"constraints": [{"constraint": "volumeFraction", "value": 3}]}, "cannot exceed 1"),
                       ({"constraints": [{"constraint": "maxStress", "value": 1}]}, "Minimize-compliance needs"), ({"config": {"maxIterations": 999}}, "maxIterations")):
        with pytest.raises(TaskFailure) as e:
            make_topology_opt(w.gen)(ctx({**GOOD, **over, "step_file": path}))
        assert e.value.code == "BAD_PARAMS" and frag in e.value.message
    for missing in ("objective", "constraints", "material"):
        with pytest.raises(TaskFailure) as e:
            make_topology_opt(w.gen)(ctx({**{k: v for k, v in GOOD.items() if k != missing}, "step_file": path}))
        assert e.value.code == "BAD_PARAMS"
    assert topo.calls == []


def test_topology_without_tools_fails_clearly_and_uses_only_your_files(world):
    path = put(world, "p.step", STEP)
    with pytest.raises(TaskFailure) as e:
        make_topology_opt(world.gen)(ctx({**GOOD, "step_file": path}))
    assert e.value.code == "TOOLS_MISSING"
    other = put(world, "t.step", STEP, owner="someone-else")


def test_topology_refuses_someone_elses_part(topo):
    other = put(topo.world, "t.step", STEP, owner="someone-else")
    with pytest.raises(TaskFailure) as e:
        make_topology_opt(topo.world.gen)(ctx({**GOOD, "step_file": other}))
    assert e.value.code == "NOT_YOUR_FILE" and topo.calls == []


def test_topology_solver_errors_map_like_the_stress_step(topo, monkeypatch):
    from fea import service
    from fea.errors import SolverFailure, SolverTimeout
    path = put(topo.world, "p.step", STEP)
    for exc, code in ((SolverTimeout("SOLVER_TIMEOUT", "slow"), "SOLVER_TIMEOUT"), (SolverFailure("BESO_RESULT_INVALID", "bad"), "SOLVER_FAILED")):
        def boom(*a, **k): raise exc
        monkeypatch.setattr(service, "run_topology", boom)
        with pytest.raises(TaskFailure) as e:
            make_topology_opt(topo.world.gen)(ctx({**GOOD, "step_file": path}))
        assert e.value.code == code


def test_heavy_and_documented(world):
    from automation import Registry
    from automation.builtins import register_builtins
    r = register_builtins(Registry(), generator=world.gen)
    cat = {c["type"]: c for c in r.catalogue()}
    assert cat["TOPOLOGY_OPT"]["heavy"] and cat["FEA_STATIC"]["heavy"] and not cat["ASSEMBLY_PACKAGE"]["heavy"] and cat["CAD_GENERATE"]["spendsCredits"]
    assert all(cat[t]["summary"] for t in cat) and "volumeFraction" in cat["TOPOLOGY_OPT"]["outputs"]
