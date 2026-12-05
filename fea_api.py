"""
HTTP routes for finite-element analysis and topology optimization (the fea/ package).
Included from web_app.py with

    app.include_router(fea_api.build_router(limiter=limiter))

Signed-in accounts only, rate limited, no credit charged (set the price where you charge for builds if you want one).
Runs are background jobs: POST returns a job id at once, and the browser polls the job.

  GET  /fea/status             are gmsh and CalculiX installed here, and which versions
  POST /fea/static             linear static analysis of one STEP solid     -> {jobId}
  POST /fea/topology           BESO topology optimization of one STEP solid -> {jobId}
  GET  /fea/jobs               your recent runs (no results)
  GET  /fea/jobs/{id}          status, progress steps, and the result or the error
  POST /fea/jobs/{id}/cancel   stop a run

Units in the request: millimetres for sizes, newtons (or kN) for forces, pascals for material numbers. Results
are in SI (metres, pascals) with a summary in mm and MPa.
"""
# NOTE: no `from __future__ import annotations` here. slowapi's @limiter.limit wraps each route, so FastAPI
# would resolve string annotations against slowapi's globals, not this module's, and treat `wallet` as a
# required query parameter ("query.wallet: Field required"). Real annotations avoid that.
import base64
import binascii
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

import wallet_auth
from config import settings
from fea import service
from fea.errors import FEAInputError
from fea.jobs import JobLimit, JobRegistry

