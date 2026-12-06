"""
Railway track from data, with no AI in the loop.

  TRACK_BUILD      builds the track itself from the alignment: two rails, sleepers and ballast along straights and curves, with gradient and cant, plus
                   platforms and signal and overhead-line masts placed at exact distances along the line. STEP and STL, free.
  TRACK_CLEARANCE  runs a vehicle along the same alignment and measures how close its body gets to the platforms, masts and overhead structures. The body
                   swings out on curves (inside at mid-length, outside at the ends) and leans with the cant, and this step includes both.

Both read one description of the line, so what is built is what is checked. The model of the line (`Track`) is plain geometry: a list of straights and
circular arcs with a gradient and a cant on each, and `frame_at(s)` gives the position and orientation of the rails at any distance s along it.

Conventions. Distances along the line are in metres in the task parameters and millimetres inside the geometry. The line starts at the origin heading along +X
with the top of the rail at Z = 0. A track frame has X forward along the rail, Y to the left and Z up, with its origin at the middle of the track at the top of the rail.
Cant raises the outer rail by tilting the track about its middle line, and the vehicle leans with it. Gradient is constant on each segment and the change of gradient
between segments is a sharp kink. Transition curves (easements) are not modelled: a curve starts and ends at its full radius and cant.
"""
from __future__ import annotations

import bisect
import hashlib
import heapq
import itertools
import logging
import math
from dataclasses import dataclass
from typing import Any, Callable

from .rail import _num
from .registry import TaskContext, TaskFailure, TaskResult

log = logging.getLogger("nitocad.automation")

STANDARD_GAUGE_MM = 1435.0
MAX_SEGMENTS = 500
MAX_WINDOW_M = 300.0
MAX_SOLIDS = 2500
SAGITTA_MM = 5.0                      # a curved rail or ballast piece may stand this far off the true arc at its ends
FURNITURE_SAGITTA_MM = 1.0            # platforms are checked against, so their pieces are cut finer: the error is at most this, in either direction
MAX_PIECE_M = 6.0

# a 172 mm rail, close to a common flat-bottom section. Overridable per run.
RAIL_DEFAULT = {"head_width_mm": 72.0, "head_height_mm": 40.0, "web_width_mm": 17.0, "base_width_mm": 150.0, "base_height_mm": 30.0, "height_mm": 172.0}
SLEEPER_DEFAULT = {"length_mm": 2600.0, "width_mm": 260.0, "height_mm": 200.0, "spacing_mm": 600.0}
BALLAST_DEFAULT = {"top_width_mm": 3600.0, "depth_mm": 300.0, "slope": 1.5}
PLATFORM_DEFAULT_WIDTH_MM = 3000.0
SIGNAL_DEFAULT_HEIGHT_MM = 4500.0
MAST_DEFAULT_HEIGHT_MM = 6000.0
SIGNAL_POLE_RADIUS_MM = 100.0
MAST_POLE_RADIUS_MM = 150.0


# --------------------------------------------------------------------------------------------------------------- the line itself
@dataclass(frozen=True)
class Seg:
    kind: str                         # "straight" or "curve"
    length: float                     # mm along the centreline
    radius: float                     # mm, 0 for a straight
    turn: int                         # +1 left, -1 right, 0 straight
    cant: float                       # mm, outer rail above inner rail
    grade: float                      # rise over run, positive uphill
    s0: float                         # mm at the start of the segment
    x0: float
    y0: float
    h0: float                         # heading at the start, radians
    z0: float                         # height of the top of the rail at the start, mm


class Track:
    def __init__(self, segs: list[Seg], gauge_mm: float):
        self.segs, self.gauge = segs, gauge_mm
        self.total = segs[-1].s0 + segs[-1].length
        self._starts = [sg.s0 for sg in segs]

    def _seg(self, s: float) -> Seg:
        return self.segs[max(0, bisect.bisect_right(self._starts, s) - 1)]

    def frame_at(self, s_mm: float, *, canted: bool = True) -> dict[str, Any]:
        """Position and orientation of the track at distance s_mm. `canted=False` gives the ground frame, for things that stand beside the track and do not tilt with it."""
        s = min(max(s_mm, 0.0), self.total)
        sg = self._seg(s)
        t = s - sg.s0
        if sg.kind == "straight":
            h = sg.h0
            x, y = sg.x0 + t * math.cos(h), sg.y0 + t * math.sin(h)
        else:
            h = sg.h0 + sg.turn * t / sg.radius
            cx, cy = sg.x0 - sg.turn * sg.radius * math.sin(sg.h0), sg.y0 + sg.turn * sg.radius * math.cos(sg.h0)
            x, y = cx + sg.turn * sg.radius * math.sin(h), cy - sg.turn * sg.radius * math.cos(h)
        z = sg.z0 + t * sg.grade
        pitch = math.atan(sg.grade)
        roll = -sg.turn * math.asin(sg.cant / self.gauge) if (canted and sg.cant) else 0.0
        f = (math.cos(pitch) * math.cos(h), math.cos(pitch) * math.sin(h), math.sin(pitch))
        l0 = (-math.sin(h), math.cos(h), 0.0)
        u0 = (f[1] * l0[2] - f[2] * l0[1], f[2] * l0[0] - f[0] * l0[2], f[0] * l0[1] - f[1] * l0[0])
        c, sn = math.cos(roll), math.sin(roll)
        left = tuple(l0[i] * c + u0[i] * sn for i in range(3))
        up = tuple(u0[i] * c - l0[i] * sn for i in range(3))
        if canted and sg.cant:
            z += sg.cant / 2 * math.cos(roll)                      # the track turns about its inner rail, so the middle line rises by half the cant
        return {"s_mm": s, "x": x, "y": y, "z": z, "heading_deg": math.degrees(h), "pitch_deg": math.degrees(pitch), "roll_deg": math.degrees(roll),
                "forward": f, "left": left, "up": up, "turn": sg.turn, "cant_mm": sg.cant, "radius_mm": sg.radius}

    def locate(self, x: float, y: float, near_s: float, window: float) -> tuple[float, float]:
        """(s, signed lateral offset in mm, left positive) of the point on the centreline nearest to the plan position (x, y), searching within `window` mm of near_s."""
        best = None
        for sg in self.segs:
            if sg.s0 + sg.length < near_s - window or sg.s0 > near_s + window:
                continue
            if sg.kind == "straight":
                dx, dy = x - sg.x0, y - sg.y0
                t = dx * math.cos(sg.h0) + dy * math.sin(sg.h0)
                lat = -dx * math.sin(sg.h0) + dy * math.cos(sg.h0)
            else:
                cx, cy = sg.x0 - sg.turn * sg.radius * math.sin(sg.h0), sg.y0 + sg.turn * sg.radius * math.cos(sg.h0)
                a0 = math.atan2(sg.y0 - cy, sg.x0 - cx)
                swept = sg.turn * (math.atan2(y - cy, x - cx) - a0)          # angle travelled round the centre, positive in the direction of travel
                arc = sg.length / sg.radius
                swept = (swept - (arc / 2 - math.pi)) % (2 * math.pi) + (arc / 2 - math.pi)   # wrapped to the half turn centred on the middle of the arc
                t = swept * sg.radius
                lat = sg.turn * (sg.radius - math.hypot(x - cx, y - cy))
            tc = min(max(t, 0.0), sg.length)
            cand = (abs(lat) + abs(t - tc), sg.s0 + tc, lat)
            if best is None or cand[0] < best[0]:
                best = cand
        if best is None:
            raise TaskFailure("BAD_PARAMS", "a point lies outside the track.")
        return best[1], best[2]


