"""
Task types that ship with the engine.

  ASSERT                    deterministic checks on data from earlier tasks. The only place evidence is produced here.
  ASSEMBLY_ANALYZE          assembly_spec.resolve_assembly      (the same call as POST /api/assembly/analyze)
  ASSEMBLY_DEEP_ANALYSIS    assembly_analysis.analyze_assembly  (POST /api/assembly/deep-analysis)
  ASSEMBLY_IMPACT           assembly_spec.analyze_change        (POST /api/assembly/impact)
  CAD_GENERATE              generator.generate_from_text, charged exactly like POST /generate (1 generation, refunded on failure);
                            formats may include step, dxf and pdf (the drawings)
  FILE_CHECK                checks the files a generation produced (a drawing, a STEP): there, whole, the right kind, owned by you; records the hash
  FEA_STATIC                fea.service.run_static on a generated STEP file (same solver and limits as POST /fea/static)
  TOPOLOGY_OPT              fea.service.run_topology (BESO concept layout), same limits as POST /fea/topology
  ASSEMBLY_PACKAGE          assembly_package.package_assembly: CAD / Drawings / BOM / Parameters / Validation folder with a manifest
  APPROVAL_GATE             handled by the engine: waits for the run's owner

The adapters import your modules when a task runs, so this package loads (and its tests run) without them.
Nothing here marks a requirement PASS because a tool ran; only ASSERT can, from a measured value.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from .registry import Registry, TaskContext, TaskFailure, TaskResult

log = logging.getLogger("nitocad.automation")


def _with_step(reason: str) -> str:
    """The technical reason followed by one sentence on how to fix it (failure_help.py)."""
    from .errors import next_step
    step = next_step(reason)
    return f"{reason.rstrip()} {step}" if step else reason
NUMERIC_OPS = {"lt", "le", "gt", "ge"}
OPS = NUMERIC_OPS | {"eq", "ne", "in", "not_in", "approx"}
_MISSING = object()


def _get(data: Any, path: str) -> Any:
    cur = data
    for p in path.replace("[", ".").replace("]", "").split("."):
        if p == "":
            continue
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        elif isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
            cur = cur[int(p)]
        else:
            return _MISSING
    return cur


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _compare(op: str, got: Any, want: Any, tol: Any) -> bool | None:
    """True / False, or None when the comparison cannot be made (wrong type): that is UNKNOWN, not FAIL."""
    if op == "eq":
        return got == want
    if op == "ne":
        return got != want
    if op in ("in", "not_in"):
        if not isinstance(want, list):
            return None
        return (got in want) if op == "in" else (got not in want)
    g, w = _num(got), _num(want)
    if g is None or w is None:
        return None
    if op == "approx":
        t = _num(tol)
        return None if t is None or t < 0 else abs(g - w) <= t
    return {"lt": g < w, "le": g <= w, "gt": g > w, "ge": g >= w}[op]


def assert_task(ctx: TaskContext) -> TaskResult:
    """params: source (data to check, usually ${tasks.x.outputs.result}) and checks:
    [{requirement, path, op, value, tolerance?, method?}]. A value that is missing or the wrong type gives UNKNOWN."""
    source, checks = ctx.params.get("source"), ctx.params.get("checks", [])
    if not isinstance(checks, list):
        raise TaskFailure("BAD_PARAMS", "checks must be a list.")
    evidence: list[dict[str, Any]] = []
    for i, ch in enumerate(checks):
        if not isinstance(ch, dict) or not ch.get("requirement") or not isinstance(ch.get("path"), str) or ch.get("op") not in OPS:
            raise TaskFailure("BAD_PARAMS", f"checks[{i}] needs requirement, path and op (one of {', '.join(sorted(OPS))}).")
        got = _get(source, ch["path"])
        base = {"path": ch["path"], "op": ch["op"], "expected": ch.get("value"), "method": str(ch.get("method") or f"assert:{ch['op']}")}
        if got is _MISSING:
            evidence.append({"requirement": ch["requirement"], "status": "UNKNOWN", "detail": {**base, "reason": "no value at that path"}})
            continue
        verdict = _compare(ch["op"], got, ch.get("value"), ch.get("tolerance"))
        if verdict is None:
            evidence.append({"requirement": ch["requirement"], "status": "UNKNOWN",
                             "detail": {**base, "measured": got, "reason": "value is not comparable"}})
        else:
            evidence.append({"requirement": ch["requirement"], "status": "PASS" if verdict else "FAIL", "detail": {**base, "measured": got}})
    tally = {k: sum(1 for e in evidence if e["status"] == k) for k in ("PASS", "FAIL", "UNKNOWN")}
    return TaskResult(outputs={"checks": len(evidence), **tally}, evidence=evidence)


def _spec(ctx: TaskContext) -> dict:
    spec = ctx.params.get("spec")
    if not isinstance(spec, dict):
        raise TaskFailure("BAD_PARAMS", "params.spec must be an assembly spec object.")
    return spec


def assembly_analyze(ctx: TaskContext) -> TaskResult:
    import assembly_spec
    try:
        return TaskResult(outputs={"result": assembly_spec.resolve_assembly(_spec(ctx)).to_dict()})
    except assembly_spec.AssemblySpecError as exc:
        raise TaskFailure("ASSEMBLY_SPEC_INVALID", "; ".join(map(str, exc.messages))) from exc


def assembly_deep_analysis(ctx: TaskContext) -> TaskResult:
    import assembly_analysis
    import assembly_spec
    p = ctx.params
    try:
        res = assembly_analysis.analyze_assembly(_spec(ctx), p.get("sweep"), p.get("stack_up"), p.get("load_case"))
    except assembly_spec.AssemblySpecError as exc:
        raise TaskFailure("ASSEMBLY_SPEC_INVALID", "; ".join(map(str, exc.messages))) from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise TaskFailure("ANALYSIS_INPUT", str(exc)[:300]) from exc
    return TaskResult(outputs={"result": res})


def assembly_impact(ctx: TaskContext) -> TaskResult:
    import assembly_spec
    p = ctx.params
    if not isinstance(p.get("part_id"), str) or not isinstance(p.get("changes"), dict):
        raise TaskFailure("BAD_PARAMS", "part_id (text) and changes (object) are required.")
    try:
        return TaskResult(outputs={"result": assembly_spec.analyze_change(_spec(ctx), p["part_id"], p["changes"])})
    except assembly_spec.AssemblySpecError as exc:
        raise TaskFailure("ASSEMBLY_SPEC_INVALID", "; ".join(map(str, exc.messages))) from exc


def _slim(res: dict, limit: int = 50_000) -> dict:
    """Keep what later tasks need (ids, parameters, checks); drop any single field bigger than `limit` characters."""
    out = {}
    for k, v in res.items():
        try:
            if len(json.dumps(v, default=str)) <= limit:
                out[k] = v
        except (TypeError, ValueError):
            continue
    return out


ALLOWED_FORMATS = ("stl", "step", "dxf", "pdf")


def _owned_file(ctx: TaskContext, generator: Any, raw: Any):
    """A file this account's own generation produced. Resolved inside the output folder, never outside it, and the job
    that produced it must belong to the person running this task (the same rule as the download routes)."""
    import db
    from file_safety import InvalidFilenameError, safe_output_path
    if not isinstance(raw, str) or not raw:
        return None
    try:
        path = safe_output_path(generator.output_dir, raw.replace("\\", "/").rsplit("/", 1)[-1])
    except InvalidFilenameError as exc:
        raise TaskFailure("NOT_YOUR_FILE", "That is not a file this run can read.") from exc
    owner = db.find_job_owner(path.name)
    if owner is not None and owner != "anonymous" and owner != ctx.owner:
        raise TaskFailure("NOT_YOUR_FILE", "That is not a file this run can read.")
    if owner is None or owner == "anonymous":
        raise TaskFailure("NOT_YOUR_FILE", "That file was not made by one of your generations.")
    return path


def _sha256(path, limit: int = 200 * 1024 * 1024) -> tuple[int, str]:
    import hashlib
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            n += len(chunk)
            if n > limit:
                raise TaskFailure("FILE_TOO_LARGE", "The file is larger than 200 MB.")
            h.update(chunk)
    return n, h.hexdigest()


def _file_problem(path, kind: str, size: int) -> str | None:
    """None if the file looks like a complete file of this kind, else what is wrong. Structure only; it does not judge the design."""
    if size == 0:
        return "the file is empty"
    with open(path, "rb") as f:
        head = f.read(4096)
        f.seek(max(0, size - 1024))
        tail = f.read(1024)
    if kind == "pdf":
        return None if head.startswith(b"%PDF-") and b"%%EOF" in tail else "not a complete PDF (missing header or end marker)"
    if kind == "step":
        return None if b"ISO-10303-21" in head[:200] and b"END-ISO-10303-21" in tail else "not a complete STEP file (missing header or end marker)"
    if kind == "dxf":
        return None if b"SECTION" in head and b"EOF" in tail else "not a complete DXF (missing a section or the end marker)"
    if kind == "stl":
        if head[:5].lower() == b"solid" and b"endsolid" in tail:
            return None
        if size >= 84 and size == 84 + 50 * int.from_bytes(head[80:84], "little"):
            return None
        return "not a complete STL"
    return f"unknown kind {kind!r}"


def make_file_check(generator: Any):
    def file_check(ctx: TaskContext) -> TaskResult:
        """params: files = [{requirement, path, kind}], kind one of pdf, step, dxf, stl; path usually
        ${tasks.<gen>.outputs.result.pdf_file}. A file that was not produced is UNKNOWN; a missing, empty or incomplete one is
        FAIL; a good one is PASS with its size and SHA-256 recorded. Files from someone else's job fail the task, not the check."""
        files = ctx.params.get("files")
        if not isinstance(files, list) or not files:
            raise TaskFailure("BAD_PARAMS", "params.files must be a non-empty list.")
        evidence, listed = [], []
        for i, f in enumerate(files):
            if not isinstance(f, dict) or not f.get("requirement") or f.get("kind") not in ALLOWED_FORMATS:
                raise TaskFailure("BAD_PARAMS", f"files[{i}] needs requirement and kind (one of {', '.join(ALLOWED_FORMATS)}).")
            kind, req = f["kind"], f["requirement"]
            base = {"kind": kind, "method": f"file_check:{kind}"}
            if not f.get("path"):
                evidence.append({"requirement": req, "status": "UNKNOWN", "detail": {**base, "reason": "this file was not produced"}})
                continue
            path = _owned_file(ctx, generator, f["path"])
            if not path.is_file():
                evidence.append({"requirement": req, "status": "FAIL", "detail": {**base, "file": path.name, "measured": {"exists": False}}})
                continue
            size, digest = _sha256(path)
            problem = _file_problem(path, kind, size)
            measured = {"exists": True, "bytes": size, "sha256": digest}
            if problem:
                evidence.append({"requirement": req, "status": "FAIL", "detail": {**base, "file": path.name, "measured": measured, "reason": problem}})
            else:
                evidence.append({"requirement": req, "status": "PASS", "detail": {**base, "file": path.name, "measured": measured}})
            listed.append({"file": path.name, "kind": kind, "bytes": size, "sha256": digest, "ok": problem is None})
        return TaskResult(outputs={"files": listed}, evidence=evidence)
    return file_check


