"""
Shipping crate template: the pre-design crate for a machine of given size and mass, as one solid made only of boxes (skids, floor,
studs, plywood panels, roof). The sizing rules (clearances, skid height by mass, floor, stud spacing) are the ones in
`shipping/assumptions.py`; they are listed there with their reasons and are open to argument by the crate maker.

Expected params (millimetres and kilograms):
- machine_length_mm, machine_width_mm, machine_height_mm: the machine's footprint as it will stand in the crate
- mass_kg: machine mass (a STEP file carries no material, so it is always entered)

This is a preliminary pre-design: not a fabrication drawing and not a lifting plan. The crate's OUTER size (what has to pass a
transport gauge) is exactly the size of the solid returned. `describe_shipping_crate(params)` returns the sizes, tare, gross mass
and the gauge verdicts without building geometry.
"""
import cadquery as cq

from shipping.crate import Box, build_crate, crate_boxes
from shipping.params import describe_machine_crate, triplet_and_mass


def _solid(b: Box):
    return cq.Workplane("XY").box(b.width, b.depth, b.height, centered=False).translate((b.x, b.y, b.z))


def describe_shipping_crate(params: dict) -> dict:
    return describe_machine_crate(params)


def generate_shipping_crate(params: dict) -> cq.Workplane:
    t, mass = triplet_and_mass(params)
    crate = build_crate(t, mass)
    boxes = crate_boxes(crate)
    body = _solid(boxes[0])
    for b in boxes[1:]:
        body = body.union(_solid(b))
    return body
