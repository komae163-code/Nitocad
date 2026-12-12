"""
Real sizes for cars and light trucks: what the person asked for, carried all the way to the parts.

Before this module a request such as "a Lamborghini" reached the planner as three words. Nothing knew how big a
Lamborghini is, nothing turned a chip like "about 4 m long" into a number, and no check compared the finished body
with the request. The result was the built-in hatchback at its default 4200 x 1780 x 1450 mm.

    target = target_for("I want to build a Lamborghini Huracan")     # sizes, a label and where they came from
    spec, changes, notes = apply_target(vspec, target)                # body, wheels and tyres follow the sizes
    problems = size_issues(spec, expanded, target)                    # plain-language mismatches, [] when it fits

What the sizes are
  Overall length, width (without mirrors), height and wheelbase in millimetres, taken from published figures and
  rounded. They are approximate: good enough that the model is recognisably the right size, not a substitute for the
  maker's drawings. Every reply that uses them says so.

What it does not do
  * It does not know the surfacing of a particular car. The body is a smooth hollow lofted skin with flat glass
    (vehicles/modules/shaped_car_body.json and shaped_coupe_body.json), shaped per body style: a Huracan gets the right size,
    stance, track, wheels, a low wedge profile with fender flares and the engine behind the seats, not its exact lines.
  * Front-engine rear-drive and mid-engine rear-drive only. Front-wheel drive, all-wheel drive, and engines behind the rear axle
    are not modelled (a 911 is built mid-engined and says so).
  * Only cars, SUVs, vans and pickups. Bicycles, bins, aircraft and the rest keep their own planners.
  * A size outside what the body modules can build (below 3 m or above 6 m long) is clamped and said so.

Pure Python, no CAD kernel.
"""
from __future__ import annotations

import copy
import re
from typing import Any

import vehicle_spec as VS

# Modules that make a car body, and how far past the body length the bumpers reach (70 mm each end).
BODY_MODULES = ("shaped_car_body", "shaped_coupe_body", "car_body", "sports_car_body")
SHAPED = ("shaped_car_body", "shaped_coupe_body")
BUMPER = 70.0
# Body parameters shared by both modules, with the limits the modules enforce.
BOUNDS: dict[str, tuple[float, float]] = {
    "body_len": (2800.0, 6000.0), "body_w": (1300.0, 2300.0), "body_h": (1000.0, 2200.0),
    "wheelbase": (1800.0, 4000.0), "wheel_dia": (400.0, 900.0), "track": (1100.0, 2200.0),
    "tyre_w": (125.0, 355.0), "ground_clr": (80.0, 400.0), "belt_z": (500.0, 1100.0), "rim_dia": (300.0, 640.0),
    "lay": (0.0, 1.0),
}
# Shape names of the curved body modules: (default, min, max). They are set per body style from fractions of the length.
SHAPE_DEFAULTS: dict[str, tuple[float, float, float]] = {
    "cabin_front": (1100, 700, 2200), "windscreen_run": (480, 300, 1300), "rear_bay": (420, 150, 1500),
    "rear_glass_run": (420, 150, 1100), "nose_len": (420, 150, 900), "tail_len": (300, 80, 700), "nose_drop": (120, 40, 450),
    "tail_drop": (70, 0, 350), "crown": (25, 0, 80), "r_top": (120, 40, 260), "waist": (30, 0, 90),
}
# per style: cabin_front, windscreen_run, rear_bay, rear_glass_run, nose_len, tail_len (shares of the body length), then
# nose_drop, tail_drop, crown, r_top, waist (mm)
_SHAPE = {
    "sports": (0.330, 0.187, 0.154, 0.143, 0.140, 0.100, 260, 170, 30, 160, 30),
    "coupe": (0.290, 0.140, 0.110, 0.120, 0.120, 0.080, 140, 80, 25, 130, 30),
    "car": (0.262, 0.120, 0.090, 0.100, 0.100, 0.070, 110, 70, 25, 120, 30),
    "suv": (0.270, 0.120, 0.070, 0.060, 0.090, 0.040, 100, 40, 20, 100, 25),
    "pickup": (0.240, 0.100, 0.340, 0.030, 0.100, 0.030, 110, 20, 20, 90, 20),
    "van": (0.200, 0.080, 0.030, 0.030, 0.070, 0.020, 120, 10, 20, 90, 20),
}
LENGTH_TOLERANCE = 0.06      # share a body may differ from the requested overall length before it is sent back
WIDTH_TOLERANCE = 0.06
HEIGHT_TOLERANCE = 0.08

