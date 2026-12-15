"""
HTTP routes for automation runs (the automation/ package). Included from web_app.py with

    app.include_router(automation_api.build_router(limiter=limiter, generator=generator))

Signed-in accounts only, rate limited. A run belongs to the account that started it; nobody else can see, cancel or approve it.
Runs are durable (SQLite): the browser polls, and a run keeps going if the page is closed or the server restarts.

  GET  /automation/status                        is the engine running, which task types exist
  GET  /automation/task-types                    every task type: what it does, takes and produces
  GET  /automation/templates                     ready-made workflows
  POST /automation/plan                          draft a workflow from a goal in words (a PROPOSAL; nothing runs)
  POST /automation/executions                    start a run (a template key or your own definition)  -> {executionId}
  GET  /automation/executions                    your recent runs
  GET  /automation/executions/{id}               tasks, states, and the validation summary (kept separate from task progress)
  GET  /automation/executions/{id}/events        the audit log (append-only), ?after=<id>
  GET  /automation/executions/{id}/evidence      every PASS / FAIL / UNKNOWN record
  POST /automation/executions/{id}/impact        preview what changing some inputs would re-run (creates nothing)
  POST /automation/executions/{id}/rerun         next revision with changed inputs: reuse what is untouched, re-run the rest
  GET  /automation/executions/{id}/proposals     fixes for failed requirements, within the levers the workflow declared
  POST /automation/executions/{id}/proposals/apply   run the next revision with a proposal (refused if it is out of date)
  GET  /automation/executions/{id}/tasks/{task}/package   download an ASSEMBLY_PACKAGE result as a zip
  POST /automation/executions/{id}/cancel
  POST /automation/executions/{id}/tasks/{task}/decision   approve or reject a gate (people only)
"""
# NOTE: no `from __future__ import annotations` here. slowapi's @limiter.limit wraps each route, so FastAPI would
# resolve string annotations against slowapi's globals and treat `wallet` as a required query parameter. Same rule as fea_api.py.
import copy
import os
import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

import wallet_auth
from automation import Engine, Registry, Store
from automation.builtins import package_root, register_builtins
from automation.errors import DefinitionError, LimitError, NotFound
from automation.llm import deepseek_llm
from automation.packaging import PackageTooLarge, zip_directory
from automation.planner import PlanError, plan_workflow
from automation.templates import get_template, list_templates
from config import settings

Wallet = Annotated[dict, Depends(wallet_auth.get_current_wallet)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequirementIn(_Strict):
    id: str = Field(min_length=1, max_length=48)
    text: str = Field(default="", max_length=300)
    candidate: bool | None = Field(default=None, exclude=True)   # the planner marks every proposed requirement this way, so a client may send them back unchanged. It is accepted and dropped


class StartBody(_Strict):
    template: str | None = Field(default=None, max_length=64)
    definition: dict[str, Any] | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    requirements: list[RequirementIn] = Field(default_factory=list, max_length=200)
    projectRevision: str = Field(default="r1", max_length=40)
    levers: list[dict[str, Any]] | None = Field(default=None, max_length=20)   # inputs a fix may change (see automation/correction.py)
    autoCorrect: int | None = Field(default=None, ge=1, le=5)                  # try up to this many fixed revisions by itself
    origin: Literal["planner"] | None = None                                   # the definition came from the planner and was confirmed
    model: str | None = Field(default=None, max_length=64)                     # AI model for the build steps that write code; must be one the person's plan allows


class PlanBody(_Strict):
    goal: str = Field(min_length=10, max_length=2000)


class ApplyBody(_Strict):
    proposalId: str = Field(min_length=1, max_length=40)
    projectRevision: str | None = Field(default=None, max_length=40)


class ChangeBody(_Strict):
    inputs: dict[str, Any] = Field(default_factory=dict)             # only the inputs that change; the rest carry over
    projectRevision: str | None = Field(default=None, max_length=40)
    requirements: list[RequirementIn] = Field(default_factory=list, max_length=200)


class DecisionBody(_Strict):
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=500)


def install_validation_hints(app: Any) -> None:
    """A rejected /automation request names the field it rejected. FastAPI's own message for an unknown field is just "Extra inputs are not
    permitted", which a client that shows only the message cannot act on. Other routes keep FastAPI's default answer."""
    from fastapi.encoders import jsonable_encoder
    from fastapi.exception_handlers import request_validation_exception_handler
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse

    @app.exception_handler(RequestValidationError)
    async def _automation_validation(request: Request, exc: RequestValidationError):
        if not request.url.path.startswith("/automation"):
            return await request_validation_exception_handler(request, exc)
        out = []
        for e in exc.errors():
            e = {k: v for k, v in e.items() if k not in ("ctx", "url", "input")}      # ctx can hold exception objects, input can echo a large body
            where = ".".join(str(part) for part in e.get("loc", ()) if part != "body")
            if e.get("type") == "extra_forbidden":
                e["msg"] = f"Extra inputs are not permitted: {where}. Remove it and try again."
            elif where:
                e["msg"] = f"{where}: {e.get('msg', 'not accepted')}"
            out.append(e)
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(out)})


