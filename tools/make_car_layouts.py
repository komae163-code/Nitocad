"""
Upgrades vehicles/examples/car.json to the layout-aware, curved-body car, and writes sports_car.json from it.

    python tools/make_car_layouts.py

What it does to the hatchback example (idempotent: running it twice changes nothing more):
  * the body is shaped_car_body (a hollow curved skin) with its shape names as parameters
  * `lay` (0 = engine in front, 1 = engine behind the seats, ahead of the rear axle) moves the engine block, the exhaust,
    the battery and the chassis rails; the propshaft shortens to match
  * the half shafts reach the wheels at any track, front wheels hang on an axle beam, and everything inside the hollow
    skin has a real mount: rails, seats and the differential stand on the floor, the front axle on a subframe
  * the exhaust and downpipe sit under the floor at any ground clearance
Then vehicle_dims.apply_target sets sizes, shape, wheels and layout for a make or style; sports_car.json is the "supercar" row.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import vehicle_dims as VD  # noqa: E402

EX = ROOT / "vehicles" / "examples"


def _tube(cid, assembly, pos, length, rot=None, od=50, wall=3):
    c = {"id": cid, "type": "tube", "assembly": assembly, "material": "steel",
         "parameters": {"outer_diameter_mm": od, "wall_thickness_mm": wall, "length_mm": length}, "position": pos}
    if rot:
        c["rotation"] = rot
    return c


def upgrade(car: dict) -> dict:
    car = json.loads(json.dumps(car))
    P, D = car["params"], car["derived"]
    comps = {c["id"]: c for c in car["components"]}

    P["lay"] = {"default": 0, "min": 0, "max": 1}
    for k, (dv, lo, hi) in VD.SHAPE_DEFAULTS.items():
        P.setdefault(k, {"default": dv, "min": lo, "max": hi})
    # wider limits now that the body is curved and the real tracks are used
    for k, (lo, hi) in VD.BOUNDS.items():
        if k in P:
            P[k]["min"], P[k]["max"] = min(P[k]["min"], lo), max(P[k]["max"], hi)

    D["cbf_x"] = "=half_l - cabin_front"
    D["fw"] = "=(1-lay)*max(body_len/2 - 1100, cbf_x) + lay*(-wheelbase/2 + 390)"
    D["hs_in"] = "=track/2 - stub_len/2 - 6"
    D["ex_z"] = "=min(95, ground_clr - 47)"          # the muffler is 90 mm across: its top stays under the floor
    D["seat_z"] = "=ground_clr + 110"
    D["rail_x"] = "=(1-lay)*(floor_end_x - 300) + lay*(gb_x - 10)"
    D["mount_x"] = "=(1-lay)*(floor_end_x - 100) + lay*(gb_x + 60)"
    D["wheel_r"] = "=wheel_dia/2"
    D["floor_end_x"] = "=min(cbf_x, front_x - (wheel_dia + 90)/2 - 10)"
    D["sub_x"] = "=max(floor_end_x - 360, 380)"
    D["rail_end"] = "=min(fw + (1-lay)*1030 + lay*700, (1-lay)*(half_l - 75) + lay*(-170))"
    D["stub_len"] = "=tyre_w + 8"

    ext = comps["exterior"]
    ext["module"] = "shaped_car_body"
    ext["params"] = {k: f"={k}" for k in ("body_len", "body_w", "body_h", "ground_clr", "belt_z", "wheelbase", "wheel_dia", "track",
                                           "tyre_w", *VD.SHAPE_DEFAULTS)}
    ext["params"]["skin_t"] = 4
    ext["params"]["port_x"] = "=(1-lay)*(-body_len/2 + 300) + lay*dp_x"
    ext["params"]["port_y"] = 95
    comps["steering_wheel"]["position"] = ["=cbf_x - 360", 330, "=seat_z + 440"]
    comps["steering_column"]["between"] = [["=cbf_x - 360", 330, "=seat_z + 440"], ["=cbf_x - 14", 330, "=seat_z + 260"]]
    comps["subframe_cross"]["position"][0] = "=fw + (1-lay)*800 + lay*310"

    for n in ("exhaust_pipe", "muffler", "tailpipe"):
        comps[n]["position"][2] = "=ex_z"
    comps["downpipe"]["position"][2] = "=ex_z + 25"
    comps["downpipe"]["parameters"]["length_mm"] = "=zc + 211.5 - ex_z - 25"        # up to the underside of the exhaust manifold

    comps["half_shaft_left"]["position"] = ["=rear_x", 100, "=wheel_r"]
    comps["half_shaft_right"]["position"] = ["=rear_x", "=-hs_in", "=wheel_r"]
    for n in ("half_shaft_left", "half_shaft_right"):
        comps[n]["parameters"]["length_mm"] = "=hs_in - 100"

    for n, y in (("subframe_rail_left", 300), ("subframe_rail_right", -300)):
        comps[n]["position"] = ["=rail_x", y, 250]
        comps[n]["parameters"]["length_mm"] = "=rail_end - rail_x"
    comps["battery"]["position"] = ["=min((1-lay)*(fw + 880) + lay*(cbf_x + 300), half_l - 200)", -375, "=wheel_r + 80"]    # on the front subframe
    for n in ("seat_base_left", "seat_base_right"):
        comps[n]["position"][2] = "=seat_z"
    for n in ("seat_back_left", "seat_back_right"):
        comps[n]["position"][2] = "=seat_z + 180"

    added = {"front_axle", "front_arm_left", "front_arm_right", "front_subframe_left", "front_subframe_right", "rail_mount_front_left", "rail_mount_front_right",
             "rail_mount_rear_left", "rail_mount_rear_right", "diff_mount_left", "diff_mount_right", "seat_post_left", "seat_post_right", "sub_mount_left", "sub_mount_right"}
    car["components"] = [c for c in car["components"] if c["id"] not in added]
    add: list[dict] = []
    if True:
        # two short arms from the hubs to the subframe tubes, so nothing crosses the engine bay
        for n, pos in (("front_arm_left", ["=front_x", 375, "=wheel_r"]), ("front_arm_right", ["=front_x", "=-hs_in - 4", "=wheel_r"])):
            add.append({"id": n, "type": "shaft", "assembly": "chassis", "material": "steel",
                        "parameters": {"diameter_mm": 30, "length_mm": "=hs_in + 4 - 375"}, "position": pos, "rotation": [-90, 0, 0]})
        # the front subframe runs from the firewall, under the front axle beam, to the radiator
        for n, y in (("front_subframe_left", 375), ("front_subframe_right", -375)):
            add.append(_tube(n, "chassis", ["=sub_x", y, "=wheel_r - 40"], "=half_l - 70 - sub_x", [0, 90, 0]))
        for n, y in (("sub_mount_left", 375), ("sub_mount_right", -375)):          # the subframe stands on the floor
            add.append(_tube(n, "chassis", ["=sub_x + 60", y, "=ground_clr + 2.5"], "=max(10, wheel_r - 65 - ground_clr - 2.5)", od=40))
        for n, y in (("rail_mount_front_left", 300), ("rail_mount_front_right", -300),
                     ("rail_mount_rear_left", 300), ("rail_mount_rear_right", -300)):
            x = "=mount_x" if "front" in n else "=(1-lay)*(floor_end_x - 250) + lay*(gb_x + 560)"
            add.append(_tube(n, "chassis", [x, y, "=ground_clr + 2.5"], "=max(10, 225 - ground_clr - 2.5)", od=40))
        for n, y in (("diff_mount_left", 70), ("diff_mount_right", -70)):
            add.append(_tube(n, "chassis", ["=rear_x", y, "=ground_clr + 2.5"], "=max(10, 220 - ground_clr - 2.5)", od=40))
        for n, y in (("seat_post_left", 330), ("seat_post_right", -330)):
            add.append(_tube(n, "interior", [145, y, "=ground_clr + 2.5"], "=seat_z - 60 - ground_clr - 2.5", od=40))
    car["components"] += add
    car.setdefault("explode", {}).setdefault("directions", {})["exterior_skin"] = [0, 0, 1]      # the shell lifts off like a bonnet

    for ch in car["checks"]:
        if ch["name"] == "downpipe_clears_ground":
            ch["expr"] = "=ground_clr > 90"
            ch["message"] = "the exhaust would drag on the ground; it sits 30 mm under the floor"
        if ch["name"] == "wheels_inside_body_width":
            ch["expr"] = "=track/2 + tyre_w/2 + 4 < body_w/2 - 4"
        if ch["name"] == "engine_under_hood":
            ch["expr"] = "=zc + 270 < belt_z + 150"
            ch["message"] = "the cam cover would poke through the body top"
    if not any(c["name"] == "rails_reach_floor" for c in car["checks"]):
        car["checks"].append({"name": "rails_reach_floor", "expr": "=mount_x > -body_len/2 + 200",
                              "message": "the engine rails have no floor under them"})
    return car


def main() -> None:
    car = upgrade(json.loads((EX / "car.json").read_text()))
    (EX / "car.json").write_text(json.dumps(car, indent=1) + "\n")
    tgt = VD.target_for("a supercar", "car")
    sports, _c, _n = VD.apply_target(car, tgt)
    sports["name"] = "sports_car"
    sports["notes"] = ("Concept layout of a mid-engined sports car, sized as a typical supercar (4.55 m long, 1.95 m wide, 1.19 m "
                       "tall) from the shaped_coupe_body module: a curved hollow skin with fender flares, a raked cabin and a sloping "
                       "tail. The 4-cylinder engine and 5-speed gearbox sit behind the seats and drive the rear wheels through a short "
                       "propshaft. Simplifications as for the hatchback: no valves, cam, crank throws, suspension arms, glass seals, "
                       "lights or wiring. Not a crash-rated or road-legal design.")
    sports.pop("target_size", None)
    (EX / "sports_car.json").write_text(json.dumps(sports, indent=1) + "\n")
    print("wrote car.json and sports_car.json")


if __name__ == "__main__":
    main()
