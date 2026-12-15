"""Mechanical assembly workflow: plan the parts, gate the plan, build and measure the real solids.

    ASSEMBLY_PLAN   An AI turns a request into a validated parts list (assembly_planner), the arithmetic gate
                    (assembly_gate) checks that list, and if the gate rejects it the exact reasons go back to the AI once.
    ASSEMBLY_GATE   The same gate on its own, for a plan from anywhere. Free. Stops the run before any credit is spent.
    ASSEMBLY_BUILD  Builds the assembly with the generator (one credit, refunded on failure) and reports what was MEASURED
                    on the real solids: overlaps, floating parts, pairs that could not be tested, the parts list.

Nothing here decides geometry. The AI only proposes; assembly_planner validates, assembly_gate does the arithmetic, and the
build's own OpenCascade checks have the last word. A part that nothing places is refused, never guessed at. A number that
was not measured is left out of `summary`, so a requirement on it comes back UNKNOWN instead of a false PASS.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable

from .registry import TaskContext, TaskFailure, TaskResult

log = logging.getLogger("nitocad.automation")


def _with_step(reason: str) -> str:
    """The technical reason followed by one sentence on how to fix it (failure_help.py)."""
    from .errors import next_step
    step = next_step(reason)
    return f"{reason.rstrip()} {step}" if step else reason

MIN_DESCRIPTION = 12
MAX_DESCRIPTION = 2000
BUILD_FORMATS = ("step", "stl", "dxf", "pdf")
MAX_REPLANS = 1                      # the AI hears the gate's exact reasons once, then the plan is rejected

DOCS: dict[str, dict[str, Any]] = {
    "ASSEMBLY_PLAN": {
        "summary": "An AI plans a mechanical assembly (parts, sizes, positions or mates) from a request; the plan is validated and gated "
                   "for overlaps before anything is built. Free: no credit is spent.",
        "params": {"description": "the assembly in words, e.g. 'a shaft carried by two bearings in a housing on a mounting bracket'",
                   "name": "optional", "requirement": "optional requirement id this plan is evidence for"},
        "outputs": "result: name, layout (custom or coupled), part_count, parts, spec, gate",
    },
    "ASSEMBLY_GATE": {
        "summary": "Check an assembly plan for parts sharing space, parts off the end of their shaft, and bad names, by arithmetic, before building.",
        "params": {"spec": "{part_type: assembly, parameters: {parts, layout}} (or give parts and layout)", "requirement": "optional requirement id"},
        "outputs": "result: ok, errors, warnings, checked, unchecked",
    },
    "ASSEMBLY_BUILD": {
        "summary": "Build a planned assembly in CadQuery and measure the real solids (overlaps, floating parts, parts list). "
                   "Spends one generation credit; refunded on failure.",
        "params": {"spec": "the plan's spec (or parts and layout)", "name": "optional", "formats": "list of step, stl, dxf, pdf"},
        "outputs": "result: job_id, step_file / stl_file / pdf_file / dxf_file, file_names, assembly_checks, summary "
                   "(part_count, interference_count, interference_major_count, unchecked_pairs, disconnected_groups when checked, bom_lines)",
    },
}


# ------------------------------------------------------------------------------------------------------------------ helpers
def _description(p: dict) -> str:
    if "api_key" in p:
        raise TaskFailure("BAD_PARAMS", "api_key is not accepted in automation parameters.")
    d = p.get("description")
    if not isinstance(d, str) or not MIN_DESCRIPTION <= len(d.strip()) <= MAX_DESCRIPTION:
        raise TaskFailure("BAD_PARAMS", f"params.description must be {MIN_DESCRIPTION} to {MAX_DESCRIPTION} characters describing the assembly.")
    return d.strip()


def _name(p: dict) -> str:
    n = p.get("name")
    if n is None or n == "":
        return "assembly"
    if not isinstance(n, str) or len(n) > 80:
        raise TaskFailure("BAD_PARAMS", "params.name must be text of at most 80 characters.")
    return n.strip() or "assembly"


def _default_name(description: str) -> str:
    """A readable name from the first words of the request, for when the caller gave none."""
    words = re.findall(r"[A-Za-z0-9]+", description)[:6]
    return (" ".join(words)[:60] or "assembly").strip()


def _json_from(text: str) -> dict:
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t[:4].lower() == "json":
            t = t[4:]
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("the model did not return a JSON object")
    data = json.loads(t[a:b + 1])
    if not isinstance(data, dict):
        raise ValueError("the model did not return a JSON object")
    return data


def _planner_call(owner: str, llm_for: Callable | None, call_llm: Callable | None) -> Callable[[str, str], dict]:
    """call(system, user) -> dict. The server's planner model unless a test or a caller supplies one."""
    if call_llm is not None:
        return call_llm
    if llm_for is None:
        import assembly_planner
        return assembly_planner.deepseek_call_llm
    llm = llm_for(owner)

    def call(system: str, user: str) -> dict:
        return _json_from(llm([{"role": "system", "content": system}, {"role": "user", "content": user}]))
    return call


