"""
Building whole mechanical systems from automation, with AI-written code instead of fixed templates.

  CODEGEN_BUILD    the AI writes CadQuery code for ONE subsystem or part (a chassis, a wheel set, a bogie, a length of track), the server
                   checks it and runs it in the locked-down sandbox (codegen_run.py), and the STEP and STL files are kept for the person.
                   A failed build goes back to the AI with the error, up to 3 tries. Charged like CAD_GENERATE: one generation, refunded on failure.
  SYSTEM_MEASURE   takes the STEP files of the subsystems that were built, puts them in one frame and measures the whole: overall size,
                   each part's size and volume, which parts collide and by how much, and the smallest gap between parts that do not touch.
                   It also writes the combined model as one STEP file. It produces numbers only. ASSERT turns them into pass or fail.

A system is built by planning its subsystems, giving each one an envelope in a shared coordinate frame, building them in parallel, then
measuring the whole. The envelopes are what make separately written parts line up: every build is told to place its geometry in global
coordinates inside its own box, never to recentre on the origin.

The model call, the code runner and the file folder are injected, so all of this is tested without a model. The CAD kernel is needed
only when a task actually runs.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import itertools
import logging
import math
import threading
from typing import Any, Callable

from .registry import TaskContext, TaskFailure, TaskResult

log = logging.getLogger("nitocad.automation")


def _with_step(reason: str) -> str:
    """The technical reason followed by one sentence on how to fix it (failure_help.py)."""
    from .errors import next_step
    step = next_step(reason)
    return f"{reason.rstrip()} {step}" if step else reason

MAX_DESCRIPTION = 2000
MIN_DESCRIPTION = 12
MAX_NOTES = 600
BUILD_FORMATS = ("step", "stl")
MAX_MEASURED_PARTS = 40
INTERFERENCE_MM3 = 1.0                      # overlap volume below this is a numerical touch, not a collision
MAX_CODE_ECHO = 40_000
AXES = ("x", "y", "z")


# --------------------------------------------------------------------------- one background loop for the async code runner
# codegen_run holds an asyncio semaphore. Running every build in its own asyncio.run() would give that semaphore a new loop each time,
# so every task shares one loop that lives in its own thread.
_loop_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None


def _shared_loop() -> asyncio.AbstractEventLoop:
    global _loop
    with _loop_lock:
        if _loop is None or _loop.is_closed():
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, daemon=True, name="nitocad-codegen-loop").start()
            _loop = loop
        return _loop


def run_async(coro: Any, timeout: float) -> Any:
    return asyncio.run_coroutine_threadsafe(coro, _shared_loop()).result(timeout=timeout)


# ------------------------------------------------------------------------------------------------------------------ the prompt
def frame_problem(frame: Any) -> str | None:
    """None when `frame` is absent or a well-formed envelope {x: [min, max], y: [...], z: [...]} in mm."""
    if frame is None:
        return None
    if not isinstance(frame, dict) or set(frame) - set(AXES) or not frame:
        return "frame must be an object with x, y and z, each [min, max] in mm."
    for a in AXES:
        v = frame.get(a)
        if (not isinstance(v, (list, tuple)) or len(v) != 2 or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)
                or not v[0] < v[1] or max(abs(v[0]), abs(v[1])) > 1e7):
            return f"frame.{a} must be [min, max] in mm with min below max."
    return None


def build_prompt(description: str, *, name: str | None = None, frame: dict | None = None, notes: str | None = None) -> str:
    parts = [description.strip()]
    if name:
        parts.insert(0, f"Subsystem: {name}.")
    if frame:
        box = ", ".join(f"{a.upper()} from {frame[a][0]:g} to {frame[a][1]:g}" for a in AXES if a in frame)
        parts.append(
            f"This is one subsystem of a larger machine and other subsystems are built separately. Build it in GLOBAL coordinates (mm), "
            f"filling this envelope: {box}. Do not recentre it on the origin and do not let any part leave the envelope. "
            "Model each physically separate part (wheel, axle, panel, rail, sleeper) as its own solid and return them as a list, "
            "unless they are one casting or weldment.")
    if notes:
        parts.append("Interfaces and notes: " + notes.strip())
    return "\n".join(parts)


# ----------------------------------------------------------------------------------------------------------------- CODEGEN_BUILD
def _int_in(v: Any, lo: int, hi: int, default: int) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default


def _default_llm(owner: str, model_id: str | None = None) -> Callable[[list[dict]], str]:
    """The model the person chose, if their plan allows it (checked again here, in case the plan changed since the run started),
    otherwise the strongest model their plan allows, picked the way the code-first CAD page picks it."""
    import ai_models
    import db
    from config import settings
    from codegen_api import MODEL_PREFERENCE
    plan = db.get_plan(owner)
    if model_id:
        spec = ai_models.find(settings, model_id)
        if spec is None or not spec.available:
            raise TaskFailure("NO_MODEL", "The AI model chosen for this run is not available on this server.", retryable=False)
        if not ai_models.allowed_for_plan(plan, spec):
            raise TaskFailure("NO_MODEL", f"The AI model chosen for this run needs the {ai_models.required_plan(spec).title()} plan.", retryable=False)
    else:
        specs = (ai_models.find(settings, m) for m in MODEL_PREFERENCE)
        spec = next((s for s in specs if s is not None and s.available and ai_models.allowed_for_plan(plan, s)), None)
        if spec is None:
            raise TaskFailure("NO_MODEL", "No AI model that can write code is available on this plan.")
    # Writing CAD code is a long reply. The normal AI timeouts (20 s for DeepSeek, 30 s for the others) fit the short planner call and cut code off midway.
    seconds = max(float(getattr(settings, "AUTOMATION_CODEGEN_TIMEOUT_SECONDS", 120.0)), float(settings.AI_TIMEOUT_SECONDS), float(settings.DEEPSEEK_TIMEOUT_SECONDS))
    try:
        longer = settings.model_copy(update={"AI_TIMEOUT_SECONDS": seconds, "DEEPSEEK_TIMEOUT_SECONDS": seconds})
    except Exception:  # noqa: BLE001
        longer = settings
    llm = ai_models.make_llm(spec, longer)
    if llm is None:
        raise TaskFailure("NO_MODEL", "The AI model for code generation is not configured on this server.")
    return llm


def describe_ai_error(error: BaseException) -> str:
    """A safe, plain reason for a failed AI call. It is built from the kind of error and its HTTP status only: the provider's own message can
    quote part of the API key, so it is never copied."""
    name = type(error).__name__.lower()
    status = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    if "timeout" in name or "timedout" in name:
        return "the AI took too long to answer"
    if status in (401, 403) or "authentication" in name or "permission" in name:
        return "the AI provider rejected the server's key"
    if status == 402:
        return "the AI provider account is out of balance"
    if status == 404:
        return "the AI provider does not know the model name set on this server"
    if status == 429 or "ratelimit" in name:
        return "the AI provider is limiting requests right now"
    if isinstance(status, int) and status >= 500:
        return "the AI provider had an error on its side"
    if "connection" in name or "connect" in name or isinstance(error, (OSError, ConnectionError)):
        return "the server could not connect to the AI provider"
    return f"the AI call failed ({type(error).__name__})"


def _recording(llm: Callable[[list[dict]], str], note: dict[str, str]) -> Callable[[list[dict]], str]:
    def call(messages: list[dict]) -> str:
        try:
            return llm(messages)
        except Exception as e:  # noqa: BLE001
            note["reason"] = describe_ai_error(e)
            log.warning("automation: AI call for CODEGEN_BUILD failed: %s (%s)", note["reason"], type(e).__name__)
            raise
    return call


def make_codegen_build(generator: Any, *, llm_for: Callable[[str], Callable] | None = None, runner: Callable | None = None):
    """llm_for(owner) -> llm(messages) -> text; runner(code, overrides, exports, library) -> result dict (codegen_run.run by default)."""

    def codegen_build(ctx: TaskContext) -> TaskResult:
        """params: description, name?, frame? ({x,y,z: [min, max]} mm), notes?, formats? (step, stl), max_attempts? (1 to 3).
        An API key is never accepted here. Outputs: result.{job_id, summary, step_file, stl_file, size_mm, solids, volume_mm3, valid, code, attempts}."""
        import db
        import codegen_llm as CL
        import codegen_run as CR
        p = ctx.params
        desc = p.get("description")
        if not isinstance(desc, str) or not MIN_DESCRIPTION <= len(desc.strip()) <= MAX_DESCRIPTION:
            raise TaskFailure("BAD_PARAMS", f"params.description must be {MIN_DESCRIPTION} to {MAX_DESCRIPTION} characters describing what to build.")
        if "api_key" in p:
            raise TaskFailure("BAD_PARAMS", "api_key is not accepted in automation parameters.")
        bad = frame_problem(p.get("frame"))
        if bad:
            raise TaskFailure("BAD_PARAMS", bad)
        notes = p.get("notes")
        if notes is not None and (not isinstance(notes, str) or len(notes) > MAX_NOTES):
            raise TaskFailure("BAD_PARAMS", f"params.notes must be text of at most {MAX_NOTES} characters.")
        name = p.get("name")
        if name is not None and (not isinstance(name, str) or len(name) > 80):
            raise TaskFailure("BAD_PARAMS", "params.name must be text of at most 80 characters.")
        formats = p.get("formats", list(BUILD_FORMATS))
        if not isinstance(formats, list) or not formats or not set(formats) <= set(BUILD_FORMATS):
            raise TaskFailure("BAD_PARAMS", f"params.formats must be a list drawn from {', '.join(BUILD_FORMATS)}.")
        attempts = _int_in(p.get("max_attempts"), 1, 3, 3)
        ctx.check_cancelled()
        failure: dict[str, str] = {}
        llm = _recording(llm_for(ctx.owner) if llm_for else _default_llm(ctx.owner, ctx.model), failure)
        run = runner or CR.run
        pool = db.charge_generation(ctx.owner)
        if pool is None:
            raise TaskFailure("INSUFFICIENT_CREDITS", "Not enough credits for this build.")
        job_id: str | None = None
        try:
            prompt = build_prompt(desc, name=name, frame=p.get("frame"), notes=notes)
            job_id = db.create_job_reserved(description=prompt[:1000], user_id=ctx.owner)
            out = run_async(CL.generate(prompt, llm, run, max_attempts=attempts, exports=("step",) if "step" in formats else ()), timeout=attempts * 300 + 60)
            if not out.get("ok"):
                if out.get("infra"):
                    raise TaskFailure("MODEL_UNAVAILABLE", f"The AI could not be reached: {failure.get('reason', 'no reason was recorded')}. You were not charged.", retryable=False)
                raise TaskFailure("BUILD_FAILED", _with_step(("; ".join(out.get("errors") or ["The code did not build."]))[:600]) + " You were not charged.")
            ctx.check_cancelled()
            res = out["result"]
            stats = res.get("stats") or {}
            files: dict[str, str] = {}
            folder = generator.output_dir
            for fmt in formats:
                data = res.get(fmt)
                if data:
                    fname = f"{job_id}_{fmt}.{fmt}"
                    (folder / fname).write_bytes(data)
                    files[fmt] = fname
            if not files:
                raise TaskFailure("BUILD_FAILED", _with_step("The build produced no files.") + " You were not charged.")
            try:
                db.transition_job_state(job_id, "built")
            except Exception:  # noqa: BLE001  the files are already owned through the job row; the state label is a nicety
                log.debug("automation: job state not advanced for %s", job_id)
            code = out.get("code") or ""
            size = stats.get("size") or [None, None, None]
            return TaskResult(outputs={"result": {
                "job_id": job_id, "summary": out.get("summary", ""), "attempts": out.get("attempts"),
                "step_file": files.get("step"), "stl_file": files.get("stl"),
                "size_mm": dict(zip(AXES, size)), "min_mm": dict(zip(AXES, stats.get("min") or [None, None, None])),
                "solids": stats.get("solids"), "volume_mm3": stats.get("volume"), "valid": stats.get("valid"), "notes": stats.get("notes") or [],
                "params": out.get("params") or {}, "code": code[:MAX_CODE_ECHO], "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
            }})
        except BaseException:
            _refund(db, ctx.owner, pool, job_id)
            raise
    return codegen_build


# ------------------------------------------------------------------------------------------------------------- PART_BUILD
def make_part_build(template_fn: Callable[[TaskContext], TaskResult], code_fn: Callable[[TaskContext], TaskResult]):
    """Template first, AI-written code when the template cannot do it.

    The template route (CAD_GENERATE) is exact and cheap, but only knows a fixed list of parts. When it cannot make the part, its charge is
    already refunded and the same description goes to the code route (CODEGEN_BUILD), so the person pays for one build. Only a failed
    generation falls through. Bad parameters, no credits and cancellation do not: those would fail the same way on the other route.
    A part with a `frame` is meant for a position inside a larger system, and templates build at the origin, so it goes straight to code."""
    def part_build(ctx: TaskContext) -> TaskResult:
        """params: description, name?, frame?, notes?, formats? (stl, step, dxf, pdf), max_attempts?, use_deepseek?, model?. Outputs: result as CODEGEN_BUILD
        or CAD_GENERATE, plus route ("template" or "code") and template_note when the template route was tried and could not make it."""
        p = ctx.params
        formats = p.get("formats", ["step", "stl"])
        note = None
        if p.get("frame") is None:
            tpl = {k: p[k] for k in ("description", "use_deepseek", "model") if k in p}
            if "api_key" in p:
                tpl["api_key"] = p["api_key"]
            tpl["formats"] = formats
            try:
                res = template_fn(dataclasses.replace(ctx, params=tpl))
                out = dict(res.outputs.get("result") or {})
                out["route"] = "template"
                return TaskResult(outputs={"result": out}, evidence=res.evidence)
            except TaskFailure as e:
                if e.code != "GENERATION_FAILED":
                    raise
                note = e.message.replace(" You were not charged.", "")[:300]
        else:
            note = "Placed in a shared frame, and templates build at the origin, so the code route was used."
        ctx.check_cancelled()
        code_formats = [f for f in formats if f in BUILD_FORMATS] if isinstance(formats, list) else None
        cp = {k: p[k] for k in ("description", "name", "frame", "notes", "max_attempts", "api_key") if k in p}
        if code_formats:
            cp["formats"] = code_formats
        res = code_fn(dataclasses.replace(ctx, params=cp))
        out = dict(res.outputs.get("result") or {})
        out["route"] = "code"
        out["template_note"] = note
        skipped = [f for f in (formats if isinstance(formats, list) else []) if f not in BUILD_FORMATS]
        if skipped:
            out["not_produced"] = skipped
        return TaskResult(outputs={"result": out}, evidence=res.evidence)
    return part_build


def _refund(db: Any, owner: str, pool: str | None, job_id: str | None) -> None:
    try:
        db.refund_generation(owner, pool)
        if job_id:
            job = db.get_job(job_id)
            if job and (job.get("state") or "") in ("reserved", "failed"):
                try:
                    db.transition_job_state(job_id, "refunded")
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001  never mask the real error with a refund problem
        log.exception("automation: refund failed")


# --------------------------------------------------------------------------------------------------------------- SYSTEM_MEASURE
def _bb(shape: Any) -> dict[str, list[float]]:
    b = shape.BoundingBox()
    return {"min": [b.xmin, b.ymin, b.zmin], "max": [b.xmax, b.ymax, b.zmax]}


def _boxes_touch_or_overlap(a: dict, b: dict, slack: float = 1e-6) -> bool:
    return all(a["min"][i] <= b["max"][i] + slack and b["min"][i] <= a["max"][i] + slack for i in range(3))


def measure_shapes(named: list[tuple[str, Any]], *, intersect_limit: float = INTERFERENCE_MM3) -> dict[str, Any]:
    """Pure measurement of CadQuery shapes already in one frame. Returns the numbers SYSTEM_MEASURE reports."""
    parts, boxes = [], {}
    for name, shape in named:
        bb = _bb(shape)
        boxes[name] = bb
        parts.append({"name": name, "size_mm": {a: round(bb["max"][i] - bb["min"][i], 3) for i, a in enumerate(AXES)},
                      "min_mm": {a: round(bb["min"][i], 3) for i, a in enumerate(AXES)},
                      "volume_mm3": round(sum(s.Volume() for s in shape.Solids()), 3), "solids": len(shape.Solids()), "valid": bool(shape.isValid())})
    lo = [min(b["min"][i] for b in boxes.values()) for i in range(3)]
    hi = [max(b["max"][i] for b in boxes.values()) for i in range(3)]
    shapes = dict(named)
    interferences, contacts, min_gap = [], 0, None
    for a, b in itertools.combinations(shapes, 2):
        if _boxes_touch_or_overlap(boxes[a], boxes[b]):
            try:
                vol = sum(s.Volume() for s in shapes[a].intersect(shapes[b]).Solids())
            except Exception:  # noqa: BLE001  a boolean that fails is reported as unmeasured, never as no collision
                interferences.append({"a": a, "b": b, "volume_mm3": None, "note": "overlap could not be computed"})
                continue
            if vol > intersect_limit:
                interferences.append({"a": a, "b": b, "volume_mm3": round(vol, 3)})
                continue
            contacts += 1
        try:
            d = shapes[a].distance(shapes[b])
        except Exception:  # noqa: BLE001
            continue
        if d > 1e-6 and (min_gap is None or d < min_gap):
            min_gap = d
    measured = [i["volume_mm3"] for i in interferences if i["volume_mm3"] is not None]
    unmeasured = sum(1 for i in interferences if i["volume_mm3"] is None)
    return {
        "part_count": len(parts), "parts": parts,
        "overall_size_mm": {a: round(hi[i] - lo[i], 3) for i, a in enumerate(AXES)},
        "overall_min_mm": {a: round(lo[i], 3) for i, a in enumerate(AXES)},
        "interference_count": len(interferences), "interferences": interferences[:50],
        "max_interference_mm3": round(max(measured), 3) if measured else 0.0, "unmeasured_pairs": unmeasured,
        "contact_pairs": contacts, "min_gap_mm": None if min_gap is None else round(min_gap, 3),
    }


def load_named_parts(ctx: TaskContext, generator: Any, parts: Any) -> list[tuple[str, Any]]:
    """[(name, CadQuery shape)] from params.parts = [{name, step_file}]. Files must be this person's (see builtins._owned_file)."""
    from .builtins import _owned_file
    if not isinstance(parts, list) or not 1 <= len(parts) <= MAX_MEASURED_PARTS:
        raise TaskFailure("BAD_PARAMS", f"params.parts must be a list of 1 to {MAX_MEASURED_PARTS} items of {{name, step_file}}.")
    names = [x.get("name") if isinstance(x, dict) else None for x in parts]
    if not all(isinstance(n, str) and n for n in names) or len(set(names)) != len(names):
        raise TaskFailure("BAD_PARAMS", "every part needs its own non-empty name.")
    missing = [n for n, x in zip(names, parts) if not x.get("step_file")]
    if missing:
        raise TaskFailure("MISSING_INPUT", "No STEP file from: " + ", ".join(missing) + ".")
    try:
        import cadquery as cq
    except Exception as exc:  # noqa: BLE001
        raise TaskFailure("TOOLS_MISSING", "The CAD kernel is not available on this server.") from exc
    named = []
    for n, x in zip(names, parts):
        ctx.check_cancelled()
        path = _owned_file(ctx, generator, x["step_file"])
        if not path.is_file():
            raise TaskFailure("FILE_MISSING", f"The STEP file for {n} is no longer on the server.")
        try:
            shape = cq.importers.importStep(str(path)).val()
        except Exception as exc:  # noqa: BLE001
            raise TaskFailure("BAD_FILE", f"The STEP file for {n} could not be read.") from exc
        named.append((n, shape))
    return named


