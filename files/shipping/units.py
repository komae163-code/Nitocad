"""Unit inference with a plausibility window. Never a silent guess: the result always carries what was decided and why."""
from __future__ import annotations

from dataclasses import dataclass

FACTOR = {"mm": 1.0, "m": 1000.0, "in": 25.4}
PLAUSIBLE_MIN_MM = 300.0        # below this it is a part, not a crated machine
PLAUSIBLE_MAX_MM = 25_000.0     # above this it is civil-engineering transport, not a crate


@dataclass(frozen=True)
class UnitResolution:
    unit: str
    scale: float
    largest_mm: float
    plausible: bool
    note: str


def resolve_unit(choice: str, largest_raw: float) -> UnitResolution:
    if choice not in ("auto", *FACTOR):
        raise ValueError("unit must be auto, mm, m or in.")
    if not largest_raw > 0:
        raise ValueError("The largest dimension must be positive.")

    def ok(mm: float) -> bool:
        return PLAUSIBLE_MIN_MM <= mm <= PLAUSIBLE_MAX_MM

    if choice != "auto":
        mm = largest_raw * FACTOR[choice]
        note = (f"Unit {choice} forced. Largest dimension: {round(mm)} mm." if ok(mm) else
                f"Unit {choice} forced, but the largest dimension comes to {round(mm)} mm, outside the "
                f"{PLAUSIBLE_MIN_MM:g} to {PLAUSIBLE_MAX_MM:g} mm window. Check the file unit.")
        return UnitResolution(choice, FACTOR[choice], mm, ok(mm), note)
    for unit in ("mm", "m", "in"):          # millimetre first: it is the STEP convention, so a plausible mm value is believed
        mm = largest_raw * FACTOR[unit]
        if ok(mm):
            if unit == "mm":
                note = f"Unit inferred: millimetre. Largest dimension: {round(mm)} mm."
            else:
                word = "metre" if unit == "m" else "inch"
                note = (f"Unit inferred: {word}. Read as millimetres it came to {largest_raw:.1f} mm, implausible for a machine. "
                        f"Largest dimension: {round(mm)} mm.")
            return UnitResolution(unit, FACTOR[unit], mm, True, note)
    note = (f"No plausible unit: {largest_raw:.1f} mm read directly, {largest_raw / 1000:.3f} m, or {largest_raw * 25.4:.0f} mm if "
            "inches. Pick the unit by hand.")
    return UnitResolution("mm", 1.0, largest_raw, False, note)