# ------------------------------------------------------------------------------------------------ the sizes
# (key, regex, label, style, length, width, height, wheelbase, track, wheel diameter, tyre width)
# style: sports (low wedge body), car, suv, pickup, van. First match wins, so specific models come before makes.
_R = [
    # Lamborghini
    ("aventador", r"aventador", "Lamborghini Aventador", "sports", 4780, 2030, 1136, 2700, 1710, 690, 295),
    ("huracan", r"hurac[aá]n", "Lamborghini Huracan", "sports", 4520, 1933, 1165, 2620, 1650, 680, 275),
    ("revuelto", r"revuelto", "Lamborghini Revuelto", "sports", 4947, 2033, 1160, 2779, 1720, 700, 295),
    ("countach", r"countach", "Lamborghini Countach", "sports", 4140, 2000, 1070, 2450, 1520, 650, 285),
    ("murcielago", r"murci[eé]lago", "Lamborghini Murcielago", "sports", 4580, 2058, 1135, 2665, 1720, 690, 295),
    ("gallardo", r"gallardo", "Lamborghini Gallardo", "sports", 4300, 1900, 1165, 2560, 1620, 660, 255),
    ("urus", r"\burus\b", "Lamborghini Urus", "suv", 5112, 2016, 1638, 3003, 1700, 790, 285),
    ("lamborghini", r"lamborghini|\blambo\b", "Lamborghini, sized as an Aventador", "sports", 4780, 2030, 1136, 2700, 1710, 690, 295),
    # Ferrari
    ("f40", r"\bf40\b", "Ferrari F40", "sports", 4358, 1970, 1124, 2450, 1595, 650, 275),
    ("enzo", r"\benzo\b", "Ferrari Enzo", "sports", 4702, 2035, 1147, 2650, 1660, 680, 295),
    ("testarossa", r"testarossa", "Ferrari Testarossa", "sports", 4485, 1976, 1130, 2550, 1520, 650, 285),
    ("roma", r"ferrari roma|\broma\b", "Ferrari Roma", "sports", 4656, 1974, 1301, 2670, 1680, 690, 275),
    ("ferrari", r"ferrari|\bf8\b|\b488\b", "Ferrari, sized as an F8 Tributo", "sports", 4611, 1979, 1206, 2650, 1680, 690, 285),
    # Other makes
    ("718", r"\b718\b|cayman|boxster", "Porsche 718", "sports", 4379, 1801, 1295, 2475, 1530, 660, 235),
    ("cayenne", r"cayenne", "Porsche Cayenne", "suv", 4930, 1983, 1676, 2895, 1680, 780, 275),
    ("taycan", r"taycan", "Porsche Taycan", "car", 4963, 1966, 1378, 2900, 1650, 690, 265),
    ("porsche", r"porsche|\b911\b", "Porsche, sized as a 911", "sports", 4519, 1852, 1298, 2450, 1550, 680, 255),
    ("mclaren", r"mclaren|\b720s\b", "McLaren, sized as a 720S", "sports", 4543, 1930, 1196, 2670, 1650, 690, 285),
    ("bugatti", r"bugatti|chiron|veyron", "Bugatti, sized as a Chiron", "sports", 4544, 2038, 1212, 2711, 1720, 700, 285),
    ("mc20", r"\bmc20\b", "Maserati MC20", "sports", 4669, 1965, 1224, 2700, 1680, 690, 285),
    ("maserati", r"maserati|ghibli", "Maserati, sized as a Ghibli", "car", 4971, 1945, 1461, 3001, 1650, 700, 255),
    ("db11", r"\bdb11\b|aston martin", "Aston Martin, sized as a DB11", "sports", 4739, 1940, 1279, 2805, 1650, 690, 265),
    ("bentayga", r"bentayga", "Bentley Bentayga", "suv", 5150, 1998, 1742, 2995, 1700, 800, 285),
    ("bentley", r"bentley|continental gt", "Bentley, sized as a Continental GT", "coupe", 4850, 1966, 1405, 2851, 1650, 720, 275),
    ("phantom", r"phantom", "Rolls-Royce Phantom", "car", 5762, 2018, 1646, 3552, 1700, 760, 255),
    ("rolls", r"rolls[- ]royce|\bghost\b", "Rolls-Royce, sized as a Ghost", "car", 5546, 1978, 1571, 3295, 1700, 740, 255),
    ("corvette", r"corvette", "Chevrolet Corvette", "sports", 4630, 1934, 1234, 2722, 1650, 690, 285),
    ("mustang", r"mustang", "Ford Mustang", "coupe", 4811, 1916, 1397, 2720, 1620, 690, 255),
    ("camaro", r"camaro", "Chevrolet Camaro", "coupe", 4784, 1897, 1348, 2811, 1600, 690, 245),
    ("model_s", r"model s\b", "Tesla Model S", "car", 4979, 1964, 1445, 2960, 1670, 690, 245),
    ("model_x", r"model x\b", "Tesla Model X", "suv", 5036, 2070, 1684, 2965, 1700, 760, 255),
    ("model_y", r"model y\b", "Tesla Model Y", "suv", 4751, 1921, 1624, 2891, 1660, 730, 255),
    ("model_3", r"model 3\b|tesla", "Tesla Model 3", "car", 4694, 1849, 1443, 2875, 1580, 660, 235),
    ("cybertruck", r"cybertruck", "Tesla Cybertruck", "pickup", 5683, 2027, 1905, 3807, 1740, 840, 285),
    ("m3", r"\bm3\b", "BMW M3", "car", 4794, 1903, 1433, 2857, 1600, 690, 255),
    ("x5", r"\bx5\b", "BMW X5", "suv", 4922, 2004, 1745, 2975, 1680, 780, 275),
    ("bmw", r"\bbmw\b|3 series", "BMW, sized as a 3 Series", "car", 4709, 1827, 1442, 2851, 1570, 660, 225),
    ("r8", r"\br8\b", "Audi R8", "sports", 4429, 1940, 1236, 2650, 1640, 680, 245),
    ("audi", r"\baudi\b|\ba4\b", "Audi, sized as an A4", "car", 4762, 1847, 1431, 2820, 1570, 660, 225),
    ("amg_gt", r"amg gt", "Mercedes-AMG GT", "sports", 4546, 1939, 1288, 2630, 1660, 690, 265),
    ("g_class", r"g[- ]class|g wagon", "Mercedes G-Class", "suv", 4817, 1931, 1969, 2890, 1650, 800, 275),
    ("s_class", r"s[- ]class", "Mercedes S-Class", "car", 5289, 1954, 1503, 3106, 1680, 700, 255),
    ("mercedes", r"mercedes|c[- ]class", "Mercedes, sized as a C-Class", "car", 4751, 1820, 1438, 2865, 1570, 660, 225),
    ("supra", r"\bsupra\b", "Toyota GR Supra", "sports", 4379, 1854, 1292, 2470, 1590, 680, 255),
    ("hilux", r"hilux", "Toyota Hilux", "pickup", 5330, 1855, 1815, 3085, 1550, 780, 265),
    ("camry", r"camry", "Toyota Camry", "car", 4885, 1840, 1445, 2825, 1580, 660, 215),
    ("toyota", r"toyota|corolla", "Toyota, sized as a Corolla", "car", 4630, 1780, 1435, 2700, 1540, 640, 205),
    ("accord", r"accord", "Honda Accord", "car", 4900, 1860, 1450, 2830, 1590, 660, 235),
    ("honda", r"honda|civic", "Honda, sized as a Civic", "car", 4673, 1802, 1415, 2735, 1560, 640, 215),
    ("golf", r"volkswagen|\bvw\b|\bgolf\b", "Volkswagen, sized as a Golf", "car", 4284, 1789, 1456, 2619, 1540, 640, 205),
    ("jeep", r"\bjeep\b|wrangler", "Jeep Wrangler, four doors", "suv", 4882, 1894, 1848, 3008, 1600, 810, 255),
    # Body styles with no make named
    ("small_city_car", r"small city car|city car|\bsupermini\b", "small city car", "car", 3650, 1650, 1500, 2450, 1420, 590, 175),
    ("hatchback", r"hatchback|hatch\b", "hatchback", "car", 4100, 1780, 1470, 2600, 1530, 640, 205),
    ("supercar", r"supercar|hypercar|sports ?car|roadster|convertible", "supercar", "sports", 4550, 1950, 1190, 2650, 1660, 680, 275),
    ("coupe", r"coupe|coup[eé]", "coupe", "coupe", 4650, 1850, 1350, 2700, 1570, 660, 235),
    ("limousine", r"limousine|\blimo\b", "limousine", "car", 5900, 1950, 1500, 3900, 1620, 680, 235),
    ("suv", r"\bsuv\b|crossover|4x4", "SUV", "suv", 4700, 1900, 1680, 2750, 1620, 760, 235),
    ("pickup", r"pick-?up", "pickup", "pickup", 5300, 1950, 1800, 3200, 1650, 780, 265),
    ("ambulance", r"ambulance", "ambulance (van body)", "van", 5400, 2000, 2200, 3300, 1700, 700, 235),
    ("van", r"\bvan\b|minivan|campervan|minibus", "van", "van", 5100, 1950, 1950, 3100, 1680, 700, 225),
    ("sedan", r"\bsedan\b|saloon|\btaxi\b", "sedan", "car", 4750, 1820, 1450, 2800, 1560, 660, 215),
]