FEA_KEEP = ("kind", "resultVersion", "summary", "checks", "warnings", "scope", "bounds", "forces", "versions", "units")


def _load_step(ctx: TaskContext, generator: Any, raw: Any) -> bytes:
    """The STEP bytes of one of this account's generated parts, with the same size and header rules as POST /fea/static."""
    from config import settings
    path = _owned_file(ctx, generator, raw)
    if not path.is_file():
        raise TaskFailure("FILE_MISSING", "The STEP file for this part is no longer on the server. Generate it again.")
    limit = int(settings.FEA_MAX_STEP_BYTES)
    if path.stat().st_size > limit:
        raise TaskFailure("FILE_TOO_LARGE", f"The STEP file is larger than {limit // (1024 * 1024)} MB.")
    step = path.read_bytes()
    if b"ISO-10303-21" not in step[:200]:
        raise TaskFailure("BAD_PARAMS", "That file is not an ISO-10303-21 STEP file.")
    return step


def _run_solver(ctx: TaskContext, call):
    """Run a solver call with a cancel token that follows the run's cancel flag, and map its errors to task failures."""
    import threading

    from fea.cancel import CancelToken
    from fea.errors import FEAInputError, IntegrationUnavailable, SolverCancelled, SolverFailure, SolverTimeout
    token, done = CancelToken(), threading.Event()

    def watch() -> None:
        while not done.wait(0.5):
            if ctx.is_cancelled():
                token.cancel()
                return
    threading.Thread(target=watch, daemon=True, name="nitocad-solver-cancel").start()
    try:
        return call(token)
    except FEAInputError as exc:
        raise TaskFailure("BAD_PARAMS", str(exc)[:400]) from exc
    except IntegrationUnavailable as exc:
        raise TaskFailure("TOOLS_MISSING", str(exc)[:300]) from exc
    except SolverCancelled as exc:
        raise TaskFailure("CANCELLED", "The analysis was cancelled.") from exc
    except SolverTimeout as exc:
        raise TaskFailure("SOLVER_TIMEOUT", str(exc)[:300], retryable=False) from exc
    except SolverFailure as exc:
        raise TaskFailure("SOLVER_FAILED", f"{getattr(exc, 'code', '')}: {exc}"[:400], retryable=False) from exc
    finally:
        done.set()


