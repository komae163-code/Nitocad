"""
Electronics enclosure template: a printable case and lid sized to a dev board.

All the decisions (case size, board placement, which wall gets which cutout, standoffs, lid screw bosses, vents)
are made by the pure-Python resolver in the `enclosure` package; this file only turns that layout into solids, so
it contains no sizing logic of its own.

Expected params (millimetres; every one optional):
- board: library id such as "rpi4b", "rpi5", "uno-r3", "esp32-devkitc" (21 boards, see enclosure/boards.json),
  or "none" for an empty case of inner_length_mm x inner_width_mm x inner_height_mm
- board_rotation_deg: 0, 90, 180 or 270
- part: "both" (case and lid side by side on one plate, default), "case" or "lid"
- wall_mm, floor_mm, corner_radius_mm, side_clearance_mm, top_clearance_mm, standoff_height_mm
- lid_style: "screw" (four corner screws, default) or "slip" (friction-fit lip only);
  lid_thickness_mm, lip_height_mm, lip_clearance_mm, lid_screw_diameter_mm
- ports: "default", "all", "none", or a list of the board's port ids; port_margin_mm
- vent_walls: list from N, E, S, W, lid; vent_slot_width_mm, vent_gap_mm
- cutouts: list of {wall: N|E|S|W|lid, shape: rect|circle, cx, z, w, h, d, label}
  (cx is measured along the wall from its left end seen from outside, z up from the inside floor; on the lid, cx and z
  are the position from the inside corner)
- auto_size (default true) and inner_length_mm / inner_width_mm / inner_height_mm for a manual size

Raises ValueError with a plain reason when a parameter is unusable. `describe_enclosure(params)` returns the resolved
layout (sizes, warnings, hardware) without building any geometry.
"""
import cadquery as cq

from enclosure.layout import EnclosureInputError, resolve, to_dict, wall_cut_box
from ._safe_ops import safe_fillet

_PART_CHOICES = ("both", "case", "lid")


def _box(x0, y0, z0, x1, y1, z1):
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def _rounded(x0, y0, z0, length, width, height, radius, warnings, label):
    body = _box(x0, y0, z0, x0 + length, y0 + width, z0 + height)
    r = min(radius, length / 2 - 0.01, width / 2 - 0.01)
    if r > 0.05:
        body = safe_fillet(body, r, "|Z", warnings=warnings, label=label)
    return body


def _post(x, y, od, inner_d, z0, height):
    wp = cq.Workplane("XY").workplane(offset=z0).center(x, y).circle(od / 2)
    if inner_d > 0:
        wp = wp.circle(inner_d / 2)
    return wp.extrude(height)


def _horizontal_hole(layout, c):
    """A round hole through an N/S/E/W wall."""
    o, w = layout.outer, layout.wall
    r = c.width / 2
    zc = c.z0 + r
    mid = c.along0 + r
    depth = w + 2.0
    if c.wall == "S":
        return cq.Solid.makeCylinder(r, depth, cq.Vector(mid, -1.0, zc), cq.Vector(0, 1, 0))
    if c.wall == "N":
        return cq.Solid.makeCylinder(r, depth, cq.Vector(mid, o["W"] - w - 1.0, zc), cq.Vector(0, 1, 0))
    if c.wall == "W":
        return cq.Solid.makeCylinder(r, depth, cq.Vector(-1.0, mid, zc), cq.Vector(1, 0, 0))
    return cq.Solid.makeCylinder(r, depth, cq.Vector(o["L"] - w - 1.0, mid, zc), cq.Vector(1, 0, 0))


def _build_case(layout, warnings):
    o, i = layout.outer, layout.inner
    body = _rounded(0, 0, 0, o["L"], o["W"], o["H"], layout.corner_r, warnings, "case corners")
    cavity = _rounded(layout.wall, layout.wall, layout.floor, i["L"], i["W"], i["H"] + 1.0, layout.cavity_corner_r, warnings, "cavity corners")
    case = body.cut(cavity)
    for s in layout.standoffs:
        case = case.union(_post(s.x, s.y, s.od, s.id, s.z0, s.h))
    for b in layout.bosses:
        case = case.union(_post(b.x, b.y, b.od, b.id, b.z0, b.h))
    for p in layout.tray_posts:
        case = case.union(cq.Workplane("XY").workplane(offset=p.z0).polyline(p.points).close().extrude(p.h))
    for pad in layout.tray_pads:
        case = case.union(_box(pad.x0, pad.y0, pad.z0, pad.x0 + pad.w, pad.y0 + pad.h, pad.z0 + pad.height))
    for c in layout.wall_cutouts:
        if c.shape == "circle":
            case = case.cut(_horizontal_hole(layout, c))
        else:
            case = case.cut(_box(*wall_cut_box(layout, c)))
    return case


def _build_lid(layout, warnings):
    o, lid = layout.outer, layout.lid
    ox = layout.lid_offset_x
    plate = _rounded(ox, 0, 0, o["L"], o["W"], lid.thickness, layout.corner_r, warnings, "lid corners")
    if lid.lip:
        lp = lid.lip
        ring = _rounded(ox + lp["out_x0"], lp["out_y0"], lid.thickness, lp["out_l"], lp["out_w"], lp["h"], lp["r"], warnings, "lip outer")
        hollow = _box(ox + lp["in_x0"], lp["in_y0"], lid.thickness - 0.01, ox + lp["in_x0"] + lp["in_l"], lp["in_y0"] + lp["in_w"], lid.thickness + lp["h"] + 1.0)
        ring = ring.cut(hollow)
        for n in lid.boss_notches:
            ring = ring.cut(_post(ox + n["x"], n["y"], n["d"], 0, lid.thickness - 0.1, lp["h"] + 0.5))
        plate = plate.union(ring)
    for h in lid.screw_holes:
        plate = plate.cut(_post(ox + h["x"], h["y"], h["d"], 0, -0.5, lid.thickness + 1.0))
    for c in lid.cutouts:
        if c.shape == "circle":
            plate = plate.cut(_post(ox + c.x0 + c.w / 2, c.y0 + c.h / 2, c.w, 0, -0.5, lid.thickness + 1.0))
        else:
            plate = plate.cut(_box(ox + c.x0, c.y0, -0.5, ox + c.x0 + c.w, c.y0 + c.h, lid.thickness + 0.5))
    return plate


def describe_enclosure(params: dict) -> dict:
    try:
        return to_dict(resolve(params))
    except EnclosureInputError as error:
        raise ValueError(str(error)) from error


def generate_enclosure(params: dict) -> cq.Workplane:
    part = params.get("part", "both")
    if part not in _PART_CHOICES:
        raise ValueError("part must be 'both', 'case' or 'lid'.")
    try:
        layout = resolve(params)
    except EnclosureInputError as error:
        raise ValueError(str(error)) from error
    warnings: list = []
    if part == "case":
        return _build_case(layout, warnings)
    if part == "lid":
        return _build_lid(layout, warnings)
    return _build_case(layout, warnings).union(_build_lid(layout, warnings))