# Where the engine sits. Everything not listed has it in front. "rear" (engine behind the rear axle) cannot be built here
# because modules cannot be turned round, so it is modelled as mid-engined and the reply says so.
MID_ENGINE = {"aventador", "huracan", "revuelto", "countach", "murcielago", "gallardo", "f40", "enzo", "testarossa", "ferrari", "718",
              "mclaren", "bugatti", "mc20", "corvette", "r8", "supercar"}
REAR_ENGINE = {"porsche"}

# The models to offer when only a make is named.
FAMILIES: dict[str, list[tuple[str, str]]] = {
    "lamborghini": [("Aventador", "aventador"), ("Huracan", "huracan"), ("Countach", "countach"), ("Urus", "urus")],
    "ferrari": [("F8 Tributo", "ferrari"), ("Roma", "roma"), ("F40", "f40"), ("Testarossa", "testarossa")],
    "porsche": [("911", "porsche"), ("718 Cayman", "718"), ("Cayenne", "cayenne"), ("Taycan", "taycan")],
    "tesla": [("Model 3", "model_3"), ("Model S", "model_s"), ("Model Y", "model_y"), ("Cybertruck", "cybertruck")],
}
# Per make: a pattern for the make, and one for any of its models. A make without a model gets the "Which model?" question.
_FAMILY_WORD = {"lamborghini": r"lamborghini|\blambo\b", "ferrari": r"ferrari", "porsche": r"porsche", "tesla": r"tesla"}
_FAMILY_MODEL = {
    "lamborghini": r"aventador|hurac[aá]n|revuelto|countach|murci[eé]lago|gallardo|\burus\b",
    "ferrari": r"\bf40\b|\benzo\b|testarossa|\broma\b|\bf8\b|\b488\b",
    "porsche": r"\b718\b|cayman|boxster|cayenne|taycan|\b911\b",
    "tesla": r"model [3sxy]\b|cybertruck",
}