def make_system_measure(generator: Any):
    def system_measure(ctx: TaskContext) -> TaskResult:
        """params: parts = [{name, step_file}] with step_file from a build step (usually ${tasks.<id>.outputs.result.step_file}).
        Measures the whole in the frame the parts were built in and writes the combined STEP. Numbers only; ASSERT decides pass or fail."""
        import db
        import cadquery as cq
        named = load_named_parts(ctx, generator, ctx.params.get("parts"))
        names = [n for n, _ in named]
        report = measure_shapes(named)
        job_id = db.create_job_reserved(description="Combined system: " + ", ".join(names)[:900], user_id=ctx.owner)
        fname = f"{job_id}_step.step"
        cq.exporters.export(cq.Workplane("XY").newObject([cq.Compound.makeCompound([s for _, s in named])]), str(generator.output_dir / fname), exportType="STEP")
        try:
            db.transition_job_state(job_id, "built")
        except Exception:  # noqa: BLE001
            log.debug("automation: job state not advanced for %s", job_id)
        return TaskResult(outputs={"result": {**report, "system_step_file": fname, "job_id": job_id}})
    return system_measure


# ---------------------------------------------------------------------------------------------------------------- SYSTEM_MOTION
JOINT_TYPES = ("revolute", "prismatic", "fixed")
MAX_JOINTS = 40
MAX_BOOLEAN_OPS = 4000
AXIS_TOLERANCE_MM = 1.0
JOINT_GAP_OK_MM = 5.0                       # parent and child of a joint must be this close at rest
CLEARANCE_WINDOW_MM = 100.0                 # distances are only computed between parts closer than this when swept


