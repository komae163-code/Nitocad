"""
Joints for coupled assemblies: which parts are meant to move, and how.

A mated part may carry a joint:

    {"name": "blade", ..., "mate": {"type": "coaxial", "to": "jar", "axis": "Z", ...},
     "joint": {"type": "revolute", "value": 30, "limits": [-360, 360]}}

    fixed     the default. Nothing moves.
    revolute  turns about the mate's axis: the shared axis of a coaxial mate, the face normal of a face mate
              (a turntable on a plate), the interface axis of an interface mate. "value" is degrees. Optional
              "pivot": {"x": "center|min|max", "y": ..., "z": ...} picks the point on the part's own box the axis
              passes through (default the centre), which is how a lid hinges about its back edge.
    slider    moves along the mate's axis (coaxial or interface), or along "axis": "X|Y|Z" on a face mate
              (a drawer on a rail). "value" is mm.

The mate still places the part at value 0. The joint then moves the part and everything mated onto it as one body,
so a lid on a jar goes with the jar. Optional "limits": [low, high] bound the value.

Pure Python (mating.py for the matrices). No CAD kernel.
"""
from __future__ import annotations

import math
from typing import Any

import mating as M

JOINT_TYPES = ("fixed", "revolute", "slider")
PIVOT_MODES = ("center", "min", "max")
AXES = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}


def euler_from_matrix(R: Any) -> tuple[float, float, float]:
    """Degrees (rx, ry, rz) with R = Rx @ Ry @ Rz, the composition every placement in NitoCAD uses."""
    sb = max(-1.0, min(1.0, float(R[0][2])))
    b = math.asin(sb)
    if abs(sb) < 1 - 1e-9:
        a = math.atan2(-R[1][2], R[2][2])
        c = math.atan2(-R[0][1], R[0][0])
    else:                                    # looking straight along an axis: spin is shared, put it all in x
        c = 0.0
        a = math.atan2(R[2][1], R[1][1])
    out = []
    for v in (a, b, c):
        d = round(math.degrees(v), 6) + 0.0
        out.append(0.0 if d == 0 else d)
    return (out[0], out[1], out[2])


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validate_joint(raw: Any, label: str, mate: dict[str, Any]) -> dict[str, Any] | None:
    """The joint as stored, or None when the part has none. `mate` is the mate that places the part (face, coaxial
    or interface). Raises ValueError with a plain message."""
    if raw is None or raw == {}:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{label}: joint must be an object")
    jtype = str(raw.get("type", "fixed")).lower()
    if jtype not in JOINT_TYPES:
        raise ValueError(f"{label}: joint type must be fixed, revolute or slider, not '{jtype}'")
    if jtype == "fixed":
        return {"type": "fixed"}
    value = raw.get("value", 0)
    if not _num(value):
        raise ValueError(f"{label}: joint value must be a number ({'degrees' if jtype == 'revolute' else 'mm'})")
    out: dict[str, Any] = {"type": jtype, "value": float(value)}
    limits = raw.get("limits")
    if limits is not None:
        if not (isinstance(limits, (list, tuple)) and len(limits) == 2 and all(_num(v) for v in limits)
                and limits[0] <= limits[1]):
            raise ValueError(f"{label}: joint limits must be [low, high] with low not above high")
        lo, hi = float(limits[0]), float(limits[1])
        if not lo - 1e-9 <= out["value"] <= hi + 1e-9:
            raise ValueError(f"{label}: joint value {out['value']:g} is outside its limits [{lo:g}, {hi:g}]")
        out["limits"] = [lo, hi]
    mtype = mate.get("type")
    if mtype == "coaxial":
        out["axis"] = str(mate["axis"]).upper()
    elif mtype == "face":
        normal = str(mate["face"]).upper()[1]
        if jtype == "revolute":
            out["axis"] = normal
        else:
            axis = str(raw.get("axis", "")).upper()
            if axis not in AXES or axis == normal:
                raise ValueError(f"{label}: a slider on a face mate slides along the face. Give \"axis\" as one of "
                                 f"{', '.join(a for a in 'XYZ' if a != normal)}")
            out["axis"] = axis
    else:                                    # interface mate: the axis is the interface's, known once it is placed
        out["axis"] = None
    pivot = raw.get("pivot")
    if pivot is not None:
        if jtype != "revolute":
            raise ValueError(f"{label}: only a revolute joint has a pivot")
        if not isinstance(pivot, dict) or any(k not in ("x", "y", "z") or v not in PIVOT_MODES for k, v in pivot.items()):
            raise ValueError(f"{label}: pivot must look like {{\"x\": \"min\", \"y\": \"center\"}} with center, min or max")
        out["pivot"] = dict(pivot)
    return out


