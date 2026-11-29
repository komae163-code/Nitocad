"""
Enclosure layout resolver: user-facing parameters in, every cutout, post, boss and vent out as explicit numbers.

Ported from zapim's lib/enclosure/config.ts (MIT, (c) 2026 Kaitane Kircher) for the single-board case. Left out for now:
extra modules on the same floor, wiring harness routing, mounting tabs and the fit-test coupon.

All lengths are millimetres. Case-local frame: origin at the outer south-west-bottom corner of the case, X = length,
Y = width, Z = up; the case occupies [0..outer.L] x [0..outer.W] x [0..outer.H] and is open at the top. The lid is a
second body printed outside-face-down at `lid_offset_x` along +X on the same plate; its (x, y) coordinates are the
ASSEMBLED ones mirrored in Y (the lid flips about the X axis when it is installed), which is already applied below.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .boards import Board, get_board

WALLS = ("N", "E", "S", "W")
LIP_W = 1.8                      # ring thickness of the lid's friction-fit lip
LID_STYLES = ("screw", "slip")
_EDGE_ROT = {"S": "W", "W": "N", "N": "E", "E": "S"}   # +90 degrees counter-clockwise


class EnclosureInputError(ValueError):
    """A parameter is unusable (unknown board, bad rotation, malformed cutout)."""


# ------------------------------------------------------------------ result types

@dataclass
class Cylinder:
    name: str
    x: float
    y: float
    od: float
    id: float            # 0 = solid
    z0: float
    h: float


@dataclass
class Post:
    name: str
    points: list[tuple[float, float]]    # counter-clockwise polygon
    z0: float
    h: float


@dataclass
class Pad:
    name: str
    x0: float
    y0: float
    w: float
    h: float
    z0: float
    height: float


@dataclass
class WallCutout:
    name: str
    label: str
    wall: str            # N | E | S | W
    shape: str           # rect | circle
    along0: float        # low coordinate along the wall (x for N/S, y for E/W); circle: centre - radius
    width: float         # along the wall (rect width, or circle diameter)
    z0: float            # bottom (rect) or centre height - radius (circle)
    height: float        # rect height, or circle diameter


@dataclass
class LidCutout:
    name: str
    label: str
    shape: str           # rect | circle
    x0: float            # print-frame, low corner (rect) or low corner of the circle's bounding box
    y0: float
    w: float
    h: float


@dataclass
class Lid:
    thickness: float
    lip: dict[str, float] | None
    screw_holes: list[dict[str, Any]]
    boss_notches: list[dict[str, Any]]
    cutouts: list[LidCutout]


@dataclass
class Layout:
    board: Board | None
    outer: dict[str, float]
    inner: dict[str, float]
    wall: float
    floor: float
    corner_r: float
    cavity_corner_r: float
    board_origin: dict[str, float] | None
    board_size: dict[str, float] | None
    standoffs: list[Cylinder] = field(default_factory=list)
    tray_posts: list[Post] = field(default_factory=list)
    tray_pads: list[Pad] = field(default_factory=list)
    bosses: list[Cylinder] = field(default_factory=list)
    wall_cutouts: list[WallCutout] = field(default_factory=list)
    lid: Lid | None = None
    lid_offset_x: float = 0.0
    warnings: list[str] = field(default_factory=list)   # problems the person should look at
    notes: list[str] = field(default_factory=list)      # things that were decided for them, informational
    hardware: str | None = None
    params: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------ small helpers

def _r3(v: float) -> float:
    return round(v, 3)


def _clamp(v: float, lo: float, hi: float) -> float:
    return min(max(v, lo), hi)


def _num(params: dict, key: str, default: float) -> float:
    v = params.get(key, default)
    if v is None:
        v = default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise EnclosureInputError(f"{key} must be a number, got {v!r}.")
    return float(v)


def _pad2(n: int) -> str:
    return f"{n:02d}"


def _ident(text: str) -> str:
    out, up = [], True
    for ch in str(text):
        if ch.isalnum():
            out.append(ch.upper() if up else ch)
            up = False
        else:
            up = True
    s = "".join(out)
    return ("n" + s) if s[:1].isdigit() else s


def screw_for_hole(hole_d: float) -> float:
    """Nominal machine-screw size that fits a PCB hole."""
    best = 2.0
    for s in (2.0, 2.5, 3.0, 4.0):
        if s <= hole_d - 0.15:
            best = s
    return best


def _edge_point(edge: str, center: float, L: float, W: float) -> tuple[float, float]:
    return {"S": (center, 0.0), "N": (center, W), "W": (0.0, center), "E": (L, center)}[edge]


def _edge_measure(edge: str, pt: tuple[float, float]) -> float:
    return pt[0] if edge in ("S", "N") else pt[1]


def rotate_board(board: Board, rotation: int):
    """Rotate the board in +90 degree steps about its centre and re-normalise to a south-west origin."""
    L, W = board.length, board.width
    holes = [(h.x, h.y, h.d) for h in board.holes]
    ports = [{"id": p.id, "label": p.label, "edge": p.edge, "center": p.center, "width": p.width, "height": p.height,
              "bottom_z": p.bottom_z} for p in board.ports]
    for _ in range(rotation // 90):
        new_l, new_w = W, L
        holes = [(new_l - y, x, d) for x, y, d in holes]
        rotated = []
        for p in ports:
            edge = _EDGE_ROT[p["edge"]]
            pt = _edge_point(p["edge"], p["center"], L, W)
            rpt = (new_l - pt[1], pt[0])
            rotated.append({**p, "edge": edge, "center": _edge_measure(edge, rpt)})
        ports = rotated
        L, W = new_l, new_w
    return L, W, holes, ports


def boss_positions(inner_l: float, inner_w: float, wall: float, boss_d: float) -> list[tuple[float, float]]:
    inset = boss_d / 2 - 0.6            # embeds 0.6 mm into the walls so the union is solid
    return [(wall + inset, wall + inset), (wall + inner_l - inset, wall + inset),
            (wall + inner_l - inset, wall + inner_w - inset), (wall + inset, wall + inner_w - inset)]


def make_lip(wall: float, inner_l: float, inner_w: float, lip_h: float, lip_clear: float, cavity_r: float):
    """The lid's friction-fit ring in case-local coordinates, or None when there is no room for a printable ring."""
    if lip_h <= 0.4:
        return None
    in_l = inner_l - 2 * lip_clear - 2 * LIP_W
    in_w = inner_w - 2 * lip_clear - 2 * LIP_W
    if in_l <= 0.5 or in_w <= 0.5:
        return None
    return {"out_x0": wall + lip_clear, "out_y0": wall + lip_clear, "out_l": inner_l - 2 * lip_clear,
            "out_w": inner_w - 2 * lip_clear, "in_x0": wall + lip_clear + LIP_W, "in_y0": wall + lip_clear + LIP_W,
            "in_l": in_l, "in_w": in_w, "r": max(cavity_r - lip_clear, 0.4), "h": lip_h}


