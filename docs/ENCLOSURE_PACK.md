# Electronics enclosure pack

Pick a dev board, get a printable case and lid sized to it: port cutouts, PCB standoffs, lid screw bosses, vents and custom
cutouts. Ported from zapim (MIT) and rebuilt on NitoCAD's CadQuery pipeline as a normal template, so it flows through chat,
the studio picker, preview, STEP/STL export and pricing like any other part.

## Use

In chat: "case for a Raspberry Pi 4 with vents on the lid", "Arduino Uno enclosure with a snap lid". In the studio picker:
Enclosures and tubes > Raspberry Pi 4 B case / Arduino Uno case. Directly:

```python
TEMPLATES["enclosure"]({"board": "rpi5", "lid_style": "screw", "vent_walls": ["lid", "N"], "ports": ["usbc-pwr", "hdmi0", "eth"]})
```

Boards (21): rpi5, rpi4b, rpi3bplus, rpizero2w, pico, uno-r3, uno-r4, leonardo, mega2560, nano, nano-every, mkr, esp32-devkitc,
esp32-devkit-v1, nodemcu-v3, xiao, teensy40, teensy41, blackpill, feather, d1-mini; or `board: "none"` for an empty case.
Each board's port ids are in `enclosure/boards.json`. All parameters are listed at the top of `cad_templates/enclosure.py`.

## How it works

`enclosure/layout.py` is a pure-Python resolver (no CadQuery): parameters in, every number out (case size, board position,
standoffs, wall cutouts, bosses, vents, lid lip, notches, screw holes). `cad_templates/enclosure.py` only turns that layout
into solids. `describe_enclosure(params)` returns the layout without building geometry, which is what a future studio panel
or the API can use to show sizes, warnings and the hardware list ("4 x M2.5 for the board, 4 x M3 for the lid").

Output is the case and the lid side by side on one plate, the lid printed outside-face-down (`part: "both"`, or `"case"`, `"lid"`).
Warnings (board does not fit, stack too tall, cutout above the rim, a boss touching the board, a value clamped) come back through
the validator; informational decisions (clearance widened for the bosses, vent slots skipped near ports) are kept as notes.

## What has and has not been verified

Run here:
* 138 tests on the layout: a data audit of all 21 boards (holes inside the board, ports inside their edges), every board at every
  rotation, rotation maths, sizing, standoff and port placement, wall cut boxes, custom cutouts on every wall and the lid,
  vent dodging, lid mirroring, validation and clamping.
* 9 wiring tests: the template is run against a stand-in kernel (point-membership solids) to prove every feature lands where the
  layout says and the booleans are in the right order.
* The four registration patches applied to a full copy of your tree; `validate_parameters("enclosure", ...)` and the two studio
  entries pass your own rule (no warnings, no corrections).

**Not verified, needs one run where CadQuery is installed:** that the real OpenCASCADE solids are valid and whole (the
fillets, the case-and-lid union, post unions). `tests/test_enclosure_geometry.py` checks exactly that, plus point-in-solid checks
of every port cutout, standoff, boss, lip and lid hole in the real kernel. Run it first:
`pytest -m requires_cadquery tests/test_enclosure_geometry.py`. Your existing `test_template_geometry.py` will also pick the new
template up automatically (defaults valid, non-empty, sane size).

Also unverified against reality: the board data (from zapim: best effort from published drawings) against your physical boards.
Print one wall as a fit test before a full case, and tell people the same.

## Not ported from zapim

More than one module on the same floor, the wiring harness router, mounting tabs, the fit-test coupon and share links.

The offline planner now routes board-case requests ("a case for a Raspberry Pi 4 with vents on the lid") through
`enclosure/intent.py`, hooked into `smart_parser.parse_description` by `shipping_smart_parser.py.diff`. It routes only when a case word
and a known board are both present, so ordinary requests are untouched (tested against the parser).
