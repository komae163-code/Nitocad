"""
Bounded, deterministic BESO topology optimization driven by real CalculiX analyses.

Ported from BeaverFlow Lite's solver/beso/run_topology.py (MIT, (c) 2026 Shawn L. Kiser), same algorithm:
  * every baseline and post-update analysis is a CalculiX run (no surrogate model),
  * hard-kill BESO: elements are active or replaced by a very soft "void" material (1e-6 of the stiffness),
  * a fixed 5 % per-iteration evolution rate, a neighbour (or physical-radius) filter on the sensitivities,
  * the elements touching supports and loads are never removed,
  * it stops when the design is feasible and stable, or at max_iterations (then `converged` is False).

It is a concept-design tool: it shows where material can go. It does not output a manufacturable part,
and first-order tetrahedra are used (so stresses are indicative, not for sign-off).
"""
from __future__ import annotations

import math
from typing import Any, Callable, Sequence

from .calculix import resolve_ccx, solve
from .cancel import CancelToken
from .errors import FEAInputError, SolverFailure
from .model import MaterialSI, MeshData, SolveResult, Vec3, positive_number, record
from .mesh import exterior_triangles

BESO_VERSION = "nitocad-beso-1 (port of repository-beso-1)"
EVOLUTION_RATE = 0.05
CHANGE_TOLERANCE = 0.005
STABLE_ITERATIONS = 2
MAX_FILTER_NEIGHBOR_PAIRS = 2_000_000
LENGTH_UNITS = {"m": 1.0, "cm": 0.01, "mm": 0.001}
STRESS_UNITS = {None: 1.0, "Pa": 1.0, "MPa": 1.0e6, "GPa": 1.0e9}


def validate_formulation(request: dict[str, Any]):
    """-> (objective, constraints, max_iterations, target_volume_fraction, filter_radius_m)"""
    objective = record(request.get("objective"), "objective").get("objective")
    if objective not in {"minimizeCompliance", "minimizeMass"}:
        raise FEAInputError("objective.objective must be minimizeCompliance or minimizeMass.")
    raw = request.get("constraints")
    if not isinstance(raw, list) or not raw:
        raise FEAInputError("At least one constraint is required.")
    constraints = [record(v, f"constraints[{i}]") for i, v in enumerate(raw)]
    kinds = {c.get("constraint") for c in constraints}
    unknown = kinds - {"volumeFraction", "complianceRatio", "maxDisplacement", "maxStress"}
    if unknown:
        raise FEAInputError(f"Unsupported constraint(s): {sorted(map(str, unknown))}.")
    if objective == "minimizeCompliance" and "volumeFraction" not in kinds:
        raise FEAInputError("Minimize-compliance needs a volumeFraction constraint.")
    if objective == "minimizeMass" and not kinds & {"complianceRatio", "maxDisplacement", "maxStress"}:
        raise FEAInputError("Minimize-mass needs a complianceRatio, maxDisplacement or maxStress constraint.")
    for i, c in enumerate(constraints):
        value = positive_number(c.get("value"), f"constraints[{i}].value")
        if c.get("constraint") == "volumeFraction" and value > 1:
            raise FEAInputError("A volume fraction cannot exceed 1.")
    config = record(request.get("config"), "config")
    iterations = config.get("maxIterations")
    if not isinstance(iterations, int) or isinstance(iterations, bool) or not 1 <= iterations <= 200:
        raise FEAInputError("config.maxIterations must be an integer from 1 through 200.")
    targets = [float(c["value"]) for c in constraints if c.get("constraint") == "volumeFraction"]
    if config.get("targetVolumeFraction") is not None:
        t = positive_number(config["targetVolumeFraction"], "config.targetVolumeFraction")
        if t > 1:
            raise FEAInputError("config.targetVolumeFraction cannot exceed 1.")
        targets.append(t)
    target = min(targets) if targets else 0.5
    radius = None
    if config.get("minimumFeatureSize") is not None:
        feature = positive_number(config["minimumFeatureSize"], "config.minimumFeatureSize")
        scale = LENGTH_UNITS.get(config.get("unit", "m"))
        if scale is None:
            raise FEAInputError("config.unit must be m, cm or mm.")
        radius = feature * scale
    return str(objective), constraints, iterations, target, radius


def _limit(constraint: dict[str, Any]) -> float:
    value = float(constraint["value"])
    kind = constraint.get("constraint")
    unit = constraint.get("unit")
    if kind == "maxDisplacement":
        scale = {None: 1.0, **LENGTH_UNITS}.get(unit)
    elif kind == "maxStress":
        scale = STRESS_UNITS.get(unit)
    else:
        scale = 1.0
    if scale is None:
        raise FEAInputError(f"Unsupported unit '{unit}' for a {kind} constraint.")
    return value * scale


