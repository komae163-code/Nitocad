# Merge: live repo + not-yet-live pack + automation

Base: the live `Nitocad-main` (background builds, code-first parts, CalculiX Dockerfile stage, slowapi annotation fix in `fea_api.py` / `shipping_api.py`, newer `validator.py` and `studio_templates.py`). Everything the repo already had was kept.

## Taken from the not-yet-live pack (it was newer for these)
* `fea/calculix.py` writes the CalculiX deck in mm / N / MPa (CalculiX 2.21 rejected valid meshes in metres: "nonpositive jacobian").
* `fea/mesh.py` starts gmsh with `interruptible=False` (gmsh failed every run from a worker thread) and logs why meshing failed.
* Guided / Professional workspace modes: `frontend/modes.js`, `studio.js`, `studio.html`, `studio.css`.
* `analysis.html` / `analysis.js` (long parts fit a narrow phone canvas, units text), `home.js` (quotes escaped inside attributes), both in `frontend/` and `frontend/files/`.
* Tests: `test_fea.py` (updated), `test_fea_real_tools.py`, `test_shipping_step_real_cadquery.py`, `test_template_sweep_real_cadquery.py`; `scripts/verify_real_tools.py`; updated `docs/FEA_PACK.md`; the `gmsh` line in `requirements.txt`.

## Kept from the repo, not overwritten
`Dockerfile` (the pack's was older), `fea_api.py`, `shipping_api.py`, `validator.py`, `studio_templates.py`, `web_app.py` and `config.py` (automation was added to them as small patches).

## Added: automation
`automation/` (engine), `automation_api.py`, `docs/AUTOMATION_PACK.md`, `frontend/automation*.{html,js}`, an "Automation" tool in the Workspace, settings `AUTOMATION_*` and `RATE_LIMIT_AUTOMATION` in `config.py`, the engine started and stopped in the app lifespan.

## Moved
The node tests that were in `frontend/tests/` (they import `../frontend/...`, so they could not run there, and that folder is the public web root) are now in `tests/` with `tests/stubs/`. Run `node --test tests/*.test.mjs`.

## Added after the merge
Change impact and next-revision re-runs (`/automation/executions/{id}/impact` and `/rerun`, a change form on the Automation page, `tests/test_automation_rerun.py`). Engine shutdown now lets running tasks finish writing their result (up to 1.5 s) before closing.

Also added: `FILE_CHECK`, `FEA_STATIC`, generation `formats`, per-type concurrency caps, the `part_study_v1` template, `tests/test_automation_fea_files.py`.

Then added: `TOPOLOGY_OPT`, `ASSEMBLY_PACKAGE` (+ zip download), levers and suggested fixes, the bounded automatic correction loop, the workflow planner (`automation/planner.py`, `automation/llm.py`), `GET /automation/task-types`, settings `RATE_LIMIT_AUTOMATION_PLAN` and `AUTOMATION_PLANNER_MODEL`, tests for each. Dark-mode surface rules added to `analysis.html` and `automation.html`.

Note: `civil.html`, `codegen.html` and `learn.html` have `.card{background:#fff}` and no dark-mode override for it, while `theme.js` forces dark mode; they may show light text on white cards. Not touched here.
