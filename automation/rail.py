"""
RAIL_ANALYZE: the engineering numbers of a railway line, from the numbers that describe it. No CAD kernel is needed.

The geometry of track, stations, signals and overhead masts is built by PART_BUILD like any other subsystem. This step is the part geometry cannot
show: how fast each curve allows, how far a train needs to stop, whether signals are far enough apart for that, whether a train fits its platforms and its
structure clearance. It reports numbers only. ASSERT compares them with the limits the person gave, so a limit is never invented here.

Formulas (standard railway practice, SI except where noted):
  curve speed       V = sqrt((cant + cant_deficiency) * R / 11.8)       V in km/h, cant and deficiency in mm, R in m. Valid for 1435 mm gauge.
                    For another gauge the 11.8 constant scales with the gauge: 11.8 * gauge / 1435. The result uses that scaling.
  braking distance  s = v * t_react + v^2 / (2 * a_eff)                 v in m/s, a_eff = a_service - g * downhill_gradient
  centre throw      Lb^2 / (8 R)    inside the curve, mid-vehicle, Lb = bogie centre spacing
  end throw         a * (a + Lb) / (2 R)   outside the curve at each end, a = overhang beyond the bogie centre
Throw and speed use the tightest curve. Anything the person did not give is reported under `assumed` with the value that was used.
"""
from __future__ import annotations

import math
from typing import Any

from .registry import TaskContext, TaskFailure, TaskResult

G = 9.81
STANDARD_GAUGE_MM = 1435.0
MAX_ITEMS = 500


def _num(v: Any, name: str, *, lo: float | None = None, hi: float | None = None, required: bool = True, default: float | None = None) -> float | None:
    if v is None:
        if required:
            raise TaskFailure("BAD_PARAMS", f"{name} is required.")
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise TaskFailure("BAD_PARAMS", f"{name} must be a number.")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise TaskFailure("BAD_PARAMS", f"{name} is out of range.")
    return float(v)


def curve_speed_kmh(radius_m: float, cant_mm: float, deficiency_mm: float, gauge_mm: float = STANDARD_GAUGE_MM) -> float:
    return math.sqrt(max(0.0, (cant_mm + deficiency_mm) * radius_m / (11.8 * gauge_mm / STANDARD_GAUGE_MM)))


def braking_distance_m(speed_kmh: float, decel_ms2: float, downhill_gradient: float = 0.0, reaction_s: float = 0.0) -> float | None:
    """None when the train cannot stop on that gradient at that deceleration."""
    v = speed_kmh / 3.6
    a = decel_ms2 - G * downhill_gradient
    if a <= 0:
        return None
    return v * reaction_s + v * v / (2 * a)


def throws_mm(radius_m: float, bogie_spacing_m: float, overhang_m: float) -> tuple[float, float]:
    centre = bogie_spacing_m ** 2 / (8 * radius_m) * 1000
    end = overhang_m * (overhang_m + bogie_spacing_m) / (2 * radius_m) * 1000
    return centre, end


