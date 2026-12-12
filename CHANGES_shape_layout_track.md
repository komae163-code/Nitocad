# Curved body, engine layouts, real track, clean inspection

Follows CHANGES_real_sizes.md. Regenerate the generated files with
`python tools/make_shaped_body.py && python tools/make_car_layouts.py`. Do not hand-edit car.json, sports_car.json or the
two shaped body modules.

## Shape
- New modules `shaped_car_body` (4 doors) and `shaped_coupe_body` (2 doors): one hollow lofted skin through 11 cross-sections
  (rounded shoulders, crowned deck, fender flares over the axles, a waist between them), 4 mm walls, 12 mm end caps.
  Thinner walls and closer end faces make the OCC boolean fail silently on some shapes.
- Arches and the cabin opening are cut into the skin. Glass and roof are flat, doors are thin slabs proud of the waist.
- Per-style shape (sports, coupe, car, suv, pickup, van) is set by vehicle_dims.py from fractions of the body length.
- The old flat `car_body` is kept for old specs; apply_target upgrades them. `sports_car_body` was removed.

## Layout
- `lay` parameter: 0 engine in front, 1 engine behind the seats and ahead of the rear axle. Mid-engined profiles use 1.
  Rear-engined (911) is built mid-engined and the reply says so: module instances cannot be rotated, so an engine cannot be flipped.
- Rails, battery, subframe, propshaft, exhaust and floor port follow the layout.

## Track and suspension
- Wheels sit at the real track (within 35 mm on all 61 profiles; was up to 100 mm). The cap keeps tyres inside the shell.
- Half shafts reach the hubs at any track. Front wheels hang on two short arms to a subframe that stands on the floor
  (a through-beam passed through the engine and gearbox on other wheelbases). Differential, rails and seats have mounts.
- Floor ends behind the front wheel; the firewall sits between the wheels and above the rails.

## Inspection
- Floating seats, intake and exhaust manifolds fixed (posts; manifolds touch the head). Downpipe reaches the manifold.
- Wheel-bearing symmetry: a part's own left/right token after the car's side is no longer treated as a car side.
- A hollow skin is a shell: it connects its own module's panels but not the engine and seats inside it.
- Bug fixed: the size check shadowed `tol`, changing the tolerance of every later check.
- Size check now also runs on the finished model (target stored in the spec).

## Verified
- 260 vehicle tests pass. All 61 profiles expand with every design check passing and no part overlaps.
- Kernel inspection: zero findings on car, sports_car, Mustang, pickup, small city car, 911 and Aventador.
- Skin hollowed correctly in the kernel on 25 of 61 profiles (every style and layout); the rest are not swept in the kernel.

## Limits
- Glass and roof are flat; the body has the car's proportions and a close profile, not its exact surfacing.
- No front-wheel or all-wheel drive; no engine behind the rear axle.
- A car build takes about 20 s in the kernel (6 s before) because of the loft.
- Sizes are approximate published figures from memory.

## Fix: "part 'exterior_skin' could not be checked" (post-build verification)
- Cause: the cabin opening was cut through the curved shoulder of the skin. The vertical cut wall met the B-spline shoulder at a
  shallow angle, the two faces meshed differently, and the app's per-solid check found open edges (on some OCP versions it raises
  `'NoneType' object has no attribute 'NbNodes'` instead). The cabin opening now ends before the shoulder starts
  (`cab_hw = hw - waist - r_top - 10`), so the cut meets the flat top squarely.
- `geometry_verify.verify_solids` now tries the kernel mesher at four settings (`MESH_SETTINGS`) and fails a solid only if none gives
  a closed mesh. A broken solid still fails at every setting. A mesher passed in by a caller is used as given.
- Verified in the kernel: every part of car.json and sports_car.json passes verify_solids; the skin alone meshes closed with retries
  off on sports, SUV, Aventador, small city car, 911, Mustang and van; the pickup needs the retry (closed at 3 of 4 settings).

## Not reproduced
- "40 degenerate (zero-area) faces" on an AI-planned 5-part wheelbarrow: the shipped wheelbarrow, the tapered tray alone and two
  guessed 5-part layouts all pass. The check (`_stl_watertight_check` in geometry_verify.py) runs on the merged STL of the assembly.
  Needs the plan (Assembly > Open > Specs) or the server log to reproduce.