def rotation_about(axis: tuple[float, float, float], degrees: float) -> list[list[float]]:
    """Rodrigues: the matrix turning by `degrees` about the unit `axis`."""
    k = M.unit(axis)
    th = math.radians(degrees)
    c, s = math.cos(th), math.sin(th)
    kx, ky, kz = k
    cross = [[0, -kz, ky], [kz, 0, -kx], [-ky, kx, 0]]
    return [[(c if i == j else 0.0) + s * cross[i][j] + (1 - c) * k[i] * k[j] for j in range(3)] for i in range(3)]


def _pivot_point(T: M.Transform, box: tuple[float, float, float, float, float, float], pivot: dict[str, str] | None,
                 world_box: Any = None, name: str = ""):
    """Point on the part's current box that a revolute axis passes through (box is xmin,ymin,zmin,xmax,ymax,zmax).
    `world_box(name, T)` gives the true box of the part as it now sits, when the caller can measure it."""
    measured = world_box(name, T) if world_box else None
    if measured is not None:
        lo, hi = list(measured[:3]), list(measured[3:])
    else:
        corners = [T.point((x, y, z)) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
        lo = [min(c[i] for c in corners) for i in range(3)]
        hi = [max(c[i] for c in corners) for i in range(3)]
    pick = {"min": lo, "max": hi, "center": [(lo[i] + hi[i]) / 2 for i in range(3)]}
    return tuple(pick[(pivot or {}).get("xyz"[i], "center")][i] for i in range(3))


def pose(order: list[str], tree: dict[str, str], joints: dict[str, dict[str, Any]], transforms: dict[str, M.Transform],
         boxes: dict[str, tuple[float, float, float, float, float, float]],
         pulls: dict[str, tuple[float, float, float]] | None = None,
         world_box: Any = None) -> tuple[dict[str, M.Transform], dict[str, dict[str, Any]]]:
    """Move every jointed part, and what is mated onto it, to its joint value.

    order       part names, base first, every part after the one it is mated to
    tree        {part: the part it is mated to}
    joints      {part: validated joint}
    transforms  {part: world transform with every joint at 0}
    boxes       {part: local box}, for the pivot
    pulls       {part: unit axis} for interface mates
    world_box   optional (name, transform) -> true box of the part as it sits now, for an exact pivot
    Returns (posed transforms, {part: joint with "axis_vector": [x, y, z]})."""
    out = dict(transforms)
    resolved: dict[str, dict[str, Any]] = {}
    kids: dict[str, list[str]] = {}
    for child, parent in tree.items():
        kids.setdefault(parent, []).append(child)

    def body(name: str) -> list[str]:
        found, stack = [], [name]
        while stack:
            n = stack.pop()
            found.append(n)
            stack.extend(kids.get(n, []))
        return found

    for name in order:
        j = joints.get(name)
        if not j or j["type"] == "fixed":
            continue
        axis = AXES[j["axis"]] if j.get("axis") else (pulls or {}).get(name)
        if axis is None:
            raise ValueError(f"part '{name}': its joint has no axis to move along")
        axis = M.unit(axis)
        resolved[name] = {**j, "axis_vector": [round(v, 6) + 0.0 for v in axis]}
        value = j.get("value", 0.0)
        if not value:
            continue
        if j["type"] == "slider":
            d = M.scale(axis, value)
            for p in body(name):
                out[p] = M.Transform(out[p].R, M.add(out[p].t, d))
        else:
            c = _pivot_point(out[name], boxes[name], j.get("pivot"), world_box, name)
            Q = rotation_about(axis, value)
            for p in body(name):
                out[p] = M.Transform(M.mat_mul(Q, out[p].R), M.add(M.mat_vec(Q, M.sub(out[p].t, c)), c))
    return out, resolved