_GROUND = {"sports": 110.0, "coupe": 130.0, "car": 150.0, "suv": 190.0, "pickup": 180.0, "van": 170.0}   # the diff bottom is at 220 mm, so the floor stays under it
_BELT = {"sports": 0.56, "coupe": 0.55, "car": 0.54, "suv": 0.56, "pickup": 0.55, "van": 0.52}
_COMPILED = [(r[0], re.compile(r[1], re.I), r[2:]) for r in _R]


def family_of(text: str) -> str | None:
    """The make named in the text when it has several models and none was picked (\"a Lamborghini\"), else None."""
    t = text or ""
    for fam, word in _FAMILY_WORD.items():
        if re.search(word, t, re.I) and not re.search(_FAMILY_MODEL[fam], t, re.I):
            return fam
    return None


def find_profile(text: str):
    """(key, label, style, L, W, H, wheelbase, track, wheel_dia, tyre_w) of the first match, or None."""
    t = text or ""
    for k, rx, row in _COMPILED:
        if rx.search(t):
            return (k,) + tuple(row)
    return None


# ------------------------------------------------------------------------------------------------ typed sizes
_NUM = r"(\d+(?:[.,]\d+)?)"
_UNIT = r"(mm|millimet\w*|cm|centimet\w*|m|metres?|meters?|ft|feet|foot|in|inch\w*)"
_WORDS = {"length": r"(?:long|length)", "width": r"(?:wide|width)", "height": r"(?:tall|high|height)",
          "wheelbase": r"wheelbase"}
_TO_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "ft": 304.8, "in": 25.4}


def _mm(num: str, unit: str) -> float:
    u = unit.lower()
    u = "mm" if u.startswith("milli") else "cm" if u.startswith("centi") else "m" if u in ("m", "metre", "metres", "meter", "meters") \
        else "ft" if u in ("ft", "feet", "foot") else "in" if u.startswith("in") else u
    return float(num.replace(",", ".")) * _TO_MM.get(u, 1.0)


