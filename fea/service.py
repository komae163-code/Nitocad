"""
One entry point per analysis: validate -> mesh -> solve (-> optimize) -> a JSON-ready result.

The result always states what was run (element type, solver versions) and carries the checks that
passed or failed. A failed solve raises; it is never turned into a partial result.
"""
from __future__ import annotations

from typing import Any, Callable

from . import calculix as cx
from . import topology as topo
from .cancel import CancelToken
from .errors import FEAInputError, IntegrationUnavailable, SolverFailure
from .mesh import gmsh_version, preprocess_step
from .model import (
    MeshData, material_from_request, positive_number, record, validate_nonzero_loads, validate_regions,
)

RESULT_VERSION = "1"
STRESS_NOTE = (
    "Peak stress is read at mesh nodes. Stress at supports and at point-like or very small loaded areas is a numerical "
    "singularity that keeps rising as the mesh is refined, so judge stress away from those regions."
)
SCOPE_NOTE = (
    "Linear-elastic, small-displacement, single-part static analysis with isotropic material. It does not include contact, "
    "plasticity, buckling, fatigue, thermal or dynamic effects. It is an engineering aid and not a certified calculation."
)


def availability() -> dict[str, Any]:
    versions: dict[str, str] = {}
    missing: list[str] = []
    try:
        versions["gmsh"] = gmsh_version()
    except IntegrationUnavailable:
        missing.append("gmsh")
    try:
        ccx = cx.resolve_ccx()
        versions["CalculiX"] = cx.calculix_version(ccx)
    except IntegrationUnavailable:
        missing.append("CalculiX (ccx)")
    return {"available": not missing, "missing": missing, "versions": versions}


def _mesh_options(request: dict[str, Any]) -> dict[str, Any]:
    mesh = request.get("mesh") or {}
    mesh = record(mesh, "mesh")
    order = mesh.get("elementOrder", 2)
    if order not in (1, 2) or isinstance(order, bool):
        raise FEAInputError("mesh.elementOrder must be 1 or 2.")
    size = positive_number(mesh["sizeMm"], "mesh.sizeMm") / 1000.0 if mesh.get("sizeMm") is not None else None
    feature = positive_number(mesh["minFeatureMm"], "mesh.minFeatureMm") / 1000.0 if mesh.get("minFeatureMm") is not None else None
    return {"element_order": order, "mesh_size_m": size, "min_feature_m": feature}


def _regions(request: dict[str, Any]):
    supports = [record(s, "support") for s in request["supports"]]
    load_regions = [record(record(l, "load")["region"], "load.region") for l in request["loads"]]
    return supports, load_regions


def _check_scale(mesh: MeshData, request: dict[str, Any]) -> dict[str, Any] | None:
    expected = request.get("expectedMaxExtentMm")
    if expected is None:
        return None
    expected_mm = positive_number(expected, "expectedMaxExtentMm")
    b = mesh.bounds_m
    actual_mm = max(abs(b[3 + a] - b[a]) for a in range(3)) * 1000.0
    ok = abs(actual_mm - expected_mm) <= 0.05 * expected_mm
    if not ok:
        raise SolverFailure("SOLVER_GEOMETRY_SCALE_INVALID",
                            f"The STEP file's largest extent is {actual_mm:.4g} mm but {expected_mm:.4g} mm was expected: the file's units are probably not what you think.")
    return {"id": "scale", "title": "Model size matches what you expected", "status": "pass",
            "detail": f"Largest extent {actual_mm:.4g} mm (expected {expected_mm:.4g} mm)."}


def _bbox_mm(mesh: MeshData) -> dict[str, list[float]]:
    b = mesh.bounds_m
    return {"minMm": [b[a] * 1000.0 for a in range(3)], "maxMm": [b[3 + a] * 1000.0 for a in range(3)]}


def _prepare(step_bytes: bytes, request: dict[str, Any]):
    validate_regions(request)
    validate_nonzero_loads(request)
    material = material_from_request(request)
    forces = cx.loads_from_request(request)
    supports, load_regions = _regions(request)
    mesh, gmsh_release = preprocess_step(step_bytes, supports, load_regions, **_mesh_options(request))
    return material, forces, mesh, gmsh_release