def parse_track(spec: dict[str, Any]) -> tuple[Track, dict[str, Any]]:
    """Builds the Track from params.alignment ([{type, length_m, radius_m, turn, cant_mm, gradient_permille}]) and params.gauge_mm. Returns (track, defaults_used)."""
    gauge = _num(spec.get("gauge_mm"), "gauge_mm", lo=500, hi=3000, required=False, default=STANDARD_GAUGE_MM)
    segs_in = spec.get("alignment")
    if not isinstance(segs_in, list) or not 1 <= len(segs_in) <= MAX_SEGMENTS:
        raise TaskFailure("BAD_PARAMS", f"alignment must be a list of 1 to {MAX_SEGMENTS} segments.")
    used: dict[str, Any] = {}
    out: list[Seg] = []
    s = x = y = h = z = 0.0
    for i, sg in enumerate(segs_in):
        if not isinstance(sg, dict) or sg.get("type") not in ("straight", "curve"):
            raise TaskFailure("BAD_PARAMS", f"alignment[{i}].type must be straight or curve.")
        length = _num(sg.get("length_m"), f"alignment[{i}].length_m", lo=0.1, hi=1e6) * 1000
        grade = _num(sg.get("gradient_permille"), f"alignment[{i}].gradient_permille", lo=-500, hi=500, required=False, default=0.0) / 1000
        if sg["type"] == "straight":
            seg = Seg("straight", length, 0.0, 0, 0.0, grade, s, x, y, h, z)
            x += length * math.cos(h)
            y += length * math.sin(h)
        else:
            r = _num(sg.get("radius_m"), f"alignment[{i}].radius_m", lo=10, hi=1e6) * 1000
            cant = _num(sg.get("cant_mm"), f"alignment[{i}].cant_mm", lo=0, hi=300, required=False, default=0.0)
            turn_name = sg.get("turn")
            if turn_name is None:
                turn_name = "left"
                used[f"alignment[{i}].turn"] = "left"
            if turn_name not in ("left", "right"):
                raise TaskFailure("BAD_PARAMS", f"alignment[{i}].turn must be left or right.")
            turn = 1 if turn_name == "left" else -1
            if cant and cant >= gauge:
                raise TaskFailure("BAD_PARAMS", f"alignment[{i}].cant_mm must be smaller than the gauge.")
            seg = Seg("curve", length, r, turn, cant, grade, s, x, y, h, z)
            cx, cy = x - turn * r * math.sin(h), y + turn * r * math.cos(h)
            h += turn * length / r
            x, y = cx + turn * r * math.sin(h), cy - turn * r * math.cos(h)
        out.append(seg)
        z += length * grade
        s += length
    return Track(out, gauge), used


# ------------------------------------------------------------------------------------------------------------------ line furniture
FURNITURE_KINDS = ("platform", "signal", "mast")


def parse_furniture(items: Any, total_mm: float) -> list[dict[str, Any]]:
    """Platforms, signals and overhead-line masts, with every distance in mm and the nearest face of each as `face_mm` from the track middle."""
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > MAX_SEGMENTS:
        raise TaskFailure("BAD_PARAMS", "furniture must be a list.")
    out = []
    for i, it in enumerate(items):
        w = f"furniture[{i}]"
        if not isinstance(it, dict) or it.get("kind") not in FURNITURE_KINDS or not isinstance(it.get("name"), str) or not it["name"]:
            raise TaskFailure("BAD_PARAMS", f"{w} needs a name and a kind of {', '.join(FURNITURE_KINDS)}.")
        if it.get("side") not in ("left", "right"):
            raise TaskFailure("BAD_PARAMS", f"{w}.side must be left or right.")
        side = 1 if it["side"] == "left" else -1
        if it["kind"] == "platform":
            a = _num(it.get("from_m"), f"{w}.from_m", lo=0, hi=total_mm / 1000) * 1000
            b = _num(it.get("to_m"), f"{w}.to_m", lo=0, hi=total_mm / 1000) * 1000
            if not a < b:
                raise TaskFailure("BAD_PARAMS", f"{w}: from_m must be below to_m.")
            face = _num(it.get("face_offset_mm"), f"{w}.face_offset_mm", lo=500, hi=10000)
            top = _num(it.get("height_mm"), f"{w}.height_mm", lo=50, hi=3000)
            width = _num(it.get("width_mm"), f"{w}.width_mm", lo=500, hi=20000, required=False, default=PLATFORM_DEFAULT_WIDTH_MM)
            out.append({"name": it["name"], "kind": "platform", "side": side, "from": a, "to": b, "face": face, "top": top, "width": width})
        else:
            sm = _num(it.get("s_m"), f"{w}.s_m", lo=0, hi=total_mm / 1000) * 1000
            off = _num(it.get("offset_mm"), f"{w}.offset_mm", lo=500, hi=10000)
            dflt, rad = (SIGNAL_DEFAULT_HEIGHT_MM, SIGNAL_POLE_RADIUS_MM) if it["kind"] == "signal" else (MAST_DEFAULT_HEIGHT_MM, MAST_POLE_RADIUS_MM)
            top = _num(it.get("height_mm"), f"{w}.height_mm", lo=500, hi=30000, required=False, default=dflt)
            out.append({"name": it["name"], "kind": it["kind"], "side": side, "from": sm - rad, "to": sm + rad, "s": sm, "offset": off, "face": off - rad, "top": top, "radius": rad})
    return out


