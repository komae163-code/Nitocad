"""
CalculiX deck writing, execution and result parsing (linear static, first- or second-order tetrahedra).

Ported from BeaverFlow Lite's solver/shared/calculix.py (MIT, (c) 2026 Shawn L. Kiser). Changes:
  * C3D10 (second-order) decks, results and the orientation repair for both element types,
  * loads become consistent nodal forces from the loaded faces and are summed per node before writing
    (repeated *CLOAD lines on one degree of freedom would overwrite each other),
  * a per-run CancelToken instead of process-wide signal handlers (this runs inside a web server),
  * strain energy per element is vectorised with numpy (first-order elements, used by topology optimization).

What this is: a wrapper that runs the real CalculiX `ccx` solver and refuses to report a result that fails
its checks (output complete, finite, reactions balancing the applied load within 1 %).
"""
from __future__ import annotations

import math
import os
import pathlib
import re
import shutil
import signal
import subprocess
import tempfile
from typing import Any, Iterable, Sequence

import numpy as np

from .cancel import CancelToken
from .errors import FEAInputError, IntegrationUnavailable, SolverCancelled, SolverFailure, SolverTimeout
from .model import MaterialSI, MeshData, SolveResult, Vec3, force_vector

DEFAULT_SOLVE_TIMEOUT_SECONDS = 300.0
MAX_SOLVER_STDOUT_BYTES = 2 * 1024 * 1024
MAX_SOLVER_STDERR_BYTES = 256 * 1024
FORCE_BALANCE_LIMIT = 0.01
_FLOAT_PATTERN = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?")
_NONPOSITIVE_JACOBIAN = re.compile(
    rb"\*ERROR\s+in\s+e_c3d:\s+nonpositive\s+jacobian\s+determinant\s+in\s+element\s+(\d+)", re.IGNORECASE)
_CCX_ERROR = re.compile(rb"\*ERROR\b", re.IGNORECASE)


# ------------------------------------------------------------------ the executable

def resolve_ccx() -> str:
    override = os.environ.get("NITOCAD_CCX")
    if override:
        path = pathlib.Path(override)
        if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
            raise IntegrationUnavailable("NITOCAD_CCX must name an absolute executable file.")
        return str(path)
    discovered = shutil.which("ccx")
    if not discovered:
        raise IntegrationUnavailable("The CalculiX 'ccx' executable is not installed on this server.")
    return str(pathlib.Path(discovered).resolve())