def parse_typed(text: str) -> dict[str, float]:
    """Sizes the person wrote, in mm: \"about 4.5 m long\", \"2 m wide\", \"1200 mm tall\", \"wheelbase 2600 mm\"."""
    out: dict[str, float] = {}
    t = text or ""
    for key, word in _WORDS.items():
        m = re.search(r"(?:about|around|roughly|approx\w*)?\s*" + _NUM + r"\s*" + _UNIT + r"\b(?:\s+\w+){0,1}?\s+" + word + r"\b", t, re.I)
        if not m:
            m = re.search(r"\b" + word + r"\b\s*(?:of|is|=|:)?\s*(?:about|around|roughly)?\s*" + _NUM + r"\s*" + _UNIT + r"\b", t, re.I)
        if m:
            try:
                out[key] = _mm(m.group(1), m.group(2))
            except ValueError:
                pass
    return out


_SCALE_WORDS = re.compile(r"\b(toy|scale model|model car|miniature|rc|remote control|1[:/]\d{1,3}\s*scale|\d+[:/]\d{1,3} scale|"
                          r"die-?cast|desk)\b", re.I)


# ------------------------------------------------------------------------------------------------ the target
def _fit(style: str, length: float, width: float, height: float, wheelbase: float, track: float, wheel_dia: float,
         tyre_w: float, key: str | None = None) -> tuple[dict[str, float], list[str]]:
    """Body-module parameter values for overall sizes, clamped to what the modules can build. Returns (values, notes)."""
    notes: list[str] = []
    gc = _GROUND.get(style, 150.0)
    want = {
        "body_len": length - 2 * BUMPER, "body_w": width, "body_h": height, "wheelbase": wheelbase, "track": track,
        "wheel_dia": wheel_dia, "tyre_w": tyre_w, "ground_clr": gc,
        "belt_z": max(wheel_dia + 80, _BELT.get(style, 0.54) * height),     # the hood must clear the tops of the tyres
        "rim_dia": round(wheel_dia * 0.67),
    }
    vals: dict[str, float] = {}
    labels = {"body_len": "length", "body_w": "width", "body_h": "height", "wheelbase": "wheelbase"}
    for k, v in want.items():
        lo, hi = BOUNDS[k]
        nv = min(max(v, lo), hi)
        if abs(nv - v) > 0.5 and k in labels:
            shown_v = v + (2 * BUMPER if k == "body_len" else 0.0)
            shown_n = nv + (2 * BUMPER if k == "body_len" else 0.0)
            notes.append(f"the body modules cannot make a {labels[k]} of {shown_v:.0f} mm, so it is {shown_n:.0f} mm")
        vals[k] = round(nv, 1)
    # The real track. The body flares over the axles, so the tyres sit inside it as on the real car. The cap keeps the tyres
    # inside the shell when a profile's body is narrower than its track plus tyre.
    vals["track"] = round(min(vals["track"], vals["body_w"] - vals["tyre_w"] - 30), 1)
    vals["belt_z"] = round(min(vals["belt_z"], vals["body_h"] - 330), 1)
    vals.update(_shape(style, vals))
    vals["lay"] = 1.0 if key in MID_ENGINE or key in REAR_ENGINE else 0.0
    if key in REAR_ENGINE:
        notes.append("rear-engined cars are modelled with the engine just ahead of the rear axle, because the spec format cannot turn "
                     "an engine round")
    return vals, notes


def _shape(style: str, v: dict[str, float]) -> dict[str, float]:
    """The shape names of the curved body for a style, from fractions of the body length, kept clear of the wheels."""
    cf, ws, rb, rg, nl, tl, nd, td, crown, rt, waist = _SHAPE.get(style, _SHAPE["car"])
    L, hl, fx, arch = v["body_len"], v["body_len"] / 2, v["wheelbase"] / 2, v["wheel_dia"] + 90
    nose_len = max(100.0, min(nl * L, hl - fx - 0.35 * arch))
    tail_len = max(60.0, min(tl * L, hl - fx - 0.35 * arch))
    rear_bay = max(rb * L, tail_len + 20)
    out = {"cabin_front": cf * L, "windscreen_run": ws * L, "rear_bay": rear_bay, "rear_glass_run": rg * L,
           "nose_len": nose_len, "tail_len": tail_len, "nose_drop": nd, "tail_drop": td, "crown": crown, "r_top": rt, "waist": waist}
    for k, (_d, lo, hi) in SHAPE_DEFAULTS.items():
        out[k] = round(min(max(out[k], lo), hi), 1)
    return out


