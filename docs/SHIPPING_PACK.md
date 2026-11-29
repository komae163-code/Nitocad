# Shipping-crate study pack

Give it a machine (a mesh, a STEP file, or just three dimensions) and its mass. It sizes the crate, checks the CRATE (never the
machine) against transport gauges, and prices every orientation so you can see which way up to ship it. Ported from AutoCrate (MIT).

The idea that makes it useful: shipping cost is not driven by the cubic metres of air, it is driven by crossing a gauge threshold.
Three centimetres of crate height can move a load from a trailer to an out-of-gauge booking and multiply the bill and the lead time.
The study finds the orientation that stays under the threshold.

## What it does

* **Oriented footprint.** A CAD file is drawn in an arbitrary frame, so a box aligned with the file is too big for a machine modelled
  at an angle. The footprint is the 2-D convex hull swept through 180 rotations, keeping the rectangle of minimal WIDTH (not area:
  the gauge depends on width; area only breaks ties). Three poses (one per machine axis up) plus the naive CAD-frame box as the "before".
* **Crate pre-design.** Skids by mass, floor, studs, plywood panels, roof, clearances, tare and gross mass, as boxes. The outer size
  is exactly what is checked against the gauge, and the generated solid has exactly that size (tested).
* **Gauge verdicts.** LCL groupage, 20' / 40' / 40' HC containers, road trailer. Door and inner volume are checked separately; payload
  is its own reason. A fit with under 50 mm margin is announced as "just fits, confirm with the crate maker".
* **Costs and lead times** per pose, and the delta against the CAD frame. If the best pose lands in the same gauge and lead time as the
  CAD frame the study says "nothing to arbitrate" instead of recommending a trivial change.
* **When nothing fits** both ways out are priced and the study does not choose: out-of-gauge (or an abnormal road convoy past the legal
  width), and breaking down into two crates. If a trailer passes where no container does, that is offered first. If everything is
  refused on payload alone, it says it is a mass problem.
* **A pose can be forbidden** (oil bath, preloaded axes): it is still computed and shown struck out.

## Use

```
POST /shipping/study      signed-in, rate limited, no credit charged
{
  "source": {"kind": "dimensions", "lengthMm": 2517, "widthMm": 1303, "heightMm": 2941},
  "massKg": 2350, "mode": "maritime", "forbidLying": false,
  "grid": {"currency": "USD", "tariffs": {"40-std": {"thresholdEur": 5200, "leadTimeDays": 6}}}
}
```
or `"source": {"kind": "file", "filename": "machine.step", "fileBase64": "..."}` for `.stl`, `.obj`, `.step/.stp`, `.iges/.igs`, `.brep`
(B-rep files go through the existing sandboxed converter). `GET /shipping/assumptions` returns the rules, gauges and default grid.
In chat or the picker, the `shipping_crate` template builds the crate solid from `machine_length_mm`, `machine_width_mm`,
`machine_height_mm` and `mass_kg`, and the validator warns when the crate fits no standard gauge.

## IMPORTANT: the price grid is not yours

The default grid is AutoCrate's: indicative French road and sea freight prices in euros, and French lead times and legal width limit.
It exists so the study runs out of the box. **Replace it with your own forwarder quotes** (and your own currency) through `grid`; unknown
keys are rejected so a typo cannot silently leave an old price in place. Gauge dimensions and crate-making rules are in
`shipping/gauges.py` and `shipping/assumptions.py` with their reasons; a crate maker is expected to argue with them.
It is a pre-design: not a fabrication drawing, not a lifting plan, and not timber design. Solid-wood export needs ISPM-15 treatment
(the output says so).

## What has and has not been verified

Verified here (62 tests plus 59 for the offline routes): AutoCrate's own test scenarios ported and passing, including the KUKA KR 600 case (laid down, the binding
constraint moves from door height to width), the three-centimetres-multiplies-the-bill threshold test, forbidden lying, payload-only
refusal, the road-before-convoy rule, and the yaw regression (a machine turned about Z then tipped about X must land with its length
on X and width on Y for every up axis). Also: the crate boxes span exactly the outer size that is checked, grid overrides, mesh parsing
(binary and ASCII STL, OBJ) with bad-file rejection, a dense-cloud hull equal to the corner hull, and the wiring of the template
against a stand-in kernel. One real bug was found and fixed by these tests (the headline crashed on a study with no CAD-frame reference).

**Not verified, needs a run in your environment:** the real OpenCASCADE solid of the crate template (validity, single solid, size)
via `tests/test_shipping_template_geometry.py`; the HTTP layer (`tests/test_shipping_api.py`, FastAPI is not installed in the build
environment); and the STEP route end to end through your CAD worker.

## Not ported from AutoCrate

The offline planner routes crate requests ("shipping crate for a machine 2000 x 1500 x 1800 mm weighing 2 t") through
`shipping/intent.py`. A mass that was not given is defaulted to 800 kg visibly, with a warning, never silently.

The per-column machine blocking (needs slicing the mesh into a machine profile), the multi-body break-down proposal (needs the machine's
separate bodies placed in each pose; the two-crate fallback here uses the simple halving assumption), the 3-D viewer scene, and the
Zoo-based CAD generation. No studio picker entry yet.