def joints_problem(joints: Any, part_names: set[str] | None = None) -> str | None:
    """None when `joints` is a usable list of joints that form a tree over the named parts. Joint ranges are degrees (revolute) or mm (prismatic)."""
    if not isinstance(joints, list) or not 1 <= len(joints) <= MAX_JOINTS:
        return f"joints must be a list of 1 to {MAX_JOINTS} joints."
    seen, children = set(), {}
    for j in joints:
        if not isinstance(j, dict):
            return "each joint must be an object."
        nm = j.get("name")
        if not isinstance(nm, str) or not nm or nm in seen:
            return "every joint needs its own non-empty name."
        seen.add(nm)
        if j.get("type") not in JOINT_TYPES:
            return f"joint {nm}: type must be one of {', '.join(JOINT_TYPES)}."
        for k in ("parent", "child"):
            if not isinstance(j.get(k), str) or not j[k]:
                return f"joint {nm}: {k} must be a part name."
            if part_names is not None and j[k] not in part_names:
                return f"joint {nm}: {k} {j[k]!r} is not one of the parts."
        if j["parent"] == j["child"]:
            return f"joint {nm}: parent and child must differ."
        if j["child"] in children:
            return (f"joint {nm}: part {j['child']!r} already has a parent joint ({children[j['child']]!r}). A part can be the child of only one joint. "
                    f"If {j['child']!r} stands for several bodies (four wheels, two doors), build each body as its own part with its own name and its own envelope, "
                    f"and give each one its own joint.")
        children[j["child"]] = j["parent"]
        if j["type"] != "fixed":
            if (j.get("origin") == "auto") != (j.get("axis") == "auto"):
                return f"joint {nm}: origin and axis must both be \"auto\" or both be numbers."
        for k in ("origin", "axis"):
            v = j.get(k)
            if j["type"] == "fixed" and v is None:
                continue
            if j["type"] != "fixed" and v == "auto":
                continue
            if (not isinstance(v, (list, tuple)) or len(v) != 3 or not all(isinstance(n, (int, float)) and not isinstance(n, bool) and abs(n) <= 1e7 for n in v)):
                return f"joint {nm}: {k} must be [x, y, z] numbers" + (" or \"auto\"." if j["type"] != "fixed" else ".")
        if j["type"] != "fixed":
            if j["axis"] != "auto" and not any(j["axis"]):
                return f"joint {nm}: axis must not be [0, 0, 0]."
            r = j.get("range")
            if (not isinstance(r, (list, tuple)) or len(r) != 2 or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in r) or not r[0] < r[1]):
                return f"joint {nm}: range must be [min, max] with min below max."
            if j["type"] == "revolute" and r[1] - r[0] > 360:
                return f"joint {nm}: a revolute range is at most 360 degrees."
            st = j.get("steps", 13)
            if not isinstance(st, int) or isinstance(st, bool) or not 2 <= st <= 37:
                return f"joint {nm}: steps must be a whole number from 2 to 37."
    for child in children:                                    # every chain must end at a part with no parent: no cycles
        node, hops = child, 0
        while node in children:
            node = children[node]; hops += 1
            if hops > len(children):
                return "the joints form a loop. They must form a tree."
    return None