def validate_track_spec(params: dict[str, Any]) -> None:
    """Raises TaskFailure with a plain reason when params describe no usable line. Used at planning time and at run time."""
    track, _ = parse_track(params)
    parse_furniture(params.get("furniture"), track.total)


# ------------------------------------------------------------------------------------------------------------------- TRACK_BUILD
def _merge(base: dict[str, float], given: Any, name: str) -> dict[str, float]:
    if given is None:
        return dict(base)
    if not isinstance(given, dict) or set(given) - set(base):
        raise TaskFailure("BAD_PARAMS", f"{name} may only contain: {', '.join(base)}.")
    out = dict(base)
    for k, v in given.items():
        out[k] = _num(v, f"{name}.{k}", lo=1e-6, hi=1e5)
    return out


def _pieces(track: Track, a: float, b: float, sagitta: float = SAGITTA_MM) -> list[tuple[float, float]]:
    """Cuts [a, b] mm at every segment boundary and at the longest piece a curve of that radius may have (SAGITTA_MM at its ends)."""
    out, cur = [], a
    while cur < b - 1e-6:
        sg = track._seg(cur + 1e-6)
        end = min(b, sg.s0 + sg.length)
        longest = MAX_PIECE_M * 1000 if sg.kind == "straight" else min(MAX_PIECE_M * 1000, math.sqrt(8 * sg.radius * sagitta))
        n = max(1, math.ceil((end - cur) / longest))
        step = (end - cur) / n
        out.extend((cur + i * step, cur + (i + 1) * step) for i in range(n))
        cur = end
    return out


def _location(frame: dict[str, Any]):
    import cadquery as cq
    return cq.Location(cq.Plane(origin=(frame["x"], frame["y"], frame["z"]), xDir=frame["forward"], normal=frame["up"]))


def furniture_shapes(track: Track, furniture: list[dict], lo: float, hi: float, ground_z: float) -> list[tuple[str, str, Any]]:
    """[(item name, kind, solid)] for the platforms, signals and masts that fall inside [lo, hi] mm. A long platform is several solids of one name."""
    import cadquery as cq
    out = []
    for f in furniture:
        if f["kind"] == "platform":
            a, b = max(f["from"], lo), min(f["to"], hi)
            if a >= b:
                continue
            for pa, pb in _pieces(track, a, b, FURNITURE_SAGITTA_MM):
                ln = pb - pa
                y0 = f["face"] if f["side"] > 0 else -(f["face"] + f["width"])
                blk = cq.Workplane("XY").box(ln, f["width"], f["top"] - ground_z, centered=(True, False, False)).translate((0, y0, ground_z)).val()
                out.append((f["name"], "platform", blk.moved(_location(track.frame_at((pa + pb) / 2, canted=False)))))
        elif lo <= f["s"] <= hi:
            fr = _location(track.frame_at(f["s"], canted=False))
            y = f["side"] * f["offset"]
            parts = [cq.Workplane("XY").circle(f["radius"]).extrude(f["top"] - ground_z).translate((0, y, ground_z)).val()]
            if f["kind"] == "signal":
                parts.append(cq.Workplane("XY").box(300, 400, 900).translate((0, y - f["side"] * 350, f["top"] - 450)).val())
            out += [(f["name"], f["kind"], p.moved(fr)) for p in parts]
    return out


def build_track_shapes(track: Track, furniture: list[dict], lo: float, hi: float, *, rail: dict, sleeper: dict, ballast: dict, detail: str) -> dict[str, list]:
    import cadquery as cq
    H, g = rail["height_mm"], track.gauge
    hw, hh, ww, bw, bt = rail["head_width_mm"], rail["head_height_mm"], rail["web_width_mm"], rail["base_width_mm"], rail["base_height_mm"]
    prof = [(-hw / 2, 0), (-hw / 2, -hh), (-ww / 2, -hh), (-ww / 2, -(H - bt)), (-bw / 2, -(H - bt)), (-bw / 2, -H), (bw / 2, -H), (bw / 2, -(H - bt)),
            (ww / 2, -(H - bt)), (ww / 2, -hh), (hw / 2, -hh), (hw / 2, 0)]
    ground_z = -H - sleeper["height_mm"] - ballast["depth_mm"]
    out: dict[str, list] = {"rails": [], "sleepers": [], "ballast": [], "platforms": [], "signals": [], "masts": []}
    rail_cache: dict[tuple[float, float], Any] = {}
    for a, b in _pieces(track, lo, hi):
        ln = b - a
        key = (round(ln, 3), 0.0)
        if key not in rail_cache:
            moved = lambda yc: cq.Workplane("YZ").polyline([(p[0] + yc, p[1]) for p in prof]).close().extrude(ln).translate((-ln / 2, 0, 0)).val()
            tw = ballast["top_width_mm"]
            bot = tw + 2 * ballast["slope"] * ballast["depth_mm"]
            ztop = -H - sleeper["height_mm"]
            bal = cq.Workplane("YZ").polyline([(-tw / 2, ztop), (tw / 2, ztop), (bot / 2, ztop - ballast["depth_mm"]), (-bot / 2, ztop - ballast["depth_mm"])]).close().extrude(ln).translate((-ln / 2, 0, 0)).val()
            off = g / 2 + hw / 2
            rail_cache[key] = (moved(off), moved(-off), bal)
        left_rail, right_rail, bal = rail_cache[key]
        loc = _location(track.frame_at((a + b) / 2))
        out["rails"] += [left_rail.moved(loc), right_rail.moved(loc)]
        out["ballast"].append(bal.moved(loc))
    if detail == "full":
        sl = cq.Workplane("XY").box(sleeper["width_mm"], sleeper["length_mm"], sleeper["height_mm"]).translate((0, 0, -H - sleeper["height_mm"] / 2)).val()
        s = lo + sleeper["spacing_mm"] / 2
        while s < hi:
            out["sleepers"].append(sl.moved(_location(track.frame_at(s))))
            s += sleeper["spacing_mm"]
    for name, kind, shp in furniture_shapes(track, furniture, lo, hi, ground_z):
        out["platforms" if kind == "platform" else "signals" if kind == "signal" else "masts"].append(shp)
    return out


