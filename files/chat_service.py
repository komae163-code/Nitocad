"""
One turn of a CAD Studio chat, and the step that pays for the result.

Everything it needs from the outside world comes in through `Deps`, so the flow is the
same in production (web_app wires the real generator, credits and DeepSeek) and in
tests (fakes).

Preview first, pay when you generate. A message never costs credits:

  run_turn      1. persist the user's message   (so a crash never loses what they typed)
                2. plan what it means           (answers cost nothing)
                3. build a free preview         (limited per wallet per day)
                4. persist the part and the reply

  unlock_part   The only place credits are spent. The person looks at the preview, and when
                they press Generate it charges once for that version, builds the full files
                (STEP, IGES, DXF, PDF) and unlocks them. If the files cannot be built the
                charge is refunded. Pressing Generate twice never charges twice.

That way fixing a wrong dimension costs nothing, and the person pays only for a version
they are happy with.
"""
from __future__ import annotations

import hashlib
import json
import re
import inspect
import threading
from dataclasses import dataclass
from typing import Any, Callable

import build_jobs
import chat_store
import design_inspect
import job_progress as JP
import conversation
import dfm
import edit_diff
import import_ops
import codegen_chat
import import_store
import materials
import manufacturability
import requirements as reqmod
import studio_templates
from conversation import Plan
from validator import merge_notes

TITLE_CHARS = 44


class ChatNotFound(Exception):
    pass


class ChatBusy(Exception):
    """Another message in this chat is still being processed."""


class ImportNotFound(Exception):
    """The attached file is not stored any more (or never was for this account)."""


class PartNotFound(Exception):
    pass


class NeedCredits(Exception):
    def __init__(self, balance: int = 0, cost: int = 1):
        super().__init__("out of credits")
        self.balance = balance
        self.cost = cost


class StepsRemaining(Exception):
    """The part on the bench is one step of a staged vehicle or assembly. Generate would deliver a part of it."""

    def __init__(self, shown: int, of: int, parts_shown: int | None = None):
        super().__init__(f"step {shown} of {of}")
        self.shown, self.of, self.parts_shown = shown, of, parts_shown


def steps_remaining(spec: dict | None) -> tuple[int, int] | None:
    """(shown, of) while a vehicle or assembly is still being built in steps, else None."""
    params = (spec or {}).get("parameters") or {}
    if (spec or {}).get("part_type") != "assembly" or not isinstance(params, dict):
        return None
    st = params.get("stage")                                   # a vehicle: {"shown": k, "of": n}
    if isinstance(st, dict) and isinstance(st.get("shown"), int) and isinstance(st.get("of"), int) and st["shown"] < st["of"]:
        return st["shown"], st["of"]
    st = (spec or {}).get("stage")                             # any other assembly: {"k", "of", "target"}
    if isinstance(st, dict) and isinstance(st.get("k"), int) and isinstance(st.get("of"), int) and st["k"] < st["of"]:
        return st["k"], st["of"]
    return None


class FilesFailed(Exception):
    """Paying worked but the files could not be built. The charge has been refunded."""


class CheckRefused(Exception):
    """This part or process cannot be checked. The message is safe to show."""


class CheckFailed(Exception):
    """The check could not be run, so nothing was charged."""


class TemplateNotFound(Exception):
    pass