def analyze(spec: dict[str, Any]) -> dict[str, Any]:
    gauge = _num(spec.get("gauge_mm"), "gauge_mm", lo=500, hi=3000, required=False, default=STANDARD_GAUGE_MM)
    segs = spec.get("alignment")
    if not isinstance(segs, list) or not 1 <= len(segs) <= MAX_ITEMS:
        raise TaskFailure("BAD_PARAMS", f"alignment must be a list of 1 to {MAX_ITEMS} segments.")
    veh = spec.get("vehicle") if isinstance(spec.get("vehicle"), dict) else {}
    assumed: dict[str, Any] = {}

    def veh_num(key: str, **kw):
        return _num(veh.get(key), f"vehicle.{key}", **kw)

    speed = veh_num("speed_kmh", lo=1, hi=500, required=False)
    decel = veh_num("service_decel_ms2", lo=0.05, hi=3, required=False)
    react = veh_num("reaction_time_s", lo=0, hi=60, required=False)
    if react is None:
        react = 0.0
        assumed["reaction_time_s"] = 0.0
    default_def = _num(spec.get("cant_deficiency_mm"), "cant_deficiency_mm", lo=0, hi=300, required=False)
    spec_gave_deficiency = default_def is not None
    if default_def is None:
        default_def = 0.0

    pos, curves, total, max_grade, min_r, ground_up = 0.0, [], 0.0, 0.0, None, 0.0
    segments = []
    for i, sg in enumerate(segs):
        if not isinstance(sg, dict) or sg.get("type") not in ("straight", "curve"):
            raise TaskFailure("BAD_PARAMS", f"alignment[{i}].type must be straight or curve.")
        length = _num(sg.get("length_m"), f"alignment[{i}].length_m", lo=0.1, hi=1e6)
        grade = _num(sg.get("gradient_permille"), f"alignment[{i}].gradient_permille", lo=-500, hi=500, required=False, default=0.0)
        entry = {"index": i, "type": sg["type"], "start_m": round(pos, 3), "end_m": round(pos + length, 3), "gradient_permille": grade}
        if sg["type"] == "curve":
            r = _num(sg.get("radius_m"), f"alignment[{i}].radius_m", lo=10, hi=1e6)
            cant = _num(sg.get("cant_mm"), f"alignment[{i}].cant_mm", lo=0, hi=300, required=False, default=0.0)
            dfc = _num(sg.get("cant_deficiency_mm"), f"alignment[{i}].cant_deficiency_mm", lo=0, hi=300, required=False, default=default_def)
            if sg.get("cant_deficiency_mm") is None and not spec_gave_deficiency:
                assumed["cant_deficiency_mm"] = 0.0                  # that curve's speed counts the cant alone
            vmax = curve_speed_kmh(r, cant, dfc, gauge)
            entry.update(radius_m=r, cant_mm=cant, cant_deficiency_mm=dfc, max_speed_kmh=round(vmax, 2))
            curves.append(entry)
            min_r = r if min_r is None else min(min_r, r)
        segments.append(entry)
        pos += length
        total += length
        max_grade = max(max_grade, abs(grade))
    out: dict[str, Any] = {
        "gauge_mm": gauge, "total_length_m": round(total, 3), "segment_count": len(segments), "curve_count": len(curves),
        "min_curve_radius_m": min_r, "max_gradient_permille": max_grade, "curves": curves,
        "min_curve_speed_limit_kmh": round(min(c["max_speed_kmh"] for c in curves), 2) if curves else None,
        "speed_margin_kmh": None, "assumed": assumed}
    if speed is not None and curves:
        out["speed_margin_kmh"] = round(out["min_curve_speed_limit_kmh"] - speed, 2)

    # braking and signal spacing
    line_speed = _num(spec.get("line_speed_kmh"), "line_speed_kmh", lo=1, hi=500, required=False, default=speed)
    worst_down = max_grade / 1000.0
    brake = braking_distance_m(line_speed, decel, worst_down, react) if (line_speed and decel) else None
    out["braking_distance_m"] = None if brake is None else round(brake, 2)
    out["can_stop_on_steepest_grade"] = None if not (line_speed and decel) else brake is not None
    sigs = spec.get("signals") or []
    if not isinstance(sigs, list) or len(sigs) > MAX_ITEMS:
        raise TaskFailure("BAD_PARAMS", "signals must be a list.")
    placed = []
    for i, sg in enumerate(sigs):
        if not isinstance(sg, dict) or not isinstance(sg.get("name"), str):
            raise TaskFailure("BAD_PARAMS", f"signals[{i}] needs a name and position_m.")
        p = _num(sg.get("position_m"), f"signals[{i}].position_m", lo=0, hi=total)
        placed.append((p, sg["name"]))
    placed.sort()
    spacings = []
    for (p0, n0), (p1, n1) in zip(placed, placed[1:]):
        gap = p1 - p0
        spacings.append({"from": n0, "to": n1, "spacing_m": round(gap, 2), "required_m": out["braking_distance_m"],
                         "margin_m": None if brake is None else round(gap - brake, 2)})
    margins = [s["margin_m"] for s in spacings if s["margin_m"] is not None]
    out.update(signal_count=len(placed), signal_spacings=spacings, min_signal_margin_m=min(margins) if margins else None)

    # stations
    sts = spec.get("stations") or []
    if not isinstance(sts, list) or len(sts) > MAX_ITEMS:
        raise TaskFailure("BAD_PARAMS", "stations must be a list.")
    train_len = veh_num("length_m", lo=1, hi=2000, required=False)
    floor = veh_num("floor_height_mm", lo=0, hi=3000, required=False)
    stations = []
    for i, st in enumerate(sts):
        if not isinstance(st, dict) or not isinstance(st.get("name"), str):
            raise TaskFailure("BAD_PARAMS", f"stations[{i}] needs a name and platform_length_m.")
        plat = _num(st.get("platform_length_m"), f"stations[{i}].platform_length_m", lo=1, hi=5000)
        row: dict[str, Any] = {"name": st["name"], "platform_length_m": plat, "platform_margin_m": None if train_len is None else round(plat - train_len, 2)}
        ph = _num(st.get("platform_height_mm"), f"stations[{i}].platform_height_mm", lo=0, hi=3000, required=False)
        row["step_height_mm"] = None if (ph is None or floor is None) else round(abs(ph - floor), 1)
        stations.append(row)
    pm = [s["platform_margin_m"] for s in stations if s["platform_margin_m"] is not None]
    sh = [s["step_height_mm"] for s in stations if s["step_height_mm"] is not None]
    out.update(station_count=len(stations), stations=stations, min_platform_margin_m=min(pm) if pm else None, max_platform_step_mm=max(sh) if sh else None)

    # clearance of the vehicle inside its structure gauge, on the tightest curve
    width, bogie, over = veh_num("width_m", lo=0.5, hi=6, required=False), veh_num("bogie_spacing_m", lo=0.5, hi=100, required=False), veh_num("end_overhang_m", lo=0, hi=50, required=False)
    structure = spec.get("structure_gauge") if isinstance(spec.get("structure_gauge"), dict) else None
    out.update(centre_throw_mm=None, end_throw_mm=None, clearance_margin_mm=None)
    if min_r and bogie and over is not None:
        c, e = throws_mm(min_r, bogie, over)
        out.update(centre_throw_mm=round(c, 1), end_throw_mm=round(e, 1))
        if structure and width is not None:
            half = _num(structure.get("half_width_m"), "structure_gauge.half_width_m", lo=0.5, hi=20)
            out["clearance_margin_mm"] = round(half * 1000 - width * 500 - max(c, e), 1)
    elif structure and width is not None:
        half = _num(structure.get("half_width_m"), "structure_gauge.half_width_m", lo=0.5, hi=20)
        out["clearance_margin_mm"] = round(half * 1000 - width * 500, 1)
    return out


