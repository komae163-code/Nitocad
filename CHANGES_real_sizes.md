# Real sizes for cars (vehicle_dims.py)

Problem: "I want to build a Lamborghini" produced the built-in hatchback (4200 x 1815 x 1450 mm). The question card
offered three fixed styles and sizes the body could not build, the chips were only text, nothing knew a make's size, and
no check compared the result with the request.

## What changed
- `vehicle_dims.py` (new): 61 size profiles (makes, models and body styles), typed-size parsing ("4.5 m long", "2 m wide"),
  fitting to the body module limits, `apply_target`, `size_issues`, and the reply wording. Pure Python.
- Planner: the real sizes go into the prompt, are applied to every plan the model returns (so a copied example cannot
  keep its own sizes), and a size check sends mismatches back to the model.
- Question card: a make with several models asks "Which model?"; a known model or style skips "What kind of car?";
  the toy/model/full-size chips are gone (the body builds 2.9 to 6.1 m only). A typed length is used as typed.
- Without an AI: the built-in hatchback or the new sports car is resized to the request, and the reply says what it is.
- Edits: "make it 4.8 m long" resizes the whole car free and at once. A model rewrite cannot drop the sizes.
- Finished-model inspection (kernel): flags an overall size more than 6% (height 8%) off the request.
- `sports_car_body` module and `sports_car` example (new, from `tools/make_sports_body.py`): low wedge, raked glass, two doors.
- `car.json`: exhaust and propshaft now follow the body length (they were fixed lengths that stuck out of shorter cars).
- Repairs to the uploaded snapshot: `tapered_tray` was never registered in `cad_templates/__init__.py` and had no validator,
  so the wheelbarrow could not expand. Registered, validator added.
- Tests: `tests/test_vehicle_dims.py` (23). Two stale tests updated, one made machine-independent. 249 vehicle tests pass.

## Limits, stated plainly
- Sizes are approximate published figures from memory of the spec sheets. Check them if they matter.
- The body is flat sheet panels. Right size and proportions, not the curves of the real car.
- Lengths below 2.9 m or above 6.1 m are not built; the reply says so. Scale a model when exporting.
- Wide-bodied supercars get a track up to about 100 mm wider than real so the tyres sit flush with the flat sides.
- Layout is front-engine, rear-drive for every car, including mid-engined supercars.
- The hatchback example already had "floating" seats and wheel-bearing symmetry findings in the kernel inspection.
  They are unchanged and not caused by this work.
