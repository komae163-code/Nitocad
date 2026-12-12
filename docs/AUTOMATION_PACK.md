# Automation pack

A durable workflow engine for multi-step engineering work: `automation/`, `automation_api.py`, the Automation page in the Workspace.

## What it does
* A **workflow** is validated JSON: tasks, `depends_on`, retry limit, time limit, declared **requirements**. Cycles, unknown task types, bad ids and missing dependencies are all reported at once, before anything runs.
* A task starts only when everything it depends on has **completed**. Independent tasks run at the same time (`AUTOMATION_MAX_WORKERS`).
* Runs live in SQLite (`automation.db`, next to `DB_PATH`, or `AUTOMATION_DB_PATH`). After a restart the engine resumes: a task that was running is retried if attempts remain, otherwise failed as `INTERRUPTED`.
* Task types that spend credits (`CAD_GENERATE`) are registered `repeatable=False`: after a crash or timeout they are **failed, never run a second time**, so nobody is charged twice.
* Failures are recorded with a code and stay failed. Running out of retries never turns into success. Dependents become `blocked`, and the run ends `failed`.
* A result is accepted only from the worker holding the task's lease; late results (after timeout, cancel or restart) are ignored and logged.
* **Approval gates** (`APPROVAL_GATE`) wait for the run's owner. Executors have no way to approve.
* `events` (audit log) and `evidence` are append-only: SQL triggers refuse UPDATE and DELETE.

