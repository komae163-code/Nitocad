# FEA and topology optimization pack

Real finite-element analysis for NitoCAD, ported from BeaverFlow Lite (MIT) and adapted to NitoCAD's CadQuery/STEP
pipeline. It meshes a STEP solid with **gmsh**, solves with **CalculiX**, and refuses to return a result that fails its checks.

## What you can do

| Route | What it does |
|---|---|
| `GET /fea/status` | Are gmsh and CalculiX installed on this server, and which versions |
| `POST /fea/static` | Linear static analysis of one solid: displacement, von Mises stress, reactions, mass |
| `POST /fea/topology` | BESO topology optimization (where the material can go), many CalculiX runs |
| `GET /fea/jobs/{id}` | Progress steps, then the result or the error |
| `POST /fea/jobs/{id}/cancel` | Stops the run, including the CalculiX process |

Signed-in accounts only, rate limited, no credit charged. Runs are background jobs: POST returns `{jobId}`, poll the job.

## Request (static)

```json
{
  "stepBase64": "<the STEP file, base64>",
  "material": {"name": "6061-T6"},
  "supports": [{"selector": {"strategy": "minXPlanar"}}],
  "loads": [{"region": {"selector": {"strategy": "maxXPlanar"}}, "force": {"y": -1000, "unit": "N"}}],
  "mesh": {"elementOrder": 2, "sizeMm": 5},
  "expectedMaxExtentMm": 1000
}
```

* **Units in:** millimetres for sizes, N or kN for force, Pa for explicit material numbers. Selector points and boxes are in **metres**.
* **Material:** a name from `materials.py` (Poisson's ratio comes from a table in `fea/model.py`), or explicit
  `elasticModulusPa`, `poissonRatio`, `densityKgPerM3`, optional `yieldStrengthPa`. Explicit numbers win.
* **Regions** pick surfaces of the solid. Strategies: `minXPlanar`/`maxXPlanar` (and Y, Z), `largestPlanar`, `cylindricalBore`,
  `nearestToPoint`, `centroidInBox` (all surfaces whose centre lies in a box), `namedInterface`; or `surfaceTags` (gmsh surface numbers).
  A load is spread over the chosen surface by area (consistent nodal forces).
* **`expectedMaxExtentMm`** (optional but recommended): if the STEP file's largest size differs by more than 5 %, the run fails
  with `SOLVER_GEOMETRY_SCALE_INVALID`. It catches a wrong-units file before you trust a number.
* **Topology** adds `objective`, `constraints`, `config`:

```json
"objective": {"objective": "minimizeCompliance"},
"constraints": [{"constraint": "volumeFraction", "value": 0.4}],
"config": {"maxIterations": 40, "minimumFeatureSize": 4, "unit": "mm"}
```
  `minimizeMass` needs a `maxStress` (with `unit` Pa/MPa/GPa), `maxDisplacement` (m/cm/mm) or `complianceRatio` constraint.

## Result

`summary` (max displacement mm, peak von Mises MPa, `yieldRatio` when the material has a yield, mass, element type), `checks`
(equilibrium: reactions must balance the applied load within 1 %), `warnings`, `scope`, `bounds`, `mesh` (surface mesh with
displacement and stress fields, SI units), `versions`. Failures carry `category` and `code` (for example `SOLVER_FORCE_IMBALANCE`,
`SOLVER_TIMEOUT`, `SOLVER_MESH_TOO_LARGE`, `FEA_INTEGRATION_UNAVAILABLE`); a failed run never returns partial numbers.

## Install

Apply the four patches in `patches/` (or make the same small edits by hand, see `INTEGRATION.md`): `config.py` settings,
`web_app.py` router, `Dockerfile` (CalculiX and gmsh libraries), `requirements.txt` (gmsh; scipy for the tests only).
Without gmsh or CalculiX the app starts normally and `/fea` answers 503 naming what is missing.

## What changed from BeaverFlow Lite

* **Second-order tetrahedra (C3D10) by default** for static analysis. BeaverFlow used first-order C3D4 only, which is much too stiff
  in bending and under-predicts stress. In the tests below, first-order lands at 36 % of the beam-theory deflection on the same mesh.
* Loads become **area-weighted consistent nodal forces** instead of an equal split per node.
* Nodal loads are summed per node before writing the deck (repeated `*CLOAD` lines on one degree of freedom overwrite each other).
* A `centroidInBox` selector (CadQuery parts have no stable face ids), `expectedMaxExtentMm` check, yield ratio, material table link.
* Per-run cancel token instead of process signal handlers; background job registry with limits and a time limit.
* Strain energy for BESO is vectorised with numpy.
* Topology iterations capped at 200 (BeaverFlow allowed 1000).

## Limits you should tell users

Linear-elastic, small displacement, one solid, isotropic material. No contact (assemblies), plasticity, buckling, fatigue, thermal or
dynamics. Stress at supports and point-like loads is a numerical singularity and keeps rising as the mesh is refined, so judge stress
away from them. Topology output is a concept layout (first-order elements), not a manufacturable part. Not a certified calculation.
The result says so in `scope` and `warnings`.

## What has and has not been verified

Unit tests (a small independent stand-in solver, `tests/fea_reference_ccx.py`, not CalculiX): deck writing for both element types, FRD/DAT parsing and its
rejection of bad output, equilibrium check, the gmsh-to-CalculiX tet10 node order, consistent load weights, region selectors, strain energy against a closed
form, inverted-element repair, timeout and cancel, the static and topology pipelines, the job registry, and the HTTP layer (24 of 25 route tests with real
FastAPI and pydantic).

With the real tools (gmsh 4.15.2, CalculiX 2.21), `tests/test_fea_real_tools.py` and `scripts/verify_real_tools.py`: a 1 m steel cantilever with second-order
elements gives 0.1910 mm and 6.02 MPa against 0.1905 mm and 6.00 MPa from beam theory, at three element sizes, in the main thread, in a worker thread, and
through `POST /fea/static` as a polled job. A real topology run removes material. The UI flow (upload, run, stress view) was also run in headless Chrome.

Two things only the real tools showed, both fixed and covered by tests that fail without the fix:
* The deck must be in mm, N and MPa. In metres CalculiX 2.21 reports "nonpositive jacobian" on valid small tetrahedra. Results are converted back to SI.
* `gmsh.initialize()` must be called with `interruptible=False`, because it otherwise fails off the main thread, where the routes and job pool run it.

Not verified: a mesh-convergence study (none is built), very large meshes (a 1 m bar at 10 mm hits the result-size guard, which is intended), and other
CalculiX or gmsh versions than the two above.

## Not built yet

A studio panel (pick faces, enter loads, see the stress and displacement overlay), saving results to a project, assemblies/contact,
mesh-convergence study, and a credit price if you want one.