def make_track_build(generator: Any):
    def track_build(ctx: TaskContext) -> TaskResult:
        """params: alignment [{type: straight|curve, length_m, radius_m, turn: left|right, cant_mm, gradient_permille}], gauge_mm?, furniture? [{name, kind: platform|signal|mast,
        side, from_m/to_m/face_offset_mm/height_mm/width_mm (platform) or s_m/offset_mm/height_mm (signal, mast)}], from_m? and to_m? (a window of at most 300 m, default the first 300 m),
        rail? sleeper? ballast? (override the default sizes), detail? (full | light, light has no sleepers), formats? (step, stl). No credits."""
        import db
        p = ctx.params
        track, used = parse_track(p)
        furniture = parse_furniture(p.get("furniture"), track.total)
        lo = _num(p.get("from_m"), "from_m", lo=0, hi=track.total / 1000, required=False, default=0.0) * 1000
        hi_default = min(track.total, lo + MAX_WINDOW_M * 1000)
        hi = _num(p.get("to_m"), "to_m", lo=0, hi=track.total / 1000, required=False, default=hi_default / 1000) * 1000
        if not lo < hi or hi - lo > MAX_WINDOW_M * 1000 + 1e-6:
            raise TaskFailure("BAD_PARAMS", f"The window must be between 0 and {MAX_WINDOW_M:g} m long. Build a long line in windows.")
        formats = p.get("formats", ["step", "stl"])
        if not isinstance(formats, list) or not formats or not set(formats) <= {"step", "stl"}:
            raise TaskFailure("BAD_PARAMS", "params.formats must be a list drawn from step, stl.")
        detail = p.get("detail", "full")
        if detail not in ("full", "light"):
            raise TaskFailure("BAD_PARAMS", "params.detail must be full or light.")
        rail, sleeper, ballast = _merge(RAIL_DEFAULT, p.get("rail"), "rail"), _merge(SLEEPER_DEFAULT, p.get("sleeper"), "sleeper"), _merge(BALLAST_DEFAULT, p.get("ballast"), "ballast")
        n_est = len(_pieces(track, lo, hi)) * 3 + len(furniture) * 3
        if detail == "full":
            n_est += int((hi - lo) / sleeper["spacing_mm"])
        for f in furniture:
            if f["kind"] == "platform" and max(f["from"], lo) < min(f["to"], hi):
                n_est += len(_pieces(track, max(f["from"], lo), min(f["to"], hi), FURNITURE_SAGITTA_MM))
        if n_est > MAX_SOLIDS:
            raise TaskFailure("TOO_LARGE", f"That window needs about {n_est} solids, more than {MAX_SOLIDS}. Use a shorter window or detail light.")
        try:
            import cadquery as cq
        except Exception as exc:  # noqa: BLE001
            raise TaskFailure("TOOLS_MISSING", "The CAD kernel is not available on this server.") from exc
        ctx.check_cancelled()
        shapes = build_track_shapes(track, furniture, lo, hi, rail=rail, sleeper=sleeper, ballast=ballast, detail=detail)
        flat = [s for group in shapes.values() for s in group]
        comp = cq.Compound.makeCompound(flat)
        ctx.check_cancelled()
        job_id = db.create_job_reserved(description=f"Track {lo / 1000:g} to {hi / 1000:g} m", user_id=ctx.owner)
        files: dict[str, str] = {}
        for fmt in formats:
            fname = f"{job_id}_{fmt}.{fmt}"
            cq.exporters.export(cq.Workplane("XY").newObject([comp]), str(generator.output_dir / fname), exportType=fmt.upper())
            files[fmt] = fname
        try:
            db.transition_job_state(job_id, "built")
        except Exception:  # noqa: BLE001
            log.debug("automation: job state not advanced for %s", job_id)
        bb = comp.BoundingBox()
        fr = lambda s: {k: (round(v, 3) if isinstance(v, float) else v) for k, v in track.frame_at(s).items() if k in ("s_mm", "x", "y", "z", "heading_deg", "pitch_deg", "roll_deg")}
        return TaskResult(outputs={"result": {
            "job_id": job_id, "step_file": files.get("step"), "stl_file": files.get("stl"),
            "window": {"from_m": lo / 1000, "to_m": hi / 1000}, "total_length_m": round(track.total / 1000, 3), "truncated": hi < track.total - 1e-6 or lo > 0,
            "counts": {k: len(v) for k, v in shapes.items()}, "solids": len(flat),
            "size_mm": {"x": round(bb.xlen, 1), "y": round(bb.ylen, 1), "z": round(bb.zlen, 1)}, "min_mm": {"x": round(bb.xmin, 1), "y": round(bb.ymin, 1), "z": round(bb.zmin, 1)},
            "start_frame": fr(lo), "end_frame": fr(hi), "gauge_mm": track.gauge, "defaults_used": used,
            "sizes": {"rail": rail, "sleeper": sleeper, "ballast": ballast},
            "note": "Straight and curved pieces meet at short chords. A curve is a plain circular arc with its full cant from the start, with no easement."}})
    return track_build