def _db_path() -> str:
    explicit = getattr(settings, "AUTOMATION_DB_PATH", "") or ""
    if explicit:
        return explicit
    base = os.path.dirname(os.path.abspath(getattr(settings, "DB_PATH", "nl_to_cad.db")))
    return os.path.join(base, "automation.db")


def build_engine(generator: Any = None) -> Engine:
    store = Store(_db_path())
    registry = register_builtins(Registry(), generator=generator)
    return Engine(store, registry,
                  max_workers=int(getattr(settings, "AUTOMATION_MAX_WORKERS", 2)),
                  max_active_per_owner=int(getattr(settings, "AUTOMATION_MAX_ACTIVE_PER_USER", 3)))


def build_router(*, limiter, generator: Any = None, engine: Engine | None = None) -> APIRouter:
    router = APIRouter(prefix="/automation", tags=["automation"])
    eng = engine or build_engine(generator)
    router.engine = eng                      # so web_app can start and stop it with the app
    limit = getattr(settings, "RATE_LIMIT_AUTOMATION", "60/minute")

    def me(wallet: dict) -> str:
        return wallet["wallet_address"]

    def check_model(owner: str, model_id: str) -> None:
        """The same rules as Studio: the model must exist, be switched on, be able to write code, and be allowed on the person's plan."""
        import ai_models
        import db
        spec = ai_models.find(settings, model_id)
        if spec is None or not spec.available:
            raise HTTPException(422, "That AI model is not available.")
        if spec.tier == "engine":
            raise HTTPException(422, "Engine-only mode cannot write code. Pick an AI model.")
        if not ai_models.allowed_for_plan(db.get_plan(owner), spec):
            raise HTTPException(403, f"That model needs the {ai_models.required_plan(spec).title()} plan.")

    @router.get("/status")
    async def status(request: Request, wallet: Wallet):
        return {"running": bool(eng._thread and eng._thread.is_alive()), "taskTypes": eng.registry.types(),
                "maxWorkers": eng.max_workers, "maxActivePerUser": eng.max_active_per_owner}

    @router.get("/templates")
    async def templates(request: Request, wallet: Wallet):
        return {"templates": list_templates(set(eng.registry.types()))}

    @router.post("/executions")
    @limiter.limit(limit)
    async def start(request: Request, body: StartBody, wallet: Wallet):
        if (body.template is None) == (body.definition is None):
            raise HTTPException(422, "Give either a template or a definition.")
        definition = body.definition
        if body.template is not None:
            definition = get_template(body.template)
            if definition is None:
                raise HTTPException(404, "No such template.")
        if body.levers is not None:
            definition = copy.deepcopy(definition)
            definition["levers"] = body.levers
        if body.model:
            await run_in_threadpool(check_model, me(wallet), body.model)
        try:
            eid = await run_in_threadpool(eng.submit, me(wallet), definition, inputs=body.inputs, revision=body.projectRevision,
                                          requirements=[r.model_dump() for r in body.requirements], auto_correct=body.autoCorrect, origin=body.origin,
                                          model=body.model or None)
        except DefinitionError as exc:
            raise HTTPException(422, exc.messages) from exc
        except LimitError as exc:
            raise HTTPException(429, str(exc)) from exc
        return {"executionId": eid}

    @router.get("/executions")
    async def list_runs(request: Request, wallet: Wallet):
        return {"executions": await run_in_threadpool(eng.store.list_executions, me(wallet))}

    @router.get("/executions/{eid}")
    async def get_run(eid: str, request: Request, wallet: Wallet):
        try:
            ex = await run_in_threadpool(eng.store.get_execution, me(wallet), eid)
            ex["validation"] = await run_in_threadpool(eng.validation, me(wallet), eid)
            return ex
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get("/executions/{eid}/events")
    async def events(eid: str, request: Request, wallet: Wallet, after: int = 0):
        try:
            return {"events": await run_in_threadpool(eng.store.events, me(wallet), eid, max(0, after))}
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get("/executions/{eid}/evidence")
    async def evidence(eid: str, request: Request, wallet: Wallet):
        try:
            return {"evidence": await run_in_threadpool(eng.store.evidence, me(wallet), eid)}
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.post("/executions/{eid}/cancel")
    @limiter.limit(limit)
    async def cancel(eid: str, request: Request, wallet: Wallet):
        try:
            await run_in_threadpool(eng.store.cancel, me(wallet), eid)
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @router.post("/executions/{eid}/tasks/{task}/decision")
    @limiter.limit(limit)
    async def decide(eid: str, task: str, body: DecisionBody, request: Request, wallet: Wallet):
        try:
            await run_in_threadpool(eng.store.decide, me(wallet), eid, task, body.decision == "approve", body.note)
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        eng._wake.set()
        return {"ok": True}

    @router.post("/executions/{eid}/impact")
    @limiter.limit(limit)
    async def impact(eid: str, body: ChangeBody, request: Request, wallet: Wallet):
        """Preview: which tasks a change to these inputs would run again, and which results would be reused. Creates nothing."""
        try:
            return await run_in_threadpool(eng.impact, me(wallet), eid, body.inputs, body.projectRevision)
        except DefinitionError as exc:
            raise HTTPException(422, exc.messages) from exc
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.post("/executions/{eid}/rerun")
    @limiter.limit(limit)
    async def rerun(eid: str, body: ChangeBody, request: Request, wallet: Wallet):
        """Start the next revision of a run with some inputs changed (a new projectRevision is required)."""
        if not body.projectRevision:
            raise HTTPException(422, "projectRevision: give the new revision, for example r2.")
        try:
            new_id = await run_in_threadpool(eng.rerun, me(wallet), eid, body.inputs, revision=body.projectRevision,
                                             requirements=[r.model_dump() for r in body.requirements])
        except DefinitionError as exc:
            raise HTTPException(422, exc.messages) from exc
        except LimitError as exc:
            raise HTTPException(429, str(exc)) from exc
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"executionId": new_id, "parent": eid}

    @router.get("/task-types")
    async def task_types(request: Request, wallet: Wallet):
        return {"taskTypes": eng.registry.catalogue()}

    @router.post("/plan")
    @limiter.limit(getattr(settings, "RATE_LIMIT_AUTOMATION_PLAN", "10/hour"))
    async def plan(request: Request, body: PlanBody, wallet: Wallet):
        """A proposal only: the steps, the requirements as candidates, and the questions the goal left open. Nothing runs."""
        if not getattr(settings, "DEEPSEEK_API_KEY", None):
            raise HTTPException(503, "The planner is not set up on this server.")
        try:
            return await run_in_threadpool(plan_workflow, body.goal, deepseek_llm(settings), eng.registry)
        except PlanError as exc:
            raise HTTPException(422, exc.messages) from exc

    @router.get("/executions/{eid}/proposals")
    async def proposals(eid: str, request: Request, wallet: Wallet):
        try:
            return await run_in_threadpool(eng.propose, me(wallet), eid)
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except DefinitionError as exc:
            raise HTTPException(422, exc.messages) from exc

    @router.post("/executions/{eid}/proposals/apply")
    @limiter.limit(limit)
    async def apply_proposal(eid: str, body: ApplyBody, request: Request, wallet: Wallet):
        try:
            new_id = await run_in_threadpool(eng.apply_proposal, me(wallet), eid, body.proposalId, body.projectRevision)
        except DefinitionError as exc:
            raise HTTPException(422, exc.messages) from exc
        except LimitError as exc:
            raise HTTPException(429, str(exc)) from exc
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"executionId": new_id, "parent": eid}

    @router.get("/executions/{eid}/tasks/{task}/package")
    async def package(eid: str, task: str, request: Request, wallet: Wallet):
        try:
            ex = await run_in_threadpool(eng.store.get_execution, me(wallet), eid)
        except NotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        t = next((x for x in ex["tasks"] if x["id"] == task and x["type"] == "ASSEMBLY_PACKAGE" and x["state"] == "completed"), None)
        folder = ((t or {}).get("outputs") or {}).get("package", {}).get("dir")
        if not folder or not re.match(r"^[A-Za-z0-9_\-]+$", folder) or generator is None:
            raise HTTPException(404, "There is no finished package for that task.")
        try:
            data = await run_in_threadpool(zip_directory, package_root(generator) / folder)
        except FileNotFoundError as exc:
            raise HTTPException(404, "The package is no longer on the server. Run the step again.") from exc
        except PackageTooLarge as exc:
            raise HTTPException(413, str(exc)) from exc
        return Response(content=data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{folder}.zip"'})

    return router
