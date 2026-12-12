"""Detailed ball bearing and split pillow-block housing. Sizes come from bearing_geometry.py.

Conventions match the other templates: the shaft axis is +Z, a bearing's base sits on z=0 and rises by its
width, a housing runs from z=0 to its length with the shaft axis through the origin (cap +Y, foot -Y).

UNVERIFIED in the environment this was written in (no CadQuery kernel). tests/test_bearing_templates.py
covers it wherever CadQuery is installed. Every detailed build is checked (valid solid, plausible volume) and
falls back to the plain ring the template always made, so a kernel problem never breaks an assembly.
Deliberately no fillets or chamfers (see _safe_ops.py).
"""
import math

import cadquery as cq

import bearing_geometry as bg


def _ring(d: float, D: float, B: float) -> cq.Workplane:
    """The plain ring: bore, outside diameter, width. Also the fallback for the detailed bearing."""
    return cq.Workplane("XY").circle(D / 2).circle(d / 2).extrude(B)


def _revolve_profile(profile: list) -> cq.Workplane:
    """Revolve a half-section [(r, z) | ("arc", mid, end)] 360 degrees about Z, the way the O-ring does:
    on the XZ plane local x is X and local y is Z, so the axis is local (0, 1, 0)."""
    wp = cq.Workplane("XZ").moveTo(*profile[0])
    for item in profile[1:]:
        if item[0] == "arc":
            wp = wp.threePointArc(item[1], item[2])
        else:
            wp = wp.lineTo(*item)
    return wp.close().revolve(360, (0, 0, 0), (0, 1, 0))


def _plausible(wp: cq.Workplane, d: float, D: float, B: float) -> bool:
    try:
        shape = wp.val()
        if not shape.isValid():
            return False
        ring = bg.bearing_ring_volume(d, D, B)
        return 0.15 * ring < shape.Volume() < 1.02 * ring
    except Exception:  # noqa: BLE001 - any kernel trouble means "use the plain ring"
        return False


def build_ball_bearing(d: float, D: float, B: float, seals: bool = False) -> cq.Workplane:
    """Inner and outer ring with a raceway groove, balls, a cage band and optional seals, fused into one solid."""
    plan = bg.ball_bearing_plan(d, D, B, seals=seals)
    if plan is None:
        return _ring(d, D, B)
    try:
        prof = bg.ring_profiles(plan)
        result = _revolve_profile(prof["inner"])
        pts = bg.ball_positions(plan)
        balls = (cq.Workplane("XY").workplane(offset=plan["zc"]).pushPoints(pts)
                 .sphere(plan["ball_radius"], combine=False))
        result = result.union(balls)
        c = plan["cage"]
        cage = (cq.Workplane("XY").workplane(offset=plan["zc"] - c["half_height"])
                .circle(c["r_out"]).circle(c["r_in"]).extrude(2 * c["half_height"]))
        result = result.union(cage).union(_revolve_profile(prof["outer"]))
        s = plan["seals"]
        if s:
            for z in (s["z_low"], s["z_high"]):
                disc = (cq.Workplane("XY").workplane(offset=z).circle(s["r_out"]).circle(s["r_in"]).extrude(s["thickness"]))
                result = result.union(disc)
    except Exception:  # noqa: BLE001
        return _ring(d, D, B)
    return result if _plausible(result, d, D, B) else _ring(d, D, B)