Wallet = Annotated[dict, Depends(wallet_auth.get_current_wallet)]
Strategy = Literal["minXPlanar", "maxXPlanar", "minYPlanar", "maxYPlanar", "minZPlanar", "maxZPlanar", "largestPlanar",
                   "cylindricalBore", "nearestToPoint", "outerRadialRegion", "namedInterface", "centroidInBox"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SelectorIn(_Strict):
    strategy: Strategy
    point: list[float] | None = Field(default=None, min_length=3, max_length=3, description="metres, for nearestToPoint")
    interfaceName: str | None = None
    min: list[float] | None = Field(default=None, min_length=3, max_length=3, description="metres, for centroidInBox")
    max: list[float] | None = Field(default=None, min_length=3, max_length=3, description="metres, for centroidInBox")


class RegionIn(_Strict):
    selector: SelectorIn | None = None
    surfaceTags: list[int] | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def _one_of(self):
        if (self.selector is None) == (self.surfaceTags is None):
            raise ValueError("give either selector or surfaceTags")
        return self


class ForceIn(_Strict):
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    unit: Literal["N", "kN"] = "N"


class LoadIn(_Strict):
    region: RegionIn
    force: ForceIn


class MaterialIn(_Strict):
    name: str | None = Field(default=None, description="a name from the material table, e.g. 6061-T6")
    elasticModulusPa: float | None = Field(default=None, gt=0)
    poissonRatio: float | None = None
    densityKgPerM3: float | None = Field(default=None, gt=0)
    yieldStrengthPa: float | None = Field(default=None, gt=0)


class MeshIn(_Strict):
    elementOrder: Literal[1, 2] = 2
    sizeMm: float | None = Field(default=None, gt=0)
    minFeatureMm: float | None = Field(default=None, gt=0)


class StaticBody(_Strict):
    stepBase64: str = Field(min_length=8)
    material: MaterialIn
    supports: list[RegionIn] = Field(min_length=1, max_length=32)
    loads: list[LoadIn] = Field(min_length=1, max_length=32)
    mesh: MeshIn = MeshIn()
    expectedMaxExtentMm: float | None = Field(default=None, gt=0, description="catches a wrong-units STEP file")


class ObjectiveIn(_Strict):
    objective: Literal["minimizeCompliance", "minimizeMass"]


class ConstraintIn(_Strict):
    constraint: Literal["volumeFraction", "complianceRatio", "maxDisplacement", "maxStress"]
    value: float = Field(gt=0)
    unit: str | None = None


class ConfigIn(_Strict):
    maxIterations: int = Field(default=40, ge=1, le=200)
    targetVolumeFraction: float | None = Field(default=None, gt=0, le=1)
    minimumFeatureSize: float | None = Field(default=None, gt=0)
    unit: Literal["m", "cm", "mm"] = "mm"


class TopologyBody(StaticBody):
    objective: ObjectiveIn
    constraints: list[ConstraintIn] = Field(min_length=1, max_length=8)
    config: ConfigIn = ConfigIn()


def _decode_step(text: str) -> bytes:
    limit = int(settings.FEA_MAX_STEP_BYTES)
    if len(text) > limit * 4 // 3 + 8:
        raise HTTPException(status_code=413, detail=f"The STEP file is larger than {limit // (1024 * 1024)} MB.")
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as error:
        raise HTTPException(status_code=422, detail="stepBase64 is not valid base64.") from error
    if b"ISO-10303-21" not in data[:4096].upper():
        raise HTTPException(status_code=422, detail="The file is not an ISO-10303-21 STEP file.")
    return data


_availability_cache: dict[str, Any] = {"at": 0.0, "value": None}


def _availability() -> dict[str, Any]:
    if time.time() - _availability_cache["at"] > 60 or _availability_cache["value"] is None:
        _availability_cache.update(at=time.time(), value=service.availability())
    return _availability_cache["value"]


def build_router(*, limiter, registry: JobRegistry | None = None) -> APIRouter:
    router = APIRouter(prefix="/fea", tags=["fea"])
    rate = settings.RATE_LIMIT_FEA
    jobs = registry or JobRegistry(
        max_concurrent=settings.FEA_MAX_CONCURRENT, max_active_per_owner=settings.FEA_MAX_ACTIVE_PER_USER,
        job_max_seconds=settings.FEA_JOB_MAX_SECONDS, ttl_seconds=settings.FEA_JOB_TTL_SECONDS)
    router.registry = jobs  # type: ignore[attr-defined]  (tests reach in to inspect jobs)

    def owner(wallet: dict) -> str:
        return str(wallet["wallet_address"])

    def require_tools() -> None:
        status = _availability()
        if not status["available"]:
            raise HTTPException(status_code=503, detail=f"Analysis tools are not installed on this server: {', '.join(status['missing'])}.")

    @router.get("/status")
    @limiter.limit(rate)
    async def status(request: Request, wallet: Wallet):
        return await run_in_threadpool(_availability)

    async def submit(kind: str, wallet: dict, body: StaticBody, runner) -> dict:
        require_tools()
        step = _decode_step(body.stepBase64)
        payload = body.model_dump(exclude_none=True)
        payload.pop("stepBase64", None)

        def work(token, progress):
            return runner(step, payload, cancel=token, progress=progress, solve_timeout_s=float(settings.FEA_SOLVE_TIMEOUT_SECONDS))

        try:
            job = jobs.submit(owner(wallet), kind, work)
        except JobLimit as error:
            raise HTTPException(status_code=429, detail=str(error)) from error
        return {"jobId": job.id, "status": job.status}

    @router.post("/static", status_code=202)
    @limiter.limit(rate)
    async def static_route(request: Request, body: StaticBody, wallet: Wallet):
        return await submit("static", wallet, body, service.run_static)

    @router.post("/topology", status_code=202)
    @limiter.limit(rate)
    async def topology_route(request: Request, body: TopologyBody, wallet: Wallet):
        # validate the formulation now so a typo fails at once, not after the queue
        try:
            from fea import topology
            topology.validate_formulation(body.model_dump(exclude_none=True))
        except FEAInputError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return await submit("topology", wallet, body, service.run_topology)

    @router.get("/jobs")
    @limiter.limit(rate)
    async def list_jobs(request: Request, wallet: Wallet):
        return {"jobs": [j.public(with_result=False) for j in jobs.list_for(owner(wallet))]}

    @router.get("/jobs/{job_id}")
    @limiter.limit(rate)
    async def get_job(request: Request, job_id: str, wallet: Wallet):
        job = jobs.get(job_id, owner(wallet))
        if job is None:
            raise HTTPException(status_code=404, detail="No such analysis (it may have expired).")
        return job.public()

    @router.post("/jobs/{job_id}/cancel")
    @limiter.limit(rate)
    async def cancel_job(request: Request, job_id: str, wallet: Wallet):
        job = jobs.cancel(job_id, owner(wallet))
        if job is None:
            raise HTTPException(status_code=404, detail="No such analysis (it may have expired).")
        return job.public(with_result=False)

    return router
