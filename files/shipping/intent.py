"""
Offline planner route for crate requests: "a shipping crate for a machine 2000 x 1500 x 1800 mm weighing 2 t" becomes part type
`shipping_crate`. Pure Python (regex), used by smart_parser.parse_description.

It routes only when a crate word AND three dimensions are present. A mass that was not given is never silently invented: the
default is used (it is the template's own) and a warning says so in plain words.
"""
from __future__ import annotations

import re
from typing import Any

_CRATE = re.compile(r"\b(crate|crating|shipping\s+box|export\s+box|transport\s+box|packing\s+case|shipping\s+case)\b", re.I)
_NUM = r"(\d+(?:[.,]\d+)?)"
_UNIT = r"(mm|cm|m|in|inch|inches|ft|feet)?"
_TRIPLE = re.compile(_NUM + r"\s*" + _UNIT + r"\s*(?:x|×|by)\s*" + _NUM + r"\s*" + _UNIT + r"\s*(?:x|×|by)\s*" + _NUM + r"\s*" + _UNIT + r"(?![\w])", re.I)
_MASS = re.compile(_NUM + r"\s*(kg|kgs|kilograms?|kilos?|t|tonnes?|tons?|lb|lbs|pounds?)\b", re.I)
_TO_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "inch": 25.4, "inches": 25.4, "ft": 304.8, "feet": 304.8}
_TO_KG = {"kg": 1.0, "kgs": 1.0, "kilogram": 1.0, "kilograms": 1.0, "kilo": 1.0, "kilos": 1.0, "t": 1000.0, "tonne": 1000.0, "tonnes": 1000.0,
          "ton": 1000.0, "tons": 1000.0, "lb": 0.45359237, "lbs": 0.45359237, "pound": 0.45359237, "pounds": 0.45359237}
DEFAULT_MASS_KG = 800.0


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def machine_dimensions_mm(text: str) -> tuple[float, float, float] | None:
    m = _TRIPLE.search(text or "")
    if not m:
        return None
    nums = [_f(m.group(1)), _f(m.group(3)), _f(m.group(5))]
    units = [(m.group(2) or "").lower(), (m.group(4) or "").lower(), (m.group(6) or "").lower()]
    fallback = next((u for u in reversed(units) if u), "mm")      # a unit given once, after the last number, applies to all three
    return tuple(round(n * _TO_MM[u or fallback], 3) for n, u in zip(nums, units))  # type: ignore[return-value]


def mass_kg(text: str) -> float | None:
    m = _MASS.search(text or "")
    return round(_f(m.group(1)) * _TO_KG[m.group(2).lower()], 3) if m else None


def crate_request(text: str) -> dict[str, Any] | None:
    text = text or ""
    if not _CRATE.search(text):
        return None
    dims = machine_dimensions_mm(text)
    if dims is None:
        return None
    mass = mass_kg(text)
    warnings: list[str] = []
    if mass is None:
        mass = DEFAULT_MASS_KG
        warnings.append(f"No machine mass was given, so {DEFAULT_MASS_KG:g} kg is assumed. Tell me the real mass: it sets the skid size and the crate weight.")
    return {
        "part_type": "shipping_crate", "warnings": warnings,
        "parameters": {"machine_length_mm": dims[0], "machine_width_mm": dims[1], "machine_height_mm": dims[2], "mass_kg": mass},
    }