def target_for(text: str, kind: str | None = None) -> dict[str, Any] | None:
    """The sizes to build to for a request about a car, SUV, van or pickup, or None when nothing says how big.

    {"label", "source", "style", "length", "width", "height", "wheelbase", "fit": {param: value}, "notes": [...],
     "approx": bool, "typed": [...]}. A length, width or height the person typed replaces the model's own, and the
    rest of the car is scaled to match so the proportions stay those of the model.
    """
    if kind not in (None, "car", "truck"):
        return None
    t = text or ""
    prof = find_profile(t)
    typed = parse_typed(t)
    scale_ask = bool(_SCALE_WORDS.search(t))
    if prof is None and (not typed and not scale_ask or kind == "truck"):
        return None                       # nothing says how big, or a truck with no known style: the planner decides
    notes: list[str] = []
    if prof is None:
        prof = (None, "sedan", "car", 4750, 1820, 1450, 2800, 1560, 660, 215)     # the sedan row: proportions for a typed size
        label, source, approx = None, "typed", False
    else:
        label, source, approx = prof[1], f"profile:{prof[0]}", True
    key, _lab, style, L, W, H, WB, TR, WD, TW = prof
    lo_len, hi_len = BOUNDS["body_len"][0] + 2 * BUMPER, BOUNDS["body_len"][1] + 2 * BUMPER
    if "length" in typed and not lo_len * 0.8 <= typed["length"] <= hi_len * 1.1:
        # A toy, a scale model or a truck-sized length: far outside the body modules. Say so and build at real size.
        notes.append(f"the car body is built at real size, {lo_len / 1000:.1f} to {hi_len / 1000:.1f} m long, so a length of "
                     f"{typed['length'] / 1000:.2f} m was not used. For a toy or scale model, build at full size and scale it "
                     "when you export or print it")
        typed, scale_ask = {}, False
    if typed:
        k = typed["length"] / L if "length" in typed else 1.0          # a typed length resizes the whole car; other sizes only themselves
        new = {"length": typed.get("length", L * k), "width": typed.get("width", W * k), "height": typed.get("height", H * k),
               "wheelbase": typed.get("wheelbase", WB * k)}
        kw, kh, kl = new["width"] / W, new["height"] / H, new["length"] / L
        TR, WD, TW = TR * kw, WD * (kh * kl) ** 0.5, TW * kw
        L, W, H, WB = new["length"], new["width"], new["height"], new["wheelbase"]
        label = (label + ", resized to your numbers") if label else f"a {L / 1000:.1f} m car"
        source = "typed" if source == "typed" else source + "+typed"
        approx = False
    elif scale_ask:
        notes.append(f"the car body is built at real size, {lo_len / 1000:.1f} to {hi_len / 1000:.1f} m long, so a toy or scale "
                     "model is made at full size. Scale it when you export or print it")
        label = label or "sedan"
    fit, fit_notes = _fit(style, L, W, H, WB, TR, WD, TW, key)
    built = {"length": round(fit["body_len"] + 2 * BUMPER, 1), "width": fit["body_w"], "height": fit["body_h"]}
    return {"label": label or f"a {L / 1000:.1f} m car", "source": source, "style": style, "length": round(L),
            "width": round(W), "height": round(H), "wheelbase": round(WB), "fit": fit, "notes": notes + fit_notes,
            "approx": approx, "typed": sorted(typed), "built": built,
            "layout": "mid" if key in MID_ENGINE else "rear" if key in REAR_ENGINE else "front"}


def prompt_line(target: dict[str, Any] | None) -> str:
    """A paragraph for the planner's prompt: the sizes and the exact parameters to use."""
    if not target:
        return ""
    f = target["fit"]
    body = "shaped_coupe_body" if target["style"] in ("sports", "coupe") else "shaped_car_body"
    return (f"\n\nREAL SIZE TO MATCH ({target['label']}): overall {target['length']} mm long, {target['width']} mm wide, "
            f"{target['height']} mm tall, wheelbase {target['wheelbase']} mm. Use the {body} module with exactly "
            + ", ".join(f"{k} {f[k]:g}" for k in ("body_len", "body_w", "body_h", "wheelbase", "track", "wheel_dia", "tyre_w",
                                                  "ground_clr", "belt_z"))
            + f", and give the wheels tyre_dia {f['wheel_dia']:g}, tyre_w {f['tyre_w']:g}, rim_dia {f['rim_dia']:g}. "
              f"The engine layout is {target.get('layout', 'front')}: set lay to {f.get('lay', 0):g}. Start from the car example and "
              "do not keep its sizes or its body shape values.")