## Planner: describe a goal, get a proposed workflow
`POST /automation/plan {goal}` asks the model (the server's DeepSeek key, JSON mode, rate limited to `RATE_LIMIT_AUTOMATION_PLAN`) to draft a workflow. **Nothing runs.** What comes back is a proposal, checked by code, not trusted:
* only task types installed on this server can appear (the model is shown the catalogue from `GET /automation/task-types`; an invented or injected type is refused and the model is told why, once);
* parameter names that look like secrets are refused; retries are capped at 2 (never for a credit-spending step); timeouts capped; at most 25 tasks;
* an approval gate is always added downstream of all the work, and loose ends are pulled under it;
* requirements it suggests come back as **candidates** for you to confirm or edit; limits your goal did not state are left empty and listed as questions, never invented;
* your goal is passed as data in the user message, not mixed into the instructions.
The page shows the steps, questions, assumptions and any credit or heavy-analysis warning; "Use this plan" fills the start form, and the run is marked as coming from the planner.

## Suggested fixes and automatic correction
A workflow can declare **levers**: inputs a fix may change (a dotted path), `min` / `max`, a `step`, an optional `gain`, and which requirement each helps (`"improves": {"R2": "-"}` = lowering it helps R2). When a requirement fails, `GET /executions/{id}/proposals` proposes moving the first helping lever that has room, by one step (or sized from the measured margin if `gain` is given), never past its bounds, with the impact preview. Requirements with no lever, levers with no room, and two requirements pulling one input in opposite directions are listed as **unresolved** for a person. `POST .../proposals/apply` runs the next revision; the proposal is recomputed and a stale or made-up id is refused.
`autoCorrect: N` (1 to 5) on a run lets the engine try up to N fixed revisions by itself. It stops when everything passes, when the budget is used, when no fix is possible, when a task failed (that needs a person, not a different input), or when the fix would spend credits (never automatic). Each superseded revision is kept, with its evidence, and marked replaced. The approval gate is asked again every revision, so a person always signs off the one that is kept.

## Templates
* `assembly_review_v1`: resolve, measure, test against requirements, wait for you (pure Python, runs on your real assembly code).
* `part_study_v1`: generate a part with STEP + PDF + DXF, check the three files (requirements `R-STEP`, `R-DWG-PDF`, `R-DWG-DXF` come with the workflow), run the stress analysis, test the stress numbers against the requirements you declare, wait for you. If the analysis tools are missing, the files are still checked and the stress requirement stays UNKNOWN; nothing passes for what did not run.
* `mechanical_assembly_v1`: one request ("a 20 mm shaft carried by two bearings in a housing on a mounting bracket") becomes a planned, gated, built, measured and packaged mechanical assembly, then waits for you. The only run input is `description`. Steps: `ASSEMBLY_PLAN` (an AI proposes the parts and where they sit; `assembly_planner` validates them and `assembly_gate` checks for overlaps by arithmetic; if the gate rejects the plan the exact reasons go back to the AI once), `ASSEMBLY_GATE` (the same gate again, as the audit record, before anything is spent), `ASSEMBLY_BUILD` (one generation credit, refunded on failure; builds in CadQuery and reports what was measured on the real solids), `FILE_CHECK` (STEP, PDF and DXF), `ASSERT` (overlaps, untested pairs, parts list), `ASSEMBLY_PACKAGE` plus an `ASSERT` that it has no failed checks, then the approval gate. Requirements: `R-PLAN`, `R-NO-INTERFERENCE`, `R-CONNECTED`, `R-FULLY-CHECKED`, `R-BOM`, `R-STEP`, `R-DWG-PDF`, `R-DWG-DXF`, `R-PACKAGE`.
  * A plan that overlaps itself, or leaves a part that nothing places, stops the run before a credit is spent. The planner quietly puts a part with no position and no mate at the origin; this template looks at the model's raw plan first, so that mistake is sent back to the AI instead of being built.
  * `R-CONNECTED` (every part touches the rest) is only measured for a coupled layout, where each part says what it sits on. For a layout of explicit positions the build does not run that check, so the requirement stays UNKNOWN and the run is not auto-validated. Nothing calls it connected for what was not measured.
  * `R-PACKAGE` means "no failed checks". Mass needs a material on every part and the packager has no structural check for DXF, so those are listed as not run in the package report instead of failing.
  * Not in v1: exploded views, assembly drawings with numbered callouts, dimensioned holes and section views on the drawings, and constraint types beyond the existing coaxial and face mates. There is no housing part type; the AI approximates one (for example a `tube` or `flange`).
* `generate_and_check_v1`: two parts in parallel, each checked.

## Change something, run the next revision
`POST /automation/executions/{id}/impact` previews, and `POST .../rerun` starts, the next revision of a run with some inputs changed (a new `projectRevision` is required; only the changed inputs are sent).
* A task is re-run if its parameters read a changed input, if anything it depends on is re-run, if it never finished in the earlier revision, or if it is an approval gate. Everything else keeps its result **and its evidence** (copied, marked `reused_from`, and tied to the new revision).
* Evidence for a re-run task is not copied, so its requirement shows UNKNOWN until the task has run again. Nothing goes stale silently and nothing is re-checked needlessly.
* Approvals are never reused: a person approved one revision, not the next.
* A task that spends credits (`CAD_GENERATE`) is reused when the change does not reach it, so the part is not generated or charged again; the preview says when a re-run will spend credits.
* The page shows the preview in plain words, marks reused tasks, and links a revision back to the one it came from.

## Task progress is not validation
`GET /automation/executions/{id}` returns `tasks` and, separately, `validation`. Validation comes only from **evidence**:
* `ASSERT` compares a measured value (from an earlier task) with a requirement: `eq ne lt le gt ge in not_in approx`. Match is PASS, mismatch FAIL, a missing or non-numeric value **UNKNOWN**.
* A PASS must carry `detail.method` and `detail.measured`. The engine refuses an executor's PASS without them, and evidence for undeclared requirements.
* A requirement with no evidence is UNKNOWN. Worst wins: FAIL, then UNKNOWN, then PASS. `validated` is true only if at least one requirement is declared and all are PASS. A run with 100 % of tasks done and no requirements is **not validated**.

## Task types
| Type | What it calls | Notes |
|---|---|---|
| `ASSERT` | itself | the only source of evidence |
| `ASSEMBLY_ANALYZE` | `assembly_spec.resolve_assembly` | same as `/api/assembly/analyze` |
| `ASSEMBLY_DEEP_ANALYSIS` | `assembly_analysis.analyze_assembly` | same as `/api/assembly/deep-analysis` |
| `ASSEMBLY_IMPACT` | `assembly_spec.analyze_change` | |
| `CAD_GENERATE` | `generator.generate_from_text` | charges 1 generation like `POST /generate`, refunds on failure (and marks the job refunded), never accepts an API key in params. `formats` may list `stl`, `step`, `dxf`, `pdf`: the drawings come from here, in the same single charge |
| `FILE_CHECK` | the files a generation produced | PDF / DXF drawings, STEP, STL: there, whole (header and end marker), the right kind, made by **your** job. Records size and SHA-256. Not produced = UNKNOWN; missing, empty or cut off = FAIL; someone else's file or a path trick fails the task (no hint about whose or where). It checks the file, not the design in it. |
| `FEA_STATIC` | `fea.service.run_static` | the same solver, limits and scope as `POST /fea/static`, on a STEP file your generation made. The large surface mesh is not stored; the numbers (`summary.maxVonMisesMpa`, `summary.maxDisplacementMm`, `summary.yieldRatio`...) and the solver's own `checks` are, and `ASSERT` tests them. Tools missing, bad input, timeout, solver failure and cancel each fail with their own code. Cancelling the run stops the solver. At most `FEA_MAX_CONCURRENT` solves run at once across all runs. |
| `TOPOLOGY_OPT` | `fea.service.run_topology` | BESO concept layout of a generated STEP part; same limits and heavy-step rule as `FEA_STATIC`. Your own `validate_formulation` checks the request before the queue. Keeps `metrics` (`volumeFraction`, `constraint`, `converged`, masses), the solver's checks and the last 20 iterations; drops the two surface meshes. |
| `ASSEMBLY_PACKAGE` | `assembly_package.package_assembly` | delivery folder (CAD, Drawings, BOM, Parameters, Validation, manifest with SHA-256) from files you generated. Its own checks give the evidence: overall PASS is PASS, FAIL is FAIL, INCOMPLETE (something it could not check, for example a DXF) is UNKNOWN. A retry starts clean. Download: `GET /executions/{id}/tasks/{task}/package`. |
| `APPROVAL_GATE` | engine | |

Add your own: `registry.register("MY_TYPE", fn)` with `fn(ctx) -> TaskResult`; raise `TaskFailure(code, message, retryable=...)`.
Parameters can reference `${inputs.x}` and `${tasks.<id>.outputs.y}`; a task can only read tasks it depends on.

## Routes (all signed-in, rate limited, owner-scoped)
`GET /automation/status`, `GET /automation/templates`, `POST /automation/executions`, `GET /automation/executions`, `GET /automation/executions/{id}` (+ `/events`, `/evidence`), `POST /automation/executions/{id}/cancel`, `POST /automation/executions/{id}/tasks/{task}/decision`.

## What was checked (merged repo)
* **Real modules, no stand-ins:** `tests/test_automation_real_assembly.py` runs the `assembly_review_v1` template through your real `assembly_spec` and `assembly_analysis` on the wheel-corner example. It passes the clearance requirement with evidence (measured value recorded), shows a FAIL for a requirement the design does not meet (the run still finishes, validation says not validated), stops with the real error on an invalid assembly, and reports a bad sweep clearly.
* 10 change-impact tests (`tests/test_automation_rerun.py`): what a change reaches, reuse of the untouched branch and its evidence, approvals not carried over, stale evidence going back to UNKNOWN, a fixed design passing in the next revision, refusals, credit-spending tasks not repeated, and an older database being upgraded.
* 19 tests for the file, FEA and generation steps (`tests/test_automation_fea_files.py`): good and bad PDF/STEP/DXF/STL files with hashes, ownership and path tricks, solver error mapping (using your real `fea.errors`), the real tools-missing check, the mesh being dropped, cancel reaching the solver, one-at-a-time heavy tasks, the whole `part_study_v1` workflow end to end (validated; failing stress and a cut-off drawing as FAIL; tools missing leaving stress UNKNOWN; changing only the stress limit reusing the part and the solve without charging), and the real `CAD_GENERATE` adapter against a fake generator and database (formats checked before any charge, one charge, refund and job state on failure, no credits means no generation).
* 31 tests for fixes (`tests/test_automation_correction.py`), on the **real assembly analysis**: lowering the rotor outer diameter opens the clearance (2.0 mm at 300 mm, 3.6 at 230, 8.0 at 220). The automatic loop walks 300 to 280, 260, 240, 220 (five revisions), ends validated and waiting for a person's approval; the budget stops it; levers with no room stop it and say what is left; a requirement with no lever is left to a person; a failed task is not "fixed" by changing inputs; credit-spending fixes are never automatic; stale proposal ids are refused; other accounts cannot see proposals.
* 14 planner tests (`tests/test_automation_planner.py`, fake model): injected task types, secrets, missing approval gate, retry and timeout caps, dependency and requirement mistakes, bad JSON and model failures, only installed types, and a proposed plan running for real.
* 14 tests for topology and packaging (`tests/test_automation_topology_package.py`): your real `package_assembly` and `fea.topology.validate_formulation`; the solver stubbed.
* 42 engine tests (`tests/test_automation.py`): ordering, parallel overlap, retry, exhausted retries, timeout and late result, crash, evidence rules, append-only triggers, approvals, cancel, ownership, limits, restart mid-run, never-repeat after a crash.
* Node tests for the page logic and page rules, plus the repo's own frontend tests: 114 pass (`node --test tests/*.test.mjs`).
* The page in headless Chrome at 390 px against the real engine **and your real assembly code**: start, approval, then change only the clearance limit, preview (2 tasks re-run, 2 reused), next revision showing Requirement failed with the earlier results reused, and the two refusals.
* The adapters were read against the real code: `db.charge_generation / refund_generation / get_job / transition_job_state`, `parse_policy.decide_parse_policy`, `generator.generate_from_text`, `assembly_spec.AssemblySpecError.messages`.

## What was NOT checked
* The FastAPI routes (`automation_api.py`, `tests/test_automation_api.py`) were not run: FastAPI, slowapi and CadQuery are not installed where this was built. A real bug of this kind was found and fixed by reading `fea_api.py`: routes wrapped by slowapi must not use `from __future__ import annotations`. Run `pytest tests/test_automation_api.py` first.
* **The planner has never talked to a real model** (no key or network here): the prompt, the adapter and the validation are tested with a fake model. Run `POST /automation/plan` once and read the proposal critically.
* **Not run for real:** CAD_GENERATE with CadQuery and the AI, drawing export (PDF/DXF) itself, and an actual CalculiX solve. The solver, generator and database were stubbed (the stubs raise your real FEA error classes); everything around them was run. Run `part_study_v1` once on a machine with the tools.
* **`mechanical_assembly_v1` not run for real:** `tests/test_automation_mech_assembly.py` (26 tests) runs the whole template through the real engine with a fake AI planner and a fake generator that writes structurally valid files. `assembly_planner`, `assembly_gate`, `assembly_package`, `FILE_CHECK` and `ASSERT` are the real ones. It proves the wiring, the refusal and refund paths, and that nothing is called passed for what was not measured. It does not prove that CadQuery builds the planned parts. Run the template once on a machine that has CadQuery and your AI key, then send the result.
* FEA concurrency: automation and the `/fea` routes each have their own limit, so on a small server one solve from each can overlap.
* The engine tests were run with a small stand-in for pytest (none installed here). Run `pytest tests/test_automation.py tests/test_automation_real_assembly.py` once.
* Single process only. With several replicas, move the store to Postgres first.
* Not built yet: AI-written *fixes* (proposals are deterministic and lever-bound on purpose), assembly drawings generated from an assembly spec (the package step bundles the drawings your generation produced), and learning levers from past runs.
