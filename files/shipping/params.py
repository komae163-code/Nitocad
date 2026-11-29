"""Parameter parsing shared by the crate template, the validator and the API: no CadQuery needed to read a request."""
from __future__ import annotations

import math

from .footprint import PoseInput, Triplet
from .study import study, to_dict


def triplet_and_mass(params: dict) -> tuple[Triplet, float]:
    def num(key: str, default: float) -> float:
        v = params.get(key, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError(f"{key} must be a number.")
        return float(v)

    t = Triplet(num("machine_length_mm", 1500), num("machine_width_mm", 1000), num("machine_height_mm", 1200))
    mass = num("mass_kg", 800)
    for name, v in (("machine_length_mm", t.length_mm), ("machine_width_mm", t.width_mm), ("machine_height_mm", t.height_mm)):
        if not 50 <= v <= 20_000:
            raise ValueError(f"{name} must be between 50 and 20000 mm.")
    if not 1 <= mass <= 200_000:
        raise ValueError("mass_kg must be between 1 and 200000 kg.")
    return t, mass


def describe_machine_crate(params: dict) -> dict:
    """Sizes, tare, gross mass and the gauge verdicts for a machine standing as given: the study of one pose, no geometry."""
    t, mass = triplet_and_mass(params)
    return to_dict(study([PoseInput("A", "As entered", t, False)], mass))
