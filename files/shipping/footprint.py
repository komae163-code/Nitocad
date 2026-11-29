"""
Oriented footprint of a machine.

A STEP file is modelled in an arbitrary frame, so a box aligned with the file's axes is visibly too big for a machine drawn
at an angle. The crate has to be aligned with the MACHINE. Method: project the vertices onto the horizontal plane, take the
2-D convex hull, sweep 180 rotations of 0.5 degree and keep the rectangle of minimal WIDTH.

Why width and not area (AutoCrate's hard-won finding): the gauge verdict depends on one dimension, the one that touches the
gauge. Height is fixed by the pose, length only binds at twelve metres, so what is left is width, and width alone is what the
rotation should minimise. Area is only the tie-break between two angles of equal width. On AutoCrate's KUKA test file the
minimal-area rectangle was 111 mm wider and tipped the crate over a container door opening (2431 mm vs 2320 mm).

Ported from AutoCrate (MIT, (c) 2026 Yacine Ourtanane) with numpy for the hull and the sweep.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .units import UnitResolution, resolve_unit

AXES = ("x", "y", "z")
USABLE_LENGTH_MM = 11_700.0     # longest length any gauge in the table can take, less what the crate adds


@dataclass(frozen=True)
class Triplet:
    length_mm: float
    width_mm: float
    height_mm: float


@dataclass(frozen=True)
class OrientedFootprint:
    length_mm: float
    width_mm: float
    height_mm: float
    yaw_deg: float
    area_mm2: float

    def triplet(self) -> Triplet:
        return Triplet(self.length_mm, self.width_mm, self.height_mm)


@dataclass(frozen=True)
class Rectangle:
    length_mm: float
    width_mm: float
    yaw_deg: float
    area_mm2: float


def as_cloud(points) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 3 or pts.shape[0] == 0:
        raise ValueError("The vertex cloud must be an N x 3 array with at least one point.")
    if not np.all(np.isfinite(pts)):
        raise ValueError("The vertex cloud contains non-finite coordinates.")
    return pts


def convex_hull_2d(points: np.ndarray) -> np.ndarray:
    """Andrew's monotone chain. Interior points cannot change a bounding rectangle, so 170 000 vertices reduce to a few dozen."""
    pts = np.unique(np.asarray(points, dtype=float).reshape(-1, 2), axis=0)
    if len(pts) < 3:
        return pts
    lst = pts.tolist()                      # np.unique already sorted the points lexicographically

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    def chain(seq):
        out: list = []
        for p in seq:
            while len(out) >= 2 and cross(out[-2], out[-1], p) <= 0:
                out.pop()
            out.append(p)
        out.pop()
        return out

    return np.array(chain(lst) + chain(lst[::-1]), dtype=float)


def sweep_rectangles(hull: np.ndarray, step_deg: float = 0.5) -> list[Rectangle]:
    if len(hull) == 0:
        raise ValueError("Empty hull: no footprint can be computed.")
    if not step_deg > 0:
        raise ValueError("step_deg must be positive.")
    degs = np.arange(0.0, 90.0, step_deg)
    rad = np.radians(degs)
    c, s = np.cos(rad)[:, None], np.sin(rad)[:, None]
    x, y = hull[:, 0][None, :], hull[:, 1][None, :]
    u = x * c + y * s
    v = -x * s + y * c
    a = u.max(axis=1) - u.min(axis=1)
    b = v.max(axis=1) - v.min(axis=1)
    out: list[Rectangle] = []
    for deg, ua, vb in zip(degs, a, b):
        # the length must end up on X (the crate is built with its length along X): when the long side lands on Y, turn a quarter
        if ua >= vb:
            out.append(Rectangle(float(ua), float(vb), float(deg), float(ua * vb)))
        else:
            out.append(Rectangle(float(vb), float(ua), float(deg + 90.0), float(ua * vb)))
    return out


def minimal_width_rectangle(hull: np.ndarray, step_deg: float = 0.5) -> Rectangle:
    candidates = sweep_rectangles(hull, step_deg)
    transportable = [r for r in candidates if r.length_mm <= USABLE_LENGTH_MM]
    pool = transportable or candidates
    best = pool[0]
    for r in pool[1:]:
        if abs(r.width_mm - best.width_mm) > 0.5:
            if r.width_mm < best.width_mm:
                best = r
        elif r.area_mm2 < best.area_mm2:
            best = r
    return best


def aligned_cloud(cloud: np.ndarray, up: str, scale: float = 1.0) -> np.ndarray:
    """Re-orient so the chosen machine axis points to world +Z (a proper rotation: no mirror, so the yaw sign stays right)."""
    p = cloud * scale
    x, y, z = p[:, 0], p[:, 1], p[:, 2]
    if up == "z":
        return np.column_stack([x, y, z])
    if up == "x":
        return np.column_stack([-z, y, x])        # -90 degrees about Y: +X goes to +Z
    if up == "y":
        return np.column_stack([x, -z, y])        # +90 degrees about X: +Y goes to +Z
    raise ValueError("up must be x, y or z.")