def layout_of(parts: Any) -> str | None:
    """How these parts are placed: "coupled" (each part says what it sits on), "custom" (every part has a position), or None
    when some part is placed by nothing. A part placed by nothing would be laid out in a row, which is not an assembly."""
    if not isinstance(parts, list) or not parts or not all(isinstance(x, dict) for x in parts):
        return None
    if any(x.get("mate") for x in parts):
        return "coupled"
    if all(x.get("position") is not None for x in parts):
        return "custom"
    return None


def unplaced_parts(raw: Any) -> list[str]:
    """Parts of the model's RAW plan that nothing places. assembly_planner quietly puts such a part at the origin, which would
    hide the mistake, so it is looked for before that happens. The first part is the root and may sit at the origin unsaid."""
    parts = raw.get("parts") if isinstance(raw, dict) else None
    out = []
    for i, x in enumerate(parts if isinstance(parts, list) else []):
        if i and isinstance(x, dict) and x.get("mate") is None and x.get("position") is None:
            label = x.get("name") or x.get("part_type") or f"part {i + 1}"
            out.append(f"{label} has neither a position nor a mate, so nothing says where it goes. Give it one.")
    return out


def _gate_dict(rep: Any) -> dict[str, Any]:
    return {"ok": rep.ok, "errors": list(rep.errors), "warnings": list(rep.warnings),
            "checked": list(rep.checked), "unchecked": list(rep.unchecked)}


def _spec_parts(p: dict) -> tuple[list[dict], str]:
    """(parts, layout) from params.spec or from params.parts + params.layout."""
    spec = p.get("spec")
    if isinstance(spec, dict):
        inner = spec.get("parameters") if isinstance(spec.get("parameters"), dict) else {}
        parts, layout = inner.get("parts"), inner.get("layout")
    else:
        parts, layout = p.get("parts"), p.get("layout")
    if not isinstance(parts, list) or not parts or not all(isinstance(x, dict) for x in parts):
        raise TaskFailure("BAD_PARAMS", "params.spec (or params.parts) must hold a non-empty list of parts.")
    if layout not in ("custom", "coupled"):
        layout = layout_of(parts)
    if layout not in ("custom", "coupled"):
        raise TaskFailure("PLAN_NOT_PLACED", "Every part needs a position, or a mate saying what it sits on.")
    if layout == "custom" and any(x.get("position") is None for x in parts):
        raise TaskFailure("PLAN_NOT_PLACED", "A custom layout needs a position for every part.")
    if layout == "coupled" and any(i and x.get("mate") is None and x.get("position") is None for i, x in enumerate(parts)):
        raise TaskFailure("PLAN_NOT_PLACED", "In a coupled layout every part after the first needs a mate or a position.")
    return parts, layout