def solver_environment() -> dict[str, str]:
    env = {"LANG": "C", "LC_ALL": "C", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    for name in ("PATH", "SYSTEMROOT", "DYLD_LIBRARY_PATH", "LD_LIBRARY_PATH"):
        value = os.environ.get(name)
        if value:
            env[name] = value
    return env


def calculix_version(executable: str | None = None) -> str:
    ccx = executable or resolve_ccx()
    try:
        done = subprocess.run([ccx, "-v"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              env=solver_environment(), timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise IntegrationUnavailable("CalculiX could not be version-probed.") from error
    text = done.stdout[:32_768].decode("utf-8", "replace")
    match = re.search(r"(?i)(?:calculix|version)[^\d]{0,20}(\d+(?:\.\d+)+)", text) or re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", text)
    return match.group(1) if match else "installed-version-unknown"


def terminate_process_group(child: subprocess.Popen) -> None:
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            child.terminate()
        except OSError:
            return
    try:
        child.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            child.kill()
        except OSError:
            pass


# ------------------------------------------------------------------ loads

# CalculiX 2.21 rejects valid tetrahedra with "nonpositive jacobian determinant" when a deck is written in metres and the
# element volume is small (found with the real solver: 138 of 3570 elements of a 1 m beam at 25 mm; the same mesh in mm
# runs clean). So the deck is mm / N / MPa / tonne-per-mm3, and results are converted back to SI here.
M_TO_MM = 1000.0
PA_TO_MPA = 1.0e-6
MPA_TO_PA = 1.0e6
KG_M3_TO_T_MM3 = 1.0e-12


def nodal_loads(mesh: MeshData, forces: Sequence[Vec3]) -> dict[int, Vec3]:
    """Total force per node from all load regions (a node shared by two regions gets the sum)."""
    if len(forces) != len(mesh.load_weights):
        raise FEAInputError("Load regions do not match the meshed model.")
    total: dict[int, list[float]] = {}
    for vector, weights in zip(forces, mesh.load_weights):
        for node, w in weights.items():
            acc = total.setdefault(node, [0.0, 0.0, 0.0])
            for axis in range(3):
                acc[axis] += vector[axis] * w
    return {n: tuple(v) for n, v in sorted(total.items())}  # type: ignore[misc]


def loads_from_request(request: dict[str, Any]) -> list[Vec3]:
    loads = request.get("loads")
    if not isinstance(loads, list):
        raise FEAInputError("loads must be a list.")
    return [force_vector(load, f"loads[{i}]") for i, load in enumerate(loads)]


# ------------------------------------------------------------------ deck

def _chunked(name_line: str, values: Iterable[int]) -> list[str]:
    out = [name_line]
    row: list[str] = []
    for v in sorted(set(values)):
        row.append(str(v))
        if len(row) == 16:
            out.append(",".join(row))
            row = []
    if row:
        out.append(",".join(row))
    return out


def write_deck(mesh: MeshData, material: MaterialSI, forces: Sequence[Vec3], *,
               active_elements: set[int] | None = None, void_stiffness_ratio: float = 1.0e-6) -> str:
    all_elements = set(mesh.tetrahedra)
    active = all_elements if active_elements is None else set(active_elements)
    if not active or not active.issubset(all_elements):
        raise FEAInputError("The active element set is invalid.")
    inactive = all_elements - active
    if inactive and mesh.order != 1:
        raise FEAInputError("Void elements (topology optimization) are only supported with first-order elements.")
    elem_type = "C3D4" if mesh.order == 1 else "C3D10"
    lines = ["*HEADING", f"NitoCAD CalculiX linear static analysis ({elem_type}), units mm N MPa t/mm3", "*NODE"]
    lines.extend(f"{n},{p[0] * M_TO_MM:.15g},{p[1] * M_TO_MM:.15g},{p[2] * M_TO_MM:.15g}" for n, p in mesh.nodes.items())
    lines.append(f"*ELEMENT,TYPE={elem_type},ELSET=ALL_ELEMENTS")
    source = mesh.tetrahedra if mesh.order == 1 else mesh.tet10
    lines.extend(f"{e}," + ",".join(str(n) for n in conn) for e, conn in source.items())
    lines.extend(_chunked("*NSET,NSET=ALL_NODES", mesh.nodes))
    lines.extend(_chunked("*NSET,NSET=SUPPORT", mesh.support_nodes))
    lines.extend(_chunked("*ELSET,ELSET=ACTIVE_ELEMENTS", active))
    lines.extend(["*MATERIAL,NAME=SOLID", "*ELASTIC", f"{material.elastic_modulus_pa * PA_TO_MPA:.15g},{material.poisson_ratio:.15g}",
                  "*DENSITY", f"{material.density_kg_m3 * KG_M3_TO_T_MM3:.15g}", "*SOLID SECTION,ELSET=ACTIVE_ELEMENTS,MATERIAL=SOLID"])
    if inactive:
        lines.extend(_chunked("*ELSET,ELSET=INACTIVE_ELEMENTS", inactive))
        lines.extend(["*MATERIAL,NAME=VOID", "*ELASTIC",
                      f"{material.elastic_modulus_pa * PA_TO_MPA * void_stiffness_ratio:.15g},{material.poisson_ratio:.15g}",
                      "*DENSITY", f"{material.density_kg_m3 * KG_M3_TO_T_MM3 * void_stiffness_ratio:.15g}",
                      "*SOLID SECTION,ELSET=INACTIVE_ELEMENTS,MATERIAL=VOID"])
    lines.extend(["*BOUNDARY", "SUPPORT,1,3,0", "*STEP", "*STATIC", "1.,1.", "*CLOAD"])
    wrote = False
    for node, vector in nodal_loads(mesh, forces).items():
        for dof, component in enumerate(vector, 1):
            if component:
                lines.append(f"{node},{dof},{component:.15g}")
                wrote = True
    if not wrote:
        raise FEAInputError("At least one load must have a nonzero force.")
    lines.extend(["*NODE FILE,OUTPUT=3D", "U", "*EL FILE,OUTPUT=3D", "S",
                  "*NODE PRINT,NSET=SUPPORT,TOTALS=NO", "RF", "*END STEP"])
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ results

def _float_values(line: str) -> list[float]:
    values: list[float] = []
    for token in _FLOAT_PATTERN.findall(line):
        try:
            value = float(token.replace("D", "E").replace("d", "e"))
        except ValueError as error:
            raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX output contains an invalid number.") from error
        if not math.isfinite(value):
            raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX output contains a non-finite number.")
        values.append(value)
    return values


def von_mises(c: Sequence[float]) -> float:
    sx, sy, sz, txy, tyz, tzx = c
    return math.sqrt(max(0.0, 0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2) + 3.0 * (txy * txy + tyz * tyz + tzx * tzx)))


def parse_frd(text: str, expected_nodes: set[int]) -> tuple[dict[int, Vec3], dict[int, float]]:
    state: str | None = None
    displacements: dict[int, Vec3] = {}
    stresses: dict[int, float] = {}
    for raw in text.splitlines():
        stripped = raw.rstrip("\r\n").lstrip()
        if stripped.startswith("-4"):
            upper = stripped.upper()
            state = "displacement" if "DISP" in upper else "stress" if "STRESS" in upper else None
            continue
        if stripped.startswith("-3"):
            state = None
            continue
        if state is None or not stripped.startswith("-1"):
            continue
        values = _float_values(stripped[2:])
        if len(values) < 4:
            raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX FRD contains a truncated result record.")
        node = int(values[0])
        if values[0] != node or node not in expected_nodes:
            raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX FRD references an unknown node.")
        if state == "displacement":
            if node in displacements:
                raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX FRD displacement records are duplicated.")
            displacements[node] = (values[1] / M_TO_MM, values[2] / M_TO_MM, values[3] / M_TO_MM)   # mm -> m
        else:
            if node in stresses or len(values) < 7:
                raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX FRD stress records are duplicate or truncated.")
            stresses[node] = von_mises(values[1:7]) * MPA_TO_PA   # MPa -> Pa
    if set(displacements) != expected_nodes or set(stresses) != expected_nodes:
        raise SolverFailure("SOLVER_OUTPUT_INCOMPLETE", "CalculiX FRD lacks complete displacement or stress results.")
    return displacements, stresses


def parse_dat_reactions(text: str, support_nodes: set[int]) -> dict[int, Vec3]:
    reactions: dict[int, Vec3] = {}
    inside = False
    saw_rows = False
    for raw in text.splitlines():
        lower = raw.lower()
        if "forces (fx,fy,fz)" in lower and "support" in lower:
            inside, saw_rows = True, False
            continue
        if not inside:
            continue
        values = _float_values(raw)
        if len(values) >= 4 and values[0].is_integer():
            node = int(values[0])
            if node not in support_nodes:
                raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX DAT reaction references an unknown support node.")
            if node in reactions:
                raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX DAT contains duplicate reactions.")
            reactions[node] = (values[1], values[2], values[3])
            saw_rows = True
        elif saw_rows and not raw.strip():
            inside = False
    if set(reactions) != support_nodes:
        raise SolverFailure("SOLVER_OUTPUT_INCOMPLETE", "CalculiX DAT lacks reaction results for every support node.")
    return reactions


def correct_support_reactions(mesh: MeshData, forces: Sequence[Vec3], reactions: dict[int, Vec3]) -> dict[int, Vec3]:
    """CalculiX's RF omits a concentrated load applied straight onto a constrained degree of freedom.
    Subtracting those nodal loads gives the external reaction used by the equilibrium check."""
    corrected = dict(reactions)
    loads = nodal_loads(mesh, forces)
    for node in mesh.support_nodes.intersection(loads):
        existing = corrected.get(node, (0.0, 0.0, 0.0))
        corrected[node] = tuple(existing[a] - loads[node][a] for a in range(3))  # type: ignore[assignment]
    return corrected


def validate_force_balance(applied: Vec3, reaction: Vec3, applied_norm_sum: float) -> float:
    imbalance = math.sqrt(sum((applied[a] + reaction[a]) ** 2 for a in range(3))) / max(applied_norm_sum, 1.0e-30)
    if not math.isfinite(imbalance) or imbalance > FORCE_BALANCE_LIMIT:
        raise SolverFailure("SOLVER_FORCE_IMBALANCE", "CalculiX reactions do not balance the applied forces within 1 %.")
    return imbalance


def element_strain_energies(mesh: MeshData, displacements: dict[int, Vec3], material: MaterialSI,
                            active_elements: set[int] | None = None, void_stiffness_ratio: float = 1.0e-6) -> dict[int, float]:
    """Strain energy of every first-order tetrahedron (void elements count at the soft stiffness)."""
    if mesh.order != 1:
        return {}
    e, nu = material.elastic_modulus_pa, material.poisson_ratio
    lam = e * nu / ((1 + nu) * (1 - 2 * nu))
    mu = e / (2 * (1 + nu))
    ids = sorted(mesh.tetrahedra)
    conn = np.array([mesh.tetrahedra[i] for i in ids], dtype=np.int64)               # (n, 4) node ids
    node_ids = np.array(sorted(mesh.nodes), dtype=np.int64)
    pos = np.searchsorted(node_ids, conn)                                              # (n, 4) row numbers
    coords = np.array([mesh.nodes[int(n)] for n in node_ids], dtype=float)
    disp = np.array([displacements[int(n)] for n in node_ids], dtype=float)
    x = coords[pos]                                                                    # (n, 4, 3)
    u = disp[pos]                                                                      # (n, 4, 3)
    m = np.concatenate([np.ones((len(ids), 4, 1)), x], axis=2)                         # rows [1, x, y, z]
    try:
        inverse = np.linalg.inv(m)
    except np.linalg.LinAlgError as error:
        raise SolverFailure("SOLVER_MESH_INVALID", "A tetrahedron interpolation matrix is singular.") from error
    g = inverse[:, 1:4, :]                                                             # (n, 3, 4): d(shape_l)/d(x,y,z)
    strain = np.empty((len(ids), 6))
    strain[:, 0] = np.einsum("nl,nl->n", g[:, 0, :], u[:, :, 0])
    strain[:, 1] = np.einsum("nl,nl->n", g[:, 1, :], u[:, :, 1])
    strain[:, 2] = np.einsum("nl,nl->n", g[:, 2, :], u[:, :, 2])
    strain[:, 3] = np.einsum("nl,nl->n", g[:, 1, :], u[:, :, 0]) + np.einsum("nl,nl->n", g[:, 0, :], u[:, :, 1])
    strain[:, 4] = np.einsum("nl,nl->n", g[:, 2, :], u[:, :, 1]) + np.einsum("nl,nl->n", g[:, 1, :], u[:, :, 2])
    strain[:, 5] = np.einsum("nl,nl->n", g[:, 2, :], u[:, :, 0]) + np.einsum("nl,nl->n", g[:, 0, :], u[:, :, 2])
    d = np.array([[lam + 2 * mu, lam, lam, 0, 0, 0], [lam, lam + 2 * mu, lam, 0, 0, 0], [lam, lam, lam + 2 * mu, 0, 0, 0],
                  [0, 0, 0, mu, 0, 0], [0, 0, 0, 0, mu, 0], [0, 0, 0, 0, 0, mu]])
    active = set(mesh.tetrahedra) if active_elements is None else active_elements
    factor = np.array([1.0 if i in active else void_stiffness_ratio for i in ids])
    stress = factor[:, None] * (strain @ d.T)
    volume = np.array([mesh.volumes[i] for i in ids])
    energy = 0.5 * volume * np.einsum("ni,ni->n", strain, stress)
    if not np.all(np.isfinite(energy)) or np.any(energy < -1.0e-12):
        raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "A calculated element strain energy is invalid.")
    return {int(i): float(max(0.0, v)) for i, v in zip(ids, energy)}


# ------------------------------------------------------------------ running ccx

def _nonpositive_jacobian_elements(stdout_path: pathlib.Path) -> tuple[int, ...]:
    output = stdout_path.read_bytes()
    matches = _NONPOSITIVE_JACOBIAN.findall(output)
    if not matches or len(matches) != len(_CCX_ERROR.findall(output)):
        return ()
    return tuple(sorted({int(v) for v in matches}))


# C3D10 order after swapping corners 1 and 2 (1-based): n2 n1 n3 n4 n5 n7 n6 n9 n8 n10
_C3D10_FLIP = (1, 0, 2, 3, 4, 6, 5, 8, 7, 9)


def flip_element_orientation(nodes: Sequence[str]) -> list[str]:
    """Reverse a tetrahedron's orientation (its node list, element id excluded)."""
    if len(nodes) == 4:
        return [nodes[1], nodes[0], nodes[2], nodes[3]]
    if len(nodes) == 10:
        return [nodes[i] for i in _C3D10_FLIP]
    raise ValueError("unsupported element size")


def _repair_orientations(input_path: pathlib.Path, elements: tuple[int, ...]) -> bool:
    requested, repaired = set(elements), set()
    in_block = False
    out: list[str] = []
    for line in input_path.read_text("ascii").splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("*"):
            compact = stripped.upper().replace(" ", "")
            in_block = compact.startswith("*ELEMENT,") and any(t in compact.split(",") for t in ("TYPE=C3D4", "TYPE=C3D10"))
        elif in_block and stripped:
            ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
            fields = line.removesuffix(ending).split(",")
            try:
                element = int(fields[0])
            except (IndexError, ValueError):
                return False
            if element in requested:
                if element in repaired or len(fields) not in (5, 11):
                    return False
                line = ",".join([fields[0], *flip_element_orientation(fields[1:])]) + ending
                repaired.add(element)
        out.append(line)
    if repaired != requested:
        return False
    input_path.write_text("".join(out), encoding="ascii")
    return True


def _run_ccx(ccx: str, directory: pathlib.Path, timeout_seconds: float, token: CancelToken) -> None:
    stdout_path, stderr_path, input_path = directory / "ccx.stdout", directory / "ccx.stderr", directory / "job.inp"
    for attempt in range(2):
        token.check()
        with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
            try:
                child = subprocess.Popen([ccx, "job"], cwd=directory, env=solver_environment(), stdin=subprocess.DEVNULL,
                                         stdout=out_f, stderr=err_f, start_new_session=True)
            except OSError as error:
                raise IntegrationUnavailable("CalculiX could not be executed.") from error
            token.attach(child)
            try:
                child.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired as error:
                terminate_process_group(child)
                raise SolverTimeout("SOLVER_TIMEOUT", "CalculiX exceeded the per-analysis time limit.") from error
            finally:
                token.detach()
        if token.cancelled:
            raise SolverCancelled("SOLVER_CANCELLED", "The analysis was cancelled.")
        if stdout_path.stat().st_size > MAX_SOLVER_STDOUT_BYTES or stderr_path.stat().st_size > MAX_SOLVER_STDERR_BYTES:
            raise SolverFailure("SOLVER_OUTPUT_TOO_LARGE", "CalculiX console output exceeded its bound.")
        if child.returncode == 0:
            return
        elements = _nonpositive_jacobian_elements(stdout_path) if attempt == 0 else ()
        if elements and _repair_orientations(input_path, elements):
            for result_path in directory.glob("job.*"):
                if result_path != input_path:
                    result_path.unlink(missing_ok=True)
            continue
        raise SolverFailure("SOLVER_EXECUTION_FAILED", f"CalculiX exited with code {child.returncode}.")


def solve(mesh: MeshData, material: MaterialSI, forces: Sequence[Vec3], *, active_elements: set[int] | None = None,
          timeout_seconds: float = DEFAULT_SOLVE_TIMEOUT_SECONDS, executable: str | None = None,
          cancel: CancelToken | None = None) -> SolveResult:
    token = cancel or CancelToken()
    token.check()
    ccx = executable or resolve_ccx()
    with tempfile.TemporaryDirectory(prefix="nitocad-ccx-") as temporary:
        directory = pathlib.Path(temporary)
        (directory / "job.inp").write_text(write_deck(mesh, material, forces, active_elements=active_elements), encoding="ascii")
        _run_ccx(ccx, directory, timeout_seconds, token)
        frd, dat = directory / "job.frd", directory / "job.dat"
        if not frd.is_file() or not dat.is_file():
            raise SolverFailure("SOLVER_OUTPUT_INCOMPLETE", "CalculiX did not create its FRD and DAT result files.")
        if frd.stat().st_size > MAX_SOLVER_STDOUT_BYTES * 8 or dat.stat().st_size > MAX_SOLVER_STDOUT_BYTES:
            raise SolverFailure("SOLVER_OUTPUT_TOO_LARGE", "CalculiX result files exceeded their bounds.")
        displacements, stresses = parse_frd(frd.read_text("ascii", errors="strict"), set(mesh.nodes))
        reactions = parse_dat_reactions(dat.read_text("ascii", errors="strict"), set(mesh.support_nodes))
    reactions = correct_support_reactions(mesh, forces, reactions)
    applied = tuple(sum(f[a] for f in forces) for a in range(3))
    reaction = tuple(sum(v[a] for v in reactions.values()) for a in range(3))
    norm_sum = sum(math.sqrt(sum(c * c for c in f)) for f in forces)
    imbalance = validate_force_balance(applied, reaction, norm_sum)  # type: ignore[arg-type]
    magnitudes = {n: math.sqrt(sum(c * c for c in v)) for n, v in displacements.items()}
    compliance = 0.0
    for vector, weights in zip(forces, mesh.load_weights):
        for node, w in weights.items():
            compliance += w * sum(vector[a] * displacements[node][a] for a in range(3))
    if not math.isfinite(compliance) or compliance < 0:
        raise SolverFailure("SOLVER_OUTPUT_MALFORMED", "CalculiX compliance is invalid.")
    return SolveResult(
        displacements=displacements, von_mises=stresses, reactions=reactions,
        applied_force=applied, applied_force_norm_sum=norm_sum, reaction_force=reaction,  # type: ignore[arg-type]
        force_balance_relative_error=imbalance, maximum_displacement=max(magnitudes.values()),
        maximum_von_mises=max(stresses.values()), compliance=compliance,
        element_strain_energy=element_strain_energies(mesh, displacements, material, active_elements),
    )


def surface_result(mesh: MeshData, solved: SolveResult) -> dict[str, Any]:
    nodes = sorted({n for tri in mesh.surface_triangles for n in tri})
    index = {n: i for i, n in enumerate(nodes)}
    return {
        "positions": [list(mesh.nodes[n]) for n in nodes],
        "triangles": [[index[n] for n in tri] for tri in mesh.surface_triangles],
        "deformedPositions": [[mesh.nodes[n][a] + solved.displacements[n][a] for a in range(3)] for n in nodes],
        "fields": {
            "displacement": [math.sqrt(sum(c * c for c in solved.displacements[n])) for n in nodes],
            "vonMisesStress": [solved.von_mises[n] for n in nodes],
        },
    }


def force_metrics(solved: SolveResult) -> dict[str, float]:
    return {
        "appliedForceXN": solved.applied_force[0], "appliedForceYN": solved.applied_force[1], "appliedForceZN": solved.applied_force[2],
        "appliedForceNormSumN": solved.applied_force_norm_sum,
        "reactionForceXN": solved.reaction_force[0], "reactionForceYN": solved.reaction_force[1], "reactionForceZN": solved.reaction_force[2],
        "forceBalanceRelativeError": solved.force_balance_relative_error,
    }
