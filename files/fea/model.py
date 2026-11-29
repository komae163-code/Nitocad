"""
Data shapes and request validation shared by the FEA pack.

Units: everything inside this package is SI (metres, newtons, pascals, kilograms). gmsh is told to
convert the STEP file to metres on import, so a CadQuery part in millimetres arrives in metres.
The API converts the person's units (mm, MPa, kN) on the way in and out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .errors import FEAInputError

Vec3 = tuple[float, float, float]

MAX_NODES = 120_000
MAX_ELEMENTS = 350_000
MAX_SURFACE_TRIANGLES = 300_000
MAX_REGIONS = 32

# Typical Poisson's ratio by material key (materials.py has no ratio). Handbook values: confirm per datasheet.
POISSON_BY_KEY = {
    "6061-T6": 0.33, "7075-T6": 0.33,
    "S235 steel": 0.30, "C45 steel": 0.30, "4140 steel": 0.29,
    "304 stainless": 0.29, "316 stainless": 0.29,
    "cast iron": 0.26, "Ti-6Al-4V": 0.34, "brass": 0.34, "copper": 0.34,
    "PLA": 0.36, "ABS": 0.35, "PETG": 0.38, "nylon": 0.39, "POM": 0.35,
    "polycarbonate": 0.37, "acrylic": 0.37,
}
POISSON_BY_CATEGORY = {"metal": 0.30, "polymer": 0.38, "wood": 0.30}


@dataclass(frozen=True)
class MaterialSI:
    elastic_modulus_pa: float
    poisson_ratio: float
    density_kg_m3: float
    yield_strength_pa: float | None = None
    name: str = "custom"
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SurfaceInfo:
    tag: int
    surface_type: str            # planar | cylindrical | other
    centroid: Vec3               # metres
    bounds: tuple[float, float, float, float, float, float]
    area: float
    radius: float | None
    name: str


@dataclass(frozen=True)
class MeshData:
    """A tetrahedral mesh ready for CalculiX. `order` is 1 (C3D4) or 2 (C3D10).

    nodes            id -> (x, y, z) in metres. Only nodes used by an element are kept.
    tetrahedra       id -> the 4 CORNER node ids (also used for volumes, adjacency, BESO).
    tet10            id -> the 10 node ids in CalculiX C3D10 order (empty for order 1).
    load_weights     one dict per load region: node id -> share of that load (sums to 1), built from the
                     loaded surface triangles (area-weighted, and consistent for quadratic faces).
    """
    order: int
    nodes: dict[int, Vec3]
    tetrahedra: dict[int, tuple[int, int, int, int]]
    tet10: dict[int, tuple[int, ...]]
    surface_triangles: tuple[tuple[int, int, int], ...]
    support_nodes: frozenset[int]
    load_weights: tuple[dict[int, float], ...]
    volumes: dict[int, float]
    adjacency: dict[int, tuple[int, ...]]
    protected_elements: frozenset[int]
    element_incidence: dict[int, tuple[int, ...]]
    bounds_m: tuple[float, float, float, float, float, float]
    resolved_surface_tags: tuple[tuple[int, ...], ...] = ()

    @property
    def load_nodes(self) -> tuple[frozenset[int], ...]:
        return tuple(frozenset(w) for w in self.load_weights)


@dataclass(frozen=True)
class SolveResult:
    displacements: dict[int, Vec3]
    von_mises: dict[int, float]
    reactions: dict[int, Vec3]
    applied_force: Vec3
    applied_force_norm_sum: float
    reaction_force: Vec3
    force_balance_relative_error: float
    maximum_displacement: float
    maximum_von_mises: float
    compliance: float
    element_strain_energy: dict[int, float] = field(default_factory=dict)


# ------------------------------------------------------------------ validation helpers

def finite_number(value: Any, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise FEAInputError(f"{name} must be a number.")
    result = float(value)
    if not math.isfinite(result):
        raise FEAInputError(f"{name} must be finite.")
    return result


def positive_number(value: Any, name: str) -> float:
    result = finite_number(value, name)
    if result <= 0:
        raise FEAInputError(f"{name} must be positive.")
    return result


def record(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise FEAInputError(f"{name} must be an object.")
    return value


def nonempty_list(value: Any, name: str, maximum: int = MAX_REGIONS) -> list[Any]:
    if not isinstance(value, list) or not value or len(value) > maximum:
        raise FEAInputError(f"{name} must be a non-empty list of at most {maximum} items.")
    return value


FORCE_UNITS = {"N": 1.0, "kN": 1000.0}
AXIS_STRATEGIES = {
    "minXPlanar": (0, False), "maxXPlanar": (0, True),
    "minYPlanar": (1, False), "maxYPlanar": (1, True),
    "minZPlanar": (2, False), "maxZPlanar": (2, True),
}
SELECTOR_STRATEGIES = {
    *AXIS_STRATEGIES, "largestPlanar", "cylindricalBore", "nearestToPoint",
    "outerRadialRegion", "namedInterface", "centroidInBox",
}


def validate_selector(selector: Any, name: str) -> dict[str, Any]:
    sel = record(selector, name)
    strategy = sel.get("strategy")
    if strategy not in SELECTOR_STRATEGIES:
        raise FEAInputError(f"{name}.strategy must be one of {sorted(SELECTOR_STRATEGIES)}.")
    if strategy == "nearestToPoint":
        point = sel.get("point")
        if not (isinstance(point, list) and len(point) == 3):
            raise FEAInputError(f"{name}.point must be [x, y, z] in metres.")
        for i, c in enumerate(point):
            finite_number(c, f"{name}.point[{i}]")
    if strategy == "namedInterface":
        if not (isinstance(sel.get("interfaceName"), str) and sel["interfaceName"].strip()):
            raise FEAInputError(f"{name}.interfaceName is required.")
    if strategy == "centroidInBox":
        for key in ("min", "max"):
            v = sel.get(key)
            if not (isinstance(v, list) and len(v) == 3):
                raise FEAInputError(f"{name}.{key} must be [x, y, z] in metres.")
            for i, c in enumerate(v):
                finite_number(c, f"{name}.{key}[{i}]")
        if any(sel["min"][i] > sel["max"][i] for i in range(3)):
            raise FEAInputError(f"{name}.min must not exceed {name}.max on any axis.")
    return sel


def _validate_region(region: dict[str, Any], name: str) -> None:
    tags = region.get("surfaceTags")
    if tags is not None:
        if not (isinstance(tags, list) and tags and len(tags) <= 1000
                and all(isinstance(t, int) and not isinstance(t, bool) and t > 0 for t in tags)):
            raise FEAInputError(f"{name}.surfaceTags must be a non-empty list of positive integers.")
    else:
        validate_selector(region.get("selector"), f"{name}.selector")


def validate_regions(request: dict[str, Any]) -> None:
    """supports: [region, ...]   loads: [{"region": region, "force": {...}}, ...]
    A region is {"selector": {...}} or {"surfaceTags": [gmsh surface numbers]}."""
    for i, item in enumerate(nonempty_list(request.get("supports"), "supports")):
        _validate_region(record(item, f"supports[{i}]"), f"supports[{i}]")
    for i, item in enumerate(nonempty_list(request.get("loads"), "loads")):
        rec = record(item, f"loads[{i}]")
        _validate_region(record(rec.get("region"), f"loads[{i}].region"), f"loads[{i}].region")


def force_vector(load: Any, name: str) -> Vec3:
    rec = record(load, name)
    vec = record(rec.get("force"), f"{name}.force")
    scale = FORCE_UNITS.get(vec.get("unit", "N"))
    if scale is None:
        raise FEAInputError(f"{name}.force.unit must be N or kN.")
    return tuple(finite_number(vec.get(axis, 0.0), f"{name}.force.{axis}") * scale for axis in "xyz")  # type: ignore[return-value]


def validate_nonzero_loads(request: dict[str, Any]) -> None:
    total = 0.0
    for i, load in enumerate(nonempty_list(request.get("loads"), "loads")):
        total += math.sqrt(sum(c * c for c in force_vector(load, f"loads[{i}]")))
    if total <= 0:
        raise FEAInputError("At least one load must have a nonzero force.")


def material_from_request(request: dict[str, Any]) -> MaterialSI:
    """Accepts {"name": "6061-T6"} (from materials.py) or explicit SI numbers; explicit numbers win."""
    mat = record(request.get("material"), "material")
    notes: list[str] = []
    name = "custom"
    e = mat.get("elasticModulusPa")
    nu = mat.get("poissonRatio")
    rho = mat.get("densityKgPerM3")
    sy = mat.get("yieldStrengthPa")
    lookup_name = mat.get("name")
    if lookup_name is not None:
        import materials as _materials  # NitoCAD's own handbook table
        found = _materials.lookup(str(lookup_name))
        if found is None:
            raise FEAInputError(f"Unknown material '{lookup_name}'. Give explicit elasticModulusPa, poissonRatio and densityKgPerM3.")
        name = found.key
        if e is None and found.e_gpa is not None:
            e = found.e_gpa * 1e9
        if rho is None:
            rho = found.density_g_cm3 * 1000.0
        if nu is None:
            nu = POISSON_BY_KEY.get(found.key, POISSON_BY_CATEGORY.get(found.category, 0.3))
        if sy is None and found.yield_mpa is not None:
            sy = found.yield_mpa * 1e6
        if found.generic:
            notes.append(f"'{lookup_name}' is a family name; analysis assumes {found.key}.")
        if found.category == "polymer":
            notes.append("Polymers are treated as linear isotropic here. Printed parts are weaker across layers and creep; treat results as indicative.")
        if found.category == "wood":
            notes.append("Wood is anisotropic; an isotropic model is only indicative.")
        if found.note:
            notes.append(found.note)
    if e is None or nu is None or rho is None:
        raise FEAInputError("material needs a known name, or elasticModulusPa, poissonRatio and densityKgPerM3.")
    e = positive_number(e, "material.elasticModulusPa")
    nu = finite_number(nu, "material.poissonRatio")
    rho = positive_number(rho, "material.densityKgPerM3")
    if not -1.0 < nu < 0.5:
        raise FEAInputError("material.poissonRatio must be strictly between -1 and 0.5.")
    if sy is not None:
        sy = positive_number(sy, "material.yieldStrengthPa")
    return MaterialSI(e, nu, rho, sy, name, tuple(notes))
