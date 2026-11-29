"""
Crate-making rules of thumb, parameterised and listed with their reasons.

This is NOT a timber design calculation. These are pre-design values you can defend in a meeting, shown on screen with
their rationale so the reader knows exactly what they are looking at. Every value here is open to argument by the crate maker:
the pre-design frames the discussion, it does not replace it.

Ported from AutoCrate's src/domain/assumptions.ts (MIT, (c) 2026 Yacine Ourtanane).
"""
from __future__ import annotations

import math

# Blocking sections. They OCCUPY the clearance: a 60 mm rail in a 60 mm gap leaves nothing for the placement tolerance, and on paper
# the machine would no longer fit its own crate. So the clearance is defined as a sum, and the sum is shown.
RAIL_MM = 45
CROSSMEMBER_MM = 70
PLACEMENT_TOLERANCE_MM = 25
CLEARANCE_MM = RAIL_MM + PLACEMENT_TOLERANCE_MM                  # per side face
TOP_CLEARANCE_MM = CROSSMEMBER_MM + PLACEMENT_TOLERANCE_MM       # above the machine

STOP_HEIGHT_MM = 150
STOP_WIDTH_MM = 300
SOLID_BLOCK_MAX_MM = 250         # beyond this depth a gap is not filled with solid timber
SPACER_THICKNESS_MM = 120
STOPS_PER_WALL = 3

PANEL_THICKNESS_MM = 10          # marine crating plywood

# Skid section by gross mass. The skid height adds in full to the overall height, which is what tips a gauge verdict.
SKID_TABLE = (
    (1_000.0, 75.0, 100.0),
    (3_000.0, 100.0, 100.0),
    (6_000.0, 120.0, 150.0),
    (12_000.0, 140.0, 150.0),
    (25_000.0, 180.0, 200.0),
    (math.inf, 200.0, 250.0),
)
STUD_THICKNESS_MM = 45           # panels are nailed to the OUTER face of the studs, so this adds to the overall size on each side
STUD_DEPTH_MM = 70

WOOD_DENSITY_KG_M3 = 500.0
PLYWOOD_DENSITY_KG_M3 = 650.0
STACKABLE_MAX_GROSS_KG = 8_000.0
STACKABLE_MAX_SLENDERNESS = 1.6


def skid_for(mass_kg: float) -> tuple[float, float]:
    for upto, height, width in SKID_TABLE:
        if mass_kg <= upto:
            return height, width
    return SKID_TABLE[-1][1], SKID_TABLE[-1][2]


def floor_thickness_mm(gross_kg: float) -> float:
    return 22.0 if gross_kg <= 3_000 else 30.0


def stud_spacing_mm(span_mm: float, mass_kg: float) -> float:
    if mass_kg > 10_000 or span_mm > 4_000:
        return 400.0
    if mass_kg > 3_000 or span_mm > 2_500:
        return 500.0
    return 600.0


def skid_count(length_mm: float) -> int:
    """Two skids, a third beyond 2.4 m, then one more every 1.5 m."""
    return max(2, 2 + math.ceil(max(0.0, length_mm - 2_400.0) / 1_500.0))


ASSUMPTIONS = (
    {"id": "clearance", "label": "Side blocking clearance",
     "value": f"{CLEARANCE_MM} mm per face: {RAIL_MM} of rail plus {PLACEMENT_TOLERANCE_MM} of tolerance",
     "rationale": "The clearance is what the blocking occupies plus what has to stay free. Blocking that fills the whole gap leaves nothing to lower the machine through, and on paper it no longer fits its own crate."},
    {"id": "top-clearance", "label": "Clearance above the machine",
     "value": f"{TOP_CLEARANCE_MM} mm: {CROSSMEMBER_MM} of cross member plus {PLACEMENT_TOLERANCE_MM} of tolerance",
     "rationale": "Same rule vertically: the retaining cross member takes its share, and the tolerance covers lowering into the crate and passing the slings."},
    {"id": "panel", "label": "Panel thickness", "value": f"{PANEL_THICKNESS_MM} mm plywood",
     "rationale": "Marine crating plywood. A wood product, so outside the scope of ISPM-15."},
    {"id": "skid", "label": "Skid height", "value": "75 to 200 mm depending on gross mass",
     "rationale": "Adds in full to the overall height. This is the item that tips a gauge verdict, and the reason the crate is checked against the gauge, never the machine."},
    {"id": "floor", "label": "Floor thickness", "value": "22 mm up to 3 t, 30 mm above",
     "rationale": "Floor nailed onto the skids, sized from the gross mass."},
    {"id": "studs", "label": "Studs", "value": f"{STUD_THICKNESS_MM} x {STUD_DEPTH_MM} mm section, 400 to 600 mm spacing",
     "rationale": "Spacing tightens with span and mass. Panels are nailed to the outer face, so the stud thickness adds to the overall size on each side."},
    {"id": "stackable", "label": "Stackability",
     "value": f"<= {STACKABLE_MAX_GROSS_KG / 1000:.0f} t and slenderness <= {STACKABLE_MAX_SLENDERNESS}",
     "rationale": "A preliminary approximation. Beyond that, load transfer through the cap needs a study this tool does not perform."},
    {"id": "wood-density", "label": "Wood density", "value": f"{WOOD_DENSITY_KG_M3:g} kg/m3 softwood, {PLYWOOD_DENSITY_KG_M3:g} kg/m3 plywood",
     "rationale": "Used to estimate the crate tare, which counts against the gauge payload."},
)
