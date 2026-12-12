"""Sizes for the detailed ball bearing and the split pillow-block housing. Pure arithmetic, no CadQuery.

The CadQuery builders in cad_templates/bearings.py take every number from here, so the sizes can be
checked (and tested) without a kernel.

Deep-groove ball bearing
    ISO 15 gives only bore d, outside diameter D and width B. The ball size and count are not in that
    table, so they are typical proportions, not a catalogue's:
        ball diameter   0.294 x (D - d), at most 0.7 x B      (6205: 7.9 mm, real 7.94)
        ball count      as many as fit at 1.5 balls diameters of pitch   (6205: 10, real 9)
    The raceway groove is a hair tighter than the ball (0.46 x ball diameter against 0.5). Real bearings
    are looser, but a ball that only touches its groove leaves the ring, balls and cage as separate solids,
    and the kernel's boolean can fail on a tangent touch. With a 0.04 x ball diameter overlap the bearing
    fuses into ONE solid, which is what the assembly checks, the mass and the export expect.
    The cage is a plain band through the ball centres. Seals are optional flat discs.

Split pillow-block housing
    One solid with a shallow groove along the split line, a bearing seat for each bearing, a smaller
    through-bore for the shaft, cap-bolt holes either side of the bore and slotless round mounting holes
    in the foot. Shaft along +Z, z from 0 to the housing length. The shaft axis is the origin, the cap
    is above it (+Y) and the foot below (-Y).
"""
from __future__ import annotations

import math
from typing import Any

BALL_PER_RADIAL = 0.294          # ball diameter as a share of (D - d)
BALL_MAX_OF_WIDTH = 0.7
GROOVE_RATIO = 0.46              # groove radius / ball diameter (ball is 0.5)
SHOULDER_RATIO = 0.30            # ring shoulder distance from the ball pitch circle / ball diameter
BALL_SPACING = 1.5               # ball diameters of pitch circle per ball
MIN_WALL_MM = 0.8


def ball_bearing_plan(d: float, D: float, B: float, seals: bool = False) -> dict[str, Any] | None:
    """The numbers for a detailed bearing, or None when the size is too small or too odd to detail
    (the template then builds the plain ring it always did)."""
    if not (0 < d < D and B > 0):
        return None
    r_bore, r_out = d / 2, D / 2
    r_m = (r_bore + r_out) / 2
    dw = min(BALL_PER_RADIAL * (D - d), BALL_MAX_OF_WIDTH * B)
    if dw < 1.0:
        return None
    ball_r = dw / 2
    rg = GROOVE_RATIO * dw
    sh = SHOULDER_RATIO * dw
    r_in_sh, r_out_sh = r_m - sh, r_m + sh                 # ring shoulders either side of the balls
    zc = B / 2
    half_open = math.sqrt(rg * rg - sh * sh)               # the groove opens this far above and below zc
    wall_in = (r_m - rg) - r_bore                          # ring material under the groove
    wall_out = r_out - (r_m + rg)
    if wall_in < MIN_WALL_MM or wall_out < MIN_WALL_MM or zc - half_open < 0.4:
        return None
    n = max(5, int(math.pi * 2 * r_m / (BALL_SPACING * dw)))
    plan: dict[str, Any] = {
        "d": d, "D": D, "B": B, "r_bore": r_bore, "r_out": r_out, "r_pitch": r_m,
        "ball_diameter": dw, "ball_radius": ball_r, "ball_count": n, "zc": zc,
        "groove_radius": rg, "inner_shoulder": r_in_sh, "outer_shoulder": r_out_sh, "groove_half_open": half_open,
        "ball_overlap": ball_r - rg, "wall_inner": wall_in, "wall_outer": wall_out,
        "cage": {"r_in": r_m - 0.12 * dw, "r_out": r_m + 0.12 * dw, "half_height": 0.15 * dw},
        "seals": None,
    }
    if seals:
        t = min(0.8, 0.12 * B)
        z_open = zc - half_open                            # the seal must sit below the groove opening
        r_in, r_o = r_in_sh - 0.4, r_out_sh + 0.4          # reaches 0.4 mm into each ring so it fuses
        if 0.25 + t < z_open - 0.2 and r_in > r_bore + 0.3 and r_o < r_out - 0.3:
            plan["seals"] = {"thickness": t, "z_low": 0.25, "z_high": B - 0.25 - t, "r_in": r_in, "r_out": r_o}
    return plan