# -------------------------------------------------------------------------------------------------------------- TRACK_CLEARANCE
def _vehicle(veh: Any) -> dict[str, float]:
    if not isinstance(veh, dict):
        raise TaskFailure("BAD_PARAMS", "vehicle must be an object.")
    lb = _num(veh.get("bogie_spacing_m"), "vehicle.bogie_spacing_m", lo=0.5, hi=100) * 1000
    a = _num(veh.get("end_overhang_m"), "vehicle.end_overhang_m", lo=0, hi=50) * 1000
    return {"bogie": lb, "overhang": a, "width": _num(veh.get("width_m"), "vehicle.width_m", lo=0.5, hi=6) * 1000,
            "height": _num(veh.get("height_m"), "vehicle.height_m", lo=0.5, hi=10) * 1000,
            "under": _num(veh.get("underframe_height_mm"), "vehicle.underframe_height_mm", lo=0, hi=3000, required=False, default=0.0)}


def sweep_clearance(track: Track, obstacles: list[dict], veh: dict[str, float], *, lo: float, hi: float, step: float, cancelled: Callable[[], bool] = lambda: None) -> dict[str, Any]:
    """Runs the vehicle from lo to hi (mm along the line, positions are the middle of the vehicle) and returns the least gap to each obstacle.
    The body is a box from its underframe height to its roof. It is placed by its two bogie centres, which stay on the centreline, so it swings
    out at the ends and in at mid-length exactly as a real vehicle does, and it leans with the cant of the track under it."""
    half_b = veh["bogie"] / 2
    results = {i: {"gap": None, "at": None, "point": None} for i in range(len(obstacles))}
    max_left = max_right = 0.0
    n = 0
    s = lo
    window = veh["bogie"] + 2 * veh["overhang"] + 2000.0
    while s <= hi + 1e-6:
        cancelled()
        sc = min(max(s, half_b), track.total - half_b) if track.total > veh["bogie"] else track.total / 2
        r, f = track.frame_at(sc - half_b), track.frame_at(sc + half_b)
        dx, dy = f["x"] - r["x"], f["y"] - r["y"]
        chord = math.hypot(dx, dy)
        ux, uy = dx / chord, dy / chord
        nx, ny = -uy, ux
        mx, my = (r["x"] + f["x"]) / 2, (r["y"] + f["y"]) / 2
        hl = chord / 2 + veh["overhang"]
        hw = veh["width"] / 2
        mid = track.frame_at(sc)
        sin_roll = mid["cant_mm"] / track.gauge
        theta = math.asin(sin_roll)
        cos_t, tan_t = math.cos(theta), math.tan(theta)
        c0 = mid["cant_mm"] / 2 * cos_t                                       # the vehicle's origin sits half the cant above the design rail level
        pts = {"front left": (hl, hw, 1), "front right": (hl, -hw, -1), "rear left": (-hl, hw, 1), "rear right": (-hl, -hw, -1), "middle left": (0.0, hw, 1), "middle right": (0.0, -hw, -1)}
        placed = []
        for name, (along, side, q) in pts.items():
            qx, qy = mx + ux * along + nx * side, my + uy * along + ny * side
            sq, lat = track.locate(qx, qy, sc + along, window)
            placed.append((name, sq, lat, q))
            max_left, max_right = max(max_left, lat), max(max_right, -lat)
        n += 1
        for i, o in enumerate(obstacles):
            if o["kind"] == "overhead":
                span = (sc - hl, sc + hl)
                if span[1] >= o["from"] and span[0] <= o["to"]:
                    gap = o["clear"] - veh["height"]
                    if results[i]["gap"] is None or gap < results[i]["gap"]:
                        results[i] = {"gap": gap, "at": sc, "point": "roof"}
                continue
            zlo, zhi = veh["under"], min(o["top"], veh["height"])
            if zlo > zhi:
                continue
            inner = o["side"] * mid["turn"] > 0
            for name, sq, lat, q in placed:
                if not o["from"] <= sq <= o["to"]:
                    continue
                ext = o["side"] * lat
                if q == o["side"] and sin_roll > 0:
                    # A body banked by theta about its origin, which sits c0 above the design rail level. A point of its side face at height z' above that origin and hw out from the
                    # middle is at height c0 + z' cos(theta) - turn * y * sin(theta) and leans inward by z' sin(theta). Only the part of the face between the underframe and the roof
                    # exists, and only the part inside the obstacle's height band can touch it.
                    y = q * hw
                    shift = mid["turn"] * y * math.sin(theta)
                    z_low = max(veh["under"], (zlo - c0 + shift) / cos_t)
                    z_high = min(veh["height"], (zhi - c0 + shift) / cos_t)
                    if z_low > z_high:
                        continue
                    ext += hw * cos_t + (z_high if inner else -z_low) * math.sin(theta) * 1.0 - hw
                gap = o["face"] - ext
                if results[i]["gap"] is None or gap < results[i]["gap"]:
                    results[i] = {"gap": gap, "at": sc, "point": name}
        s += step
    return {"results": results, "positions": n, "max_left": max_left, "max_right": max_right}