def _ensure_ccw(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    area = 0.0
    for i, (x1, y1) in enumerate(pts):
        x2, y2 = pts[(i + 1) % len(pts)]
        area += x1 * y2 - x2 * y1
    return pts if area >= 0 else list(reversed(pts))


def wall_cut_box(layout: Layout, c: WallCutout, overshoot: float = 1.0) -> tuple[float, float, float, float, float, float]:
    """(x0, y0, z0, x1, y1, z1) of the box to subtract for a wall cutout, case-local. It reaches `overshoot` outside
    the outer face and the same distance inside the cavity so the cut is clean."""
    o, w = layout.outer, layout.wall
    lo, hi = c.along0, c.along0 + c.width
    z0, z1 = c.z0, c.z0 + c.height
    if c.wall == "S":
        return (lo, -overshoot, z0, hi, w + overshoot, z1)
    if c.wall == "N":
        return (lo, o["W"] - w - overshoot, z0, hi, o["W"] + overshoot, z1)
    if c.wall == "W":
        return (-overshoot, lo, z0, w + overshoot, hi, z1)
    return (o["L"] - w - overshoot, lo, z0, o["L"] + overshoot, hi, z1)


# ------------------------------------------------------------------ the resolver

def _parse_ports(spec: Any, board: Board | None) -> dict[str, bool]:
    if board is None:
        return {}
    if spec in (None, "default"):
        return {p.id: p.default_on for p in board.ports}
    if spec == "all":
        return {p.id: True for p in board.ports}
    if spec == "none":
        return {p.id: False for p in board.ports}
    if isinstance(spec, (list, tuple)):
        wanted = {str(s) for s in spec}
        unknown = wanted - {p.id for p in board.ports}
        if unknown:
            raise EnclosureInputError(f"Unknown port(s) for {board.name}: {sorted(unknown)}. Available: {[p.id for p in board.ports]}.")
        return {p.id: p.id in wanted for p in board.ports}
    raise EnclosureInputError("ports must be 'default', 'all', 'none' or a list of port ids.")


def _custom_cutouts(raw: Any) -> list[dict[str, Any]]:
    if raw in (None, []):
        return []
    if not isinstance(raw, list) or len(raw) > 40:
        raise EnclosureInputError("cutouts must be a list of at most 40 items.")
    out = []
    for i, c in enumerate(raw):
        if not isinstance(c, dict):
            raise EnclosureInputError(f"cutouts[{i}] must be an object.")
        wall = c.get("wall")
        shape = c.get("shape", "rect")
        if wall not in (*WALLS, "lid") or shape not in ("rect", "circle"):
            raise EnclosureInputError(f"cutouts[{i}] needs wall N/E/S/W/lid and shape rect/circle.")
        vals = {k: _num(c, k, 0.0) for k in ("cx", "z", "w", "h", "d")}
        if shape == "rect" and (vals["w"] <= 0 or vals["h"] <= 0):
            raise EnclosureInputError(f"cutouts[{i}]: a rect cutout needs w and h greater than 0.")
        if shape == "circle" and vals["d"] <= 0:
            raise EnclosureInputError(f"cutouts[{i}]: a circle cutout needs d greater than 0.")
        out.append({"id": str(c.get("id", i + 1)), "wall": wall, "shape": shape, "label": str(c.get("label", "custom cutout")), **vals})
    return out


def resolve(params: dict[str, Any]) -> Layout:
    warnings: list[str] = []
    notes: list[str] = []
    board_id = params.get("board", "rpi4b")
    board = None if str(board_id).lower() == "none" else get_board(board_id)
    if board is None and str(board_id).lower() != "none":
        raise EnclosureInputError(f"Unknown board '{board_id}'. Use 'none' for an empty case or one of the library ids.")
    rotation = int(_num(params, "board_rotation_deg", 0))
    if rotation not in (0, 90, 180, 270):
        raise EnclosureInputError("board_rotation_deg must be 0, 90, 180 or 270.")
    style = params.get("lid_style", "screw")
    if style not in LID_STYLES:
        raise EnclosureInputError("lid_style must be 'screw' or 'slip'.")

    def clamped(key: str, default: float, lo: float, hi: float) -> float:
        v = _num(params, key, default)
        c = _clamp(v, lo, hi)
        if c != v:
            warnings.append(f"{key} {v:g} mm is outside {lo:g} to {hi:g} mm; using {c:g} mm.")
        return c

    wall = clamped("wall_mm", 2.4, 1.2, 8)
    floor = clamped("floor_mm", 2.0, 1.2, 8)
    standoff_h = clamped("standoff_height_mm", 4.0, 2, 15)
    lid_t = clamped("lid_thickness_mm", 2.4, 1.2, 8)
    lip_h = clamped("lip_height_mm", 2.5, 0, 6)
    lip_clear = clamped("lip_clearance_mm", 0.25, 0.0, 2.0)
    screw_d = clamped("lid_screw_diameter_mm", 3.0, 2.0, 5.0)
    side_clear = clamped("side_clearance_mm", 3.0, 0.0, 30.0)
    top_clear = clamped("top_clearance_mm", 4.0, 0.0, 60.0)
    margin = clamped("port_margin_mm", 1.5, 0.0, 5.0)
    auto_size = params.get("auto_size", True) not in (False, 0, "false")
    if board is None:
        auto_size = False

    boss_d = screw_d * 2.4
    need_clear = max(side_clear, boss_d - 1) if style == "screw" else side_clear

    placed = rotate_board(board, rotation) if board else None
    bL, bW = (placed[0], placed[1]) if placed else (0.0, 0.0)
    if board:
        stack_h = standoff_h + board.pcb_thickness + board.height_above
    else:
        stack_h = 0.0

    inner = {"L": _num(params, "inner_length_mm", 90.0), "W": _num(params, "inner_width_mm", 60.0), "H": _num(params, "inner_height_mm", 28.0)}
    if auto_size and board:
        inner = {"L": bL + 2 * need_clear, "W": bW + 2 * need_clear, "H": stack_h + top_clear}
        if style == "screw" and need_clear > side_clear:
            notes.append(f"Side clearance increased to {need_clear:.3g} mm so the corner screw bosses clear the board.")
    for k, lo, hi in (("L", 20, 400), ("W", 20, 400), ("H", 8, 200)):
        c = _clamp(inner[k], lo, hi)
        if c != inner[k]:
            warnings.append(f"Inner {k} {inner[k]:g} mm is outside {lo} to {hi} mm; using {c:g} mm.")
        inner[k] = c

    outer = {"L": inner["L"] + 2 * wall, "W": inner["W"] + 2 * wall, "H": inner["H"] + floor}
    corner_r = _clamp(_num(params, "corner_radius_mm", 3.0), 0, max(min(outer["L"], outer["W"]) / 2 - 1, 0))
    cavity_r = max(corner_r - wall, 0.6)

    origin = None
    if board:
        origin = {"x": _r3(wall + (inner["L"] - bL) / 2), "y": _r3(wall + (inner["W"] - bW) / 2)}

    layout = Layout(board=board, outer={k: _r3(v) for k, v in outer.items()}, inner={k: _r3(v) for k, v in inner.items()},
                    wall=wall, floor=floor, corner_r=_r3(corner_r), cavity_corner_r=_r3(cavity_r), board_origin=origin,
                    board_size={"L": bL, "W": bW} if board else None, warnings=warnings, notes=notes, params=dict(params))

    # ---- board mounting: standoffs, or corner retainers for a board with no mounting holes
    pcb_top_z = floor + standoff_h + board.pcb_thickness if board else 0.0
    if board and origin:
        _, _, holes, _ports = placed  # type: ignore[misc]
        if holes:
            for i, (hx, hy, hd) in enumerate(holes, 1):
                pilot = _r3(screw_for_hole(hd) * 0.85)
                layout.standoffs.append(Cylinder(f"standoff{_pad2(i)}", _r3(origin["x"] + hx), _r3(origin["y"] + hy),
                                                 _r3(pilot + 4), pilot, _r3(floor - 0.5), _r3(standoff_h + 0.5)))
        else:
            c, t = 0.3, 1.8
            arm = max(3.0, min(8.0, bL / 3, bW / 3))
            post_h = standoff_h + board.pcb_thickness + 2
            x0, y0, x1, y1 = origin["x"], origin["y"], origin["x"] + bL, origin["y"] + bW
            corners = [(x0 - c, y0 - c, 1, 1), (x1 + c, y0 - c, -1, 1), (x1 + c, y1 + c, -1, -1), (x0 - c, y1 + c, 1, -1)]
            for i, (cx, cy, sx, sy) in enumerate(corners, 1):
                ox, oy = cx - sx * t, cy - sy * t
                pts = [(ox, oy), (ox + sx * (arm + t), oy), (ox + sx * (arm + t), oy + sy * t),
                       (ox + sx * t, oy + sy * t), (ox + sx * t, oy + sy * (arm + t)), (ox, oy + sy * (arm + t))]
                layout.tray_posts.append(Post(f"trayPost{_pad2(i)}", [(_r3(a), _r3(b)) for a, b in _ensure_ccw(pts)],
                                              _r3(floor - 0.5), _r3(post_h + 0.5)))
                pad = arm * 0.75
                layout.tray_pads.append(Pad(f"trayPad{_pad2(i)}", _r3(cx + c if sx == 1 else cx - c - pad),
                                            _r3(cy + c if sy == 1 else cy - c - pad), _r3(pad), _r3(pad),
                                            _r3(floor - 0.5), _r3(standoff_h + 0.5)))
            layout.notes.append("This board has no mounting holes: four corner retainers hold it and the lid keeps it seated.")
            if board.height_below > standoff_h:
                layout.warnings.append(f"Parts under the PCB ({board.height_below:g} mm) exceed the pad height ({standoff_h:g} mm): increase standoff_height_mm.")
        if stack_h > inner["H"] + 0.05:
            layout.warnings.append(f"The {board.name} stack is {stack_h:.3g} mm tall but the cavity is {inner['H']:.3g} mm: increase inner_height_mm or turn auto_size on.")
        if (origin["x"] < wall - 0.05 or origin["y"] < wall - 0.05 or origin["x"] + bL > wall + inner["L"] + 0.05
                or origin["y"] + bW > wall + inner["W"] + 0.05):
            layout.warnings.append(f"The {board.name} does not fit inside the cavity: enlarge the case or turn auto_size on.")

    # ---- lid screw bosses
    if style == "screw":
        pilot = _r3(screw_d * 0.85)
        for i, (bx, by) in enumerate(boss_positions(inner["L"], inner["W"], wall, boss_d), 1):
            # 0.15 mm below the rim: a boss top exactly level with the rim makes some CAD kernels' boolean union fail
            layout.bosses.append(Cylinder(f"boss{_pad2(i)}", _r3(bx), _r3(by), _r3(boss_d), pilot, _r3(floor - 0.5), _r3(inner["H"] + 0.35)))

    # ---- wall cutouts: board ports, custom, then vents (vents last so they can dodge everything else)
    occupied: dict[str, list[tuple[float, float]]] = {w: [] for w in WALLS}
    lid_cuts: list[LidCutout] = []

    def push_wall_rect(name, label, wall_id, along0, z0, width, height):
        occupied[wall_id].append((along0, along0 + width))
        layout.wall_cutouts.append(WallCutout(name, label, wall_id, "rect", _r3(along0), _r3(width), _r3(z0), _r3(height)))

    def push_wall_circle(name, label, wall_id, along, zc, d):
        occupied[wall_id].append((along - d / 2, along + d / 2))
        layout.wall_cutouts.append(WallCutout(name, label, wall_id, "circle", _r3(along - d / 2), _r3(d), _r3(zc - d / 2), _r3(d)))

    ow = layout.outer["W"]

    def push_lid_rect(name, label, x0, y0, w, h):
        lid_cuts.append(LidCutout(name, label, "rect", _r3(x0), _r3(ow - y0 - h), _r3(w), _r3(h)))

    def push_lid_circle(name, label, x, y, r):
        lid_cuts.append(LidCutout(name, label, "circle", _r3(x - r), _r3(ow - y - r), _r3(2 * r), _r3(2 * r)))

    enabled = _parse_ports(params.get("ports"), board)
    if board and origin and placed:
        for p in placed[3]:
            if not enabled.get(p["id"]):
                continue
            w, h = p["width"] + 2 * margin, p["height"] + 2 * margin
            z_bottom = pcb_top_z + p["bottom_z"] - margin
            base = origin["x"] if p["edge"] in ("S", "N") else origin["y"]
            push_wall_rect(f"port{_ident(p['id'])}", p["label"], p["edge"], base + p["center"] - w / 2, z_bottom, w, h)

    for c in _custom_cutouts(params.get("cutouts")):
        name = f"custom{_ident(c['id'])}"
        if c["wall"] == "lid":
            if c["shape"] == "rect":
                push_lid_rect(name, c["label"], wall + c["cx"], wall + c["z"], c["w"], c["h"])
            else:
                push_lid_circle(name, c["label"], wall + c["cx"], wall + c["z"], c["d"] / 2)
            continue
        span = inner["L"] if c["wall"] in ("S", "N") else inner["W"]
        left_is_low = c["wall"] in ("S", "E")      # viewed from outside, the left end of the wall is its low coordinate
        if c["shape"] == "rect":
            low = wall + c["cx"] if left_is_low else wall + span - c["cx"] - c["w"]
            push_wall_rect(name, c["label"], c["wall"], low, floor + c["z"], c["w"], c["h"])
        else:
            along = wall + c["cx"] if left_is_low else wall + span - c["cx"]
            push_wall_circle(name, c["label"], c["wall"], along, floor + c["z"], c["d"])

    vent_walls = params.get("vent_walls") or []
    if not isinstance(vent_walls, (list, tuple)) or any(v not in (*WALLS, "lid") for v in vent_walls):
        raise EnclosureInputError("vent_walls must be a list drawn from N, E, S, W, lid.")
    slot_w = clamped("vent_slot_width_mm", 2.0, 0.8, 10.0)
    gap = clamped("vent_gap_mm", 3.5, 1.0, 20.0)
    pitch = slot_w + gap
    pad_v = 2.0
    occ_snapshot = {w: list(v) for w, v in occupied.items()}
    lid_occ = [(c.x0, c.y0, c.x0 + c.w, c.y0 + c.h) for c in lid_cuts]
    skipped = 0
    idx = 0
    for vw in dict.fromkeys(vent_walls):
        if vw == "lid":
            m = 8.0
            span_x = inner["L"] - 2 * m
            slot_len = max(inner["W"] - 2 * m, 8.0)
            n = int(max(1, min(50, math.floor(span_x / pitch))))
            total = n * pitch - gap
            start_x = wall + (inner["L"] - total) / 2
            for i in range(n):
                sx, sy = start_x + i * pitch, wall + (inner["W"] - slot_len) / 2
                fy = ow - sy - slot_len
                if any(sx < x1 + pad_v and sx + slot_w > x0 - pad_v and fy < y1 + pad_v and fy + slot_len > y0 - pad_v
                       for x0, y0, x1, y1 in lid_occ):
                    skipped += 1
                    continue
                idx += 1
                push_lid_rect(f"ventLid{_pad2(idx)}", "lid vent", sx, sy, slot_w, slot_len)
            continue
        span = inner["L"] if vw in ("S", "N") else inner["W"]
        usable = span - 14.0
        n = int(max(1, min(40, math.floor(usable / pitch))))
        total = n * pitch - gap
        slot_h = max(min(inner["H"] - 9, 20.0), 4.0)
        z0 = floor + 3.5
        start = wall + (span - total) / 2
        for i in range(n):
            along = start + i * pitch
            if any(along < b + pad_v and along + slot_w > a - pad_v for a, b in occ_snapshot[vw]):
                skipped += 1
                continue
            push_wall_rect(f"vent{vw}{_pad2(i + 1)}", "vent slot", vw, along, z0, slot_w, slot_h)
    if skipped:
        layout.notes.append(f"{skipped} vent slot{'s' if skipped > 1 else ''} skipped to keep clear of ports and cutouts.")

    # ---- lid
    lip = make_lip(wall, inner["L"], inner["W"], lip_h, lip_clear, cavity_r)
    screw_holes, notches = [], []
    if style == "screw":
        for b in layout.bosses:
            lx, ly = b.x, ow - b.y
            screw_holes.append({"name": f"lidHole{len(screw_holes) + 1}", "x": _r3(lx), "y": _r3(ly), "d": _r3(screw_d + 0.5)})
            if lip:
                notches.append({"name": f"lidNotch{len(notches) + 1}", "x": _r3(lx), "y": _r3(ly), "d": _r3(b.od + 0.8)})
    elif lip_h > 0.4 and lip is None:
        layout.warnings.append("The cavity is too small for a printable lid lip; the lid will be a flat plate.")
    layout.lid = Lid(lid_t, lip, screw_holes, notches, lid_cuts)
    layout.lid_offset_x = _r3(layout.outer["L"] + clamped("layout_gap_mm", 12.0, 2.0, 100.0))

    # ---- sanity checks on the result
    top = floor + inner["H"]
    for c in layout.wall_cutouts:
        if c.z0 + c.height > top + 1.01:
            layout.warnings.append(f'Cutout "{c.label}" pokes above the case rim and will open the top edge.')
        if c.z0 < -0.01:
            layout.warnings.append(f'Cutout "{c.label}" reaches below the case floor: raise standoff_height_mm or reduce port_margin_mm.')
    if origin:
        for b in layout.bosses:
            nx = max(origin["x"], min(b.x, origin["x"] + bL))
            ny = max(origin["y"], min(b.y, origin["y"] + bW))
            if math.hypot(b.x - nx, b.y - ny) < b.od / 2 - 0.05:
                layout.warnings.append(f'A lid screw boss intrudes into the {board.name}: increase side_clearance_mm.')  # type: ignore[union-attr]
                break
    bits = []
    if board and placed and placed[2]:
        nom = screw_for_hole(placed[2][0][2])
        bits.append(f"{len(placed[2])} x M{nom:g} self-tapping (about {math.ceil(standoff_h + board.pcb_thickness + 3)} mm) for the board")
    if style == "screw":
        bits.append(f"4 x M{screw_d:g} (about {math.ceil(lid_t + 8)} mm) for the lid")
    layout.hardware = ", ".join(bits) or None
    return layout


def to_dict(layout: Layout) -> dict[str, Any]:
    """JSON-ready view of a layout (for the API and for tests)."""
    from dataclasses import asdict
    d = asdict(layout)
    d["board"] = None if layout.board is None else {"id": layout.board.id, "name": layout.board.name, "notes": layout.board.notes}
    d.pop("params", None)
    return d
