"""
STEP -> tetrahedral mesh (gmsh) -> MeshData for CalculiX.

Ported from BeaverFlow Lite's solver/shared/mesh.py (MIT, (c) 2026 Shawn L. Kiser) and extended:
  * second-order tetrahedra (C3D10) as well as first-order (C3D4),
  * loads spread over the loaded SURFACE TRIANGLES by area (consistent nodal forces), not equally per node,
  * a `centroidInBox` selector, since CadQuery parts have no stable face ids,
  * the gmsh -> CalculiX C3D10 node-order conversion (gmsh swaps the last two mid-edge nodes).

Everything that does not need the gmsh module is a plain function and is unit-tested without it.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import math
import pathlib
import tempfile
import logging
import threading
from typing import Any, Iterable, Sequence

from .errors import FEAInputError, IntegrationUnavailable, SolverFailure
from .model import (
    AXIS_STRATEGIES, MAX_ELEMENTS, MAX_NODES, MAX_SURFACE_TRIANGLES, MeshData, SurfaceInfo,
    record,
)

_MIN_VOLUME = 1.0e-24
_GMSH_LOCK = threading.Lock()   # gmsh keeps global state: one meshing run at a time per process


# ------------------------------------------------------------------ gmsh access

def _import_gmsh() -> Any:
    """The gmsh module, or IntegrationUnavailable saying which of the two things is wrong: not installed, or installed but unable to load.
    The second is the usual one on a slim server image: the pip wheel is there but a system library it loads at import (libGLU.so.1 and a few
    X11 ones) is not, and the import then fails with an OSError that must not be reported as 'not installed'."""
    try:
        return importlib.import_module("gmsh")
    except ModuleNotFoundError as error:
        raise IntegrationUnavailable("The gmsh Python module is not installed.") from error
    except Exception as error:  # noqa: BLE001
        why = str(error).strip().splitlines()[0][:160] if str(error).strip() else type(error).__name__
        raise IntegrationUnavailable(f"The gmsh Python module is installed but cannot start: {why}. "
                                     "The server image is missing a system library it needs (libglu1-mesa, libxcursor1, libxft2, libxinerama1, libfontconfig1).") from error


def gmsh_version() -> str:
    try:
        version = importlib.metadata.version("gmsh")
    except importlib.metadata.PackageNotFoundError:
        return str(getattr(_import_gmsh(), "__version__", "installed-version-unknown"))
    _import_gmsh()                                    # a package that is listed but cannot load must not look available
    return version


def _gmsh_module() -> Any:
    return _import_gmsh()


def decode_step(data: bytes) -> bytes:
    if not data or b"ISO-10303-21" not in data[:4096].upper():
        raise FEAInputError("The geometry is not an ISO-10303-21 STEP file.")
    return data


# ------------------------------------------------------------------ pure mesh helpers

def tetrahedron_volume(points: Sequence[Sequence[float]]) -> float:
    a, b, c, d = points
    ab = [b[i] - a[i] for i in range(3)]
    ac = [c[i] - a[i] for i in range(3)]
    ad = [d[i] - a[i] for i in range(3)]
    cross = (ac[1] * ad[2] - ac[2] * ad[1], ac[2] * ad[0] - ac[0] * ad[2], ac[0] * ad[1] - ac[1] * ad[0])
    return abs(sum(ab[i] * cross[i] for i in range(3))) / 6.0


def gmsh_tet10_to_ccx(connectivity: Sequence[int]) -> tuple[int, ...]:
    """gmsh type-11 tetrahedron -> CalculiX/Abaqus C3D10 node order.

    Corners are 0..3 in both. The mid-edge nodes (0-based positions 4..9) are:
      gmsh : 4=edge 0-1, 5=edge 1-2, 6=edge 2-0, 7=edge 0-3, 8=edge 2-3, 9=edge 1-3
      ccx  : 4=edge 0-1, 5=edge 1-2, 6=edge 2-0, 7=edge 0-3, 8=edge 1-3, 9=edge 2-3
    so only positions 8 and 9 trade places. (Same permutation meshio uses for Abaqus output.)
    """
    c = [int(v) for v in connectivity]
    if len(c) != 10:
        raise SolverFailure("SOLVER_MESH_INVALID", "A second-order tetrahedron needs 10 nodes.")
    return (*c[:8], c[9], c[8])


def canonicalize_mesh(nodes: Iterable[tuple[int, Sequence[float]]],
                      tetrahedra: Iterable[tuple[int, Sequence[int]]]):
    """Sort gmsh output without renumbering solver-visible node ids."""
    sorted_nodes = {int(tag): tuple(float(c) for c in point)
                    for tag, point in sorted(nodes, key=lambda item: int(item[0]))}
    sorted_tets = {int(tag): tuple(int(n) for n in conn)
                   for tag, conn in sorted(tetrahedra, key=lambda item: int(item[0]))}
    return sorted_nodes, sorted_tets


def build_adjacency(tetrahedra: dict[int, tuple[int, int, int, int]]) -> dict[int, tuple[int, ...]]:
    face_owners: dict[tuple[int, int, int], list[int]] = {}
    for element_id, n in tetrahedra.items():
        for face in ((n[0], n[1], n[2]), (n[0], n[1], n[3]), (n[0], n[2], n[3]), (n[1], n[2], n[3])):
            face_owners.setdefault(tuple(sorted(face)), []).append(element_id)  # type: ignore[arg-type]
    neighbors: dict[int, set[int]] = {e: set() for e in tetrahedra}
    for owners in face_owners.values():
        if len(owners) > 2:
            raise SolverFailure("SOLVER_MESH_INVALID", "gmsh returned a non-manifold tetrahedral mesh.")
        if len(owners) == 2:
            neighbors[owners[0]].add(owners[1])
            neighbors[owners[1]].add(owners[0])
    return {e: tuple(sorted(v)) for e, v in neighbors.items()}


def exterior_triangles(tetrahedra: dict[int, tuple[int, int, int, int]],
                       active: set[int] | None = None) -> tuple[tuple[int, int, int], ...]:
    """Outward-oriented boundary triangles of the active tetrahedra (faces owned by exactly one)."""
    selected = set(tetrahedra) if active is None else active
    faces: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
    for element_id in sorted(selected):
        n = tetrahedra[element_id]
        for face in ((n[0], n[2], n[1]), (n[0], n[1], n[3]), (n[0], n[3], n[2]), (n[1], n[2], n[3])):
            key = tuple(sorted(face))
            faces[key] = None if key in faces else face  # type: ignore[index]
    return tuple(faces[k] for k in sorted(faces) if faces[k] is not None)  # type: ignore[misc]


def node_element_incidence(tetrahedra: dict[int, tuple[int, int, int, int]]) -> dict[int, tuple[int, ...]]:
    incidence: dict[int, list[int]] = {}
    for element_id, n in tetrahedra.items():
        for node in n:
            incidence.setdefault(node, []).append(element_id)
    return {node: tuple(sorted(els)) for node, els in incidence.items()}


def triangle_area(a: Sequence[float], b: Sequence[float], c: Sequence[float]) -> float:
    u = [b[i] - a[i] for i in range(3)]
    v = [c[i] - a[i] for i in range(3)]
    cross = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
    return 0.5 * math.sqrt(sum(x * x for x in cross))


def consistent_face_weights(faces: Iterable[Sequence[int]], nodes: dict[int, Sequence[float]]) -> dict[int, float]:
    """Share of a uniformly distributed face load carried by each node (sums to 1).

    3-node face: each corner takes 1/3 of the face's area share.
    6-node face (corners first, then mid-edges 12, 23, 31): corners take 0, each mid-edge takes 1/3.
    That is the work-equivalent (consistent) lumping for a uniform traction, so stresses near the load
    are not distorted the way an equal split per node would be on a non-uniform or quadratic mesh.
    """
    weights: dict[int, float] = {}
    total = 0.0
    for face in faces:
        face = [int(n) for n in face]
        area = triangle_area(*(nodes[n] for n in face[:3]))
        if not math.isfinite(area) or area <= 0:
            continue
        total += area
        if len(face) == 3:
            for n in face:
                weights[n] = weights.get(n, 0.0) + area / 3.0
        elif len(face) == 6:
            for n in face[3:]:
                weights[n] = weights.get(n, 0.0) + area / 3.0
        else:
            raise SolverFailure("SOLVER_MESH_INVALID", "A loaded face must be a 3- or 6-node triangle.")
    if total <= 0 or not weights:
        raise SolverFailure("SOLVER_REGION_UNRESOLVED", "The loaded surface has no usable triangles.")
    return {n: w / total for n, w in sorted(weights.items())}


# ------------------------------------------------------------------ surfaces and selectors

def _resolved_tags(tags: Iterable[int], available: set[int]) -> tuple[int, ...]:
    chosen = sorted({int(t) for t in tags})
    missing = [t for t in chosen if t not in available]
    if missing:
        raise SolverFailure("SOLVER_REGION_UNRESOLVED", f"Surface tag(s) {missing} do not exist in the imported STEP.")
    return tuple(chosen)


def select_surfaces(region: dict[str, Any], surfaces: Sequence[SurfaceInfo]) -> tuple[int, ...]:
    """Resolve one region to gmsh surface tags. Deterministic: ties break on the lowest tag."""
    available = {s.tag for s in surfaces}
    if region.get("surfaceTags") is not None:
        return _resolved_tags(region["surfaceTags"], available)
    selector = record(region.get("selector"), "region.selector")
    strategy = selector.get("strategy")
    planar = [s for s in surfaces if s.surface_type == "planar"]
    chosen: SurfaceInfo | None = None
    if strategy in AXIS_STRATEGIES:
        if planar:
            axis, maximum = AXIS_STRATEGIES[strategy]
            direction = -1.0 if maximum else 1.0
            chosen = min(planar, key=lambda s: (direction * s.centroid[axis], s.tag))
    elif strategy == "largestPlanar" and planar:
        chosen = sorted(planar, key=lambda s: (-s.area, s.tag))[0]
    elif strategy == "cylindricalBore":
        cylinders = [s for s in surfaces if s.surface_type == "cylindrical" and s.radius]
        if cylinders:
            chosen = min(cylinders, key=lambda s: (s.centroid[0] ** 2 + s.centroid[1] ** 2, float(s.radius or 0), s.tag))
            r2 = chosen.centroid[0] ** 2 + chosen.centroid[1] ** 2
            tol_r2 = max(r2 * 1.0e-8, 1.0e-16)
            radius = float(chosen.radius or 0)
            tol_r = max(radius * 1.0e-8, 1.0e-12)
            return tuple(sorted(
                s.tag for s in cylinders
                if abs(s.centroid[0] ** 2 + s.centroid[1] ** 2 - r2) <= tol_r2 and abs(float(s.radius or 0) - radius) <= tol_r
            ))
    elif strategy == "nearestToPoint":
        point = selector.get("point")
        if isinstance(point, list) and len(point) == 3:
            chosen = min(surfaces, key=lambda s: (sum((s.centroid[i] - float(point[i])) ** 2 for i in range(3)), s.tag))
    elif strategy == "outerRadialRegion":
        chosen = max(surfaces, key=lambda s: (s.centroid[0] ** 2 + s.centroid[1] ** 2, -s.tag))
    elif strategy == "namedInterface":
        matches = [s for s in surfaces if s.name == str(selector.get("interfaceName", "")).strip()]
        if len(matches) == 1:
            chosen = matches[0]
    elif strategy == "centroidInBox":
        lo, hi = selector["min"], selector["max"]
        inside = tuple(sorted(
            s.tag for s in surfaces
            if all(float(lo[i]) <= s.centroid[i] <= float(hi[i]) for i in range(3))
        ))
        if inside:
            return inside
    if chosen is None:
        raise SolverFailure("SOLVER_REGION_UNRESOLVED", f"Selector '{strategy}' matched no surface.")
    return (chosen.tag,)


# ------------------------------------------------------------------ gmsh-backed part

def _configure_gmsh(gmsh: Any, order: int) -> None:
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.NumThreads", 1)
    gmsh.option.setNumber("Mesh.MaxNumThreads1D", 1)
    gmsh.option.setNumber("Mesh.MaxNumThreads2D", 1)
    gmsh.option.setNumber("Mesh.MaxNumThreads3D", 1)
    gmsh.option.setNumber("Mesh.ElementOrder", order)
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)          # Delaunay: robust on CAD solids
    gmsh.option.setNumber("Mesh.RandomFactor", 1.0e-12)
    gmsh.option.setNumber("Mesh.HighOrderOptimize", 1 if order == 2 else 0)
    gmsh.option.setString("Geometry.OCCTargetUnit", "M")  # whatever units the STEP has, work in metres


def _surface_infos(gmsh: Any) -> list[SurfaceInfo]:
    infos: list[SurfaceInfo] = []
    for _, tag in sorted(gmsh.model.getEntities(2)):
        raw_type = str(gmsh.model.getType(2, tag)).lower()
        surface_type = "planar" if "plane" in raw_type else "cylindrical" if "cylinder" in raw_type else "other"
        centroid = gmsh.model.occ.getCenterOfMass(2, tag)
        bounds = gmsh.model.getBoundingBox(2, tag)
        radius = None
        if surface_type == "cylindrical":
            _, props = gmsh.model.getEntityProperties(2, tag)
            if len(props) >= 7 and math.isfinite(float(props[6])) and abs(float(props[6])) > 0:
                radius = abs(float(props[6]))
        infos.append(SurfaceInfo(
            tag=int(tag), surface_type=surface_type,
            centroid=tuple(float(v) for v in centroid), bounds=tuple(float(v) for v in bounds),  # type: ignore[arg-type]
            area=float(gmsh.model.occ.getMass(2, tag)), radius=radius,
            name=str(gmsh.model.getEntityName(2, tag) or ""),
        ))
    if not infos:
        raise SolverFailure("SOLVER_MESH_INVALID", "The imported STEP geometry contains no surfaces.")
    return infos


def _surface_nodes(gmsh: Any, tags: Iterable[int]) -> frozenset[int]:
    result: set[int] = set()
    for tag in tags:
        node_tags, _, _ = gmsh.model.mesh.getNodes(2, tag, True, False)
        result.update(int(n) for n in node_tags)
    if not result:
        raise SolverFailure("SOLVER_REGION_UNRESOLVED", "A selected surface contains no mesh nodes.")
    return frozenset(result)


def _surface_faces(gmsh: Any, tags: Iterable[int], order: int) -> list[tuple[int, ...]]:
    """Triangles on the selected surfaces: 3-node (order 1) or 6-node (order 2: corners, then mid-edges 12, 23, 31)."""
    want_type, size = (2, 3) if order == 1 else (9, 6)
    faces: list[tuple[int, ...]] = []
    for tag in tags:
        types, _, conns = gmsh.model.mesh.getElements(2, tag)
        for element_type, conn in zip(types, conns):
            if int(element_type) != want_type:
                continue
            for i in range(0, len(conn), size):
                faces.append(tuple(int(v) for v in conn[i:i + size]))
    if not faces:
        raise SolverFailure("SOLVER_REGION_UNRESOLVED", "A selected surface contains no mesh triangles.")
    return faces


def preprocess_step(step_bytes: bytes, supports: list[dict[str, Any]], loads: list[dict[str, Any]], *,
                    element_order: int = 2, mesh_size_m: float | None = None,
                    min_feature_m: float | None = None) -> tuple[MeshData, str]:
    """Mesh one STEP solid. `supports` are regions; `loads` are the load regions in request order."""
    if element_order not in (1, 2):
        raise FEAInputError("element_order must be 1 or 2.")
    decode_step(step_bytes)
    gmsh = _gmsh_module()
    version = gmsh_version()
    with _GMSH_LOCK:
        initialized = False
        try:
            # interruptible=False: gmsh otherwise installs a signal handler, which Python only allows on the main thread. The web
            # routes and the job pool run this in worker threads, and with the default every real run failed (found with a real browser).
            gmsh.initialize([], interruptible=False)
            initialized = True
            _configure_gmsh(gmsh, element_order)
            gmsh.model.add("nitocad_fea")
            with tempfile.TemporaryDirectory(prefix="nitocad-step-") as directory:
                step_path = pathlib.Path(directory) / "geometry.step"
                step_path.write_bytes(step_bytes)
                imported = gmsh.model.occ.importShapes(str(step_path), highestDimOnly=True)
            if not imported:
                raise SolverFailure("SOLVER_STEP_IMPORT_FAILED", "gmsh imported no volume from the STEP file.")
            gmsh.model.occ.synchronize()
            volumes = gmsh.model.getEntities(3)
            if not volumes:
                raise SolverFailure("SOLVER_STEP_IMPORT_FAILED", "The STEP file contains no solid volume.")
            if len(volumes) != 1:
                raise FEAInputError("This analysis needs exactly one solid. Assemblies (contact between parts) are not supported yet.")
            bounds = tuple(float(v) for v in gmsh.model.getBoundingBox(3, volumes[0][1]))
            extents = [abs(bounds[3 + a] - bounds[a]) for a in range(3)]
            positive = [e for e in extents if e > 0]
            if not positive:
                raise SolverFailure("SOLVER_STEP_IMPORT_FAILED", "The solid has no volume.")
            surfaces = _surface_infos(gmsh)
            support_tags = tuple(sorted({t for r in supports for t in select_surfaces(r, surfaces)}))
            load_tags = tuple(select_surfaces(r, surfaces) for r in loads)
            size = mesh_size_m if mesh_size_m else min(max(positive) / 12.0, min(positive) / 4.0)
            if min_feature_m:
                size = min(size, min_feature_m)
            if not math.isfinite(size) or size <= 0:
                raise FEAInputError("The derived mesh size is invalid.")
            gmsh.option.setNumber("Mesh.MeshSizeMin", size)   # uniform size, like the BeaverFlow original
            gmsh.option.setNumber("Mesh.MeshSizeMax", size)
            gmsh.model.mesh.generate(3)                        # Mesh.ElementOrder (set above) makes this C3D10 when 2

            node_tags, coords, _ = gmsh.model.mesh.getNodes()
            raw_nodes = [(int(t), tuple(float(coords[i * 3 + a]) for a in range(3))) for i, t in enumerate(node_tags)]
            want_type, per = (4, 4) if element_order == 1 else (11, 10)
            e_types, e_tags, e_nodes = gmsh.model.mesh.getElements(3)
            raw_tets: list[tuple[int, tuple[int, ...]]] = []
            for et, tags, conn in zip(e_types, e_tags, e_nodes):
                if int(et) != want_type:
                    continue
                for i, tag in enumerate(tags):
                    raw_tets.append((int(tag), tuple(int(v) for v in conn[i * per:(i + 1) * per])))
            tri: list[tuple[int, int, int]] = []
            for _, st in gmsh.model.getEntities(2):
                types, _, conns = gmsh.model.mesh.getElements(2, st)
                for et, conn in zip(types, conns):
                    if int(et) in (2, 9):
                        step = 3 if int(et) == 2 else 6
                        tri.extend(tuple(int(v) for v in conn[i:i + 3]) for i in range(0, len(conn), step))  # corners only
            support_nodes = _surface_nodes(gmsh, support_tags)
            load_faces = [_surface_faces(gmsh, tags, element_order) for tags in load_tags]
        except (FEAInputError, IntegrationUnavailable, SolverFailure):
            raise
        except Exception as error:  # noqa: BLE001
            logging.getLogger("nitocad.fea").warning("gmsh meshing failed: %r", error, exc_info=True)   # the reason stays in the server log
            raise SolverFailure("SOLVER_STEP_IMPORT_FAILED", "gmsh failed to import or mesh the STEP geometry.") from error
        finally:
            if initialized:
                try:
                    gmsh.finalize()
                except Exception:  # noqa: BLE001
                    pass
    mesh = assemble_mesh(raw_nodes, raw_tets, tri, support_nodes, load_faces, element_order, bounds, (support_tags, *load_tags))
    return mesh, version


def assemble_mesh(raw_nodes, raw_tets, triangles, support_nodes, load_faces, order, bounds, tags=()) -> MeshData:
    """Validate and index raw gmsh output (also used directly by tests with a synthetic mesh)."""
    all_nodes, tets_full = canonicalize_mesh(raw_nodes, raw_tets)
    if order == 2:
        tet10 = {e: gmsh_tet10_to_ccx(c) for e, c in tets_full.items()}
        tetrahedra = {e: tuple(c[:4]) for e, c in tet10.items()}
    else:
        tet10 = {}
        tetrahedra = {e: tuple(c) for e, c in tets_full.items()}
    used = {n for conn in (tet10 or tetrahedra).values() for n in conn}
    nodes = {n: p for n, p in all_nodes.items() if n in used}
    if not nodes or not tetrahedra:
        raise SolverFailure("SOLVER_MESH_INVALID", "gmsh returned an incomplete tetrahedral mesh.")
    uniq: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    for t in triangles:
        t = tuple(int(n) for n in t)
        if len(set(t)) != 3:
            raise SolverFailure("SOLVER_MESH_INVALID", "gmsh returned a degenerate surface triangle.")
        uniq.setdefault(tuple(sorted(t)), t)  # type: ignore[arg-type]
    surface_triangles = tuple(uniq[k] for k in sorted(uniq))
    if len(nodes) > MAX_NODES or len(tetrahedra) > MAX_ELEMENTS or len(surface_triangles) > MAX_SURFACE_TRIANGLES:
        raise SolverFailure("SOLVER_MESH_TOO_LARGE", "The mesh is too large for this server. Use a coarser mesh size or first-order elements.")
    volumes = {e: tetrahedron_volume([nodes[n] for n in conn]) for e, conn in tetrahedra.items()}
    if any(not math.isfinite(v) or v <= _MIN_VOLUME for v in volumes.values()):
        raise SolverFailure("SOLVER_MESH_INVALID", "gmsh returned degenerate tetrahedra.")
    load_weights = tuple(consistent_face_weights(faces, nodes) for faces in load_faces)
    region_nodes = set(support_nodes)
    for w in load_weights:
        region_nodes.update(w)
    # Region nodes of a quadratic mesh include mid-edge nodes; protect elements that touch a region with a corner face.
    protected = frozenset(e for e, conn in tetrahedra.items() if len(region_nodes.intersection(conn)) >= 3)
    if not protected:
        raise SolverFailure("SOLVER_REGION_UNRESOLVED", "No tetrahedra touch the support or load surfaces.")
    missing = [n for n in region_nodes if n not in nodes]
    if missing:
        raise SolverFailure("SOLVER_REGION_UNRESOLVED", "A support or load node is not part of any element.")
    return MeshData(
        order=order, nodes=nodes, tetrahedra=tetrahedra, tet10=tet10,
        surface_triangles=surface_triangles, support_nodes=frozenset(support_nodes),
        load_weights=load_weights, volumes=volumes, adjacency=build_adjacency(tetrahedra),
        protected_elements=protected, element_incidence=node_element_incidence(tetrahedra),
        bounds_m=tuple(bounds), resolved_surface_tags=tuple(tuple(t) for t in tags),  # type: ignore[arg-type]
    )
