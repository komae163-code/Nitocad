#!/usr/bin/env python3
"""
Run this ON YOUR SERVER (where gmsh, CalculiX and CadQuery are installed) after applying the packs, from the project root:

    python scripts/verify_real_tools.py

It checks the things that could not be checked while the packs were built, because the build environment had none of those tools:
  1. gmsh and CalculiX are installed and report versions.
  2. A real 1 m steel cantilever (STEP made by CadQuery) goes through the real FEA pipeline and its tip deflection is compared with
     beam theory (pass: within 10 % for second-order elements).
  3. A topology run on a small part completes and removes material.
  4. Every board in the enclosure library builds one valid solid for the case and one for the lid.
  5. The shipping crate template builds one valid solid of exactly the checked outer size.
Exit code 0 only if everything passed. Nothing here writes to your database or calls any paid service.
"""
from __future__ import annotations

import math
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
results: list[tuple[str, bool, str]] = []


def check(name: str):
    def deco(fn):
        t0 = time.time()
        try:
            detail = fn() or ""
            results.append((name, True, f"{detail} ({time.time() - t0:.1f}s)".strip()))
        except Exception as error:  # noqa: BLE001
            results.append((name, False, f"{type(error).__name__}: {error}"))
            traceback.print_exc(limit=2)
        return fn
    return deco


@check("1. gmsh and CalculiX are installed")
def _tools():
    from fea import service
    status = service.availability()
    assert status["available"], f"missing: {status['missing']}"
    return f"gmsh {status['versions']['gmsh']}, CalculiX {status['versions']['CalculiX']}"


def _cantilever_step(directory: Path, l=1000.0, w=100.0, h=100.0) -> bytes:
    import cadquery as cq
    path = directory / "beam.step"
    cq.exporters.export(cq.Workplane("XY").box(l, w, h, centered=(False, True, True)), str(path))
    return path.read_bytes()


@check("2. cantilever deflection matches beam theory (second-order, within 10 %)")
def _beam():
    from fea import service
    with tempfile.TemporaryDirectory() as d:
        step = _cantilever_step(Path(d))
    request = {"material": {"name": "S235 steel"}, "supports": [{"selector": {"strategy": "minXPlanar"}}],
               "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1000.0, "unit": "N"}}],
               "mesh": {"elementOrder": 2, "sizeMm": 25}, "expectedMaxExtentMm": 1000}
    out = service.run_static(step, request)
    e, inertia = 210e9, 0.1 * 0.1 ** 3 / 12                 # S235 as in materials.py: confirm the table value below
    import materials
    e = materials.lookup("S235 steel").e_gpa * 1e9
    theory_mm = 1000.0 * 1.0 ** 3 / (3 * e * inertia) * 1000.0
    got = out["summary"]["maxDisplacementMm"]
    ratio = got / theory_mm
    assert 0.9 < ratio < 1.1, f"deflection {got:.4f} mm against beam theory {theory_mm:.4f} mm (ratio {ratio:.3f})"
    assert all(c["status"] == "pass" for c in out["checks"]), out["checks"]
    return f"{got:.4f} mm against {theory_mm:.4f} mm (ratio {ratio:.3f}), {out['summary']['elements']} elements"


@check("3. topology optimization completes and removes material")
def _topology():
    from fea import service
    with tempfile.TemporaryDirectory() as d:
        step = _cantilever_step(Path(d), 200.0, 40.0, 30.0)
    request = {"material": {"name": "S235 steel"}, "supports": [{"selector": {"strategy": "minXPlanar"}}],
               "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -500.0, "unit": "N"}}],
               "mesh": {"elementOrder": 1, "sizeMm": 8}, "objective": {"objective": "minimizeCompliance"},
               "constraints": [{"constraint": "volumeFraction", "value": 0.6}], "config": {"maxIterations": 8, "unit": "mm"}}
    out = service.run_topology(step, request)
    m = out["metrics"]
    assert m["finalMassKg"] < m["baselineMassKg"], m
    return f"kept {m['volumeFraction'] * 100:.0f} % in {m['analysisCount']} analyses"


@check("4. every enclosure board builds a valid case and lid")
def _boards():
    from cad_templates import TEMPLATES
    from enclosure.boards import list_boards
    gen, n = TEMPLATES["enclosure"], 0
    for b in list_boards():
        for part in ("case", "lid"):
            solids = gen({"board": b["id"], "part": part, "ports": "all", "vent_walls": ["N", "lid"]}).solids().vals()
            assert len(solids) == 1 and solids[0].isValid(), f"{b['id']} {part}: {len(solids)} solids"
            n += 1
    return f"{n} solids"


@check("5. shipping crate is one valid solid of exactly the checked size")
def _crate():
    from cad_templates import TEMPLATES
    from shipping.crate import build_crate
    from shipping.footprint import Triplet
    for l, w, h, kg in ((1130, 530, 1170, 52), (2000, 1500, 1800, 2000), (6000, 2500, 2400, 14000)):
        wp = TEMPLATES["shipping_crate"]({"machine_length_mm": l, "machine_width_mm": w, "machine_height_mm": h, "mass_kg": kg})
        solids = wp.solids().vals()
        assert len(solids) == 1 and solids[0].isValid()
        c, bb = build_crate(Triplet(l, w, h), kg), wp.val().BoundingBox()
        assert all(math.isclose(a, b, abs_tol=0.05) for a, b in ((bb.xlen, c.outer.length_mm), (bb.ylen, c.outer.width_mm), (bb.zlen, c.outer.height_mm)))
    return "3 crates"


print()
width = max(len(n) for n, _, _ in results)
for name, ok, detail in results:
    print(f"{'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {detail}")
failed = [n for n, ok, _ in results if not ok]
print("\nAll checks passed." if not failed else f"\n{len(failed)} check(s) failed. Send me this output and I will fix what it shows.")
sys.exit(1 if failed else 0)