def make_rail_analyze():
    def rail_analyze(ctx: TaskContext) -> TaskResult:
        """params: alignment [{type straight|curve, length_m, radius_m, cant_mm, cant_deficiency_mm, gradient_permille}], vehicle {speed_kmh, service_decel_ms2,
        reaction_time_s, length_m, width_m, bogie_spacing_m, end_overhang_m, floor_height_mm}, signals [{name, position_m}], stations [{name, position_m,
        platform_length_m, platform_height_mm}], structure_gauge {half_width_m}, gauge_mm, line_speed_kmh, cant_deficiency_mm.
        Numbers only. Anything not given is listed under assumed."""
        return TaskResult(outputs={"result": analyze(ctx.params)})
    return rail_analyze


DOCS = {
    "RAIL_ANALYZE": {
        "summary": "Railway engineering numbers from the line's data: maximum speed on each curve, braking distance, whether signals are far enough apart to stop a train, "
                   "platform length against train length, platform step height, and vehicle clearance inside its structure gauge on the tightest curve. No credits. "
                   "Geometry of track, stations, signals and masts is built separately with PART_BUILD.",
        "params": {"alignment": "[{type: straight|curve, length_m, radius_m, cant_mm, cant_deficiency_mm, gradient_permille}] in order along the line",
                   "vehicle": "{speed_kmh, service_decel_ms2, reaction_time_s, length_m, width_m, bogie_spacing_m, end_overhang_m, floor_height_mm}",
                   "signals": "[{name, position_m}] along the line", "stations": "[{name, position_m, platform_length_m, platform_height_mm}]",
                   "structure_gauge": "{half_width_m} the clear half width the vehicle must fit inside", "gauge_mm": "default 1435", "line_speed_kmh": "default the vehicle speed"},
        "outputs": "result: total_length_m, min_curve_radius_m, min_curve_speed_limit_kmh, speed_margin_kmh, braking_distance_m, min_signal_margin_m, "
                   "min_platform_margin_m, max_platform_step_mm, centre_throw_mm, end_throw_mm, clearance_margin_mm, max_gradient_permille, assumed, curves, signal_spacings, stations"},
}


def register_rail(registry: Any) -> Any:
    registry.register("RAIL_ANALYZE", make_rail_analyze(), doc=DOCS["RAIL_ANALYZE"])
    return registry