def make_track_clearance():
    def track_clearance(ctx: TaskContext) -> TaskResult:
        """params: alignment, gauge_mm?, furniture? (as TRACK_BUILD, so platforms and masts are checked automatically), vehicle {bogie_spacing_m, end_overhang_m, width_m, height_m,
        underframe_height_mm?}, obstacles? [{name, kind: wall|overhead, side, from_m, to_m, face_offset_mm, height_mm (wall) or clear_height_mm (overhead)}], from_m? to_m? step_m? (default 1).
        Numbers only. The vehicle is modelled as a box from its underframe to its roof, which is conservative for a body narrower below the waist."""
        p = ctx.params
        track, used = parse_track(p)
        veh = _vehicle(p.get("vehicle"))
        if "underframe_height_mm" not in (p.get("vehicle") or {}):
            used["vehicle.underframe_height_mm"] = 0.0
        obstacles = [{**f, "kind": "lateral", "label": f["name"], "what": f["kind"]} for f in parse_furniture(p.get("furniture"), track.total)]
        for i, o in enumerate(p.get("obstacles") or []):
            w = f"obstacles[{i}]"
            if not isinstance(o, dict) or o.get("kind") not in ("wall", "overhead") or not isinstance(o.get("name"), str):
                raise TaskFailure("BAD_PARAMS", f"{w} needs a name and a kind of wall or overhead.")
            a = _num(o.get("from_m"), f"{w}.from_m", lo=0, hi=track.total / 1000) * 1000
            b = _num(o.get("to_m"), f"{w}.to_m", lo=0, hi=track.total / 1000) * 1000
            if o["kind"] == "overhead":
                obstacles.append({"kind": "overhead", "label": o["name"], "what": "overhead", "from": a, "to": b, "clear": _num(o.get("clear_height_mm"), f"{w}.clear_height_mm", lo=500, hi=30000)})
            else:
                if o.get("side") not in ("left", "right"):
                    raise TaskFailure("BAD_PARAMS", f"{w}.side must be left or right.")
                obstacles.append({"kind": "lateral", "label": o["name"], "what": "wall", "side": 1 if o["side"] == "left" else -1, "from": a, "to": b,
                                  "face": _num(o.get("face_offset_mm"), f"{w}.face_offset_mm", lo=500, hi=20000), "top": _num(o.get("height_mm"), f"{w}.height_mm", lo=50, hi=30000)})
        if not obstacles:
            raise TaskFailure("BAD_PARAMS", "Give furniture (platforms, masts) or obstacles to check against.")
        lo = _num(p.get("from_m"), "from_m", lo=0, hi=track.total / 1000, required=False, default=0.0) * 1000
        hi = _num(p.get("to_m"), "to_m", lo=0, hi=track.total / 1000, required=False, default=track.total / 1000) * 1000
        step = _num(p.get("step_m"), "step_m", lo=0.05, hi=50, required=False, default=1.0) * 1000
        if not lo <= hi or (hi - lo) / step > 20000:
            raise TaskFailure("BAD_PARAMS", "the run is too long for that step. Use a larger step_m or a shorter from_m to to_m.")
        run = sweep_clearance(track, obstacles, veh, lo=lo, hi=hi, step=step, cancelled=ctx.check_cancelled)
        rows, gaps = [], []
        for i, o in enumerate(obstacles):
            r = run["results"][i]
            row = {"name": o["label"], "kind": o["what"], "min_gap_mm": None if r["gap"] is None else round(r["gap"], 1),
                   "at_m": None if r["at"] is None else round(r["at"] / 1000, 2), "point": r["point"]}
            rows.append(row)
            if r["gap"] is not None:
                gaps.append(r["gap"])
        return TaskResult(outputs={"result": {
            "obstacle_count": len(obstacles), "obstacles_reached": len(gaps), "obstacles": rows,
            "min_gap_mm": round(min(gaps), 1) if gaps else None, "collisions": sum(1 for g in gaps if g < 0),
            "max_left_excursion_mm": round(run["max_left"], 1), "max_right_excursion_mm": round(run["max_right"], 1),
            "positions_checked": run["positions"], "step_m": step / 1000, "assumed": used,
            "note": "The vehicle is a full-width box from its underframe to its roof on two bogie centres, leaning with the track cant. An obstacle the vehicle never comes level with has a null gap."}})
    return track_clearance


# ---------------------------------------------------------------------------------------------------------- TRACK_VEHICLE_CHECK
VEHICLE_WINDOW_MM = 400.0                     # only parts whose boxes come this close get an exact distance. Farther ones count as this far
MAX_VEHICLE_POSES = 800                       # each pose costs about 5 ms per platform piece near the vehicle, so this bounds the run
MAX_VEHICLE_DEPTH = 5


def _unit3(v: tuple[float, float, float]) -> tuple[float, float, float]:
    n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) or 1.0
    return (v[0] / n, v[1] / n, v[2] / n)


def vehicle_pose(track: Track, sc: float, bogie_mm: float) -> dict[str, Any]:
    """Where a rigid vehicle on two bogies sits when the middle of its bogies is at sc. Both bogie centres are on the rails, so the body rides on their chord:
    it swings in at mid-length on a curve and out at the ends, and it banks with the cant. The vehicle's own frame is X forward, Y left, Z up, with the origin
    in the middle of the bogie centres at the top of the rail."""
    r, f = track.frame_at(sc - bogie_mm / 2), track.frame_at(sc + bogie_mm / 2)
    fwd = _unit3((f["x"] - r["x"], f["y"] - r["y"], f["z"] - r["z"]))
    u0 = _unit3(tuple(r["up"][i] + f["up"][i] for i in range(3)))
    d = sum(u0[i] * fwd[i] for i in range(3))
    up = _unit3(tuple(u0[i] - d * fwd[i] for i in range(3)))
    left = (up[1] * fwd[2] - up[2] * fwd[1], up[2] * fwd[0] - up[0] * fwd[2], up[0] * fwd[1] - up[1] * fwd[0])
    return {"origin": ((r["x"] + f["x"]) / 2, (r["y"] + f["y"]) / 2, (r["z"] + f["z"]) / 2), "fwd": fwd, "left": left, "up": up}


def _corners(pose: dict[str, Any], box: dict[str, list[float]]) -> list[tuple[float, float, float]]:
    o, f, l, u = pose["origin"], pose["fwd"], pose["left"], pose["up"]
    return [tuple(o[i] + x * f[i] + y * l[i] + z * u[i] for i in range(3)) for x in (box["min"][0], box["max"][0]) for y in (box["min"][1], box["max"][1]) for z in (box["min"][2], box["max"][2])]


