"""
HTTP routes for the shipping-crate study (the shipping/ package).
Included from web_app.py with

    app.include_router(shipping_api.build_router(limiter=limiter))

Signed-in accounts only, rate limited, no credit charged. The study itself is milliseconds to a second or two of arithmetic.

  GET  /shipping/assumptions   the crate rules, the gauge table and the default price grid (so a client can show them)
  POST /shipping/study         the study, from a machine's three dimensions or from a file (.stl, .obj, .step/.stp, .iges/.igs, .brep)

A STEP, IGES or BREP file is converted by the existing sandboxed worker (file_import.process_cad). Units: sizes in millimetres unless
`unit` says otherwise ("auto" infers mm, m or inches and always says what it decided); mass in kilograms; money in the grid's currency.
"""
# (no `from __future__ import annotations`: slowapi's wrapper breaks FastAPI's annotation lookup for `wallet`)

import base64
import binascii
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

import wallet_auth
from config import settings
from shipping import footprint as fp
from shipping import gauges as gz
from shipping.assumptions import ASSUMPTIONS
from shipping.meshio import MeshError, load_vertices
from shipping.study import study, to_dict

Wallet = Annotated[dict, Depends(wallet_auth.get_current_wallet)]
_CAD_EXTS = {"step", "stp", "iges", "igs", "brep"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DimensionsSource(_Strict):
    kind: Literal["dimensions"]
    lengthMm: float = Field(gt=0, le=1e7)
    widthMm: float = Field(gt=0, le=1e7)
    heightMm: float = Field(gt=0, le=1e7)


class FileSource(_Strict):
    kind: Literal["file"]
    filename: str = Field(min_length=3, max_length=200)
    fileBase64: str = Field(min_length=8)


class StudyBody(_Strict):
    source: DimensionsSource | FileSource = Field(discriminator="kind")
    massKg: float = Field(gt=0, le=1e6)
    up: Literal["x", "y", "z"] = "z"
    unit: Literal["auto", "mm", "m", "in"] = "auto"
    mode: Literal["maritime", "route"] = "maritime"
    forbidLying: bool = False
    grid: dict[str, Any] | None = Field(default=None, description="price and gauge overrides, see shipping.gauges.grid_with_overrides")


def _decode(text: str, limit: int) -> bytes:
    if len(text) > limit * 4 // 3 + 8:
        raise HTTPException(status_code=413, detail=f"The file is larger than {limit // (1024 * 1024)} MB.")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as error:
        raise HTTPException(status_code=422, detail="fileBase64 is not valid base64.") from error


def _run_study(poses: fp.PosesResult, body: StudyBody, grid: gz.Grid, source_note: str) -> dict:
    result = to_dict(study(poses.poses, body.massKg, forbid_lying=body.forbidLying, mode=body.mode, grid=grid))
    result["unit"] = {"unit": poses.unit.unit, "plausible": poses.unit.plausible, "note": poses.unit.note}
    result["footprintAreaGainPct"] = round(poses.area_gain_pct, 1)
    result["source"] = source_note
    return result


def build_router(*, limiter) -> APIRouter:
    router = APIRouter(prefix="/shipping", tags=["shipping"])
    rate = settings.RATE_LIMIT_SHIPPING

    @router.get("/assumptions")
    @limiter.limit(rate)
    async def assumptions(request: Request, wallet: Wallet):
        g = gz.DEFAULT_GRID
        return {
            "assumptions": list(ASSUMPTIONS),
            "gauges": [{"id": x.id, "label": x.label, "mode": x.mode, "maxLengthMm": x.max_length_mm, "maxWidthMm": x.max_width_mm,
                        "maxHeightMm": x.max_height_mm, "doorWidthMm": x.door_width_mm, "doorHeightMm": x.door_height_mm,
                        "maxPayloadKg": x.max_payload_kg} for x in g.gauges],
            "tariffs": {k: {"thresholdEur": t.threshold_eur, "leadTimeDays": t.lead_time_days, "volumeEurPerM3": t.volume_eur_per_m3}
                        for k, t in g.tariffs.items()},
            "oversize": {"thresholdEur": g.oversize.threshold_eur, "leadTimeDays": g.oversize.lead_time_days},
            "convoy": {"thresholdEur": g.convoy.threshold_eur, "leadTimeDays": g.convoy.lead_time_days},
            "rates": {"volumeEurPerM3": g.volume_eur_per_m3, "cratePanelEurPerM2": g.crate_panel_eur_per_m2,
                      "crateWoodEurPerM3": g.crate_wood_eur_per_m3, "crateFixedEur": g.crate_fixed_eur,
                      "splitEngineeringEur": g.split_engineering_eur, "splitExtraDays": g.split_extra_days,
                      "convoyWidthThresholdMm": g.convoy_width_threshold_mm},
            "currency": g.currency,
            "note": "The price grid and lead times are indicative (French road and sea freight, euros). Send your own through `grid` on the study.",
        }

    @router.post("/study")
    @limiter.limit(rate)
    async def run(request: Request, body: StudyBody, wallet: Wallet):
        try:
            grid = gz.grid_with_overrides(body.grid)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        src = body.source
        try:
            if isinstance(src, DimensionsSource):
                poses = fp.poses_from_dimensions(src.lengthMm, src.widthMm, src.heightMm, body.unit if body.unit != "auto" else "mm")
                note = "dimensions"
            else:
                data = _decode(src.fileBase64, int(settings.SHIPPING_MAX_FILE_BYTES))
                ext = src.filename.rsplit(".", 1)[-1].lower() if "." in src.filename else ""
                unit = body.unit
                if ext in _CAD_EXTS:
                    import file_import as fim                      # the existing sandboxed OpenCascade worker
                    fmt = fim.format_of(src.filename)
                    if not fim.sniff_cad(fmt, data[:4096]):
                        raise fim.UnsupportedUpload(f"This does not look like a real {fmt.upper()} file (its contents do not match the extension).")
                    cad = await fim.process_cad(data, fmt, [], ["stl"])
                    points = await run_in_threadpool(load_vertices, cad["stl"], "converted.stl")
                    unit = "mm" if unit == "auto" else unit        # B-rep files are converted to millimetres
                    note = f"{fmt} file converted to a mesh"
                else:
                    points = await run_in_threadpool(load_vertices, data, src.filename)
                    note = f"{ext} mesh"
                poses = await run_in_threadpool(fp.build_poses, points, body.up, unit)
        except (MeshError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        try:
            return await run_in_threadpool(_run_study, poses, body, grid, note)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return router
