"""
Writes vehicles/modules/shaped_car_body.json (four doors) and shaped_coupe_body.json (two doors).

    python tools/make_shaped_body.py

Why this exists. car_body and sports_car_body are flat sheets: boxes with a few slopes. These modules build the outer
skin as ONE hollow lofted shell, so the nose, the deck, the shoulders and the fenders are curved:

  * 11 cross-sections along the car (tail tip, tail, rear overhang, rear axle, quarter points, front axle, hood, nose
    tip), each a rounded rectangle with a crowned top. The loft between them is smooth, not ruled.
  * The sections are wider at the axles (fender flares) and narrower at the waist between them.
  * The shell is an outer loft with an inner loft cut away: 4 mm walls (thinner walls make the boolean unreliable), open at the bottom, closed at both ends.
  * Wheel arches are cut through the flares, and the cabin opening is cut through the top.
  * Flat glass, roof and door panels sit on top. Doors are thin proud slabs at the waist.

Everything is driven by the same names as car_body (body_len, body_w, body_h, belt_z, wheelbase, wheel_dia, track,
tyre_w, ground_clr, rear_bay) plus shape names (nose_len, tail_len, nose_drop, tail_drop, cabin_front, windscreen_run,
rear_glass_run, crown, r_top, waist). vehicle_dims.py sets the shape names per body style as fractions of the length.

Edit this script and rerun it; do not hand-edit the generated files.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODS = ROOT / "vehicles" / "modules"

N_STATIONS = 11


def _p(default, lo, hi):
    return {"default": default, "min": lo, "max": hi}


def _c(a: float) -> float:
    return round(math.cos(math.radians(a)), 4)


def _s(a: float) -> float:
    return round(math.sin(math.radians(a)), 4)


def _section(w: str, z0: str, t: str, rb: str, rt: str, crown: str, wall_shrink: bool = False) -> list[list[str]]:
    """17 points of a rounded rectangle with a crowned top, as (y, z) formulas. Half-width w, bottom z0, top t."""
    pts: list[list[str]] = []
    for a in (-90, -60, -30, 0):                                    # bottom right corner
        pts.append([f"={w} - {rb} + {rb}*{_c(a)}", f"={z0} + {rb} + {rb}*{_s(a)}"])
    for a in (0, 30, 60, 90):                                       # top right corner
        pts.append([f"={w} - {rt} + {rt}*{_c(a)}", f"={t} - {rt} + {rt}*{_s(a)}"])
    pts.append(["=0", f"={t} + {crown}"])                           # crown on the centre line
    for a in (90, 120, 150, 180):                                   # top left corner
        pts.append([f"=-({w} - {rt}) + {rt}*{_c(a)}", f"={t} - {rt} + {rt}*{_s(a)}"])
    for a in (180, 210, 240, 270):                                  # bottom left corner
        pts.append([f"=-({w} - {rb}) + {rb}*{_c(a)}", f"={z0} + {rb} + {rb}*{_s(a)}"])
    return pts


def build(doors: int) -> dict:
    base = json.loads((MODS / "car_body.json").read_text())
    params = {
        "body_len": _p(4200, 2800, 6000), "body_w": _p(1780, 1300, 2300), "body_h": _p(1450, 1000, 2200),
        "ground_clr": _p(150, 80, 400), "belt_z": _p(780, 500, 1100), "wheelbase": _p(2600, 1800, 4000),
        "wheel_dia": _p(640, 400, 900), "track": _p(1550, 1100, 2200), "tyre_w": _p(205, 125, 355),
        "wall": _p(2.5, 1.5, 4), "skin_t": _p(4, 3, 8), "glass_t": _p(4, 3, 8), "tunnel_z": base["params"]["tunnel_z"],
        "tunnel_d": base["params"]["tunnel_d"],
        # shape
        "rear_bay": _p(420, 150, 1500), "cabin_front": _p(1100, 700, 2200), "windscreen_run": _p(480, 300, 1300),
        "rear_glass_run": _p(420, 150, 1100), "nose_len": _p(420, 150, 900), "tail_len": _p(300, 80, 700),
        "nose_drop": _p(120, 40, 450), "tail_drop": _p(70, 0, 350), "crown": _p(25, 0, 80), "r_top": _p(120, 40, 260),
        "r_bot": _p(15, 5, 40), "waist": _p(30, 0, 90), "port_x": _p(-1500, -3000, 3000), "port_y": _p(95, -600, 600),
    }
    # cab_hw is inside the flat top: a cut through the curved shoulder leaves a mesh with open edges
    d: dict[str, str] = {
        "hl": "=body_len/2", "hw": "=body_w/2", "fx": "=wheelbase/2", "wheel_r": "=wheel_dia/2", "arch_dia": "=wheel_dia + 90",
        "nose_x": "=hl - nose_len", "tail_x": "=-hl + tail_len",
        "cbf": "=hl - cabin_front", "cbr": "=-hl + rear_bay", "rf": "=cbf - windscreen_run", "rr": "=cbr + rear_glass_run",
        "cab_hw": "=hw - waist - r_top - 10", "roof_hw": "=cab_hw - glass_t",
        "win_off": "=cab_hw - glass_t/2", "wy_in": "=track/2 - tyre_w/2 - 20", "pocket_w": "=hw - skin_t - wy_in",
        "floor_end": "=min(cbf, fx - arch_dia/2 - 10)", "fl_hw": "=hw - waist - r_bot - 8", "fl_w": "=2*(hw - waist - r_bot - 8)",
        "door_off": "=hw - waist + wall/2", "door_z0": "=ground_clr + 120", "door_z1": "=belt_z - 30",
        "dh": "=door_z1 - door_z0", "dcz": "=(door_z0 + door_z1)/2", "dgap": "=3",
    }
    if doors == 4:
        d["door_x1"] = "=fx - arch_dia/2 - 12"
        d["door_x0"] = "=20"
    else:
        d["door_x1"] = "=min(fx - arch_dia/2 - 12, cbf - 40)"
        d["door_x0"] = "=door_x1 - 1000"
    d["dw"] = "=door_x1 - door_x0"
    d["dcx"] = "=(door_x0 + door_x1)/2"
    d["bump_w"] = "=1.6*hw - 80"

    # --- stations along X: x, half width, top height, bottom height
    xs = ["=-hl", "=-hl + tail_len*0.5", "=tail_x", "=-fx", "=-fx*0.5", "=0", "=fx*0.5", "=fx", "=nose_x",
          "=hl - nose_len*0.5", "=hl"]
    ws = ["=hw*0.80", "=hw*0.90", "=hw*0.96", "=hw + 10", "=hw - waist", "=hw - waist", "=hw - waist", "=hw + 10", "=hw*0.97",
          "=hw*0.90", "=hw*0.80"]
    ts = ["=belt_z - tail_drop", "=belt_z - tail_drop*0.5", "=belt_z", "=belt_z", "=belt_z", "=belt_z", "=belt_z", "=belt_z",
          "=belt_z", "=belt_z - nose_drop*0.5", "=belt_z - nose_drop"]
    z0s = ["=ground_clr + 40", "=ground_clr + 15", "=ground_clr", "=ground_clr", "=ground_clr", "=ground_clr", "=ground_clr",
           "=ground_clr", "=ground_clr", "=ground_clr + 15", "=ground_clr + 40"]
    for k in range(N_STATIONS):
        d[f"sx{k}"], d[f"sw{k}"], d[f"st{k}"], d[f"sz{k}"] = xs[k], ws[k], ts[k], z0s[k]

    outer, inner = [], []
    for k in range(N_STATIONS):
        outer.append({"plane": "YZ", "offset": f"=sx{k}", "profile": {
            "type": "polygon", "points": _section(f"sw{k}", f"sz{k}", f"st{k}", "r_bot", "r_top", "crown")}})
        off = "=sx0 + 12" if k == 0 else (f"=sx{k} - 12" if k == N_STATIONS - 1 else f"=sx{k}")   # 12 mm end caps: closer end faces break the boolean
        inner.append({"plane": "YZ", "offset": off, "profile": {
            "type": "polygon", "points": _section(f"(sw{k} - skin_t)", f"(sz{k} - 10)", f"(st{k} - skin_t)", "5",
                                                  "max(r_top - skin_t, 20)", "crown")}})

    skin_feats: list[dict] = [
        {"id": "outer", "op": "loft", "sections": outer},
        {"id": "hollow", "op": "loft", "mode": "cut", "sections": inner},
        {"id": "cabin_open", "op": "extrude", "mode": "cut", "plane": "XY", "offset": "=belt_z - 150", "distance": 400,
         "profile": {"type": "rect", "center": ["=(cbr + cbf)/2", 0], "width": "=cbf - cbr", "height": "=2*cab_hw"}},
    ]
    for tag, x in (("front", "fx"), ("rear", "-fx")):
        for side, sgn in (("l", -1), ("r", 1)):
            skin_feats.append({"id": f"arch_{tag}_{side}", "op": "extrude", "mode": "cut", "plane": "XZ",
                               "offset": f"={sgn}*(hw - 40)", "distance": 160, "symmetric": True,
                               "profile": {"type": "circle", "diameter": "=arch_dia", "center": [f"={x}", "=wheel_r"]}})

    def ft(cid, feats, material="steel"):
        return {"id": cid, "type": "feature_tree", "material": material, "parameters": {"features": feats}, "position": [0, 0, 0]}

    comps: list[dict] = [ft("skin", skin_feats)]
    # floor with the wheel wells (as car_body, narrower so it sits inside the waist)
    comps.append(ft("floor", [
        {"id": "slab", "op": "extrude", "plane": "XY", "offset": "=ground_clr", "distance": "=wall",
         "profile": {"type": "rect", "center": ["=(floor_end - hl)/2", 0], "width": "=floor_end + hl - 2*wall", "height": "=fl_w"}},
        # a port for the exhaust downpipe where it passes up through the floor (mid-engined cars)
        {"id": "exhaust_port", "op": "extrude", "plane": "XY", "offset": "=ground_clr + wall/2", "distance": "=wall*3",
         "symmetric": True, "mode": "cut",
         "profile": {"type": "rect", "center": ["=port_x", "=port_y"], "width": 70, "height": 70}},
        *[{"id": f"well_{n}_{s}", "op": "extrude", "plane": "XY", "offset": "=ground_clr + wall/2", "distance": "=wall*3",
           "symmetric": True, "mode": "cut",
           "profile": {"type": "rect", "center": [f"={x}", f"={sg}*(wy_in + (fl_hw - wy_in)/2 + 10)"], "width": "=arch_dia",
                       "height": "=fl_hw - wy_in + 20"}}
          for n, x in (("rear", "-fx"),) for s, sg in (("l", 1), ("r", -1))]]))
    comps.append(ft("firewall", [
        # between the front wheels and above the chassis rails and the axle beam, so nothing has to pass through it
        {"id": "plate", "op": "extrude", "plane": "YZ", "offset": "=cbf - wall", "distance": "=wall",
         "profile": {"type": "rect", "center": [0, "=(wheel_r + 20 + belt_z - wall)/2"], "width": "=2*wy_in",
                     "height": "=belt_z - wall - wheel_r - 20"}},
        {"id": "tunnel", "op": "extrude", "plane": "YZ", "offset": "=cbf - wall/2", "distance": "=wall*3", "symmetric": True,
         "mode": "cut", "profile": {"type": "rect", "center": [0, "=tunnel_z"], "width": "=tunnel_d", "height": "=tunnel_d"}}]))
    # glass and roof
    comps.append(ft("windscreen", [
        {"id": "glass", "op": "extrude", "plane": "XZ", "offset": 0, "distance": "=2*roof_hw", "symmetric": True,
         "profile": {"type": "polygon", "points": [["=cbf", "=belt_z"], ["=rf", "=body_h"], ["=rf - glass_t", "=body_h"],
                                                   ["=cbf - glass_t", "=belt_z"]]}}], "acrylic"))
    comps.append(ft("rear_window", [
        {"id": "glass", "op": "extrude", "plane": "XZ", "offset": 0, "distance": "=2*roof_hw", "symmetric": True,
         "profile": {"type": "polygon", "points": [["=cbr", "=belt_z - 15"], ["=rr", "=body_h"], ["=rr + glass_t", "=body_h"],
                                                   ["=cbr + glass_t", "=belt_z - 15"]]}}], "acrylic"))
    for side, off in (("left", "=-win_off"), ("right", "=win_off")):
        comps.append(ft(f"side_window_{side}", [
            {"id": "glass", "op": "extrude", "plane": "XZ", "offset": off, "distance": "=glass_t", "symmetric": True,
             "profile": {"type": "polygon", "points": [["=cbr", "=belt_z - 15"], ["=cbf", "=belt_z - 15"], ["=rf", "=body_h"],
                                                       ["=rr", "=body_h"]]}}], "acrylic"))
    comps.append(ft("roof", [
        {"id": "sheet", "op": "extrude", "plane": "XY", "offset": "=body_h - wall", "distance": "=wall",
         "profile": {"type": "rect", "center": ["=(rr + rf)/2", 0], "width": "=rf - rr - 2*glass_t", "height": "=2*roof_hw"}}]))
    # doors: thin slabs proud of the waist
    door_specs = [("front_left", "=-door_off", "=dcx"), ("front_right", "=door_off", "=dcx")]
    if doors == 4:
        door_specs += [("rear_left", "=-door_off", "=-dcx"), ("rear_right", "=door_off", "=-dcx")]
    for name, off, cx in door_specs:
        comps.append(ft(f"door_{name}", [
            {"id": "skin", "op": "extrude", "plane": "XZ", "offset": off, "distance": "=wall", "symmetric": True,
             "profile": {"type": "rect", "center": [cx, "=dcz"], "width": "=dw - 2*dgap", "height": "=dh - 2*dgap"}}]))
    # bumpers: bars that touch the nose and tail tips (they add 70 mm to each end, so the overall length is body_len + 140)
    for nm, off in (("front_bumper", "=hl"), ("rear_bumper", "=-hl - 70")):
        comps.append(ft(nm, [
            {"id": "bar", "op": "extrude", "plane": "YZ", "offset": off, "distance": 70,
             "profile": {"type": "rect", "center": [0, "=ground_clr + 150"], "width": "=bump_w", "height": 200}}]))

    desc = (
        f"Curved car body with {doors} doors: one smooth hollow lofted skin (nose, hood, shoulders, fender flares over the "
        "axles, narrow waist, sloping tail) with wheel arches and a cabin opening cut in, plus floor, firewall, flat glass, roof, "
        f"{'four' if doors == 4 else 'two'} proud door slabs and two bumper bars. Origin at the centre of the footprint on the ground, "
        "front is +X, left is +Y. Give wheelbase, wheel_dia, track and tyre_w the same values as the wheels, and set belt_z above "
        "wheel_dia + 60 so the hood clears the tyres. Shape names (nose_len, tail_len, nose_drop, tail_drop, cabin_front, "
        "windscreen_run, rear_glass_run, rear_bay, crown, r_top, waist) change the profile: a low wedge for a supercar, a boxy "
        "tail for an SUV. The overall length is body_len + 140 (bumpers). Place it once, as an instance named for the body, and "
        "add wheels, engine and interior as separate components. The skin is a hollow shell, so parts inside it need their own mounts.")
    checks = [
        {"name": "tyres_inside_body", "expr": "=track/2 + tyre_w/2 + 4 < hw - skin_t",
         "message": "the tyres stick out past the body; narrow the track or widen the body"},
        {"name": "hood_clears_tyres", "expr": "=belt_z > wheel_dia + 40",
         "message": "the tyres would poke through the hood; raise belt_z or use smaller wheels"},
        {"name": "arch_inside_side", "expr": "=wheel_dia + 90 < belt_z - ground_clr + 400", "message": "the wheel arch is taller than the body side"},
        {"name": "roof_above_belt", "expr": "=body_h > belt_z + 300", "message": "the roof is too close to the belt line to fit a cabin"},
        {"name": "nose_has_height", "expr": "=belt_z - nose_drop - ground_clr > r_top + r_bot + 80",
         "message": "the nose is too low for its rounded corners; reduce nose_drop or r_top"},
        {"name": "tail_has_height", "expr": "=belt_z - tail_drop - ground_clr > r_top + r_bot + 80",
         "message": "the tail is too low for its rounded corners; reduce tail_drop or r_top"},
        {"name": "tail_slope_clears_axle", "expr": "=tail_x < -fx - 60", "message": "the tail slope starts over the rear wheel; shorten tail_len"},
        {"name": "nose_slope_clears_axle", "expr": "=nose_x > fx + 60", "message": "the nose slope starts over the front wheel; shorten nose_len"},
        {"name": "cabin_roof_has_length", "expr": "=rf - rr > 300", "message": "the roof is too short; reduce windscreen_run or rear_glass_run"},
        {"name": "cabin_wide_enough", "expr": "=cab_hw > 450", "message": "the cabin is too narrow; reduce r_top or widen the body"},
        {"name": "cabin_inside_body", "expr": "=cbr > -hl + 100 and cbf < hl - 100", "message": "the cabin runs into the nose or tail"},
        {"name": "door_has_length", "expr": "=door_x1 - door_x0 > 350", "message": "the doors are too short; widen the wheelbase or shrink the wheel"},
    ]
    return {"description": desc, "params": params, "derived": d, "components": comps, "checks": checks}


def main() -> None:
    for doors, name in ((4, "shaped_car_body"), (2, "shaped_coupe_body")):
        (MODS / f"{name}.json").write_text(json.dumps(build(doors), separators=(",", ":")) + "\n")
        print("wrote", name)


if __name__ == "__main__":
    main()