# ------------------------------------------------------------------------------------------------------------------ ASSEMBLY_PLAN
def make_assembly_plan(*, llm_for: Callable | None = None, call_llm: Callable | None = None):
    def assembly_plan(ctx: TaskContext) -> TaskResult:
        """params: description, name?, requirement?. Outputs result.{name, layout, part_count, parts, spec, gate}."""
        import assembly_gate
        import assembly_planner as AP
        p = ctx.params
        desc = _description(p)
        name = _name(p) if p.get("name") else _default_name(desc)
        ctx.check_cancelled()
        base_call = _planner_call(ctx.owner, llm_for, call_llm)
        seen: dict[str, Any] = {}

        def call(system: str, user: str) -> dict:
            seen["raw"] = base_call(system, user)          # the plan as the model wrote it, before defaults are filled in
            return seen["raw"]
        ask, last = desc, []
        parts: list[dict] = []
        layout: str | None = None
        spec: dict = {}
        rep = None
        for _ in range(MAX_REPLANS + 1):
            try:
                parts = AP.plan_assembly(ask, call_llm=call)
            except AP.AssemblyPlanError as exc:
                why = "; ".join(str(e) for e in exc.errors)[:600]
                if any(str(e).startswith("Planner call failed") for e in exc.errors):
                    raise TaskFailure("MODEL_UNAVAILABLE", "The AI planner could not be reached: " + why, retryable=True) from exc
                raise TaskFailure("PLAN_REJECTED", why or "The planner could not produce a valid plan.") from exc
            ctx.check_cancelled()
            layout = layout_of(parts)
            loose = unplaced_parts(seen.get("raw"))
            if loose or layout is None:
                last = loose or ["Every part needs either a position or a mate saying what it sits on."]
            else:
                spec = {"part_type": "assembly", "parameters": {"parts": parts, "layout": layout}}
                rep = assembly_gate.check(spec)
                last = rep.errors[:8]
            if not last:
                break
            ask = (desc + "\n\nThe previous plan was rejected by deterministic checks. Fix these exact failures and "
                   "return the complete JSON again:\n- " + "\n- ".join(last))
        else:
            raise TaskFailure("PLAN_REJECTED", "The plan could not be made consistent: " + "; ".join(last)[:500])
        assert rep is not None and layout is not None
        evidence = []
        if p.get("requirement"):
            evidence.append({"requirement": p["requirement"], "status": "PASS",
                             "detail": {"method": "assembly_planner.validate_spec + assembly_gate",
                                        "measured": {"parts": len(parts), "layout": layout, "gate_checked": len(rep.checked),
                                                     "gate_unchecked": list(rep.unchecked)}}})
        return TaskResult(outputs={"result": {"name": name, "layout": layout, "part_count": len(parts), "parts": parts,
                                              "spec": spec, "gate": _gate_dict(rep)}}, evidence=evidence)
    return assembly_plan


# ------------------------------------------------------------------------------------------------------------------ ASSEMBLY_GATE
def assembly_gate_task(ctx: TaskContext) -> TaskResult:
    """params: spec (or parts + layout), requirement?. Fails the task, before anything is built, when the plan is wrong."""
    import assembly_gate
    parts, layout = _spec_parts(ctx.params)
    rep = assembly_gate.check({"part_type": "assembly", "parameters": {"parts": parts, "layout": layout}})
    if rep.errors:
        raise TaskFailure("PLAN_OVERLAPS", "; ".join(rep.errors)[:600])
    evidence = []
    req = ctx.params.get("requirement")
    if req:
        measured = {"checked": list(rep.checked), "unchecked": list(rep.unchecked)}
        if rep.checked:
            evidence.append({"requirement": req, "status": "PASS", "detail": {"method": "assembly_gate", "measured": measured}})
        else:
            evidence.append({"requirement": req, "status": "UNKNOWN",
                             "detail": {"method": "assembly_gate", "measured": measured,
                                        "reason": "the gate has no model for these parts or this layout; overlap is judged on the built solids"}})
    return TaskResult(outputs={"result": _gate_dict(rep)}, evidence=evidence)