def build_pillow_block(D: float, B: float, d: float, seats: int = 1, mount_bolt_d: float = 8.0,
                       cap_bolt_d: float | None = None) -> cq.Workplane:
    """Housing: arched cap and square lower body in one extrusion, a foot plate, bearing seats, a through-bore,
    cap-bolt holes, mounting holes and a shallow groove along the split line."""
    p = bg.pillow_block_plan(D, B, d, seats, mount_bolt_d, cap_bolt_d)
    Rt, L = p["outer_radius"], p["length"]
    # body: lower block from y=-Rt to 0, arch above the axis, one outline, extruded along +Z
    body = (cq.Workplane("XY").moveTo(-Rt, -Rt).lineTo(Rt, -Rt).lineTo(Rt, 0)
            .threePointArc((0, Rt), (-Rt, 0)).close().extrude(L))
    foot = cq.Workplane("XY").box(p["foot_width"], p["foot_thickness"], L, centered=(True, False, False)).translate((0, -Rt, 0))
    body = body.union(foot)
    # shaft through-bore, then each bearing seat
    body = body.cut(cq.Workplane("XY").workplane(offset=-1).circle(p["through_radius"]).extrude(L + 2))
    for z0 in p["seat_starts"]:
        body = body.cut(cq.Workplane("XY").workplane(offset=z0).circle(p["seat_radius"]).extrude(p["seat_width"]))
    # mounting holes: straight down through the foot lugs
    mount = [(sx * p["mount_x"], z) for sx in (-1, 1) for z in p["mount_z"]]
    body = body.cut(cq.Workplane("XZ").workplane(offset=-(Rt + 1)).pushPoints(mount)
                    .circle(p["mount_hole"] / 2).extrude(2 * Rt + 2))
    # cap-bolt holes: from the top of the cap down to the foot's top face
    cap = [(sx * p["cap_x"], z) for sx in (-1, 1) for z in p["cap_z"]]
    depth = 2 * Rt + 1 - p["foot_thickness"]
    body = body.cut(cq.Workplane("XZ").workplane(offset=-(Rt + 1)).pushPoints(cap)
                    .circle(p["cap_hole"] / 2).extrude(depth))
    # the split line: a shallow groove down both sides
    g = p["split_groove"]
    for sx in (-1, 1):
        body = body.cut(cq.Workplane("XY").box(g["depth"] + 1.0, g["height"], L + 2)
                        .translate((sx * (Rt - g["depth"] / 2 + 0.5), 0, L / 2)))
    return body


def _detail(params: dict) -> str:
    """\"detailed\" (default) or \"envelope\", the plain ring."""
    value = str(params.get("detail", "detailed")).strip().lower()
    if value not in ("detailed", "envelope"):
        raise ValueError('detail must be "detailed" or "envelope"')
    return value


def _seals(params: dict) -> bool:
    value = params.get("seals", False)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "both", "2rs")
    return bool(value)


def bearing_from_sizes(d: float, D: float, B: float, params: dict) -> cq.Workplane:
    """Shared by the `bearing` and `std_bearing` templates: the ring or the detailed bearing, by `detail`."""
    if _detail(params) == "envelope":
        return _ring(d, D, B)
    return build_ball_bearing(d, D, B, seals=_seals(params))


def generate_pillow_block(params: dict) -> cq.Workplane:
    """
    Split pillow-block housing for one or two deep-groove ball bearings.

    Expected params (either a bearing number or the three sizes):
    - designation: ISO 15 bearing number, e.g. "6205". Sets the seat size and the shaft diameter.
    - bearing_outer_diameter_mm, bearing_width_mm, shaft_diameter_mm: used when there is no designation
    - seats: 1 (default) or 2 bearings, one at each end with a short web between
    - mount_bolt_diameter_mm: foot bolts, default 8
    - cap_bolt_diameter_mm: cap bolts, default from the seat size (8, 10 or 12)

    Shaft axis +Z through the origin, z from 0 to the housing length. Cap +Y, foot -Y. A bearing of width B
    sits at z = end wall (+ B + 4 mm for the second seat); the sizes are in bearing_geometry.pillow_block_plan.
    """
    if params.get("designation"):
        from standards_data import lookup_bearing
        spec = lookup_bearing(params["designation"])
        d, D, B = spec["d"], spec["D"], spec["B"]
    else:
        D = float(params.get("bearing_outer_diameter_mm", 52.0))
        B = float(params.get("bearing_width_mm", 15.0))
        d = float(params.get("shaft_diameter_mm", 25.0))
    cap = params.get("cap_bolt_diameter_mm")
    return build_pillow_block(D, B, d, int(params.get("seats", 1)),
                              float(params.get("mount_bolt_diameter_mm", 8.0)), float(cap) if cap else None)