def _group(child: str, joints: list[dict]) -> list[str]:
    out, todo = [child], [child]
    while todo:
        cur = todo.pop()
        for j in joints:
            if j["parent"] == cur and j["child"] not in out:
                out.append(j["child"]); todo.append(j["child"])
    return out


# ---- finding the real axis of a joint from the geometry
SNAP_MAX_ANGLE_DEG = 10.0
SNAP_MAX_OFFSET_MM = 100.0
MAX_REFINE_DEPTH = 6


def _unit(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return (v[0] / n, v[1] / n, v[2] / n)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _line_distance(point, line_point, line_dir):
    """Distance of `point` from the infinite line through line_point along the unit vector line_dir."""
    w = (point[0] - line_point[0], point[1] - line_point[1], point[2] - line_point[2])
    t = _dot(w, line_dir)
    return math.sqrt(max(0.0, _dot(w, w) - t * t))


def cylinder_axes(shape: Any) -> list[dict[str, Any]]:
    """Every cylindrical face of a shape as {p: point on its axis, d: unit direction, r: radius, area}."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    out = []
    for f in shape.Faces():
        ad = BRepAdaptor_Surface(f.wrapped)
        if ad.GetType() != GeomAbs_Cylinder:
            continue
        cyl = ad.Cylinder()
        ax = cyl.Axis()
        loc, d = ax.Location(), ax.Direction()
        out.append({"p": (loc.X(), loc.Y(), loc.Z()), "d": _unit((d.X(), d.Y(), d.Z())), "r": cyl.Radius(), "area": f.Area()})
    return out


def detect_shared_axes(child: Any, parent: Any) -> list[dict[str, Any]]:
    """Axes shared by a cylindrical face of the child and one of the parent that fit each other (a shaft in its bore): parallel, on the same line, radii alike.
    Strongest first, by the area of the faces that agree on the line."""
    found: list[dict[str, Any]] = []
    for cf in cylinder_axes(child):
        for pf in cylinder_axes(parent):
            if abs(_dot(cf["d"], pf["d"])) < math.cos(math.radians(1.0)):
                continue
            if _line_distance(pf["p"], cf["p"], cf["d"]) > 0.5:
                continue
            if abs(cf["r"] - pf["r"]) > max(2.0, 0.05 * max(cf["r"], pf["r"])):
                continue
            for ax in found:
                if abs(_dot(ax["d"], cf["d"])) >= math.cos(math.radians(1.0)) and _line_distance(cf["p"], ax["p"], ax["d"]) <= 0.5:
                    ax["score"] += cf["area"] + pf["area"]
                    break
            else:
                found.append({"p": cf["p"], "d": cf["d"], "score": cf["area"] + pf["area"], "r": round(min(cf["r"], pf["r"]), 3)})
    return sorted(found, key=lambda a: -a["score"])


def resolve_joint_axis(joint: dict, shapes: dict[str, Any], boxes: dict[str, dict]) -> dict[str, Any]:
    """Returns the joint with the axis it will really use, and says where that axis came from.
    "auto" takes the strongest shared axis of the two parts. A written axis is kept when it already agrees with the geometry, snapped to the nearest shared axis when it is
    close but off (within SNAP_MAX_ANGLE_DEG and SNAP_MAX_OFFSET_MM), and kept as written, to be reported as a miss, when it is far from any shared axis."""
    out = dict(joint)
    if joint["type"] == "fixed":
        out.setdefault("origin", [0, 0, 0])
        out["axis_source"] = "none"
        return out
    try:
        axes = detect_shared_axes(shapes[joint["child"]], shapes[joint["parent"]])
    except Exception:  # noqa: BLE001  detection is a help, never a reason to stop the check
        log.debug("automation: axis detection failed for %s", joint["name"], exc_info=True)
        axes = []
    cb = boxes[joint["child"]]
    centre = tuple((cb["min"][i] + cb["max"][i]) / 2 for i in range(3))
    if joint.get("axis") == "auto":
        if not axes:
            raise TaskFailure("AXIS_NOT_FOUND", f"joint {joint['name']}: {joint['child']} and {joint['parent']} share no cylindrical axis (a shaft and its bore). Give origin and axis as numbers.")
        best = axes[0]
        d = best["d"]
        t = _dot((centre[0] - best["p"][0], centre[1] - best["p"][1], centre[2] - best["p"][2]), d)
        out.update(origin=[round(best["p"][i] + d[i] * t, 4) for i in range(3)], axis=[round(c, 6) for c in d], axis_source="detected", snapped=False)
        return out
    declared_d, declared_o = _unit(tuple(joint["axis"])), tuple(joint["origin"])
    best, best_cost = None, None
    for ax in axes:
        ang = math.degrees(math.acos(min(1.0, abs(_dot(ax["d"], declared_d)))))
        off = _line_distance(ax["p"], declared_o, declared_d)
        if ang <= SNAP_MAX_ANGLE_DEG and off <= SNAP_MAX_OFFSET_MM and (best_cost is None or ang * 10 + off < best_cost):
            best, best_cost, best_ang, best_off = ax, ang * 10 + off, ang, off
    out["axis_source"], out["snapped"] = "declared", False
    if best is not None and (best_ang > 0.5 or best_off > 0.5):
        d = best["d"] if _dot(best["d"], declared_d) >= 0 else tuple(-c for c in best["d"])
        t = _dot((declared_o[0] - best["p"][0], declared_o[1] - best["p"][1], declared_o[2] - best["p"][2]), d)
        out.update(origin=[round(best["p"][i] + d[i] * t, 4) for i in range(3)], axis=[round(c, 6) for c in d], axis_source="detected", snapped=True,
                   declared={"origin": list(joint["origin"]), "axis": list(joint["axis"]), "angle_off_deg": round(best_ang, 2), "offset_mm": round(best_off, 2)})
    elif best is not None:
        out["axis_source"] = "declared and confirmed"
    return out


def sweep_joint(joint: dict, shapes: dict[str, Any], joints: list[dict], boxes: dict[str, dict], budget: list[int], cancelled: Callable[[], bool]) -> dict[str, Any]:
    """Moves the child of one joint (and everything attached below it) through its range with every other joint at rest.

    Clearance at each sample is the distance to the nearest other part, capped at CLEARANCE_WINDOW_MM. Between two samples the moving part can travel at most D (its
    farthest point from the axis times the angle, or the slide distance). A part that is c0 clear at one sample and c1 clear at the next cannot touch anything in between
    when D < c0 + c1. Where that does not hold the interval is split in half and both halves are checked again, down to MAX_REFINE_DEPTH. An interval that can still not be
    shown clear is counted as unproven and never reported as safe."""
    import cadquery as cq
    V = cq.Vector
    joint = resolve_joint_axis(joint, shapes, boxes)
    origin, parent, child = V(*joint["origin"]), joint["parent"], joint["child"]
    moving = _group(child, joints)
    others = [n for n in shapes if n not in moving and n != parent]
    rep: dict[str, Any] = {"name": joint["name"], "type": joint["type"], "parent": parent, "child": child, "moves": moving, "axis_source": joint.get("axis_source")}
    for k in ("snapped", "declared"):
        if k in joint:
            rep[k] = joint[k]
    if joint["type"] != "fixed":
        rep["origin"], rep["axis"] = list(joint["origin"]), list(joint["axis"])
    try:
        rep["joint_gap_mm"] = round(shapes[child].distance(shapes[parent]), 3)
    except Exception:  # noqa: BLE001
        rep["joint_gap_mm"] = None
    if joint["type"] == "fixed":
        rep.update(steps=0, collision_free=True, proven_collision_free=True, unproven_intervals=0, collisions=[], min_clearance_mm=None, axis_ok=True)
        return rep
    axis = V(*joint["axis"]).normalized()
    diag = max(1.0, max(max(b["max"][i] - b["min"][i] for i in range(3)) for b in boxes.values()))
    line = cq.Solid.makeCylinder(0.01, diag * 4, origin - axis * (diag * 2), axis)
    try:
        dc, dp = shapes[child].distance(line), shapes[parent].distance(line)
        rep["axis_distance_child_mm"], rep["axis_distance_parent_mm"] = round(dc, 3), round(dp, 3)
        # A shaft sits on the axis and a hub has a bore around it, so the axis passes through the material of one part and through the envelope of the other.
        def through_box(name: str) -> bool:
            b = boxes[name]
            box = cq.Solid.makeBox(*[max(b["max"][i] - b["min"][i], 1e-3) for i in range(3)], pnt=V(*b["min"]))
            return box.distance(line) <= 1e-6
        near_enough = rep["joint_gap_mm"] is not None and rep["joint_gap_mm"] <= JOINT_GAP_OK_MM
        rep["axis_ok"] = bool(min(dc, dp) <= AXIS_TOLERANCE_MM and through_box(child) and through_box(parent) and near_enough)
    except Exception:  # noqa: BLE001
        rep["axis_ok"] = False
    lo, hi = joint["range"]
    n = joint.get("steps", 13)
    # the farthest any point of the moving group can be from the axis: the largest corner distance of the group's boxes (distance to a line is convex)
    ad = (axis.x, axis.y, axis.z)
    reach = max(_line_distance((x, y, z), (origin.x, origin.y, origin.z), ad)
                for m in moving for x in (boxes[m]["min"][0], boxes[m]["max"][0]) for y in (boxes[m]["min"][1], boxes[m]["max"][1]) for z in (boxes[m]["min"][2], boxes[m]["max"][2]))
    travel = (lambda a, b: reach * math.radians(abs(b - a))) if joint["type"] == "revolute" else (lambda a, b: abs(b - a))
    collisions: dict[tuple[str, str], dict] = {}
    state = {"min_real": None, "exhausted": False}

    def at(v: float, *, strict: bool) -> float:
        """Clearance (a lower bound, capped at the window) with the group at value v; records collisions."""
        cancelled()
        if joint["type"] == "revolute":
            moved = {m: shapes[m].rotate(origin, origin + axis, v) for m in moving}
        else:
            moved = {m: shapes[m].translate(axis * v) for m in moving}
        clear = CLEARANCE_WINDOW_MM
        for m, ms in moved.items():
            mb = _bb(ms)
            for o in others:
                ob = boxes[o]
                if not all(mb["min"][i] - CLEARANCE_WINDOW_MM <= ob["max"][i] and ob["min"][i] - CLEARANCE_WINDOW_MM <= mb["max"][i] for i in range(3)):
                    continue
                budget[0] -= 1
                if budget[0] < 0:
                    if strict:
                        raise TaskFailure("TOO_LARGE", f"The motion check needs more than {MAX_BOOLEAN_OPS} geometry operations. Use fewer steps or fewer parts.")
                    state["exhausted"] = True
                    return 0.0
                if _boxes_touch_or_overlap(mb, ob):
                    try:
                        vol = sum(x.Volume() for x in ms.intersect(shapes[o]).Solids())
                    except Exception:  # noqa: BLE001  an overlap that cannot be computed is reported, never counted as clear
                        collisions[(m, o)] = {"at": round(v, 3), "with": o, "part": m, "volume_mm3": None}
                        clear = 0.0
                        continue
                    if vol > INTERFERENCE_MM3:
                        prev = collisions.get((m, o))
                        if prev is None or (prev["volume_mm3"] or 0) < vol:
                            collisions[(m, o)] = {"at": round(v, 3), "with": o, "part": m, "volume_mm3": round(vol, 3)}
                        clear = 0.0
                        state["min_real"] = 0.0
                        continue
                try:
                    d = ms.distance(shapes[o])
                except Exception:  # noqa: BLE001
                    clear = 0.0                                   # unmeasurable counts as no clearance, so it can never help prove anything
                    continue
                if state["min_real"] is None or d < state["min_real"]:
                    state["min_real"] = d
                clear = min(clear, d)
        return clear

    samples = [(lo + (hi - lo) * i / (n - 1), None) for i in range(n)]
    samples = [(v, at(v, strict=True)) for v, _ in samples]
    unproven, refined = 0, 0
    todo = [(a, b, 0) for a, b in zip(samples, samples[1:])]
    while todo:
        (v0, c0), (v1, c1), depth = todo.pop()
        if travel(v0, v1) < c0 + c1:
            continue                                              # shown clear: nothing can touch between these two samples
        if depth >= MAX_REFINE_DEPTH or state["exhausted"]:
            unproven += 1
            continue
        mid = (v0 + v1) / 2
        cm = at(mid, strict=False)
        refined += 1
        if state["exhausted"]:
            unproven += 1
            continue
        todo.append(((v0, c0), (mid, cm), depth + 1))
        todo.append(((mid, cm), (v1, c1), depth + 1))
    found = sorted(collisions.values(), key=lambda c: -(c["volume_mm3"] or 0))
    rep.update(steps=n, range=[lo, hi], collision_free=not found, collisions=found[:10], refined_samples=refined, unproven_intervals=unproven,
               proven_collision_free=(not found and unproven == 0 and not state["exhausted"]), reach_mm=round(reach, 2),
               min_clearance_mm=None if state["min_real"] is None else round(state["min_real"], 3))
    return rep


def make_system_motion(generator: Any):
    def system_motion(ctx: TaskContext) -> TaskResult:
        """params: parts = [{name, step_file}] (as SYSTEM_MEASURE) and joints = [{name, type (revolute | prismatic | fixed), parent, child,
        origin [x,y,z] mm, axis [x,y,z], range [min, max] (degrees or mm), steps?}]. Each joint is swept alone through its range with the child and everything
        attached to it, and the moving parts are checked against all the others. Numbers only; ASSERT decides pass or fail."""
        p = ctx.params
        named = load_named_parts(ctx, generator, p.get("parts"))
        shapes = dict(named)
        bad = joints_problem(p.get("joints"), set(shapes))
        if bad:
            raise TaskFailure("BAD_PARAMS", bad)
        joints = p["joints"]
        boxes = {n: _bb(sh) for n, sh in named}
        budget = [MAX_BOOLEAN_OPS]
        reports = [sweep_joint(j, shapes, joints, boxes, budget, ctx.check_cancelled) for j in joints]
        swept = [r for r in reports if r["type"] != "fixed"]
        clear = [r["min_clearance_mm"] for r in swept if r.get("min_clearance_mm") is not None]
        gaps = [r["joint_gap_mm"] for r in reports if r.get("joint_gap_mm") is not None]
        return TaskResult(outputs={"result": {
            "joint_count": len(reports), "joints": reports,
            "joints_colliding": sum(1 for r in swept if not r["collision_free"]),
            "joints_unproven": sum(1 for r in swept if r["collision_free"] and not r["proven_collision_free"]),
            "all_proven_collision_free": all(r["proven_collision_free"] for r in reports),
            "axes_snapped": sum(1 for r in reports if r.get("snapped")),
            "collision_count": sum(len(r["collisions"]) for r in swept),
            "axis_misses": sum(1 for r in swept if not r.get("axis_ok", True)),
            "min_clearance_mm": round(min(clear), 3) if clear else None,
            "max_joint_gap_mm": round(max(gaps), 3) if gaps else None,
            "note": "Each joint was swept alone with every other joint at rest. Between samples the sweep is refined until clearance is proven, and any interval it could not prove is counted in unproven_intervals."}})
    return system_motion


DOCS: dict[str, dict[str, Any]] = {
    "PART_BUILD": {
        "summary": "Build ONE part or subsystem. Tries the exact catalogue template first and, when no template fits, AI writes the CAD code instead, so any "
                   "description works. Give a `frame` for a subsystem inside a larger system (it then goes straight to code). Spends one generation credit; refunded on failure.",
        "params": {"description": "what to build, with the dimensions that matter", "name": "optional short name",
                   "frame": "optional envelope {x: [min, max], y: [...], z: [...]} in mm in the shared system frame", "notes": "optional interfaces to neighbours",
                   "formats": "list from step, stl, dxf, pdf (default step and stl; dxf and pdf only come from the template route)", "max_attempts": "1 to 3 for the code route"},
        "outputs": "result: route (template or code), template_note, job_id, step_file, stl_file, size_mm (code route), parameters (template route)"},
    "CODEGEN_BUILD": {
        "summary": "AI writes CAD code for ONE subsystem or part of any mechanical machine (chassis, body, wheel set, powertrain, bogie, coupler, length of track, "
                   "frame, fork) and it is built and exported. Use it for anything the fixed part list of CAD_GENERATE cannot make. Spends one generation credit; refunded on failure.",
        "params": {"description": "what to build, with the dimensions that matter, 12 to 2000 characters",
                   "name": "optional short subsystem name",
                   "frame": "optional envelope in the shared system frame {x: [min, max], y: [min, max], z: [min, max]} in mm; give every subsystem of one system its own box so they line up",
                   "notes": "optional interfaces to neighbouring subsystems, such as where the axle centre sits",
                   "formats": "list of step, stl (default both)", "max_attempts": "1 to 3 (default 3)"},
        "outputs": "result: job_id, summary, step_file, stl_file, size_mm {x,y,z}, min_mm, solids, volume_mm3, valid, params, code, attempts"},
    "SYSTEM_MOTION": {
        "summary": "Check that joints work: wheels turn on axles, steering swings, couplers yaw, suspension travels. Each joint is swept through its range with the child and "
                   "everything attached to it and checked for collisions and clearance, and its axis must pass through both parts. Use after the subsystems are built.",
        "params": {"parts": "[{name, step_file}] as for SYSTEM_MEASURE",
                   "joints": "[{name, type: revolute|prismatic|fixed, parent, child (part names), origin [x,y,z] mm on the axis, axis [x,y,z] (or both \"auto\" to take the shared shaft and bore axis from the geometry), range [min,max] in degrees (revolute) or mm (prismatic), steps? 2 to 37}]"},
        "outputs": "result: joint_count, joints_colliding, joints_unproven, all_proven_collision_free, axes_snapped, collision_count, axis_misses, min_clearance_mm, max_joint_gap_mm, joints (one entry each, with the axis actually used and where it came from)"},
    "SYSTEM_MEASURE": {
        "summary": "Measure the whole system from the STEP files of its built subsystems: overall size, volume, collisions between parts and the smallest gap. Also writes the combined STEP.",
        "params": {"parts": "[{name, step_file}] with step_file from CODEGEN_BUILD, for example ${tasks.<id>.outputs.result.step_file}"},
        "outputs": "result: overall_size_mm {x,y,z}, part_count, parts, interference_count, max_interference_mm3, unmeasured_pairs, contact_pairs, min_gap_mm, system_step_file"},
}


def register_system_builders(registry: Any, *, generator: Any, llm_for: Callable | None = None, runner: Callable | None = None, template_fn: Callable | None = None) -> Any:
    code_fn = make_codegen_build(generator, llm_for=llm_for, runner=runner)
    registry.register("CODEGEN_BUILD", code_fn, repeatable=False, max_concurrent=2, doc=DOCS["CODEGEN_BUILD"])
    from .builtins import make_cad_generate
    registry.register("PART_BUILD", make_part_build(template_fn or make_cad_generate(generator), code_fn), repeatable=False, max_concurrent=2, doc=DOCS["PART_BUILD"])
    registry.register("SYSTEM_MEASURE", make_system_measure(generator), max_concurrent=1, doc=DOCS["SYSTEM_MEASURE"])
    registry.register("SYSTEM_MOTION", make_system_motion(generator), max_concurrent=1, doc=DOCS["SYSTEM_MOTION"])
    return registry