# ------------------------------------------------------------------------------------------------ apply to a spec
def _bounds_for(key: str, value: float) -> tuple[float, float]:
    lo, hi = BOUNDS.get(key, (value * 0.5, value * 1.5))
    return min(lo, value), max(hi, value)


def _set_param(params: dict[str, Any], key: str, value: float) -> str | None:
    """Set a named size, widening its limits to hold the value. Returns 'old to new' when it changed."""
    cur = params.get(key)
    old = cur.get("default") if isinstance(cur, dict) else cur
    lo, hi = _bounds_for(key, value)
    if isinstance(cur, dict):
        lo0, hi0 = cur.get("min"), cur.get("max")
        cur["default"] = value
        cur["min"] = min(lo, lo0) if isinstance(lo0, (int, float)) else lo
        cur["max"] = max(hi, hi0) if isinstance(hi0, (int, float)) else hi
    else:
        params[key] = {"default": value, "min": lo, "max": hi}
    if isinstance(old, (int, float)) and abs(old - value) > 0.05:
        return f"{key.replace('_', ' ')} {old:g} to {value:g}"
    return None if old is not None else f"{key.replace('_', ' ')} set to {value:g}"


def body_components(vspec: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in (vspec.get("components") or []) if isinstance(c, dict) and c.get("module") in BODY_MODULES]


def _is_formula(v: Any) -> bool:
    return isinstance(v, str) and v.startswith("=")


def apply_target(vspec: dict[str, Any], target: dict[str, Any] | None) -> tuple[dict[str, Any], list[str], list[str]]:
    """A copy of the spec with its body, wheels and tyres set to the target sizes, the sizes that changed, and notes.
    A spec with no car body module (the planner drew a body from custom parts) is returned unchanged with a note, and
    size_issues or the finished-model inspection then says what is off. Never raises."""
    if not target or not isinstance(vspec, dict):
        return vspec, [], []
    try:
        return _apply(vspec, target)
    except Exception:  # noqa: BLE001 - sizing must never break a plan
        return vspec, [], ["the sizes could not be applied to this plan"]


def _apply(vspec: dict[str, Any], target: dict[str, Any]):
    new = copy.deepcopy(vspec)
    fit = target["fit"]
    bodies = body_components(new)
    notes = list(target.get("notes") or [])
    if not bodies:
        notes.append("this plan has no car body module, so its sizes were not changed")
        new["target_size"] = _stored(target, applied=False)
        return new, [], notes
    params = new.setdefault("params", {})
    if not isinstance(params, dict):
        params = new["params"] = {}
    changes: list[str] = []
    for k, v in fit.items():
        c = _set_param(params, k, v)
        if c:
            changes.append(c)
    want_module = "shaped_coupe_body" if target["style"] in ("sports", "coupe") else "shaped_car_body"
    for b in bodies:
        if b["module"] != want_module:
            changes.append(f"body changed from {b['module']} to {want_module}")
            b["module"] = want_module
        bp = b.setdefault("params", {})
        for k in ("body_len", "body_w", "body_h", "wheelbase", "track", "wheel_dia", "tyre_w", "ground_clr", "belt_z", *SHAPE_DEFAULTS):
            bp[k] = f"={k}"
    for c in new.get("components") or []:
        if isinstance(c, dict) and c.get("module") == "wheel_on_axle":
            wp = c.setdefault("params", {})
            wp["tyre_dia"], wp["tyre_w"], wp["rim_dia"] = "=wheel_dia", "=tyre_w", "=rim_dia"
            wp["axle_len"] = "=tyre_w + 8"
            pos = c.get("position")
            if isinstance(pos, list) and len(pos) == 3 and not any(_is_formula(p) for p in pos):
                x, y = float(pos[0]), float(pos[1])
                c["position"] = ["=wheelbase/2" if x >= 0 else "=-wheelbase/2", "=track/2" if y >= 0 else "=-track/2",
                                 "=wheel_dia/2"]
    new["target_size"] = _stored(target, applied=True)
    return new, changes, notes


def _stored(target: dict[str, Any], applied: bool) -> dict[str, Any]:
    return {k: target[k] for k in ("label", "source", "style", "length", "width", "height", "wheelbase", "approx")} | {
        "layout": target.get("layout", "front"), "applied": applied, "notes": list(target.get("notes") or []),
        "built": dict(target.get("built") or {k: target[k] for k in ("length", "width", "height")})}