def naive_footprint(cloud: np.ndarray, up: str, scale: float = 1.0) -> Triplet:
    """The file-aligned box: the 'before'."""
    if up not in AXES:
        raise ValueError("up must be x, y or z.")
    ext = (cloud.max(axis=0) - cloud.min(axis=0)) * scale
    u = AXES.index(up)
    a, b = [ext[i] for i in range(3) if i != u]
    return Triplet(float(max(a, b)), float(min(a, b)), float(ext[u]))


def oriented_footprint(cloud: np.ndarray, up: str, scale: float = 1.0, step_deg: float = 0.5) -> OrientedFootprint:
    aligned = aligned_cloud(cloud, up, scale)
    hull = convex_hull_2d(aligned[:, :2])
    rect = minimal_width_rectangle(hull if len(hull) >= 3 else np.unique(aligned[:, :2], axis=0), step_deg)
    return OrientedFootprint(rect.length_mm, rect.width_mm, float(aligned[:, 2].max() - aligned[:, 2].min()), rect.yaw_deg, rect.area_mm2)


@dataclass(frozen=True)
class PoseInput:
    pose: str                    # reference | A | B | C
    label: str
    footprint: Triplet
    lying: bool


@dataclass(frozen=True)
class PosesResult:
    unit: UnitResolution
    reference: OrientedFootprint
    oriented: list[tuple[str, OrientedFootprint]]
    poses: list[PoseInput]
    area_gain_pct: float


def build_poses(points, declared_up: str = "z", unit_choice: str = "auto") -> PosesResult:
    """The naive reference plus three poses (one per machine axis pointing up). Pose A is always the machine as the user sees it."""
    cloud = as_cloud(points)
    if declared_up not in AXES:
        raise ValueError("declared_up must be x, y or z.")
    raw = naive_footprint(cloud, declared_up, 1.0)
    unit = resolve_unit(unit_choice, max(raw.length_mm, raw.width_mm, raw.height_mm))
    naive = naive_footprint(cloud, declared_up, unit.scale)
    reference = OrientedFootprint(naive.length_mm, naive.width_mm, naive.height_mm, 0.0, naive.length_mm * naive.width_mm)
    order = [declared_up, *[a for a in AXES if a != declared_up]]
    oriented = [(axis, oriented_footprint(cloud, axis, unit.scale)) for axis in order]
    poses = [PoseInput("reference", "CAD frame (naive)", naive, False)]
    for i, (axis, fp) in enumerate(oriented):
        letter = "ABC"[i]
        poses.append(PoseInput(letter, f"Pose {letter}, {'upright' if i == 0 else f'laid on {axis.upper()}'}", fp.triplet(), axis != declared_up))
    upright = oriented[0][1]
    return PosesResult(unit, reference, oriented, poses, (1.0 - upright.area_mm2 / reference.area_mm2) * 100.0)


def poses_from_dimensions(length_mm: float, width_mm: float, height_mm: float, unit_choice: str = "mm") -> PosesResult:
    """No mesh, just the machine's bounding dimensions: the three poses are the three ways to stand a box (no yaw gain possible)."""
    dims = [float(length_mm), float(width_mm), float(height_mm)]
    if not all(d > 0 and np.isfinite(d) for d in dims):
        raise ValueError("length, width and height must be positive numbers.")
    unit = resolve_unit(unit_choice, max(dims))
    d = [v * unit.scale for v in dims]
    standing = [(Triplet(max(d[0], d[1]), min(d[0], d[1]), d[2]), "z"),
                (Triplet(max(d[1], d[2]), min(d[1], d[2]), d[0]), "x"),
                (Triplet(max(d[0], d[2]), min(d[0], d[2]), d[1]), "y")]
    ref = Triplet(d[0], d[1], d[2]) if d[0] >= d[1] else Triplet(d[1], d[0], d[2])
    reference = OrientedFootprint(ref.length_mm, ref.width_mm, ref.height_mm, 0.0, ref.length_mm * ref.width_mm)
    poses = [PoseInput("reference", "CAD frame (naive)", ref, False)]
    oriented = []
    for i, (t, axis) in enumerate(standing):
        letter = "ABC"[i]
        oriented.append((axis, OrientedFootprint(t.length_mm, t.width_mm, t.height_mm, 0.0, t.length_mm * t.width_mm)))
        poses.append(PoseInput(letter, f"Pose {letter}, {'upright' if i == 0 else f'laid on {axis.upper()}'}", t, i != 0))
    return PosesResult(unit, reference, oriented, poses, 0.0)


def place_cloud(cloud: np.ndarray, up: str, yaw_deg: float, scale: float = 1.0) -> tuple[np.ndarray, tuple[float, float, float]]:
    """The machine as it sits in the crate: aligned so `up` points to +Z, then turned by -yaw about Z so the footprint's length lies
    on X and its width on Y. Returns the points and their extents. If the sign of the yaw were wrong the machine would turn the wrong
    way and overhang its own crate with no calculation complaining, so this is what the tests check against the announced footprint."""
    p = aligned_cloud(cloud, up, scale)
    th = np.radians(-yaw_deg)
    c, s = np.cos(th), np.sin(th)
    q = np.column_stack([p[:, 0] * c - p[:, 1] * s, p[:, 0] * s + p[:, 1] * c, p[:, 2]])
    ext = q.max(axis=0) - q.min(axis=0)
    return q, (float(ext[0]), float(ext[1]), float(ext[2]))
