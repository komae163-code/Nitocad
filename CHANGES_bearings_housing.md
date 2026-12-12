# Detailed ball bearing and split pillow-block housing

## What changed
- `bearing_geometry.py` (new, no CadQuery): every size for the two parts, so they can be tested without a kernel.
- `cad_templates/bearings.py` (new): builds them.
  - Bearing: inner and outer ring with a raceway groove (one revolved outline each), balls, a cage band and optional seal discs, fused into ONE solid. ISO 15 gives only d, D and B, so ball size and count are typical proportions: 6205 gets 7.9 mm balls (catalogue 7.94) and 10 balls (catalogue 9). The groove is a hair tighter than the ball (a 0.04 x ball diameter overlap) so the parts fuse; a ball that only touches its groove would leave separate solids and risks a tangent boolean failure.
  - Housing `pillow_block`: arched cap and lower body as one extrusion, foot plate, a seat for 1 or 2 bearings, a smaller through-bore for the shaft, cap-bolt holes (blind, stop on the foot), mounting holes in the foot lugs, a shallow groove along the split line. Shaft along +Z, cap +Y, foot -Y.
- `bearing` and `std_bearing` now build the detailed bearing by default. `detail: "envelope"` gives the old plain ring. `seals: true` adds a seal disc each side (`std_bearing` also reads `-2RS` in the designation). Same bore, outside diameter and width, so the gate, mates and relations are unchanged.
- Every detailed build is checked (valid solid, volume between 15 % and 102 % of the plain ring) and falls back to the plain ring, so a kernel problem never breaks an assembly.
- `validator.py`: `validate_pillow_block`, and a `detail` check on both bearing types. `assembly_gate._KNOWN_PARAMS` knows `detail` and `seals`. Planner hints, the parser prompt and the refine prompt list `pillow_block`.
- Tests: `tests/test_bearing_geometry.py` (runs without CadQuery; every bearing in the table, with and without seals, 1 and 2 seats) and `tests/test_bearing_templates.py` (needs CadQuery).

## Not run here
- No CadQuery in the build environment, so none of the geometry was built. Run `pytest tests/test_bearing_templates.py` first. If `test_detailed_bearing_is_not_the_fallback` fails, a boolean in `build_ball_bearing` is returning the plain ring: look there.
- The revolve uses the same XZ-plane pattern as the O-ring. `piping.py` notes a server where `revolve()` failed outright. On such a server the bearing falls back to the ring.

## Limits
- Mass: a detailed 6205 is lighter than the old solid ring, closer to a real one.
- The housing is one solid, so a bearing seated in it is inside lips on both sides. The split is a groove, not two parts. The cap bolts are separate `fastener` parts in an assembly.
- No end covers, grease nipple, fillets or chamfers.
- Not added to the Studio template list yet.