def _tools_or_fail() -> None:
    from fea import service
    status = service.availability()
    if not status["available"]:
        raise TaskFailure("TOOLS_MISSING", "Analysis tools are not installed on this server: " + ", ".join(status["missing"]) + ".")


def make_fea_static(generator: Any):
    def fea_static(ctx: TaskContext) -> TaskResult:
        """params: step_file (from a generation), material, supports, loads, and optionally mesh and expectedMaxExtentMm: the same
        request body as POST /fea/static, minus the file. The solver, its limits and its scope are the same. The surface mesh
        (large, only for drawing the picture) is not kept; the numbers and the solver's own checks are, and ASSERT can test them,
        for example summary.maxVonMisesMpa le 150, or checks.0.status eq "pass"."""
        from config import settings
        from fea import service
        p = ctx.params
        for k in ("material", "supports", "loads"):
            if not p.get(k):
                raise TaskFailure("BAD_PARAMS", f"params.{k} is required.")
        _tools_or_fail()
        step = _load_step(ctx, generator, p.get("step_file"))
        payload = {k: p[k] for k in ("material", "supports", "loads", "mesh", "expectedMaxExtentMm") if p.get(k) is not None}
        res = _run_solver(ctx, lambda token: service.run_static(step, payload, cancel=token, solve_timeout_s=float(settings.FEA_SOLVE_TIMEOUT_SECONDS)))
        return TaskResult(outputs={"result": {k: res[k] for k in FEA_KEEP if k in res}})
    return fea_static