def constraint_utilization(objective: str, constraints: list[dict[str, Any]], solved: SolveResult,
                           baseline: SolveResult, volume_fraction: float) -> float:
    """Largest used-fraction of the relevant constraints (<= 1 means feasible)."""
    values: list[float] = []
    for c in constraints:
        kind, limit = c.get("constraint"), _limit(c)
        if objective == "minimizeCompliance" and kind != "volumeFraction":
            continue
        if objective == "minimizeMass" and kind == "volumeFraction":
            continue
        if kind == "volumeFraction":
            values.append(volume_fraction / limit)
        elif kind == "complianceRatio":
            values.append((solved.compliance / max(baseline.compliance, 1.0e-30)) / limit)
        elif kind == "maxDisplacement":
            values.append(solved.maximum_displacement / limit)
        elif kind == "maxStress":
            values.append(solved.maximum_von_mises / limit)
    if not values or not all(math.isfinite(v) and v >= 0 for v in values):
        raise SolverFailure("BESO_CONSTRAINT_INVALID", "BESO produced an invalid constraint utilization.")
    return max(values)


def sensitivity_neighborhoods(mesh: MeshData, radius_m: float | None) -> dict[int, tuple[tuple[int, float], ...]]:
    if radius_m is None:
        return {e: tuple((n, 1.0) for n in (*mesh.adjacency[e], e)) for e in mesh.tetrahedra}
    centroids = {e: tuple(sum(mesh.nodes[n][a] for n in conn) / 4.0 for a in range(3)) for e, conn in mesh.tetrahedra.items()}
    buckets: dict[tuple[int, int, int], list[int]] = {}
    for e, p in centroids.items():
        buckets.setdefault(tuple(math.floor(c / radius_m) for c in p), []).append(e)  # type: ignore[arg-type]
    out: dict[int, tuple[tuple[int, float], ...]] = {}
    pairs = 0
    for e in sorted(mesh.tetrahedra):
        p = centroids[e]
        cell = tuple(math.floor(c / radius_m) for c in p)
        found: list[tuple[int, float]] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for cand in buckets.get((cell[0] + dx, cell[1] + dy, cell[2] + dz), ()):
                        dist = math.dist(p, centroids[cand])
                        if dist < radius_m:
                            pairs += 1
                            if pairs > MAX_FILTER_NEIGHBOR_PAIRS:
                                raise FEAInputError("config.minimumFeatureSize creates too many filter neighbourhoods; use a larger value.")
                            found.append((cand, radius_m - dist))
        out[e] = tuple(sorted(found))
    return out


def filtered_sensitivities(mesh: MeshData, solved: SolveResult, active: set[int], previous: dict[int, float] | None,
                           neighborhoods: dict[int, tuple[tuple[int, float], ...]]) -> dict[int, float]:
    raw = {e: solved.element_strain_energy[e] / mesh.volumes[e] for e in active}
    filtered: dict[int, float] = {}
    for e in sorted(mesh.tetrahedra):
        available: list[tuple[float, float]] = []
        for neighbor, weight in neighborhoods[e]:
            if neighbor in raw:
                available.append((raw[neighbor], weight))
            elif e not in raw and neighbor != e and previous is not None and neighbor in previous:
                available.append((previous[neighbor], weight))
        if not available:
            filtered[e] = previous.get(e, 0.0) if previous else 0.0
        else:
            current = sum(v * w for v, w in available) / sum(w for _, w in available)
            filtered[e] = current if previous is None else 0.5 * current + 0.5 * previous.get(e, current)
    return filtered


def choose_active_elements(mesh: MeshData, sensitivity: dict[int, float], target_fraction: float) -> set[int]:
    target_volume = target_fraction * sum(mesh.volumes.values())
    chosen = set(mesh.protected_elements)
    volume = sum(mesh.volumes[e] for e in chosen)
    for e in sorted((e for e in mesh.tetrahedra if e not in chosen), key=lambda e: (-sensitivity[e], e)):
        if volume >= target_volume:
            break
        if volume + mesh.volumes[e] <= target_volume or not chosen:
            chosen.add(e)
            volume += mesh.volumes[e]
    return chosen


def active_volume_fraction(mesh: MeshData, active: set[int]) -> float:
    return sum(mesh.volumes[e] for e in active) / sum(mesh.volumes.values())


def optimized_mesh(mesh: MeshData, active: set[int]) -> dict[str, Any]:
    triangles = exterior_triangles(mesh.tetrahedra, active)
    if not triangles:
        raise SolverFailure("BESO_RESULT_INVALID", "The remaining elements have no exterior boundary.")
    nodes = sorted({n for t in triangles for n in t})
    index = {n: i for i, n in enumerate(nodes)}
    density = [sum(1.0 if e in active else 0.0 for e in mesh.element_incidence[n]) / len(mesh.element_incidence[n]) for n in nodes]
    return {"positions": [list(mesh.nodes[n]) for n in nodes], "triangles": [[index[n] for n in t] for t in triangles],
            "fields": {"density": density}}


def baseline_mesh(mesh: MeshData) -> dict[str, Any]:
    nodes = sorted({n for t in mesh.surface_triangles for n in t})
    index = {n: i for i, n in enumerate(nodes)}
    return {"positions": [list(mesh.nodes[n]) for n in nodes], "triangles": [[index[n] for n in t] for t in mesh.surface_triangles]}