def run_static(step_bytes: bytes, request: dict[str, Any], *, cancel: CancelToken | None = None,
               progress: Callable[[str], None] | None = None, solve_timeout_s: float = cx.DEFAULT_SOLVE_TIMEOUT_SECONDS) -> dict[str, Any]:
    say = progress or (lambda _m: None)
    token = cancel or CancelToken()
    say("Checking the request")
    ccx = cx.resolve_ccx()
    ccx_release = cx.calculix_version(ccx)
    say("Meshing the part")
    material, forces, mesh, gmsh_release = _prepare(step_bytes, request)
    token.check()
    checks: list[dict[str, Any]] = []
    scale = _check_scale(mesh, request)
    if scale:
        checks.append(scale)
    say(f"Solving ({len(mesh.tetrahedra):,} elements)")
    solved = cx.solve(mesh, material, forces, executable=ccx, cancel=token, timeout_seconds=solve_timeout_s)
    checks.append({"id": "equilibrium", "title": "Reactions balance the applied load", "status": "pass",
                   "detail": f"Relative imbalance {solved.force_balance_relative_error:.2e} (limit {cx.FORCE_BALANCE_LIMIT:.0e})."})
    warnings = list(material.notes)
    if mesh.order == 1:
        warnings.append("First-order tetrahedra are stiff and under-predict stress. Use second-order elements (mesh.elementOrder 2) for stress.")
    warnings.append(STRESS_NOTE)
    volume = sum(mesh.volumes.values())
    summary: dict[str, Any] = {
        "maxDisplacementMm": solved.maximum_displacement * 1000.0,
        "maxVonMisesMpa": solved.maximum_von_mises / 1e6,
        "complianceJ": solved.compliance,
        "meshVolumeMm3": volume * 1e9,
        "massKg": volume * material.density_kg_m3,
        "elements": len(mesh.tetrahedra), "nodes": len(mesh.nodes),
        "elementType": "C3D4" if mesh.order == 1 else "C3D10",
        "material": material.name,
    }
    if material.yield_strength_pa:
        summary["yieldStrengthMpa"] = material.yield_strength_pa / 1e6
        summary["yieldRatio"] = solved.maximum_von_mises / material.yield_strength_pa
        summary["yieldNote"] = "Peak von Mises divided by yield. Above 1.0 the linear result no longer holds there. See the stress note."
    return {
        "kind": "staticResult", "resultVersion": RESULT_VERSION, "summary": summary, "checks": checks, "warnings": warnings,
        "scope": SCOPE_NOTE, "bounds": _bbox_mm(mesh), "forces": cx.force_metrics(solved),
        "mesh": cx.surface_result(mesh, solved), "units": {"mesh": "m", "displacement": "m", "vonMisesStress": "Pa"},
        "versions": {"gmsh": gmsh_release, "CalculiX": ccx_release},
    }


def run_topology(step_bytes: bytes, request: dict[str, Any], *, cancel: CancelToken | None = None,
                 progress: Callable[[str], None] | None = None, solve_timeout_s: float = cx.DEFAULT_SOLVE_TIMEOUT_SECONDS) -> dict[str, Any]:
    say = progress or (lambda _m: None)
    token = cancel or CancelToken()
    say("Checking the request")
    formulation = topo.validate_formulation(request)
    ccx = cx.resolve_ccx()
    ccx_release = cx.calculix_version(ccx)
    opts = dict(request.get("mesh") or {})
    opts["elementOrder"] = 1                       # BESO runs on first-order tetrahedra
    request = {**request, "mesh": opts}
    say("Meshing the part")
    material, forces, mesh, gmsh_release = _prepare(step_bytes, request)
    scale = _check_scale(mesh, request)
    result = topo.run_beso(mesh, material, forces, formulation, executable=ccx, cancel=token, progress=say, solve_timeout_s=solve_timeout_s)
    result["checks"] = ([scale] if scale else []) + [{
        "id": "equilibrium", "title": "Reactions balanced the load in every analysis", "status": "pass",
        "detail": f"Largest relative imbalance {result['metrics']['forceBalanceMaximumRelativeError']:.2e}."}]
    result["warnings"] = [*material.notes, *result.get("warnings", []),
                          "Topology results are a concept layout from first-order elements. Re-analyse and redesign the shape in CAD before relying on it.",
                          SCOPE_NOTE]
    result["resultVersion"] = RESULT_VERSION
    result["bounds"] = _bbox_mm(mesh)
    result["units"] = {"mesh": "m"}
    result["versions"] = {"gmsh": gmsh_release, "CalculiX": ccx_release, "BESO": topo.BESO_VERSION}
    return result