TOPO_KEEP = ("kind", "resultVersion", "metrics", "checks", "warnings", "bounds", "versions", "units")


def make_topology_opt(generator: Any):
    def topology_opt(ctx: TaskContext) -> TaskResult:
        """params: step_file, material, supports, loads, objective, constraints, config (optional), mesh (optional): the request of
        POST /fea/topology minus the file. Keeps the metrics (volumeFraction, constraint, converged, masses...), the solver's checks
        and the last 20 iterations; drops the two surface meshes (they are only for the picture). The result is a concept layout:
        ASSERT can test metrics.converged, metrics.constraint and metrics.volumeFraction, and a person decides what it means."""
        from config import settings
        from fea import service
        from fea import topology as topo
        from fea.errors import FEAInputError
        p = ctx.params
        for k in ("material", "supports", "loads", "objective", "constraints"):
            if not p.get(k):
                raise TaskFailure("BAD_PARAMS", f"params.{k} is required.")
        payload = {k: p[k] for k in ("material", "supports", "loads", "mesh", "expectedMaxExtentMm", "objective", "constraints", "config") if p.get(k) is not None}
        try:
            topo.validate_formulation(payload)                      # a typo fails now, not after the queue and the meshing
        except FEAInputError as exc:
            raise TaskFailure("BAD_PARAMS", str(exc)[:400]) from exc
        _tools_or_fail()
        step = _load_step(ctx, generator, p.get("step_file"))
        res = _run_solver(ctx, lambda token: service.run_topology(step, payload, cancel=token, solve_timeout_s=float(settings.FEA_SOLVE_TIMEOUT_SECONDS)))
        out = {k: res[k] for k in TOPO_KEEP if k in res}
        out["iterationHistory"] = list(res.get("iterationHistory") or [])[-20:]
        out["iterations"] = len(res.get("iterationHistory") or [])
        return TaskResult(outputs={"result": out})
    return topology_opt


