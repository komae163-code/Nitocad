"""
Tests for the FEA / topology pack (fea/, fea_api.py).

What runs here: everything except real gmsh meshing and the real CalculiX binary, neither of which is installed
in CI. A test-double solver (tests/fea_reference_ccx.py, an independent small FE code) stands in for `ccx`, so the
real wrapper (deck writer, runner, FRD/DAT parsers, equilibrium check, BESO loop) is exercised end to end and the
physics is compared with beam theory. Tests marked `needs_gmsh` / `needs_ccx` run the real tools when present.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):           # tests/ has no __init__.py: import siblings and the project root by path
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import math
import shutil

import numpy as np
import pytest

pytest.importorskip("scipy")

from fea import calculix as cx
from fea import mesh as fm
from fea import topology as topo
from fea.cancel import CancelToken
from fea.errors import FEAInputError, SolverCancelled, SolverFailure, SolverTimeout
from fea.model import MaterialSI, material_from_request

from fea_helpers import box_mesh, reference_ccx

STEEL = MaterialSI(210e9, 0.30, 7850.0, 235e6, "S235 steel")


# ---------------------------------------------------------------- pure helpers

def test_tet10_order_matches_calculix_edges():
    # build a tet in gmsh order, convert, and check each mid-node sits on the edge CalculiX names
    corners = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], float)
    gmsh_edges = [(0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1)]      # gmsh positions 4..9
    pts = list(corners) + [(corners[a] + corners[b]) / 2 for a, b in gmsh_edges]
    conv = fm.gmsh_tet10_to_ccx(range(10))
    ccx_edges = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]       # C3D10 positions 4..9
    for pos, (a, b) in zip(range(4, 10), ccx_edges):
        assert np.allclose(pts[conv[pos]], (corners[a] + corners[b]) / 2)
    with pytest.raises(SolverFailure):
        fm.gmsh_tet10_to_ccx(range(4))


def test_consistent_face_weights():
    nodes = {1: (0, 0, 0), 2: (1, 0, 0), 3: (0, 1, 0), 4: (1, 1, 0), 5: (.5, 0, 0), 6: (.5, .5, 0), 7: (0, .5, 0)}
    w3 = fm.consistent_face_weights([(1, 2, 3), (2, 4, 3)], nodes)
    assert math.isclose(sum(w3.values()), 1.0)
    assert math.isclose(w3[2], 2 / 6) and math.isclose(w3[1], 1 / 6)        # shared corner gets two triangle shares
    w6 = fm.consistent_face_weights([(1, 2, 3, 5, 6, 7)], nodes)
    assert set(w6) == {5, 6, 7} and all(math.isclose(v, 1 / 3) for v in w6.values())  # corners carry nothing
    with pytest.raises(SolverFailure):
        fm.consistent_face_weights([(1, 2, 3, 4)], nodes)


def test_selectors_are_deterministic_and_strict():
    surf = [
        fm.SurfaceInfo(1, "planar", (0, 0, .5), (0,) * 6, 1.0, None, ""),
        fm.SurfaceInfo(2, "planar", (1, 0, .5), (0,) * 6, 1.0, None, ""),
        fm.SurfaceInfo(3, "planar", (.5, 0, 0), (0,) * 6, 2.0, None, "top"),
    ]
    sel = lambda **k: fm.select_surfaces({"selector": k}, surf)  # noqa: E731
    assert sel(strategy="minXPlanar") == (1,) and sel(strategy="maxXPlanar") == (2,)
    assert sel(strategy="largestPlanar") == (3,)
    assert sel(strategy="nearestToPoint", point=[0.9, 0, 0.5]) == (2,)
    assert sel(strategy="centroidInBox", min=[-.1, -1, -1], max=[.1, 1, 1]) == (1,)
    assert sel(strategy="namedInterface", interfaceName="top") == (3,)
    assert fm.select_surfaces({"surfaceTags": [2, 1]}, surf) == (1, 2)
    for bad in ({"surfaceTags": [9]}, {"selector": {"strategy": "centroidInBox", "min": [5, 5, 5], "max": [6, 6, 6]}},
                {"selector": {"strategy": "cylindricalBore"}}):
        with pytest.raises(SolverFailure):
            fm.select_surfaces(bad, surf)


def test_material_lookup_and_validation():
    m = material_from_request({"material": {"name": "6061-T6"}})
    assert math.isclose(m.elastic_modulus_pa, 68.9e9) and math.isclose(m.yield_strength_pa, 276e6) and m.poisson_ratio == 0.33
    assert any("family" in n for n in material_from_request({"material": {"name": "steel"}}).notes)
    assert material_from_request({"material": {"name": "6061", "elasticModulusPa": 1e9}}).elastic_modulus_pa == 1e9
    for bad in ({"name": "unobtainium"}, {"elasticModulusPa": 1e9}, {"elasticModulusPa": 1e9, "poissonRatio": 0.6, "densityKgPerM3": 1}):
        with pytest.raises(FEAInputError):
            material_from_request({"material": bad})


def test_deck_c3d4_and_c3d10_and_summed_loads():
    for order, etype in ((1, "C3D4"), (2, "C3D10")):
        mesh = box_mesh(1, .1, .1, 2, 1, 1, order=order)
        deck = cx.write_deck(mesh, STEEL, [(0, 0, -100.0)])
        assert f"*ELEMENT,TYPE={etype}" in deck and "*CLOAD" in deck and "SUPPORT,1,3,0" in deck
        z = [float(l.split(",")[2]) for l in deck.split("*CLOAD")[1].split("*NODE FILE")[0].strip().splitlines()]
        assert math.isclose(sum(z), -100.0, rel_tol=1e-9)
    mesh = box_mesh(1, .1, .1, 2, 1, 1)
    with pytest.raises(FEAInputError):
        cx.write_deck(mesh, STEEL, [(0, 0, 0.0)])
    with pytest.raises(FEAInputError):
        cx.write_deck(mesh, STEEL, [(1, 0, 0), (1, 0, 0)])          # wrong number of loads
    m2 = box_mesh(1, .1, .1, 2, 1, 1, order=2)
    with pytest.raises(FEAInputError):
        cx.write_deck(m2, STEEL, [(0, 0, -1.0)], active_elements=set(list(m2.tetrahedra)[:3]))   # void needs order 1


def test_frd_and_dat_parsers_reject_bad_output():
    frd = " -4  DISP        4    1\n -1         1 1.00000E-03-2.00000E-03 0.00000E+00\n -3\n -4  STRESS      6    1\n -1         1 1.0E+06 0.0E+00 0.0E+00 0.0E+00 0.0E+00 0.0E+00\n -3\n"
    d, s = cx.parse_frd(frd, {1})
    # the deck is in mm / MPa, so FRD values come back in mm and MPa and the parser converts them to m and Pa
    assert d[1] == (1e-6, -2e-6, 0.0) and math.isclose(s[1], 1e12)          # negative number run onto the previous field
    with pytest.raises(SolverFailure):
        cx.parse_frd(frd, {1, 2})                                          # node 2 missing
    with pytest.raises(SolverFailure):
        cx.parse_frd(frd.replace("         1 1.0E+06", "         9 1.0E+06"), {1})   # unknown node
    with pytest.raises(SolverFailure):
        cx.parse_frd(frd.replace("1.00000E-03", "NaN"), {1})
    dat = " forces (fx,fy,fz) for set SUPPORT and time  0.1E+01\n\n         1  1.0E+00 2.0E+00 3.0E+00\n\n"
    assert cx.parse_dat_reactions(dat, {1}) == {1: (1.0, 2.0, 3.0)}
    with pytest.raises(SolverFailure):
        cx.parse_dat_reactions(dat, {1, 2})


def test_force_balance_limit():
    assert cx.validate_force_balance((0, 0, -100), (0, 0, 100), 100) == 0
    with pytest.raises(SolverFailure, match="within 1"):
        cx.validate_force_balance((0, 0, -100), (0, 0, 90), 100)


def test_strain_energy_matches_uniform_strain():
    mesh = box_mesh(1, 1, 1, 1, 1, 1)
    eps = 1e-4                                                              # uniaxial strain in x, all else free: u = (eps*x, 0, 0)
    disp = {n: (eps * p[0], 0.0, 0.0) for n, p in mesh.nodes.items()}
    e, nu = STEEL.elastic_modulus_pa, STEEL.poisson_ratio
    lam, mu = e * nu / ((1 + nu) * (1 - 2 * nu)), e / (2 * (1 + nu))
    expected = 0.5 * (lam + 2 * mu) * eps ** 2 * 1.0                        # volume 1 m^3
    total = sum(cx.element_strain_energies(mesh, disp, STEEL).values())
    assert math.isclose(total, expected, rel_tol=1e-9)
    void = cx.element_strain_energies(mesh, disp, STEEL, active_elements=set())
    assert math.isclose(sum(void.values()), expected * 1e-6, rel_tol=1e-9)


def test_orientation_flip_keeps_c3d10_edges_consistent():
    nodes = [str(i) for i in range(1, 11)]
    flipped = cx.flip_element_orientation(nodes)
    # flipping twice returns the original, and the edge nodes follow their corners
    assert cx.flip_element_orientation(flipped) == nodes
    assert flipped[:4] == ["2", "1", "3", "4"] and flipped[4] == "5" and flipped[9] == "10"
    assert cx.flip_element_orientation(["1", "2", "3", "4"]) == ["2", "1", "3", "4"]


# ---------------------------------------------------------------- end to end with the test-double solver

L, H, W, P = 1.0, 0.1, 0.1, 1000.0
BEAM = (210e9, P * L ** 3 / (3 * 210e9 * (W * H ** 3 / 12)))               # (E, tip deflection by beam theory)


@pytest.mark.parametrize("order,low,high", [(2, 0.94, 1.06), (1, 0.2, 0.8)])
def test_cantilever_matches_beam_theory(tmp_path, order, low, high):
    mesh = box_mesh(L, H, W, 10, 2, 2, order=order)
    solved = cx.solve(mesh, STEEL, [(0, -P, 0)], executable=reference_ccx(tmp_path))
    assert solved.force_balance_relative_error < 1e-4      # the solver prints 6-7 digits; the wrapper's own limit is 1e-2
    assert math.isclose(solved.reaction_force[1], P, rel_tol=1e-4)
    # beam theory tip deflection: second-order lands within a few %; first-order tetrahedra are far too stiff in bending
    ratio = solved.maximum_displacement / BEAM[1]
    assert low < ratio < high, ratio
    assert solved.compliance > 0 and solved.maximum_von_mises > 0
    if order == 1:
        assert len(solved.element_strain_energy) == len(mesh.tetrahedra)


def test_second_order_is_closer_to_beam_theory_than_first(tmp_path):
    ccx = reference_ccx(tmp_path)
    d1 = cx.solve(box_mesh(L, H, W, 10, 2, 2, order=1), STEEL, [(0, -P, 0)], executable=ccx).maximum_displacement
    d2 = cx.solve(box_mesh(L, H, W, 10, 2, 2, order=2), STEEL, [(0, -P, 0)], executable=ccx).maximum_displacement
    assert abs(d2 - BEAM[1]) < abs(d1 - BEAM[1])


def test_runner_failure_modes(tmp_path, monkeypatch):
    ccx = reference_ccx(tmp_path)
    mesh = box_mesh(L, H, W, 4, 1, 1)
    with pytest.raises(SolverFailure) as e:
        cx.solve(mesh, STEEL, [(0, -P, 0)], executable=reference_ccx(tmp_path, "fail"))
    assert e.value.code == "SOLVER_EXECUTION_FAILED"
    with pytest.raises(SolverFailure) as e:
        cx.solve(mesh, STEEL, [(0, -P, 0)], executable=reference_ccx(tmp_path, "skipdat"))
    assert e.value.code == "SOLVER_OUTPUT_INCOMPLETE"
    token = CancelToken()
    token.cancel()
    with pytest.raises(SolverCancelled):
        cx.solve(mesh, STEEL, [(0, -P, 0)], executable=ccx, cancel=token)


def test_inverted_element_is_flipped_and_rerun(tmp_path):
    # one tetrahedron has negative volume; the double rejects it like ccx does, the wrapper must flip it and run again
    for order in (1, 2):
        mesh = box_mesh(L, H, W, 4, 1, 1, order=order, invert_first=True)
        solved = cx.solve(mesh, STEEL, [(0, -P, 0)], executable=reference_ccx(tmp_path))
        assert solved.force_balance_relative_error < 1e-4
        assert math.isclose(solved.maximum_displacement / cx.solve(box_mesh(L, H, W, 4, 1, 1, order=order), STEEL, [(0, -P, 0)],
                            executable=reference_ccx(tmp_path)).maximum_displacement, 1.0, rel_tol=1e-6)


def test_timeout(tmp_path):
    slow = tmp_path / "slow"
    slow.write_text("#!/bin/sh\nsleep 5\n")
    slow.chmod(0o755)
    with pytest.raises(SolverTimeout):
        cx.solve(box_mesh(L, H, W, 2, 1, 1), STEEL, [(0, -P, 0)], executable=str(slow), timeout_seconds=0.5)


def test_missing_ccx_is_reported(monkeypatch):
    monkeypatch.delenv("NITOCAD_CCX", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    from fea.errors import IntegrationUnavailable
    with pytest.raises(IntegrationUnavailable):
        cx.resolve_ccx()


# ---------------------------------------------------------------- BESO

def test_beso_validation():
    ok = {"objective": {"objective": "minimizeCompliance"}, "constraints": [{"constraint": "volumeFraction", "value": 0.5}],
          "config": {"maxIterations": 10}}
    assert topo.validate_formulation(ok)[3] == 0.5
    for patch in ({"constraints": [{"constraint": "maxStress", "value": 1}]},
                  {"constraints": [{"constraint": "volumeFraction", "value": 1.5}]},
                  {"constraints": [{"constraint": "bogus", "value": 1}]},
                  {"config": {"maxIterations": 0}}, {"config": {"maxIterations": 1000}},
                  {"objective": {"objective": "minimizeMass"}}):
        with pytest.raises(FEAInputError):
            topo.validate_formulation({**ok, **patch})


def test_beso_reduces_volume_and_keeps_supports_and_loads(tmp_path):
    mesh = box_mesh(1.0, .2, .1, 8, 2, 1, order=1)
    formulation = topo.validate_formulation({
        "objective": {"objective": "minimizeCompliance"}, "constraints": [{"constraint": "volumeFraction", "value": 0.6}],
        "config": {"maxIterations": 12}})
    steps = []
    out = topo.run_beso(mesh, STEEL, [(0, -2000.0, 0)], formulation, executable=reference_ccx(tmp_path), progress=steps.append)
    m = out["metrics"]
    assert 0.55 < m["volumeFraction"] <= 0.62
    assert m["finalMassKg"] < m["baselineMassKg"]
    assert m["finalComplianceJ"] > m["baselineComplianceJ"]            # less material is never stiffer
    assert m["forceBalanceMaximumRelativeError"] < 1e-4
    assert out["iterationHistory"] and steps[0].startswith("Baseline")
    # the optimized surface contains every node on the support face (protected elements stay)
    xs = [p[0] for p in out["optimizedMesh"]["positions"]]
    assert min(xs) < 1e-9 and max(xs) > 1.0 - 1e-9


def test_beso_is_deterministic(tmp_path):
    f = topo.validate_formulation({"objective": {"objective": "minimizeCompliance"},
                                   "constraints": [{"constraint": "volumeFraction", "value": 0.7}], "config": {"maxIterations": 4}})
    ccx = reference_ccx(tmp_path)
    runs = [topo.run_beso(box_mesh(1.0, .2, .1, 6, 2, 1), STEEL, [(0, -1000.0, 0)], f, executable=ccx)["iterationHistory"] for _ in range(2)]
    assert runs[0] == runs[1]


def test_beso_refuses_second_order_and_honours_cancel(tmp_path):
    f = topo.validate_formulation({"objective": {"objective": "minimizeCompliance"},
                                   "constraints": [{"constraint": "volumeFraction", "value": 0.7}], "config": {"maxIterations": 3}})
    with pytest.raises(FEAInputError):
        topo.run_beso(box_mesh(1, .2, .1, 4, 1, 1, order=2), STEEL, [(0, -1.0, 0)], f, executable=reference_ccx(tmp_path))
    token = CancelToken()
    token.cancel()
    with pytest.raises(SolverCancelled):
        topo.run_beso(box_mesh(1, .2, .1, 4, 1, 1), STEEL, [(0, -1.0, 0)], f, executable=reference_ccx(tmp_path), cancel=token)


# ---------------------------------------------------------------- real tools, when installed

@pytest.mark.skipif(not (shutil.which("ccx") and fm.importlib.util.find_spec("gmsh")), reason="needs gmsh and CalculiX")
def test_real_tools_cantilever(tmp_path):  # pragma: no cover - runs only where the tools exist
    import cadquery as cq
    from fea import service
    step = tmp_path / "b.step"
    cq.exporters.export(cq.Workplane("XY").box(1000, 100, 100, centered=(False, True, True)), str(step))
    body = {"material": {"name": "S235 steel"},
            "supports": [{"selector": {"strategy": "minXPlanar"}}],
            "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1000.0}}],
            "mesh": {"elementOrder": 2, "sizeMm": 25}, "expectedMaxExtentMm": 1000}
    out = service.run_static(step.read_bytes(), body)
    ratio = out["summary"]["maxDisplacementMm"] / (BEAM[1] * 1000)
    assert 0.9 < ratio < 1.1


def test_deck_is_written_in_mm_n_mpa_and_results_come_back_in_si():
    # Regression: CalculiX 2.21 rejected valid tets with "nonpositive jacobian" when the deck was in metres (found with the
    # real solver). The deck must be mm / N / MPa / t per mm3, and the parsers must convert back to m and Pa.
    mesh = box_mesh(1, .1, .1, 2, 1, 1, order=2)
    deck = cx.write_deck(mesh, STEEL, [(0, -1000.0, 0)])
    lines = deck.splitlines()
    written = {}
    for l in lines[lines.index("*NODE") + 1:]:
        if l.startswith("*"):
            break
        f = l.split(",")
        written[int(f[0])] = [float(v) for v in f[1:]]
    assert all(math.isclose(written[n][a], mesh.nodes[n][a] * 1000.0, abs_tol=1e-9) for n in mesh.nodes for a in range(3))   # mm
    elastic = float(lines[lines.index("*ELASTIC") + 1].split(",")[0])
    assert math.isclose(elastic, 210e3)                                   # MPa
    density = float(lines[lines.index("*DENSITY") + 1])
    assert math.isclose(density, 7850.0e-12)                              # tonne per mm3
    cload = lines[lines.index("*CLOAD") + 1:lines.index("*NODE FILE,OUTPUT=3D")]
    assert math.isclose(sum(float(l.split(",")[2]) for l in cload if l.split(",")[1] == "2"), -1000.0, rel_tol=1e-9)   # loads stay in N
    frd = " -4  DISP        4    1\n -1         1 1.00000E+00 0.00000E+00 0.00000E+00\n -3\n -4  STRESS      6    1\n -1         1 1.0E+00 0.0E+00 0.0E+00 0.0E+00 0.0E+00 0.0E+00\n -3\n"
    d, s = cx.parse_frd(frd, {1})
    assert d[1] == (1e-3, 0.0, 0.0) and math.isclose(s[1], 1e6)            # 1 mm -> 0.001 m, 1 MPa -> 1e6 Pa