@dataclass
class Deps:
    # (history, current spec) -> Plan. A planner that also accepts `facts=` is given the measured facts
    # of the current version (see conversation.facts_digest); one that does not is called with two arguments.
    plan: Callable[..., Plan]
    generate: Callable[[str, dict, str, str], dict]  # (description, spec, user_id, source) -> generator result
    balance: Callable[[str], int]
    # Every message that calls an AI model uses part of a daily allowance for that AI tier.
    # ai_allowed says whether any is left, ai_used records one. Both are bound to the tier
    # the person picked when the Deps are built.
    ai_allowed: Callable[[str], bool] = lambda user_id: True
    ai_used: Callable[[str], None] = lambda user_id: None
    # What pressing Generate costs for this job (set by the AI tier that planned it).
    job_cost: Callable[[str], int] = lambda job_id: 1
    # Paying for one preview's full files (see unlock_part).
    charge_job: Callable[[str, str], tuple[str, str | None]] | None = None  # (job_id, user_id) -> (status, pool)
    refund_job: Callable[[str, str], Any] | None = None                      # (job_id, user_id)
    build_files: Callable[[str], None] | None = None                         # raises if the files cannot be built
    # Manufacturability check (see run_check). part_mesh gives (vertices, triangles) in mm or None.
    part_mesh: Callable[[str], Any] | None = None                            # (job_id) -> (verts, tris) | None
    # Code-first parts (see codegen_chat). All three are None when the code builder is not available, and then nothing
    # in the chat changes. start(user_id, prompt) and revise(user_id, model_id, instruction) return
    # {"ok", "id", "summary", "values", "stats", "params", "charged"} or {"ok": False, "message", "needs_credits"}.
    codegen_start: Callable[[str, str], dict] | None = None
    codegen_revise: Callable[[str, str, str], dict] | None = None
    codegen_mesh: Callable[[str, dict], Any] | None = None                   # (user_id, ref) -> (verts, tris)
    check_cost: int = 5
    # What a plain answer costs (a question, advice, a clarifying reply) when an AI plan wrote it. Previews cost
    # nothing. uses_ai says whether the plan the person picked calls an AI model at all (Engine does not).
    answer_cost: int = 0
    uses_ai: bool = False
    charge_credits: Callable[[str, int], str | None] | None = None           # (user_id, amount) -> pool or None
    refund_credits: Callable[[str, str | None, int], Any] | None = None      # (user_id, pool, amount)
    history_limit: int = 30
    max_chats: int = 200
    max_messages: int = 400


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(chat_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(chat_id, threading.Lock())


def titleize(part_type: str) -> str:
    if part_type == "pcb_board":
        return "PCB board"
    return (part_type or "part").replace("_", " ").strip().capitalize()


def part_title(spec: dict) -> str:
    """An imported part is named after its file. Everything else after its type."""
    if spec.get("part_type") == "imported":
        name = str((spec.get("parameters") or {}).get("filename") or "").strip()
        if name:
            return name[:40]
    return titleize(spec.get("part_type"))


def _chat_title(text: str) -> str:
    t = " ".join(text.split())
    return t if len(t) <= TITLE_CHARS else t[: TITLE_CHARS - 2].rstrip() + "..."


def _spec_from_result(result: dict, fallback: dict) -> dict:
    """What was actually built, including any auto-corrections the validator made, so the
    next edit starts from the real values and not from what was asked for."""
    p = result.get("parameters") or {}
    return {
        "part_type": p.get("part_type") or fallback["part_type"],
        "parameters": p.get("parameters") or fallback["parameters"],
        "material": p.get("material") or fallback.get("material"),
        "operations": p.get("operations") or fallback.get("operations") or [],
    }


def _keep_stage(planned: dict, built: dict) -> dict:
    """A build in steps keeps its finished design and the step that is showing (build_steps.py). The generator
    keeps four fields, so put the stage back on the saved spec. Never raises."""
    try:
        import build_steps
        return build_steps.keep_stage(planned, built)
    except Exception:  # noqa: BLE001
        return built


def _keep_vehicle(planned: dict, built: dict) -> dict:
    """The generator keeps only an assembly's parts list. A vehicle part also keeps the vehicle spec it came from,
    so the next edit, the exploded view and the package start from it. Never raises."""
    try:
        import vehicle_chat
        return vehicle_chat.restore_vehicle(planned, built)
    except Exception:  # noqa: BLE001
        return built


def _notes_sentence(notes: list[str]) -> str:
    """Say what actually happened: kept-as-typed flags are not adjustments."""
    if not notes:
        return ""
    kept = [n for n in notes if "Kept as you typed" in n]
    if len(kept) == len(notes):
        return " I kept the sizes you typed and flagged a few that may cause problems. Details are under Specs."
    if kept:
        return " I adjusted some values and flagged others you typed. Details are under Specs."
    return " I adjusted a few values to keep it manufacturable. Details are under Specs."


def _notes(result: dict) -> list[str]:
    v = result.get("validation") or {}
    return merge_notes(v.get("warnings") or [], v.get("corrections") or {})[:12]


def spec_hash(spec: dict) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _call_plan(deps: Deps, history: list[dict], spec: dict | None, facts: dict | None) -> Plan:
    try:
        params = inspect.signature(deps.plan).parameters
        takes_facts = "facts" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        takes_facts = False
    return deps.plan(history, spec, facts=facts) if takes_facts else deps.plan(history, spec)


def run_turn(deps: Deps, user_id: str, chat_id: str, text: str, *, resume: bool = False) -> dict[str, Any]:
    """One chat turn. `resume=True` is a background job run again after a restart: the person's message is already saved,
    so it is not added twice, and a turn that had already saved its reply is returned as it is, not run again."""
    lock = _lock_for(chat_id)
    if not lock.acquire(blocking=False):
        raise ChatBusy()
    try:
        if chat_store.get_chat(user_id, chat_id) is None:
            raise ChatNotFound()
        JP.step("Reading your request")

        user_msg = None
        if resume:
            state, user_msg, reply_msg = build_jobs.resume_state(chat_store.recent_messages(user_id, chat_id, 2), text)
            if state == "done":
                return {"user_message": user_msg, "assistant_message": reply_msg, "part": None, "charged": 0,
                        "balance": deps.balance(user_id), "needs_credits": False, "intent": "answer", "plan_source": None,
                        "requirements": [], "new_requirements": [], "resumed": True}
        if user_msg is None:
            user_msg = chat_store.add_message(user_id, chat_id, "user", text, max_messages=deps.max_messages)
        chat_store.set_title_if_default(user_id, chat_id, _chat_title(text))

        new_reqs = reqmod.parse_requirements(text)
        added = chat_store.add_requirements(user_id, chat_id, new_reqs) if new_reqs else []

        history = chat_store.recent_messages(user_id, chat_id, deps.history_limit)
        current = chat_store.latest_part(user_id, chat_id)
        current_spec = current["spec"] if current else None

        def evaluate(facts):
            return reqmod.evaluate(chat_store.list_requirements(user_id, chat_id), facts)

        plan: Plan | None = None

        def finish(content: str, *, part: dict | None = None, meta: dict | None = None, charged: int = 0, **extra) -> dict:
            msg = chat_store.add_message(user_id, chat_id, "assistant", content,
                                         part_id=part["id"] if part else None, meta=meta,
                                         max_messages=deps.max_messages + 1)
            return {"user_message": user_msg, "assistant_message": msg, "part": part,
                    "charged": charged, "balance": deps.balance(user_id), "needs_credits": False,
                    "intent": plan.intent if plan else "answer",
                    "plan_source": plan.source if plan else None,
                    "requirements": extra.pop("requirements", []), "new_requirements": added, **extra}

        # A question about making the current part ("can this be 3D printed?") is answered from the
        # part's real parameters by the manufacturability rules. It costs no AI message.
        manufacturing = dfm_answer(text, current) if current and not added else None
        if manufacturing:
            plan = Plan("answer", manufacturing, None, "rules")
            return finish(manufacturing, requirements=evaluate(current["facts"]))

        # Planning calls the AI, which costs real money. Someone with no credits left is asked to upgrade
        # before anything is spent. The Engine plan calls no AI, so it is never blocked here.
        if deps.uses_ai and deps.answer_cost > 0 and deps.balance(user_id) < deps.answer_cost:
            return finish("You have used all your credits. Upgrade to keep going. Nothing was changed.",
                          meta={"needs_credits": True}, needs_credits=True)
        if not deps.ai_allowed(user_id):      # kept for a plan that sets its own limit; the built-in ones have none
            return finish("You have used today's messages for this AI. Pick a different AI in the box below, "
                          "or try again later. Nothing was changed and nothing was charged.", meta={"limit": True})

        # Code-first parts: an edit to a part the code builder wrote, or a person asking for code outright.
        cg_mode = codegen_chat.pre_plan_mode(text, current_spec) if (deps.codegen_start and not added) else None
        if cg_mode == "material":
            plan = Plan("edit", "", None, "rules")
            return _codegen_material_turn(user_id, chat_id, text, current, finish, evaluate)
        if cg_mode:
            plan = Plan("edit" if cg_mode == "revise" else "build", "", None, "rules")
            return _codegen_turn(deps, user_id, chat_id, text, cg_mode, current, finish, evaluate, count_ai=True,
                                 prompt=codegen_chat.start_prompt(text, history) if cg_mode == "start" else None)

        # The planner sees what the current version measured, so it knows what an edit would disturb. A code part has no
        # template spec for it to edit, so a question about one is planned as if no part were open.
        on_code = codegen_chat.is_part_spec(current_spec)
        before_results = evaluate(current["facts"]) if current and not on_code else []
        JP.step("Planning the design")
        plan = _call_plan(deps, history, None if on_code else current_spec,
                          conversation.facts_digest(current["facts"], before_results) if current and not on_code else None)
        if plan.source == "llm":
            try:
                deps.ai_used(user_id)
            except Exception:  # noqa: BLE001 - a counting problem must never lose the person's answer
                import logging
                logging.getLogger(__name__).exception("ai usage log failed")

        if (deps.codegen_start and plan.intent == "answer" and plan.spec is None and plan.no_match and not added
                and codegen_chat.looks_like_build(text)):
            plan = Plan("build", "", None, plan.source)
            return _codegen_turn(deps, user_id, chat_id, text, "start", current, finish, evaluate, count_ai=plan.source != "llm",
                                 prompt=codegen_chat.start_prompt(text, history))

        if plan.intent == "answer" or plan.spec is None:
            reply = plan.reply or "Tell me a bit more about the part you want."
            if plan.no_match and plan.source == "llm" and not deps.codegen_start:
                reply = ("That shape is outside my part catalogue, and the code builder is not available on this plan, "
                         "so I cannot make it.")
            results = evaluate(current["facts"]) if current else []
            if added:
                reply = "Noted. I will check every version against: " + "; ".join(reqmod.describe(r) for r in added) + "."
                if current:
                    reply += " " + _requirement_sentence(results, "The current version")
            # An answer the AI wrote costs credits. Noting a requirement, a rules reply and a failed AI call cost nothing.
            charged = 0
            if plan.source == "llm" and not added and deps.answer_cost > 0 and deps.charge_credits:
                try:
                    if deps.charge_credits(user_id, deps.answer_cost):
                        charged = deps.answer_cost
                except Exception:  # noqa: BLE001 - a billing hiccup must never lose the person's answer
                    import logging
                    logging.getLogger(__name__).exception("answer charge failed")
            return finish(reply, meta={"choices": plan.choices} if plan.choices else None, charged=charged, requirements=results)

        description = text.strip()
        JP.step("Building the model")
        try:
            result = deps.generate(description, plan.spec, user_id, plan.source)
        except Exception as exc:  # noqa: BLE001 - a failed preview must never break the chat
            return _explained_failure(finish, str(exc)[:200] or "The preview failed.", _retry_request(history, text))

        if not result.get("success"):
            reason = (result.get("error") or "The preview did not complete.").strip()
            return _explained_failure(finish, reason, _retry_request(history, text))

        inspected = ""
        if JP.active() and plan.intent in ("build", "edit") and plan.source is not None:
            plan, result, inspected = _inspect_built(deps, history, description, user_id, plan, result)    # background builds only

        spec = _spec_from_result(result, plan.spec)
        spec = _keep_vehicle(plan.spec, spec)
        spec = _keep_stage(plan.spec, spec)
        facts = reqmod.facts_from_result(result, spec["part_type"])
        JP.step("Saving your design")
        part = chat_store.add_part(
            user_id, chat_id, job_id=result.get("job_id"), title=part_title(spec),
            part_type=spec["part_type"], spec=spec, notes=_notes(result), facts=facts,
        )
        reply = plan.reply or _default_reply(plan, part)
        reply += _notes_sentence(part["notes"] or [])
        if inspected:
            reply += " " + inspected
        results = evaluate(facts)
        # What the edit did to the build, compared with the version before it. Built from the spec that
        # was actually made, so validator corrections and follow-on changes show up too.
        diff = None
        if plan.intent == "edit" and current:
            try:
                lines = conversation.label_changes(conversation.diff_specs(current["spec"], spec), plan.changes)
                diff = edit_diff.build(lines, current["facts"], facts, before_results, results, current.get("version"), part["version"])
            except Exception:  # noqa: BLE001 - a diff problem must never lose the person's new version
                diff = None
            reply += edit_diff.warning_sentence(diff, requirements=False)
        sentence = _requirement_sentence(results, f"Version {part['version']}")
        if sentence:
            reply += " " + sentence
        return finish(reply, part=part, requirements=results, meta={"diff": diff} if diff else None, diff=diff)
    finally:
        lock.release()


def _inspect_built(deps: Deps, history: list[dict], description: str, user_id: str, plan, result: dict):
    """Look at a finished assembly or circuit board, fix what is wrong (at most two fixes, kept only if the checks come
    back better), and say what was found. Only inside a background build, because it takes time. Vehicles have their own
    inspection (vehicle_inspect.py), code parts and single parts are not inspected. Never raises, except to stop a job
    that was cancelled or ran too long. Returns (plan, result, sentence to add to the reply)."""
    try:
        import vehicle_chat
        if vehicle_chat.vehicle_of(plan.spec) is not None:
            return plan, result, ""
        kind = design_inspect.kind_of(plan.spec, result)
        if kind is None:
            return plan, result, ""

        def rebuild(s: dict):
            r = deps.generate(description, s, user_id, plan.source)
            return r if r.get("success") else None

        replan = None
        if kind == "assembly" and deps.uses_ai:
            def replan(instruction: str, cur: dict):
                p = _call_plan(deps, list(history) + [{"role": "user", "content": instruction}], cur, None)
                ok = p is not None and p.spec and p.intent in ("build", "edit") and p.spec.get("part_type") == cur.get("part_type")
                return p.spec if ok else None

        rep = design_inspect.refine(kind, plan.spec, result, rebuild=rebuild, replan=replan, say=JP.step)
        if rep["changed"]:
            plan.spec = rep["spec"]
            plan.changes = list(plan.changes or []) + ["fixed after inspection"]
            result = rep["result"]
        return plan, result, rep["summary"]
    except (JP.JobCancelled, JP.JobTimeout):
        raise
    except Exception:  # noqa: BLE001 - an inspection problem must never lose the finished design
        import logging
        logging.getLogger(__name__).exception("inspection failed")
        return plan, result, ""


def _codegen_material_turn(user_id: str, chat_id: str, text: str, current: dict, finish: Callable[..., dict],
                           evaluate: Callable[[dict], list]) -> dict[str, Any]:
    """Set the material of a code part. The shape is untouched, so this is a new version with new mass, free of AI and
    of charge. It is what lets a "weigh under 80 g" requirement be answered for a part written as code."""
    material = codegen_chat.material_of(text)
    old = current["facts"] or {}
    facts = dict(old, material=material, mass_note=None)
    volume = old.get("volume_mm3")
    density = materials.density_g_cm3(material)
    facts["mass_g"] = round(float(volume) / 1000.0 * density, 3) if volume and density else None
    if facts["mass_g"] is None:
        facts["mass_note"] = "mass is unknown because the volume was not measured"
    spec = dict(current["spec"], material=material)
    part = chat_store.add_part(user_id, chat_id, job_id=None, title=current["title"], part_type=codegen_chat.PART_TYPE,
                               spec=spec, notes=[], facts=facts)
    results = evaluate(facts)
    answer = f"Set the material to {material}. The shape is unchanged and nothing was charged."
    if facts["mass_g"] is not None:
        answer += f" It now weighs about {facts['mass_g']:g} g."
    sentence = _requirement_sentence(results, f"Version {part['version']}")
    if sentence:
        answer += " " + sentence
    return finish(answer, part=part, requirements=results)


def _retry_request(history: list[dict] | None, text: str) -> str:
    """What to repeat when the person taps Try again or Simpler version after a failed build. Their last message may only be an answer
    to the questions card (\"RC model, about 600 mm\"), so walk back to the message that asked for the thing, and keep the answers after it."""
    try:
        import re
        make = re.compile(r"\b(creat\w*|make|build|design|draw|model|generate|want|need|start|construct|assemble)\b", re.I)
        mine = [str(m.get("content") or m.get("text") or "") for m in (history or []) if isinstance(m, dict) and m.get("role") == "user"]
        mine.append(text or "")
        picked: list[str] = []
        for t in reversed(mine[-4:]):
            picked.append(t.strip())
            if make.search(t) and not t.lstrip().lower().startswith(("how ", "what ", "should ")):
                break
        return " ".join(reversed(picked))
    except Exception:  # noqa: BLE001 - a retry hint must never break the chat
        return text or ""


def _explained_failure(finish: Callable[..., dict], reason: str, request: str, **extra: Any) -> dict[str, Any]:
    """A build that did not finish: say what went wrong, that nothing was charged, how to fix it, and offer tappable next steps
    (failure_help.py). The website and the Android app both draw meta.choices."""
    import failure_help
    message, meta = failure_help.meta_for(reason, request)
    return finish(message, meta=meta, **extra)


def _codegen_turn(deps: Deps, user_id: str, chat_id: str, text: str, mode: str, current: dict | None,
                  finish: Callable[..., dict], evaluate: Callable[[dict], list], *, count_ai: bool,
                  prompt: str | None = None) -> dict[str, Any]:
    """Write or revise a part as code, save it as a chat part, and answer. The code builder charges for itself and
    refunds itself unless it saved a model, so a failure here costs nothing."""
    import logging
    log = logging.getLogger(__name__)
    if count_ai:
        try:
            deps.ai_used(user_id)
        except Exception:  # noqa: BLE001 - a counting problem must never lose the person's answer
            log.exception("ai usage log failed")
    if mode != "revise" and prompt is not None and not prompt.strip():
        # "yes, write it as code" with no request behind it. Sent alone, the builder used to make up an object
        # (a planter pot for a car chat). Ask instead. Nothing was started, so nothing is charged.
        return finish("What should I write as code? Describe the part, for example: a bracket 100 mm wide with four "
                      "6 mm holes. You were not charged.")
    try:
        if mode == "revise":
            out = deps.codegen_revise(user_id, codegen_chat.ref(current["spec"])["id"], text)
        else:
            out = deps.codegen_start(user_id, prompt or text)
    except Exception:  # noqa: BLE001 - the chat must survive a code builder problem
        log.exception("code builder failed in chat")
        return _explained_failure(finish, "The build service hit a problem and nothing was added to this chat.", text)
    if not out.get("ok"):
        needs = bool(out.get("needs_credits"))
        message = (out.get("message") or "The code builder could not make that.").strip()
        if needs:
            return finish(message, meta={"needs_credits": True}, needs_credits=True)
        return _explained_failure(finish, message, text, needs_credits=False)
    material = (current["spec"].get("material") if current and mode == "revise" else None)
    spec = codegen_chat.make_spec(out["id"], out.get("values"), material)
    facts = codegen_chat.facts_from_stats(out.get("stats"), material)
    try:
        part = chat_store.add_part(user_id, chat_id, job_id=None, title=codegen_chat.title(out),
                                   part_type=codegen_chat.PART_TYPE, spec=spec, notes=[], facts=facts)
    except Exception:  # noqa: BLE001
        log.exception("could not save the code part to the chat")
        return finish("The part was written but could not be added to this chat. It is saved in your code models.",
                      meta={"error": True}, charged=int(out.get("charged") or 0))
    results = evaluate(facts)
    answer = codegen_chat.reply(out, revised=mode == "revise")
    sentence = _requirement_sentence(results, f"Version {part['version']}")
    if sentence:
        answer += " " + sentence
    return finish(answer, part=part, requirements=results, charged=int(out.get("charged") or 0))


def unlock_part(deps: Deps, user_id: str, chat_id: str, part_id: str, allow_partial: bool = False) -> dict[str, Any]:
    """Pay for one preview and unlock its full files. Spends at most one generation, once
    per version: calling it again for a version that is already paid returns charged=0.

    A vehicle or assembly that is still being built in steps is refused (nothing charged) unless allow_partial is
    set: its files would hold only the parts shown so far, which looks like the finished design but is not."""
    if chat_store.get_chat(user_id, chat_id) is None:
        raise ChatNotFound()
    chat = chat_store.get_chat(user_id, chat_id)
    part = next((p for p in chat["parts"] if p["id"] == part_id), None)
    if part is None or not part.get("job_id"):
        raise PartNotFound()
    job_id = part["job_id"]
    left = None if allow_partial else steps_remaining(part["spec"])
    if left is not None:
        raise StepsRemaining(left[0], left[1])
    if (part["spec"].get("parameters") or {}).get("kind") in import_ops.MESH_KINDS:
        # A mesh can only be exported as STL, and the STL is already free, so there is nothing to buy.
        return {"paid": True, "charged": 0, "balance": deps.balance(user_id), "job_id": job_id, "part_id": part_id,
                "mesh": True}

    lock = _lock_for("unlock:" + job_id)
    if not lock.acquire(blocking=False):
        raise ChatBusy()
    try:
        status, _pool = deps.charge_job(job_id, user_id)
        if status == "not_found":
            raise PartNotFound()
        if status == "insufficient":
            raise NeedCredits(deps.balance(user_id), deps.job_cost(job_id))
        try:
            deps.build_files(job_id)
        except Exception as exc:  # noqa: BLE001 - paying for nothing is never acceptable
            if status == "charged":
                _safe_refund_job(deps, user_id, job_id)
            raise FilesFailed(str(exc)[:200] or "The files could not be built.") from exc
        return {"paid": True, "charged": deps.job_cost(job_id) if status == "charged" else 0, "balance": deps.balance(user_id),
                "job_id": job_id, "part_id": part_id}
    finally:
        lock.release()


def start_import_part(deps: Deps, user_id: str, chat_id: str, import_id: str) -> dict[str, Any]:
    """Open a stored attached file as an editable part in the chat. Free, like every preview.
    The file is built as it came in. The person then edits it by chatting."""
    lock = _lock_for(chat_id)
    if not lock.acquire(blocking=False):
        raise ChatBusy()
    try:
        if chat_store.get_chat(user_id, chat_id) is None:
            raise ChatNotFound()
        rec = import_store.get(user_id, import_id)
        if rec is None:
            raise ImportNotFound()
        params: dict[str, Any] = {"import_id": rec.id, "kind": rec.kind, "filename": rec.filename, "edits": []}
        if rec.kind in import_ops.PROFILE_KINDS:
            params["thickness_mm"] = float(rec.meta.get("suggested_thickness_mm") or 3.0)
        spec = {"part_type": "imported", "parameters": params, "material": None, "operations": []}
        user_msg = chat_store.add_message(user_id, chat_id, "user", f"Edit {rec.filename}", max_messages=deps.max_messages)
        chat_store.set_title_if_default(user_id, chat_id, _chat_title(f"Edit {rec.filename}"))

        def finish(content: str, *, part: dict | None = None, meta: dict | None = None) -> dict:
            msg = chat_store.add_message(user_id, chat_id, "assistant", content, part_id=part["id"] if part else None,
                                         meta=meta, max_messages=deps.max_messages + 1)
            return {"user_message": user_msg, "assistant_message": msg, "part": part, "charged": 0,
                    "balance": deps.balance(user_id), "needs_credits": False, "intent": "build", "plan_source": "rules"}

        try:
            result = deps.generate(f"Edit {rec.filename}", spec, user_id, "rules")
        except Exception as exc:  # noqa: BLE001
            return finish("I could not open that file. " + (str(exc)[:200] or "Try attaching it again."), meta={"error": True})
        if not result.get("success"):
            return finish((result.get("error") or "I could not open that file.").strip(), meta={"error": True})
        built = _spec_from_result(result, spec)
        part = chat_store.add_part(user_id, chat_id, job_id=result.get("job_id"), title=part_title(built),
                                   part_type="imported", spec=built, notes=_notes(result),
                                   facts=reqmod.facts_from_result(result, "imported"))
        is_mesh = rec.kind in import_ops.MESH_KINDS
        how = ("You can scale, rotate, move, mirror, rest it on the ground or center it. Holes and fillets need a solid, "
               "so a mesh cannot take them." if is_mesh else
               "Try: scale it to 150 mm long, add a 6 mm hole at the center, fillet the edges 2 mm"
               + (", or make it 5 mm thick." if rec.kind in import_ops.PROFILE_KINDS else "."))
        return finish(f"Opened {rec.filename}. {how}", part=part)
    finally:
        lock.release()


def run_check(deps: Deps, user_id: str, chat_id: str, part_id: str, process: str) -> dict[str, Any]:
    """The manufacturability check for one part version and one process.

    Costs deps.check_cost credits once for that version and process. The report is stored, so opening it
    again returns it with charged=0. It runs no AI. The report is worked out first and the credits are
    taken after, so a check that cannot run never charges, and a charge is refunded if the report cannot
    be saved."""
    part = chat_store.get_part(user_id, chat_id, part_id)
    if part is None:
        raise PartNotFound()
    if not manufacturability.is_process(process):
        raise CheckRefused("Pick one of: " + ", ".join(manufacturability.PROCESSES) + ".")
    why = manufacturability.refusal(part["part_type"])
    if why:
        raise CheckRefused(why)

    saved = chat_store.get_check(user_id, chat_id, part_id, process)
    if saved is not None:
        return {"report": saved, "charged": 0, "balance": deps.balance(user_id), "part_id": part_id, "process": process}

    lock = _lock_for(f"check:{part_id}:{process}")
    if not lock.acquire(blocking=False):
        raise ChatBusy()
    try:
        saved = chat_store.get_check(user_id, chat_id, part_id, process)      # someone finished while we waited
        if saved is not None:
            return {"report": saved, "charged": 0, "balance": deps.balance(user_id), "part_id": part_id, "process": process}
        cost = deps.check_cost
        balance = deps.balance(user_id)
        if balance < cost:
            raise NeedCredits(balance, cost)
        spec = part["spec"]
        mesh = None
        is_code = codegen_chat.is_part_spec(spec)
        if is_code and deps.codegen_mesh:
            try:
                mesh = deps.codegen_mesh(user_id, codegen_chat.ref(spec))
            except Exception:  # noqa: BLE001
                import logging
                logging.getLogger(__name__).warning("code part mesh unavailable for check", exc_info=True)
        if is_code and mesh is None:
            # A code part has no dimension rules, so without its mesh the report would be empty.
            raise CheckFailed("I could not rebuild this part to read its mesh, so nothing was checked and you were not charged.")
        if deps.part_mesh and part.get("job_id") and not is_code:
            try:
                mesh = deps.part_mesh(part["job_id"])
            except Exception:  # noqa: BLE001 - no mesh means a dimensions-only check, which the report says
                import logging
                logging.getLogger(__name__).warning("part mesh unavailable for check", exc_info=True)
        try:
            report = manufacturability.run(part["part_type"], spec.get("parameters") or {}, spec.get("material"), process, mesh)
        except Exception as exc:  # noqa: BLE001 - never charge for a check that did not run
            raise CheckFailed(str(exc)[:200] or "The check could not run.") from exc

        pool = deps.charge_credits(user_id, cost) if (deps.charge_credits and cost > 0) else "free"
        if pool is None:
            raise NeedCredits(deps.balance(user_id), cost)
        try:
            stored = chat_store.save_check(user_id, chat_id, part_id, process, report, cost)
        except Exception as exc:  # noqa: BLE001
            _safe_refund_credits(deps, user_id, pool, cost)
            raise CheckFailed("I could not save the check, so you were not charged.") from exc
        if not stored:                                                         # lost a race: keep theirs, give the credits back
            _safe_refund_credits(deps, user_id, pool, cost)
            report = chat_store.get_check(user_id, chat_id, part_id, process) or report
            return {"report": report, "charged": 0, "balance": deps.balance(user_id), "part_id": part_id, "process": process}
        return {"report": report, "charged": cost if cost > 0 else 0, "balance": deps.balance(user_id),
                "part_id": part_id, "process": process}
    finally:
        lock.release()


def _safe_refund_credits(deps: Deps, user_id: str, pool: str | None, amount: int) -> None:
    if deps.refund_credits is None or pool in (None, "free"):
        return
    try:
        deps.refund_credits(user_id, pool, amount)
    except Exception:  # noqa: BLE001 - never mask the real error with a refund problem
        import logging
        logging.getLogger(__name__).exception("check refund failed")


def start_template_part(deps: Deps, user_id: str, chat_id: str, template_id: str) -> dict[str, Any]:
    """Start a part or assembly from a catalogue template. Free, like every preview, and no AI."""
    template = studio_templates.get(template_id)
    if template is None:
        raise TemplateNotFound()
    lock = _lock_for(chat_id)
    if not lock.acquire(blocking=False):
        raise ChatBusy()
    try:
        if chat_store.get_chat(user_id, chat_id) is None:
            raise ChatNotFound()
        text = f"Start from the template: {template.title}"
        earlier = studio_templates.earlier_request(chat_store.recent_messages(user_id, chat_id, 12))      # what they asked before pressing it
        user_msg = chat_store.add_message(user_id, chat_id, "user", text, max_messages=deps.max_messages)
        chat_store.set_title_if_default(user_id, chat_id, _chat_title(template.title))
        spec = studio_templates.spec_of(template)

        def finish(content: str, *, part: dict | None = None, meta: dict | None = None) -> dict:
            msg = chat_store.add_message(user_id, chat_id, "assistant", content, part_id=part["id"] if part else None,
                                         meta=meta, max_messages=deps.max_messages + 1)
            return {"user_message": user_msg, "assistant_message": msg, "part": part, "charged": 0,
                    "balance": deps.balance(user_id), "needs_credits": False, "intent": "build", "plan_source": "rules",
                    "requirements": evaluate_for(part), "new_requirements": []}

        def evaluate_for(part: dict | None) -> list[dict]:
            return reqmod.evaluate(chat_store.list_requirements(user_id, chat_id), part["facts"]) if part else []

        try:
            result = deps.generate(text, spec, user_id, "rules")
        except Exception as exc:  # noqa: BLE001 - a failed preview must never break the chat
            return _explained_failure(finish, str(exc)[:200] or "That template did not build.", "")
        if not result.get("success"):
            reason = (result.get("error") or "The template did not build.").strip()
            return _explained_failure(finish, reason, "")
        built = _spec_from_result(result, spec)
        part = chat_store.add_part(user_id, chat_id, job_id=result.get("job_id"), title=part_title(built),
                                   part_type=built["part_type"], spec=built, notes=_notes(result),
                                   facts=reqmod.facts_from_result(result, built["part_type"]))
        reply = studio_templates.reply_for(template) + _notes_sentence(part["notes"] or [])
        sentence = _requirement_sentence(evaluate_for(part), f"Version {part['version']}")
        if earlier:
            reply += f' You asked earlier: "{earlier}". This template does not use it yet; tap below to apply it, or tell me what to change.'
        return finish(reply + (" " + sentence if sentence else ""), part=part,
                      meta={"choices": studio_templates.next_steps(template, earlier)})
    finally:
        lock.release()


def _requirement_sentence(results: list[dict], subject: str) -> str:
    """One sentence on how a version stands against the requirements. Empty when there are none."""
    if not results:
        return ""
    failing = [r for r in results if r["status"] == "fail"]
    if failing:
        shown = "; ".join(f"{r['text']} ({r['detail']})" for r in failing[:3])
        more = f" and {len(failing) - 3} more" if len(failing) > 3 else ""
        return f"{subject} breaks: {shown}{more}."
    unknown = [r for r in results if r["status"] == "unknown"]
    if unknown and len(unknown) == len(results):
        return f"I could not measure {subject.lower()} against your requirements yet."
    return f"{subject} meets all {len(results) - len(unknown)} measurable requirement{'s' if len(results) - len(unknown) != 1 else ''}."


_ASK = re.compile(r"\?|^\s*(can|could|would|will|is|does|do|how|what|which|should)\b", re.I)
_PROCESS_WORDS = [
    ("fdm_print", re.compile(r"3d[\s-]?print|printable|\bprinted\b|\bfdm\b", re.I)),
    ("sheet_metal", re.compile(r"sheet[\s-]?metal|press brake|bent from", re.I)),
    ("turning", re.compile(r"\blathe\b|\bturned\b|\bturning\b", re.I)),
    ("cnc_milling", re.compile(r"\bcnc\b|\bmill(?:ed|ing)?\b|\bmachin(?:e|ed|ing)\b", re.I)),
]
_GENERIC = re.compile(r"manufactur|make this|be made|buildable|producible", re.I)


def dfm_answer(text: str, part: dict | None) -> str | None:
    """Answer 'can this be 3D printed / machined / bent from sheet?' from the current part, or None
    when the message is not that kind of question."""
    if not part or not _ASK.search(text):
        return None
    process = next((p for p, rx in _PROCESS_WORDS if rx.search(text)), None)
    if process is None and not _GENERIC.search(text):
        return None
    spec = part["spec"]
    params, material, ptype = spec.get("parameters") or {}, spec.get("material"), spec["part_type"]
    if ptype in ("codegen", "imported"):
        # There are no dimension rules for a free shape, so the rules would find nothing and say "no problems".
        return ("I have no dimension rules for this shape, so a quick yes from me would mean nothing. Run the "
                "manufacturability check on the part instead. It reads the mesh for closed surfaces, thin walls and overhangs.")
    names = {"fdm_print": "3D printing", "sheet_metal": "sheet metal", "turning": "turning", "cnc_milling": "CNC milling"}
    tail = " These are rule-of-thumb checks, not a shop quote."
    if process:
        findings = dfm.check(ptype, params, process, material)
        issues = [f for f in findings if f["severity"] in ("error", "warning")]
        if not issues:
            return f"I found no problems with {names[process]} this part from its dimensions." + tail
        lines = " ".join(f["message"] for f in issues[:3])
        verdict = (f"It cannot be made by {names[process]} as it stands." if any(f["severity"] == "error" for f in issues)
                   else f"It can be made by {names[process]}, with caveats.")
        return f"{verdict} {lines}" + tail
    ranked = dfm.best_fit(ptype, params, material)
    parts = [f"{names[r['process']]} ({r['errors']} blocking, {r['warnings']} caution{'s' if r['warnings'] != 1 else ''})" for r in ranked]
    return "Best fit first: " + ", ".join(parts) + "." + tail


def _safe_refund_job(deps: Deps, user_id: str, job_id: str) -> None:
    try:
        deps.refund_job(job_id, user_id)
    except Exception:  # noqa: BLE001 - never mask the real error with a refund problem
        import logging
        logging.getLogger(__name__).exception("chat refund failed")


def _default_reply(plan: Plan, part: dict) -> str:
    if plan.intent == "edit":
        what = "; ".join(plan.changes[:3]) if plan.changes else "your change"
        return f"Updated to version {part['version']}: {what}. This is a free preview."
    if part["spec"].get("part_type") == "imported":
        return ("Here is your file with the change applied, as a free preview. Tell me what else to change"
                + ("." if (part["spec"].get("parameters") or {}).get("kind") in import_ops.MESH_KINDS
                   else ", then press Generate when it looks right."))
    if part["spec"].get("part_type") == "assembly":
        n = len((part["spec"].get("parameters") or {}).get("parts") or [])
        layout = (part["spec"].get("parameters") or {}).get("layout")
        how = {"mated": "placed by how they connect",
               "coupled": "coupled, each part placed on the part it mates to",
               "custom": "placed at their positions"}.get(layout, "laid out side by side")
        return (f"Here is a free preview of your assembly with {n} part line{'s' if n != 1 else ''}, {how}. "
                "Tell me what to change, then press Generate when it looks right.")
    n = len(part["spec"].get("parameters") or {})
    return f"Here is a free preview of your {part['title'].lower()}, built with {n} parameter{'s' if n != 1 else ''}. Press Generate when it looks right."