def make_track_vehicle_check(generator: Any):
    def track_vehicle_check(ctx: TaskContext) -> TaskResult:
        """params: alignment, gauge_mm?, furniture? (as TRACK_BUILD), vehicle_step_file (the vehicle built with its origin in the middle of its bogie centres at the top of the rail,
        X forward, Y left, Z up), bogie_spacing_m, obstacle_files? [{name, step_file}] (other structures built in the track's frame), from_m? to_m? step_m? (default 5),
        rail? sleeper? ballast? (as TRACK_BUILD, they set where the platform solids stop). The vehicle is placed pose by pose and measured against the real solids.
        Between two poses the check proves the gap or splits the step, the least certain interval first, down to a depth of 5 and at most 800 poses in all; what it cannot prove is counted in unproven_intervals."""
        from .builtins import _owned_file
        from .system_build import INTERFERENCE_MM3, _bb, _boxes_touch_or_overlap, load_named_parts
        p = ctx.params
        track, used = parse_track(p)
        furniture = parse_furniture(p.get("furniture"), track.total)
        bogie = _num(p.get("bogie_spacing_m"), "bogie_spacing_m", lo=0.5, hi=100) * 1000
        if not p.get("vehicle_step_file"):
            raise TaskFailure("MISSING_INPUT", "No STEP file for the vehicle.")
        if track.total < bogie:
            raise TaskFailure("BAD_PARAMS", "The line is shorter than the vehicle's bogie spacing.")
        lo = _num(p.get("from_m"), "from_m", lo=0, hi=track.total / 1000, required=False, default=0.0) * 1000
        hi = _num(p.get("to_m"), "to_m", lo=0, hi=track.total / 1000, required=False, default=track.total / 1000) * 1000
        step = _num(p.get("step_m"), "step_m", lo=0.1, hi=50, required=False, default=5.0) * 1000
        if not lo <= hi or (hi - lo) / step > 5000:
            raise TaskFailure("BAD_PARAMS", "the run is too long for that step. Use a larger step_m or a shorter from_m to to_m.")
        rail, sleeper, ballast = _merge(RAIL_DEFAULT, p.get("rail"), "rail"), _merge(SLEEPER_DEFAULT, p.get("sleeper"), "sleeper"), _merge(BALLAST_DEFAULT, p.get("ballast"), "ballast")
        try:
            import cadquery as cq
        except Exception as exc:  # noqa: BLE001
            raise TaskFailure("TOOLS_MISSING", "The CAD kernel is not available on this server.") from exc
        veh = load_named_parts(ctx, generator, [{"name": "vehicle", "step_file": p["vehicle_step_file"]}])[0][1]
        vbox = _bb(veh)
        extra = p.get("obstacle_files") or []
        if not isinstance(extra, list):
            raise TaskFailure("BAD_PARAMS", "obstacle_files must be a list of {name, step_file}.")
        obstacles: list[tuple[str, Any]] = []
        if extra:
            obstacles += load_named_parts(ctx, generator, extra)
        ground_z = -rail["height_mm"] - sleeper["height_mm"] - ballast["depth_mm"]
        obstacles += [(name, shp) for name, _kind, shp in furniture_shapes(track, furniture, 0.0, track.total, ground_z)]
        if not obstacles:
            raise TaskFailure("BAD_PARAMS", "Give furniture (platforms, masts) or obstacle_files to check against.")
        boxes = [_bb(shp) for _, shp in obstacles]
        names = sorted({n for n, _ in obstacles}, key=lambda n: [o[0] for o in obstacles].index(n))
        gap: dict[str, float | None] = {n: None for n in names}
        where: dict[str, float | None] = {n: None for n in names}
        hits: dict[tuple[str, str], dict] = {}
        poses = [0]

        def at(sc: float) -> float:
            ctx.check_cancelled()
            poses[0] += 1
            pose = vehicle_pose(track, sc, bogie)
            moved = veh.moved(cq.Location(cq.Plane(origin=pose["origin"], xDir=pose["fwd"], normal=pose["up"])))
            mb = _bb(moved)
            clear = VEHICLE_WINDOW_MM
            for (name, shp), ob in zip(obstacles, boxes):
                if not all(mb["min"][i] - VEHICLE_WINDOW_MM <= ob["max"][i] and ob["min"][i] - VEHICLE_WINDOW_MM <= mb["max"][i] for i in range(3)):
                    continue
                try:
                    d = moved.distance(shp)
                except Exception:  # noqa: BLE001
                    clear = 0.0                                   # unmeasurable counts as no clearance, so it can never help prove anything
                    continue
                if d <= 1e-6:                                     # touching or overlapping: only now is the expensive overlap volume needed
                    try:
                        vol = sum(x.Volume() for x in moved.intersect(shp).Solids())
                    except Exception:  # noqa: BLE001  an overlap that cannot be computed counts as a collision, never as clear
                        vol = None
                    if vol is None or vol > INTERFERENCE_MM3:
                        key = (name, "")
                        if key not in hits or (hits[key]["volume_mm3"] or 0) < (vol or 0):
                            hits[key] = {"obstacle": name, "at_m": round(sc / 1000, 2), "volume_mm3": None if vol is None else round(vol, 3)}
                        d = -1.0 if vol is None else -(vol ** (1 / 3))        # a depth in mm, only so that a deeper collision sorts as the least gap
                if gap[name] is None or d < gap[name]:
                    gap[name], where[name] = d, sc
                clear = min(clear, max(d, 0.0))
            return clear

        def clamp(x: float) -> float:
            return min(max(x, bogie / 2), track.total - bogie / 2)

        def travel(a: float, b: float) -> float:
            m = (a + b) / 2
            ca, cm, cb = (_corners(vehicle_pose(track, clamp(v), bogie), vbox) for v in (a, m, b))
            return max(math.dist(x, y) + math.dist(y, z) for x, y, z in zip(ca, cm, cb))

        pts = []
        sc = lo
        while sc <= hi + 1e-6:
            pts.append(clamp(sc))
            sc += step
        if pts[-1] < clamp(hi) - 1e-6:
            pts.append(clamp(hi))
        if len(pts) > MAX_VEHICLE_POSES:
            raise TaskFailure("TOO_LARGE", f"That run needs {len(pts)} poses and at most {MAX_VEHICLE_POSES} are allowed. Use a larger step_m or a shorter from_m to to_m.")
        samples = [(v, at(v)) for v in pts]
        heap: list = []
        order = itertools.count()
        unproven = refined = 0

        def consider(x: tuple[float, float], y: tuple[float, float], depth: int) -> None:
            tr = travel(x[0], y[0])
            if tr >= x[1] + y[1]:                                   # it could have moved far enough to touch in between: look closer, the least certain first
                heapq.heappush(heap, ((x[1] + y[1] - tr) / 2, next(order), x, y, depth))

        for x, y in zip(samples, samples[1:]):
            if y[0] > x[0] + 1e-6:
                consider(x, y, 0)
        while heap:
            _, _, x, y, depth = heapq.heappop(heap)
            if depth >= MAX_VEHICLE_DEPTH or poses[0] >= MAX_VEHICLE_POSES:
                unproven += 1
                continue
            mid = (x[0] + y[0]) / 2
            m = (mid, at(mid))
            refined += 1
            consider(x, m, depth + 1)
            consider(m, y, depth + 1)
        rows = [{"name": n, "min_gap_mm": None if gap[n] is None else round(gap[n], 1), "at_m": None if where[n] is None else round(where[n] / 1000, 2)} for n in names]
        real = [g for g in gap.values() if g is not None]
        found = sorted(hits.values(), key=lambda h: -(h["volume_mm3"] or 0))
        return TaskResult(outputs={"result": {
            "min_gap_mm": round(min(real), 1) if real else None, "collisions": len(found), "collision_list": found[:20], "obstacles": rows,
            "obstacles_reached": len(real), "positions_checked": len(samples), "refined_samples": refined, "poses_used": poses[0], "unproven_intervals": unproven,
            "proven_clear": (not found and unproven == 0), "step_m": step / 1000, "assumed": used,
            "vehicle_size_mm": {a: round(vbox["max"][i] - vbox["min"][i], 1) for i, a in enumerate("xyz")},
            "note": "The vehicle is one rigid body on its two bogie centres. A negative gap is a collision and its size is the cube root of the overlap volume. "
                    "Between two poses the check assumes the vehicle moves smoothly, and an obstacle it never comes within 200 mm of has a null gap."}})
    return track_vehicle_check