def ball_positions(plan: dict[str, Any]) -> list[tuple[float, float]]:
    """(x, y) of every ball centre on the pitch circle."""
    n, r = plan["ball_count"], plan["r_pitch"]
    return [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n)) for i in range(n)]


def ring_profiles(plan: dict[str, Any]) -> dict[str, list]:
    """Half-section outlines (r, z) of the two rings. Entries are points, or ("arc", mid, end) for the groove."""
    r_b, r_o, B, zc = plan["r_bore"], plan["r_out"], plan["B"], plan["zc"]
    ri, ro, rg, h, rm = plan["inner_shoulder"], plan["outer_shoulder"], plan["groove_radius"], plan["groove_half_open"], plan["r_pitch"]
    inner = [(r_b, 0.0), (ri, 0.0), (ri, zc - h), ("arc", (rm - rg, zc), (ri, zc + h)), (ri, B), (r_b, B)]
    outer = [(ro, 0.0), (r_o, 0.0), (r_o, B), (ro, B), (ro, zc + h), ("arc", (rm + rg, zc), (ro, zc - h))]
    return {"inner": inner, "outer": outer}


def bearing_ring_volume(d: float, D: float, B: float) -> float:
    return math.pi / 4 * (D * D - d * d) * B


# ------------------------------------------------------------------ housing ---

def _clearance_hole(bolt_d: float) -> float:
    return bolt_d + (1.0 if bolt_d <= 8 else 1.5 if bolt_d <= 16 else 2.0)


def pillow_block_plan(D: float, B: float, d: float, seats: int = 1,
                      mount_bolt_d: float = 8.0, cap_bolt_d: float | None = None) -> dict[str, Any]:
    """Sizes for a housing that holds `seats` bearings of outside diameter D and width B on a shaft of diameter d.
    Raises ValueError for sizes that cannot work."""
    if seats not in (1, 2):
        raise ValueError("seats must be 1 or 2")
    if not (D > d > 0 and B > 0):
        raise ValueError("need bearing outside diameter > shaft diameter > 0 and a positive bearing width")
    if mount_bolt_d <= 0 or (cap_bolt_d is not None and cap_bolt_d <= 0):
        raise ValueError("bolt diameters must be positive")
    R = D / 2
    cap_bolt = cap_bolt_d if cap_bolt_d else (8.0 if D <= 62 else 10.0 if D <= 100 else 12.0)
    wall = max(14.0, 0.3 * D, 1.8 * _clearance_hole(cap_bolt))
    Rt = R + wall                                         # outer radius of the cap's arch, and half the body width
    lip = max(3.0, 0.1 * D)                               # shoulder that holds the bearing's outer ring
    through_r = max(d / 2 + 1.5, R - lip)
    if through_r > R - 1.5:                                # shaft almost as big as the seat: keep a 1.5 mm lip
        through_r = R - 1.5
    if through_r < d / 2 + 0.5:
        raise ValueError("the shaft is too large for a seat this size")
    end_wall = max(4.0, 0.12 * D)
    gap = 4.0
    length = 2 * end_wall + seats * B + (seats - 1) * gap
    seat_starts = [end_wall + k * (B + gap) for k in range(seats)]
    foot_t = max(8.0, 0.18 * D)
    mount_hole = _clearance_hole(mount_bolt_d)
    cap_hole = _clearance_hole(cap_bolt)
    lug = max(16.0, 2.2 * mount_hole)
    foot_w = 2 * Rt + 2 * lug
    mount_x = Rt + lug / 2
    mount_z = [0.22 * length, 0.78 * length] if length >= 60 else [length / 2]
    cap_x = R + wall / 2
    cap_z = [0.3 * length, 0.7 * length] if length >= 70 else [length / 2]
    if cap_x - cap_hole / 2 <= R + 1.0 or cap_x + cap_hole / 2 >= Rt - 1.0:
        raise ValueError("no room for the cap bolt beside the seat")
    return {
        "seat_radius": R, "seat_width": B, "seat_starts": seat_starts, "through_radius": through_r,
        "length": length, "end_wall": end_wall, "outer_radius": Rt, "wall": wall,
        "foot_thickness": foot_t, "foot_width": foot_w, "mount_hole": mount_hole, "mount_x": mount_x, "mount_z": mount_z,
        "cap_hole": cap_hole, "cap_x": cap_x, "cap_z": cap_z, "cap_bolt": cap_bolt, "mount_bolt": mount_bolt_d,
        "axis_height": Rt,                                 # shaft axis above the foot's underside
        "split_groove": {"height": 0.6, "depth": 1.2},
        "shaft_diameter": d,
    }