def stored_target(vspec: dict[str, Any] | None) -> dict[str, Any] | None:
    """The target a vehicle was built to, as saved inside its spec, for checks that run later."""
    t = (vspec or {}).get("target_size") if isinstance(vspec, dict) else None
    if isinstance(t, dict) and all(isinstance(t.get(k), (int, float)) for k in ("length", "width", "height")):
        return t
    return None


# ------------------------------------------------------------------------------------------------ measuring
def effective_body(vspec: dict[str, Any]) -> dict[str, float] | None:
    """The body sizes the spec will actually build: body_len, body_w, body_h with each formula resolved. None when
    the plan has no car body module (nothing to measure without the CAD kernel)."""
    try:
        bodies = body_components(vspec)
        if not bodies:
            return None
        errs: list[str] = []
        pspecs = VS._param_specs(vspec.get("params"), errs)
        values, _ = VS.resolve({}, pspecs)
        env = {k: v for k, v in values.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
        VS._eval_derived(vspec.get("derived"), env, errs)
        mod = VS.load_module(bodies[0]["module"], None, None) or {}
        out: dict[str, float] = {}
        for k in ("body_len", "body_w", "body_h"):
            raw = (bodies[0].get("params") or {}).get(k)
            if raw is None:
                d = (mod.get("params") or {}).get(k)
                raw = d.get("default") if isinstance(d, dict) else d
            val = VS._resolve_value(raw, env)
            if not isinstance(val, (int, float)):
                return None
            out[k] = float(val)
        return out
    except Exception:  # noqa: BLE001
        return None


def size_issues(vspec: dict[str, Any], target: dict[str, Any] | None) -> list[str]:
    """Plain-language problems when the body is not the requested size, each ending in what to set. [] when it fits
    or when there is nothing to measure."""
    if not target:
        return []
    eff = effective_body(vspec)
    if eff is None:
        return []
    out: list[str] = []
    want_sizes = target.get("built") or target          # what the modules can build, which differs from the request when clamped
    overall = eff["body_len"] + 2 * BUMPER
    checks = (("length", overall, want_sizes["length"], LENGTH_TOLERANCE, f"body_len {want_sizes['length'] - 2 * BUMPER:g}"),
              ("width", eff["body_w"], want_sizes["width"], WIDTH_TOLERANCE, f"body_w {want_sizes['width']:g}"),
              ("height", eff["body_h"], want_sizes["height"], HEIGHT_TOLERANCE, f"body_h {want_sizes['height']:g}"))
    for name, got, want, tol, fix in checks:
        if want > 0 and abs(got - want) / want > tol:
            out.append(f"the car is {got:.0f} mm {name} but the request ({target['label']}) needs about {want:.0f} mm. "
                       f"Set {fix} on the body module, and keep the wheels and tyres matched to it")
    return out


def describe(target: dict[str, Any] | None, changes: list[str] | None = None, extra_notes: list[str] | None = None, *,
             from_example: bool = False) -> str:
    """Two or three plain sentences for the chat reply: what size this is, where the numbers came from, what it is not."""
    if not target:
        return ""
    t = target.get("built") or target
    first = (f"Sized as {target['label']}: {t['length'] / 1000:.2f} m long, {t['width'] / 1000:.2f} m wide, "
             f"{t['height'] / 1000:.2f} m tall, wheelbase {target['wheelbase'] / 1000:.2f} m"
             + (", from approximate published figures." if target.get("approx") else "."))
    layout = target.get("layout", "front")
    engine = {"mid": "The engine sits behind the seats, driving the rear wheels.",
              "rear": "The engine sits behind the seats, just ahead of the rear axle.",
              "front": "The engine is in front, driving the rear wheels."}.get(layout, "")
    shape = ("The body is one smooth curved shell with flat glass, so it has the car's proportions and a close profile but not the "
             "exact surfacing of the real car.")
    bits = [first, engine, shape]
    for n in (extra_notes if extra_notes is not None else target.get("notes") or [])[:2]:
        bits.append(n[0].upper() + n[1:] + ("" if n.endswith(".") else "."))
    return " ".join(b for b in bits if b)


def default_note(kind: str | None) -> str:
    """Said when a car was asked for with no make, style or size: the built-in hatchback is what you get."""
    if kind == "car":
        return ("No make, style or size was given, so this is the built-in hatchback at 4.2 m long. "
                "Name a car, a style such as sedan or supercar, or a length, and I will resize it.")
    return ""