# ------------------------------------------------------------------------------------------------------------------ ASSEMBLY_BUILD
def summarize_checks(checks: Any, layout: str) -> dict[str, Any]:
    """The numbers a requirement can be tested on. A value that was not measured is absent, so it can only be UNKNOWN."""
    if not isinstance(checks, dict) or not checks:
        return {"checks_available": False}
    inter = checks.get("interferences")
    bom = checks.get("bom") if isinstance(checks.get("bom"), dict) else {}
    out: dict[str, Any] = {"checks_available": True, "layout": layout}
    if isinstance(inter, list):
        out["interference_count"] = len(inter)
        out["interference_major_count"] = sum(1 for i in inter if isinstance(i, dict) and i.get("severity") == "major")
    if isinstance(checks.get("unchecked_pairs"), list):
        out["unchecked_pairs"] = len(checks["unchecked_pairs"])
    # Floating-part detection is only run for a coupled assembly; for a custom layout it is not measured, so it is not reported.
    if layout == "coupled" and isinstance(checks.get("disconnected_groups"), list):
        out["disconnected_groups"] = len(checks["disconnected_groups"])
    if isinstance(bom.get("part_count"), int):
        out["part_count"] = bom["part_count"]
    if isinstance(bom.get("line_count"), int):
        out["bom_lines"] = bom["line_count"]
    if isinstance(bom.get("mass_is_complete"), bool):
        out["mass_is_complete"] = bom["mass_is_complete"]
    if checks.get("overall_size_mm"):
        out["overall_size_mm"] = checks["overall_size_mm"]
    return out


def make_assembly_build(generator: Any):
    def assembly_build(ctx: TaskContext) -> TaskResult:
        """params: spec (or parts + layout), name?, formats? (step stl dxf pdf). An API key is never accepted here."""
        import db
        from smart_parser import ParsedParameters
        from .builtins import _slim
        p = ctx.params
        if "api_key" in p:
            raise TaskFailure("BAD_PARAMS", "api_key is not accepted in automation parameters.")
        parts, layout = _spec_parts(p)
        name = _name(p)
        formats = p.get("formats", list(BUILD_FORMATS))
        if not isinstance(formats, list) or not formats or not all(isinstance(f, str) for f in formats) or not set(formats) <= set(BUILD_FORMATS):
            raise TaskFailure("BAD_PARAMS", f"params.formats must be a list drawn from {', '.join(BUILD_FORMATS)}.")
        ctx.check_cancelled()
        pool = db.charge_generation(ctx.owner)
        if pool is None:
            raise TaskFailure("INSUFFICIENT_CREDITS", "Not enough credits for this build.")

        def refund(job_id: str | None = None) -> None:
            try:
                db.refund_generation(ctx.owner, pool)
                if job_id:
                    job = db.get_job(job_id)
                    if job and (job.get("state") or "") == "failed":
                        db.transition_job_state(job_id, "refunded")
            except Exception:  # noqa: BLE001  never mask the real error with a refund problem
                log.exception("automation: refund failed")

        try:
            res = generator.generate_from_text(
                f"Assembly: {name}", use_deepseek=False, api_key=None, user_id=ctx.owner,
                formats=list(dict.fromkeys(formats)), endpoint="paid",
                preparsed=ParsedParameters(part_type="assembly", parameters={"parts": parts, "layout": layout},
                                           parser="automation_plan", confidence=1.0))
        except Exception:
            refund()
            raise
        if not res.get("success"):
            refund(res.get("job_id"))
            raise TaskFailure("BUILD_FAILED", _with_step(res.get("error") or "The assembly did not build.") + " You were not charged.")
        slim = _slim(res)
        slim["summary"] = summarize_checks(res.get("assembly_checks"), layout)
        # Bare file names, because the packager is asked for names, not paths.
        slim["file_names"] = {f: Path(res[f"{f}_file"]).name for f in BUILD_FORMATS if res.get(f"{f}_file")}
        return TaskResult(outputs={"result": slim})
    return assembly_build


def register_mech_assembly(registry: Any, *, generator: Any = None, llm_for: Callable | None = None, call_llm: Callable | None = None) -> Any:
    registry.register("ASSEMBLY_PLAN", make_assembly_plan(llm_for=llm_for, call_llm=call_llm), doc=DOCS["ASSEMBLY_PLAN"])
    registry.register("ASSEMBLY_GATE", assembly_gate_task, doc=DOCS["ASSEMBLY_GATE"])
    if generator is not None:
        registry.register("ASSEMBLY_BUILD", make_assembly_build(generator), repeatable=False, max_concurrent=2, doc=DOCS["ASSEMBLY_BUILD"])
    return registry