def run_beso(mesh: MeshData, material: MaterialSI, forces: Sequence[Vec3], formulation: tuple, *,
             executable: str | None = None, cancel: CancelToken | None = None,
             progress: Callable[[str], None] | None = None, solve_timeout_s: float = 300.0) -> dict[str, Any]:
    if mesh.order != 1:
        raise FEAInputError("Topology optimization runs on first-order elements (set element_order to 1).")
    objective_kind, constraints, max_iterations, target_fraction, radius = formulation
    token = cancel or CancelToken()
    say = progress or (lambda _m: None)
    neighborhoods = sensitivity_neighborhoods(mesh, radius)
    ccx = executable or resolve_ccx()
    all_elements = set(mesh.tetrahedra)
    say("Baseline analysis (all material)")
    baseline = solve(mesh, material, forces, active_elements=all_elements, executable=ccx, cancel=token, timeout_seconds=solve_timeout_s)
    active = set(all_elements)
    history_prev: dict[int, float] | None = None
    histories: list[dict[str, Any]] = []
    stable = 0
    converged = False
    balance_max = baseline.force_balance_relative_error
    final = baseline
    current_constraint = constraint_utilization(objective_kind, constraints, baseline, baseline, 1.0) if objective_kind == "minimizeMass" else math.inf
    last_feasible = set(active) if objective_kind == "minimizeMass" and current_constraint <= 1.0 else None
    settling = False
    protected_fraction = active_volume_fraction(mesh, set(mesh.protected_elements))
    for iteration in range(1, max_iterations + 1):
        token.check()
        history_prev = filtered_sensitivities(mesh, final, active, history_prev, neighborhoods)
        if objective_kind == "minimizeCompliance":
            desired = max(target_fraction, 1.0 - EVOLUTION_RATE * iteration)
            next_active = choose_active_elements(mesh, history_prev, desired)
        elif settling and last_feasible is not None:
            next_active = set(last_feasible)
        elif current_constraint > 1.0:
            if last_feasible is None:
                next_active = set(active)
            else:
                next_active = set(last_feasible)
                settling = True
        else:
            last_feasible = set(active)
            desired = max(protected_fraction, active_volume_fraction(mesh, active) - EVOLUTION_RATE)
            next_active = choose_active_elements(mesh, history_prev, desired)
            if next_active == active:
                removable = sorted(active.difference(mesh.protected_elements), key=lambda e: (history_prev[e], e))
                if removable:
                    next_active = set(active)
                    next_active.remove(removable[0])
                else:
                    settling = True
        change = len(active.symmetric_difference(next_active)) / len(all_elements)
        active = next_active
        say(f"Iteration {iteration} of up to {max_iterations}")
        final = solve(mesh, material, forces, active_elements=active, executable=ccx, cancel=token, timeout_seconds=solve_timeout_s)
        balance_max = max(balance_max, final.force_balance_relative_error)
        fraction = active_volume_fraction(mesh, active)
        constraint = constraint_utilization(objective_kind, constraints, final, baseline, fraction)
        mass = material.density_kg_m3 * sum(mesh.volumes[e] for e in active)
        histories.append({
            "activeElementCount": len(active), "analysisIndex": iteration + 1, "change": change, "constraint": constraint,
            "iteration": iteration, "objective": final.compliance if objective_kind == "minimizeCompliance" else mass,
            "volumeFraction": fraction,
        })
        current_constraint = constraint
        if objective_kind == "minimizeMass":
            stable = stable + 1 if settling and constraint <= 1.0 and change <= CHANGE_TOLERANCE else 0
        else:
            stable = stable + 1 if constraint <= 1.0 and change <= CHANGE_TOLERANCE else 0
        if stable >= STABLE_ITERATIONS:
            converged = True
            break
    if not histories:
        raise SolverFailure("BESO_RESULT_INVALID", "BESO completed no post-update analysis.")
    last = histories[-1]
    metrics = {
        "analysisCount": 1 + len(histories), "baselineComplianceJ": baseline.compliance, "constraint": last["constraint"],
        "converged": converged, "finalComplianceJ": final.compliance, "forceBalanceMaximumRelativeError": balance_max,
        "objective": last["objective"], "volumeFraction": last["volumeFraction"],
        "finalMassKg": material.density_kg_m3 * sum(mesh.volumes[e] for e in active),
        "baselineMassKg": material.density_kg_m3 * sum(mesh.volumes.values()),
    }
    warnings = []
    if not converged:
        warnings.append("The optimization stopped at the iteration limit before it settled. Treat the shape as a work in progress, or allow more iterations.")
    if last["constraint"] > 1.0:
        warnings.append("The final design does not satisfy every constraint.")
    return {
        "kind": "topologyResult", "baselineMesh": baseline_mesh(mesh), "optimizedMesh": optimized_mesh(mesh, active),
        "iterationHistory": histories, "metrics": metrics, "warnings": warnings,
    }