DOCS = {
    "TRACK_VEHICLE_CHECK": {
        "summary": "Run the REAL vehicle solid along the line and measure its clearance to the real platform and mast solids and to any other structures built in the track frame. The vehicle is "
                   "placed pose by pose on its two bogie centres, swinging out on curves and banking with cant, and each gap between poses is proven or the step is split. Free. "
                   "Stronger than TRACK_CLEARANCE, which uses a plain box. Build the vehicle with its origin in the middle of its bogie centres at the top of the rail, X forward, Y left, Z up.",
        "params": {"alignment": "as TRACK_BUILD", "furniture": "as TRACK_BUILD", "vehicle_step_file": "${tasks.<id>.outputs.result.step_file} of the vehicle build",
                   "bogie_spacing_m": "distance between the two bogie centres", "obstacle_files": "[{name, step_file}] other structures in the track frame", "step_m": "default 5"},
        "outputs": "result: min_gap_mm, collisions, collision_list, proven_clear, unproven_intervals, obstacles (min_gap_mm and at_m each), positions_checked, vehicle_size_mm"},
    "TRACK_BUILD": {
        "summary": "Build railway track from data, with no AI: two rails, sleepers and ballast along straights and curves with gradient and cant, plus platforms, signal masts and "
                   "overhead-line masts at exact distances along the line. Free. The line starts at the origin heading along +X with the top of the rail at Z = 0. Builds a window of at most 300 m "
                   "(the first 300 m unless from_m and to_m are given) and reports truncated when the line is longer.",
        "params": {"alignment": "[{type: straight|curve, length_m, radius_m, turn: left|right, cant_mm, gradient_permille}] in order along the line", "gauge_mm": "default 1435",
                   "furniture": "[{name, kind: platform, side, from_m, to_m, face_offset_mm (track middle to platform edge), height_mm (above the rail top), width_mm?} or "
                                "{name, kind: signal|mast, side, s_m, offset_mm (track middle to the pole), height_mm?}]",
                   "from_m": "window start", "to_m": "window end", "detail": "full or light (no sleepers)", "formats": "step, stl", "rail/sleeper/ballast": "optional size overrides in mm"},
        "outputs": "result: job_id, step_file, stl_file, window, total_length_m, truncated, counts, solids, size_mm, start_frame, end_frame, defaults_used"},
    "TRACK_CLEARANCE": {
        "summary": "Run a vehicle along the same line and measure how close its body gets to the platforms, masts, walls and overhead structures, including the swing-out on curves and the "
                   "lean with cant. Free. Numbers only: ASSERT min_gap_mm and collisions.",
        "params": {"alignment": "as TRACK_BUILD", "furniture": "as TRACK_BUILD, checked automatically",
                   "vehicle": "{bogie_spacing_m, end_overhang_m, width_m, height_m, underframe_height_mm?}",
                   "obstacles": "[{name, kind: wall, side, from_m, to_m, face_offset_mm, height_mm} or {name, kind: overhead, from_m, to_m, clear_height_mm}]", "step_m": "default 1"},
        "outputs": "result: min_gap_mm, collisions, obstacles (one row each with min_gap_mm, at_m and the point of the body), max_left_excursion_mm, max_right_excursion_mm, assumed"},
}


def register_track(registry: Any, *, generator: Any) -> Any:
    registry.register("TRACK_BUILD", make_track_build(generator), max_concurrent=1, doc=DOCS["TRACK_BUILD"])
    registry.register("TRACK_CLEARANCE", make_track_clearance(), doc=DOCS["TRACK_CLEARANCE"])
    registry.register("TRACK_VEHICLE_CHECK", make_track_vehicle_check(generator), max_concurrent=1, doc=DOCS["TRACK_VEHICLE_CHECK"])
    return registry
