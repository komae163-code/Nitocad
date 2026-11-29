"""
Crate sizing: a pure function from a machine footprint and mass to a crate (inner and outer size, skids, tare, gross mass),
and the crate as a list of boxes.

Only boxes: no fillets, no real joinery, no screws. Same inputs, same outputs, no CAD. The OUTER size is what gets checked
against a transport gauge, never the machine's own footprint (blocking, panels and especially skids add 100 to 200 mm).

Ported from AutoCrate's src/moteur/structure.ts and src/engine/caisse.ts (MIT, (c) 2026 Yacine Ourtanane). The per-column
machine blocking in engine/calage.ts is not ported (it needs a mesh slicing step); the tare includes an allowance for it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import assumptions as A
from .footprint import Triplet


@dataclass(frozen=True)
class Crate:
    machine: Triplet
    outer: Triplet
    inner: Triplet
    skid_height_mm: float
    skid_width_mm: float
    skid_count: int
    floor_thickness_mm: float
    panel_thickness_mm: float
    stud_spacing_mm: float
    clearance_mm: float
    tare_kg: int
    gross_kg: int
    has_solid_wood: bool = True


@dataclass(frozen=True)
class Box:
    name: str
    x: float
    y: float
    z: float
    width: float     # along X
    depth: float     # along Y
    height: float    # along Z


def _mm3_to_m3(v: float) -> float:
    return v / 1e9


def js_round(x: float) -> int:
    """Round half up, like JavaScript's Math.round (Python's round() rounds half to even)."""
    return int(math.floor(x + 0.5))


def blocking_allowance_mm3(inner: Triplet, clearance_mm: float) -> float:
    """Timber volume of the blocking, estimated from the crate size alone. Deliberately conservative: it feeds the tare, so it is
    better to announce a crate slightly too heavy than slightly too light."""
    rails = 2 * inner.length_mm * A.RAIL_MM * A.RAIL_MM
    depth = max(min(clearance_mm, A.SOLID_BLOCK_MAX_MM), 2 * A.SPACER_THICKNESS_MM)
    stops = 2 * A.STOPS_PER_WALL * A.STOP_WIDTH_MM * depth * A.STOP_HEIGHT_MM
    cross = 2 * A.CROSSMEMBER_MM * inner.width_mm * A.CROSSMEMBER_MM
    return rails + stops + cross


def build_crate(machine: Triplet, mass_kg: float) -> Crate:
    if not (machine.length_mm > 0 and machine.width_mm > 0 and machine.height_mm > 0):
        raise ValueError("Invalid machine footprint: all three dimensions must be positive.")
    if not (mass_kg > 0 and math.isfinite(mass_kg)):
        raise ValueError("Invalid mass: a STEP file carries no material, so the mass is entered by hand and must be positive.")
    skid_h, skid_w = A.skid_for(mass_kg)
    clearance = A.CLEARANCE_MM
    stud_t = A.STUD_THICKNESS_MM
    inner = Triplet(machine.length_mm + 2 * clearance, machine.width_mm + 2 * clearance, machine.height_mm + A.TOP_CLEARANCE_MM)
    floor = A.floor_thickness_mm(mass_kg)
    t = A.PANEL_THICKNESS_MM
    outer = Triplet(inner.length_mm + 2 * (stud_t + t), inner.width_mm + 2 * (stud_t + t), skid_h + floor + inner.height_mm + t)
    skids = A.skid_count(outer.length_mm)
    spacing = A.stud_spacing_mm(max(outer.length_mm, outer.width_mm), mass_kg)

    skid_vol = skids * skid_h * skid_w * outer.width_mm
    floor_vol = outer.length_mm * outer.width_mm * floor
    stud_count = math.ceil(2 * (outer.length_mm + outer.width_mm) / spacing)
    stud_vol = stud_count * stud_t * A.STUD_DEPTH_MM * inner.height_mm
    panel_area = 2 * outer.length_mm * outer.height_mm + 2 * outer.width_mm * outer.height_mm + outer.length_mm * outer.width_mm
    solid_m3 = _mm3_to_m3(skid_vol + floor_vol + stud_vol + blocking_allowance_mm3(inner, clearance))
    ply_m3 = _mm3_to_m3(panel_area * t)
    tare = js_round(solid_m3 * A.WOOD_DENSITY_KG_M3 + ply_m3 * A.PLYWOOD_DENSITY_KG_M3)
    return Crate(machine, outer, inner, skid_h, skid_w, skids, floor, t, spacing, clearance, tare, js_round(mass_kg + tare))


def crate_quantities(c: Crate) -> tuple[float, float]:
    """(panel area in m2, solid timber in m3): what the crate costs to make follows these, not the empty space in the middle."""
    o, i = c.outer, c.inner
    panel_m2 = (2 * o.length_mm * o.height_mm + 2 * o.width_mm * o.height_mm + o.length_mm * o.width_mm) / 1e6
    studs = math.ceil(2 * (o.length_mm + o.width_mm) / c.stud_spacing_mm)
    wood_m3 = _mm3_to_m3(c.skid_count * c.skid_height_mm * c.skid_width_mm * o.width_mm + o.length_mm * o.width_mm * c.floor_thickness_mm
                         + studs * A.STUD_THICKNESS_MM * A.STUD_DEPTH_MM * i.height_mm + blocking_allowance_mm3(i, c.clearance_mm))
    return panel_m2, wood_m3


def is_stackable(c: Crate) -> bool:
    slenderness = c.outer.height_mm / min(c.outer.length_mm, c.outer.width_mm)
    return c.gross_kg <= A.STACKABLE_MAX_GROSS_KG and slenderness <= A.STACKABLE_MAX_SLENDERNESS


def crate_boxes(c: Crate) -> list[Box]:
    """The crate as boxes. Origin at the crate centre in X and Y, z = 0 under the skids. The stacking in Z matches the
    verdict exactly (skids, floor, inner volume, roof panel), so the drawn crate is the one that was checked against the gauge."""
    o, inner, t, floor = c.outer, c.inner, c.panel_thickness_mm, c.floor_thickness_mm
    L, W = o.length_mm, o.width_mm
    x0, y0 = -L / 2, -W / 2
    z_floor = c.skid_height_mm
    z_floor_top = z_floor + floor
    z_roof = z_floor_top + inner.height_mm
    boxes: list[Box] = []
    n = c.skid_count
    for i in range(n):
        x = -c.skid_width_mm / 2 if n == 1 else x0 + i * (L - c.skid_width_mm) / (n - 1)
        boxes.append(Box(f"skid_{i + 1}", x, y0, 0.0, c.skid_width_mm, W, c.skid_height_mm))      # full-width: forks enter on the long sides
    boxes.append(Box("floor", x0, y0, z_floor, L, W, floor))
    st, sd, spacing = A.STUD_THICKNESS_MM, A.STUD_DEPTH_MM, c.stud_spacing_mm
    along_x = max(2, round_half_up((L - 2 * t) / spacing) + 1)
    along_y = max(2, round_half_up((W - 2 * t) / spacing) + 1)
    for i in range(along_x):
        x = x0 + t + i * (L - 2 * t - sd) / (along_x - 1)
        for side, y in (("a", y0 + t), ("b", y0 + W - t - st)):
            boxes.append(Box(f"stud_long_{i + 1}_{side}", x, y, z_floor_top, sd, st, inner.height_mm))
    for i in range(1, along_y - 1):                 # end walls skip the corners: the long-side studs already hold them
        y = y0 + t + i * (W - 2 * t - sd) / (along_y - 1)
        for side, x in (("a", x0 + t), ("b", x0 + L - t - st)):
            boxes.append(Box(f"stud_end_{i}_{side}", x, y, z_floor_top, st, sd, inner.height_mm))
    wall_h = z_roof - z_floor_top
    boxes += [
        Box("panel_long_a", x0, y0, z_floor_top, L, t, wall_h),
        Box("panel_long_b", x0, y0 + W - t, z_floor_top, L, t, wall_h),
        # the end panels are shortened so they do not overlap the long ones (an exported STEP would carry the material twice)
        Box("panel_end_a", x0, y0 + t, z_floor_top, t, W - 2 * t, wall_h),
        Box("panel_end_b", x0 + L - t, y0 + t, z_floor_top, t, W - 2 * t, wall_h),
        Box("roof", x0, y0, z_roof, L, W, t),
    ]
    return boxes


def round_half_up(x: float) -> int:
    return js_round(x)


def boxes_envelope(boxes: list[Box]):
    lo = [min(b.x for b in boxes), min(b.y for b in boxes), min(b.z for b in boxes)]
    hi = [max(b.x + b.width for b in boxes), max(b.y + b.depth for b in boxes), max(b.z + b.height for b in boxes)]
    return lo, hi, [hi[i] - lo[i] for i in range(3)]