def package_root(generator: Any):
    return generator.output_dir / "automation_packages"


def make_assembly_package(generator: Any):
    def assembly_package(ctx: TaskContext) -> TaskResult:
        """params: name, parts [{name, part_type, parameters, material}], params (object), artifacts [paths from generation],
        requested [file names that must be delivered], volumes (optional), requirement (optional id). Lays out CAD / Drawings / BOM /
        Parameters / Validation with a manifest (sizes and SHA-256), using assembly_package.package_assembly. Its own checks decide the
        evidence: overall PASS -> PASS, FAIL -> FAIL, INCOMPLETE (something it could not check) -> UNKNOWN. Files must be yours."""
        import shutil

        import assembly_package
        p = ctx.params
        name, parts = p.get("name"), p.get("parts")
        if not isinstance(name, str) or not name.strip() or not isinstance(parts, list) or not parts or not all(isinstance(x, dict) for x in parts):
            raise TaskFailure("BAD_PARAMS", "params.name and a non-empty params.parts (a list of objects) are required.")
        arts = p.get("artifacts") or []
        requested = p.get("requested") or []
        if not isinstance(arts, list) or not isinstance(requested, list) or not all(isinstance(x, str) for x in requested):
            raise TaskFailure("BAD_PARAMS", "params.artifacts and params.requested must be lists.")
        files = [_owned_file(ctx, generator, a) for a in arts if a]
        out = package_root(generator) / f"{ctx.execution_id}_{ctx.task_id}"
        if out.exists():
            shutil.rmtree(out)                                  # a retry starts clean, so a package never mixes two attempts
        try:
            manifest = assembly_package.package_assembly(name.strip(), parts, out, params=p.get("params") or {}, artifacts=files,
                                                         requested=requested, volumes=p.get("volumes"))
            report = __import__("json").loads((out / "Validation" / "validation_report.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise TaskFailure("PACKAGE_FAILED", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        overall = report["overall"]
        evidence = []
        if p.get("requirement"):
            bad = [c["name"] for c in report["checks"] if c["status"] != "pass"]
            evidence.append({"requirement": p["requirement"], "status": {"PASS": "PASS", "FAIL": "FAIL"}.get(overall, "UNKNOWN"),
                             "detail": {"method": "assembly_package", "measured": {"overall": overall, "counts": report["counts"], "files": len(manifest["files"]),
                                                                                    "missing": manifest["missing"]}, "not_passing": bad[:20]}})
        return TaskResult(outputs={"package": {"dir": out.name, "overall": overall, "counts": report["counts"], "missing": manifest["missing"],
                                               "files": manifest["files"], "checks": report["checks"], "limits": report["limits"]}}, evidence=evidence)
    return assembly_package


def make_cad_generate(generator: Any):
    def cad_generate(ctx: TaskContext) -> TaskResult:
        """params: description, use_deepseek (default true), model (optional). An API key is never accepted here:
        task parameters are stored, so keys must not travel through them. The server's own key is used."""
        import db
        from config import settings
        from parse_policy import decide_parse_policy
        p = ctx.params
        desc = p.get("description")
        if not isinstance(desc, str) or not desc.strip():
            raise TaskFailure("BAD_PARAMS", "params.description is required.")
        if "api_key" in p:
            raise TaskFailure("BAD_PARAMS", "api_key is not accepted in automation parameters.")
        formats = p.get("formats", ["stl"])
        if (not isinstance(formats, list) or not formats or not all(isinstance(f, str) for f in formats)
                or not set(formats) <= set(ALLOWED_FORMATS)):
            raise TaskFailure("BAD_PARAMS", f"params.formats must be a list drawn from {', '.join(ALLOWED_FORMATS)}.")
        use_ds = bool(p.get("use_deepseek", True))
        policy = decide_parse_policy(desc, "paid", use_ds, deepseek_key_available=bool(settings.DEEPSEEK_API_KEY))
        if policy.decision == "reject":
            raise TaskFailure("POLICY", str(policy.reason))
        pool = db.charge_generation(ctx.owner)
        if pool is None:
            raise TaskFailure("INSUFFICIENT_CREDITS", "Not enough credits for this generation.")
        try:
            res = generator.generate_from_text(desc, use_deepseek=True if policy.force_deepseek else use_ds, api_key=None,
                                               model=p.get("model"), user_id=ctx.owner, formats=list(dict.fromkeys(formats)), endpoint="paid", parse_policy=policy)
        except Exception:
            db.refund_generation(ctx.owner, pool)
            raise
        if not res.get("success"):
            try:
                db.refund_generation(ctx.owner, pool)
                job_id = res.get("job_id")
                if job_id:
                    job = db.get_job(job_id)
                    if job and (job.get("state") or "") == "failed":
                        db.transition_job_state(job_id, "refunded")
            except Exception:  # noqa: BLE001 - never mask the real error with a refund problem
                log.exception("automation: refund failed")
            raise TaskFailure("GENERATION_FAILED", _with_step(res.get("error") or "Generation failed") + " You were not charged.")
        return TaskResult(outputs={"result": _slim(res)})
    return cad_generate


def _fea_cap() -> int:
    try:
        from config import settings
        return int(getattr(settings, "FEA_MAX_CONCURRENT", 1))
    except Exception:  # noqa: BLE001 - settings not importable (tests): one solve at a time
        return 1


DOCS: dict[str, dict[str, Any]] = {
    "ASSERT": {"summary": "Test measured values from earlier tasks against requirements. The only task that produces evidence (PASS / FAIL / UNKNOWN).",
               "params": {"source": "usually ${tasks.<id>.outputs.result}", "checks": "[{requirement, path, op (eq ne lt le gt ge in not_in approx), value, tolerance?}]"},
               "outputs": "counts of PASS / FAIL / UNKNOWN"},
    "ASSEMBLY_ANALYZE": {"summary": "Resolve an assembly spec into placed parts and mates.", "params": {"spec": "assembly spec object"}, "outputs": "result: resolved assembly (ok, parts, mates, findings)"},
    "ASSEMBLY_DEEP_ANALYSIS": {"summary": "Measure clearances (min_non_mating_clearance_mm), fits, optional sweep, stack-up and load case.",
                               "params": {"spec": "assembly spec", "sweep": "optional", "stack_up": "optional", "load_case": "optional"},
                               "outputs": "result: ok, clearances.min_non_mating_clearance_mm, findings, ..."},
    "ASSEMBLY_IMPACT": {"summary": "Which parts and mates a change to one part affects.", "params": {"spec": "assembly spec", "part_id": "text", "changes": "object"}, "outputs": "result"},
    "CAD_GENERATE": {"summary": "Generate one simple part from a description that names the part and its sizes. Spends one generation credit; refunded on failure.",
                     "params": {"description": "ONE simple part with sizes in mm, e.g. 'steel box 900 x 600 x 300 mm, 3 mm walls'. Not a whole product.", "formats": "list of stl, step, dxf, pdf (drawings)", "use_deepseek": "bool", "model": "optional"},
                     "outputs": "result: job_id, parameters, step_file / pdf_file / dxf_file paths, checks"},
    "FILE_CHECK": {"summary": "Check generated files exist, are complete and are yours; records size and SHA-256.",
                   "params": {"files": "[{requirement, kind (pdf step dxf stl), path}]"}, "outputs": "files list; evidence per file"},
    "FEA_STATIC": {"summary": "Linear static stress analysis of one STEP part (CalculiX).",
                   "params": {"step_file": "path from CAD_GENERATE", "material": "{name}", "supports": "regions", "loads": "regions with force", "mesh": "optional"},
                   "outputs": "result.summary.maxVonMisesMpa, maxDisplacementMm, yieldRatio, massKg; result.checks"},
    "TOPOLOGY_OPT": {"summary": "Topology optimisation (BESO) concept layout of one STEP part.",
                     "params": {"step_file": "path", "material": "{name}", "supports": "regions", "loads": "regions with force", "objective": "{objective}", "constraints": "list", "config": "optional"},
                     "outputs": "result.metrics.volumeFraction, constraint, converged, finalMassKg"},
    "ASSEMBLY_PACKAGE": {"summary": "Bundle parts, drawings, BOM and parameters into a delivery folder with a manifest and validation report.",
                         "params": {"name": "text", "parts": "list", "params": "object", "artifacts": "file paths from CAD_GENERATE", "requested": "file names that must be delivered", "requirement": "optional id"},
                         "outputs": "package: overall, counts, missing, files, checks"},
    "APPROVAL_GATE": {"summary": "Wait for the person who started the run to approve or reject. Nothing else can approve.", "params": {}, "outputs": "decision, by, note"},
}


def register_builtins(registry: Registry, *, generator: Any = None, llm_for: Any = None, runner: Any = None) -> Registry:
    registry.docs["APPROVAL_GATE"] = DOCS["APPROVAL_GATE"]            # handled by the engine, but the planner and the page still describe it
    registry.register("ASSERT", assert_task, doc=DOCS["ASSERT"])
    registry.register("ASSEMBLY_ANALYZE", assembly_analyze, doc=DOCS["ASSEMBLY_ANALYZE"])
    registry.register("ASSEMBLY_DEEP_ANALYSIS", assembly_deep_analysis, doc=DOCS["ASSEMBLY_DEEP_ANALYSIS"])
    registry.register("ASSEMBLY_IMPACT", assembly_impact, doc=DOCS["ASSEMBLY_IMPACT"])
    if generator is not None:
        registry.register("CAD_GENERATE", make_cad_generate(generator), repeatable=False, doc=DOCS["CAD_GENERATE"])
        registry.register("FILE_CHECK", make_file_check(generator), doc=DOCS["FILE_CHECK"])
        registry.register("FEA_STATIC", make_fea_static(generator), max_concurrent=_fea_cap(), doc=DOCS["FEA_STATIC"])
        registry.register("TOPOLOGY_OPT", make_topology_opt(generator), max_concurrent=_fea_cap(), doc=DOCS["TOPOLOGY_OPT"])
        registry.register("ASSEMBLY_PACKAGE", make_assembly_package(generator), doc=DOCS["ASSEMBLY_PACKAGE"])
        from .system_build import register_system_builders
        register_system_builders(registry, generator=generator, llm_for=llm_for, runner=runner)
    from .mech_assembly import register_mech_assembly
    register_mech_assembly(registry, generator=generator, llm_for=llm_for)
    from .rail import register_rail
    register_rail(registry)
    if generator is not None:
        from .track import register_track
        register_track(registry, generator=generator)
    else:
        from .track import make_track_clearance, DOCS as _TRACK_DOCS
        registry.register("TRACK_CLEARANCE", make_track_clearance(), doc=_TRACK_DOCS["TRACK_CLEARANCE"])
    return registry
