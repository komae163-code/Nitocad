"""
HTTP routes for a vehicle part in the studio. See vehicle_chat.py (planning) and vehicle_views.py (what is shown).

  GET /chats/{chat_id}/parts/{part_id}/vehicle            sizes, groups, design checks   (free)
  GET /chats/{chat_id}/parts/{part_id}/vehicle/exploded   viewer JSON for exploded.html   (free, needs the CAD kernel)
  GET /chats/{chat_id}/parts/{part_id}/vehicle/package    the zipped package             (only after Generate)
  GET /chats/{chat_id}/parts/{part_id}/explode-mesh       the real parts, each with its own triangles and pull
                                                          distance, for the studio's Explode slider (any assembly)

Same sign-in as the chat routes. Nothing here spends credits: the package is served only for a part whose files
Generate has already unlocked. A built package is kept for a few minutes (package_cache.py), so pressing download
twice does not build it twice. The payment check always runs first; the cache never decides who may download.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

import chat_store
import db
import explode_mesh
import package_cache
import vehicle_build as VB
import vehicle_chat
import vehicle_views as VV
import wallet_auth
from config import settings
from logging_config import get_logger

logger = get_logger(__name__)
Wallet = Annotated[dict, Depends(wallet_auth.get_current_wallet)]

_FETCH_EXTERNAL = True            # the package includes parts fetched from outside libraries (licence-gated, see vehicle_build)
_package_cache: package_cache.PackageCache | None = None


def package_cache_instance() -> package_cache.PackageCache:
    """Built vehicle packages, kept briefly so a repeat download does not rebuild them (package_cache.py)."""
    global _package_cache
    if _package_cache is None:
        _package_cache = package_cache.PackageCache(settings.VEHICLE_PACKAGE_CACHE_TTL_S,
                                                    settings.VEHICLE_PACKAGE_CACHE_MAX_ITEMS)
    return _package_cache


_explode_cache: dict[Any, dict[str, Any]] = {}


def _explode_mesh(spec: dict[str, Any], parts: list[dict[str, Any]], group: str | None = None, by: str | None = None) -> dict[str, Any]:
    """Tessellate each part, then work out the pull. A vehicle brings its own directions and fixed part."""
    import vehicle_spec as VS
    try:
        meshes, notes = explode_mesh.kernel_part_meshes(parts)
    except ImportError:
        return {"ok": False, "errors": ["The exploded view needs the CAD kernel, which is not available on this server."]}
    dirs: dict[str, Any] = {}
    fixed = None
    contact: list[Any] = []
    v = vehicle_chat.vehicle_of(spec)
    boxes = explode_mesh._boxes(meshes) if meshes else {}
    if v is not None and boxes:
        try:
            ex = VS.expand_vehicle(v, None, None, None)
        except Exception:  # noqa: BLE001 - the plan can no longer be read: fall back to name-based directions
            ex = {"ok": False}
        if ex.get("ok"):
            settings_ = ex.get("explode") or {}
            dirs = {k: d for k, d in (settings_.get("directions") or {}).items() if k in boxes}
            contact = list(settings_.get("intended_contact", []))
            fixed = next((f for f in (ex.get("fixed") or {}).values() if f in boxes), None)
    if boxes:
        lo = [min(b["min"][i] for b in boxes.values()) for i in range(3)]
        hi = [max(b["max"][i] for b in boxes.values()) for i in range(3)]
        ref = tuple((lo[i] + hi[i]) / 2 for i in range(3))
        for n, b in boxes.items():            # a part with no set direction gets one from its name and side
            if n not in dirs:
                d = VV.default_direction(n, tuple((b["min"][i] + b["max"][i]) / 2 for i in range(3)), ref)
                if d is not None:
                    dirs[n] = d
    plan = None
    scales = None
    sequence = None
    if v is None:
        # A coupled assembly knows how it goes together, so it comes apart the same way: each part off the face or
        # axis it was mated on, following the part it sits on. Anything else keeps the radial and name-based pull.
        import coupling
        try:
            plan = coupling.explode_plan(parts, group=group, by=by)
        except ValueError as exc:
            return {"ok": False, "errors": [str(exc)]}
        if plan is not None:
            dirs, fixed, scales, sequence = plan["directions"], plan["fixed"], plan["scales"], plan["sequence"]
            contact = []                       # mated parts must come apart, so none is allowed to stay overlapping
    out = explode_mesh.build(meshes, directions=dirs, fixed=fixed, intended_contact=contact, scales=scales, sequence=sequence)
    if out.get("ok"):
        explode_mesh.attach_materials(out, parts)
    if out.get("ok") and plan is not None:
        out["base"] = plan["fixed"]
        out["tree"] = plan["tree"]            # {part: the part it is mated to}, for a component tree and subassembly picking
        out["subassemblies"] = plan["subassemblies"]     # {path: {parts, parent, children}}
        out["joints"] = plan["joints"]        # {part: {type, value, limits, axis_vector}} for the parts meant to move
        out["group"] = group
        out["by"] = plan["by"]
    if out.get("ok") and notes:
        out["warnings"] = list(out.get("warnings") or []) + notes
    return out


def _uid(wallet: dict) -> str:
    return wallet["wallet_address"].lower()


def _vehicle_part(uid: str, chat_id: str, part_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    part = chat_store.get_part(uid, chat_id, part_id)
    if part is None:
        raise HTTPException(status_code=404, detail="Part not found")
    v = vehicle_chat.vehicle_of(part["spec"])
    if v is None:
        raise HTTPException(status_code=422, detail="This part is not a vehicle.")
    return part, v


def build_router(*, limiter: Any = None) -> APIRouter:
    router = APIRouter(tags=["vehicles"])

    @router.get("/chats/{chat_id}/parts/{part_id}/vehicle")
    async def vehicle_summary(chat_id: str, part_id: str, wallet: Wallet):
        _part, v = await run_in_threadpool(_vehicle_part, _uid(wallet), chat_id, part_id)
        out = await run_in_threadpool(VV.summary, v)
        if not out["ok"]:
            raise HTTPException(status_code=422, detail="This vehicle's plan could not be read: " + "; ".join(out["errors"][:2]))
        return out

    @router.get("/chats/{chat_id}/parts/{part_id}/vehicle/exploded")
    async def vehicle_exploded(chat_id: str, part_id: str, wallet: Wallet, group: str | None = None):
        part, v = await run_in_threadpool(_vehicle_part, _uid(wallet), chat_id, part_id)
        bbox = VB.kernel_bbox_fn()
        if bbox is None:
            raise HTTPException(status_code=503, detail="The exploded view needs the CAD kernel, which is not available on this server.")
        parts = (part["spec"].get("parameters") or {}).get("parts") or []
        out = await run_in_threadpool(VV.exploded, v, parts, bbox, group=group)
        if not out["ok"]:
            raise HTTPException(status_code=422, detail="; ".join(out["errors"][:2]))
        return out

    @router.get("/chats/{chat_id}/parts/{part_id}/explode-mesh")
    async def explode_mesh_route(chat_id: str, part_id: str, wallet: Wallet, group: str | None = None, by: str | None = None):
        """Per-part geometry for the Explode slider. 422 when the part is not a placed list of parts (the studio then
        falls back to cutting the preview mesh). Free."""
        part = await run_in_threadpool(chat_store.get_part, _uid(wallet), chat_id, part_id)
        if part is None:
            raise HTTPException(status_code=404, detail="Part not found")
        spec = part["spec"] or {}
        params = (spec.get("parameters") or {}) if spec.get("part_type") == "assembly" else {}
        parts = params.get("parts")
        if not (isinstance(parts, list) and parts and all(isinstance(p, dict) and p.get("position") is not None for p in parts)):
            parts = params.get("placed")          # an assembly built by the interface (mated) route keeps its placed parts here
        if not isinstance(parts, list) or len(parts) < 2 or not all(isinstance(p, dict) and p.get("position") is not None for p in parts):
            raise HTTPException(status_code=422, detail="This part is not a placed list of parts.")
        key = (part_id, group, by, hash(repr(parts)))
        hit = _explode_cache.get(key)
        if hit is not None:
            return hit
        out = await run_in_threadpool(_explode_mesh, spec, parts, group, by)
        if not out.get("ok"):
            raise HTTPException(status_code=422, detail="; ".join(out.get("errors") or ["could not build the exploded view"]))
        if len(_explode_cache) >= 8:
            _explode_cache.pop(next(iter(_explode_cache)))
        _explode_cache[key] = out
        return out

    @router.get("/chats/{chat_id}/parts/{part_id}/ports")
    async def part_ports(chat_id: str, part_id: str, wallet: Wallet):
        """Connection points of every part of a placed assembly, in assembly coordinates: top, bottom, front, back,
        left, right and axis, from each part's real bounding box (ports.py). What a "port" mate refers to. Free."""
        part = await run_in_threadpool(chat_store.get_part, _uid(wallet), chat_id, part_id)
        if part is None:
            raise HTTPException(status_code=404, detail="Part not found")
        spec = part["spec"] or {}
        params = (spec.get("parameters") or {}) if spec.get("part_type") == "assembly" else {}
        parts = params.get("parts")
        if not (isinstance(parts, list) and parts and all(isinstance(p, dict) and p.get("position") is not None for p in parts)):
            parts = params.get("placed")
        if not isinstance(parts, list) or not parts or not all(isinstance(p, dict) and p.get("position") is not None for p in parts):
            raise HTTPException(status_code=422, detail="This part is not a placed list of parts.")

        def build() -> dict[str, Any]:
            try:
                import assembly
            except ImportError:
                raise HTTPException(status_code=503, detail="Ports need the CAD kernel, which is not available on this server.")
            import ports as PT
            return {"ok": True, "ports": PT.world_ports(parts, assembly._template_bbox)}

        return await run_in_threadpool(build)

    def _package(v: dict[str, Any]) -> tuple[Path, Path]:
        work = Path(tempfile.mkdtemp(prefix="nito_pkg_"))
        try:
            res = VV.build_package(v, work, bbox_fn=VB.kernel_bbox_fn(), export_fn=VB.kernel_export_fn(),
                                   fetch=_FETCH_EXTERNAL)
        except Exception:
            shutil.rmtree(work, ignore_errors=True)
            raise
        if not res["ok"]:
            shutil.rmtree(work, ignore_errors=True)
            raise HTTPException(status_code=422, detail="; ".join(res["errors"][:2]) or "The package could not be built.")
        return work, Path(res["zip"])

    def _zip_bytes(v: dict[str, Any]) -> tuple[bytes, str]:
        """Build the package, read the zip into memory and remove the scratch folder at once."""
        work, zpath = _package(v)
        try:
            return zpath.read_bytes(), zpath.name
        finally:
            shutil.rmtree(work, ignore_errors=True)

    async def _serve_package(chat_id: str, part_id: str, wallet: dict):
        uid = _uid(wallet)
        part, v = await run_in_threadpool(_vehicle_part, uid, chat_id, part_id)
        job = await run_in_threadpool(db.get_job, part.get("job_id")) if part.get("job_id") else None
        if not job or (job.get("user_id") or "").lower() != uid:
            raise HTTPException(status_code=404, detail="Part not found")
        if db.is_job_locked(job):
            raise HTTPException(status_code=402, detail="Press Generate to unlock the package for this version.")
        data, name, _from_cache = await run_in_threadpool(
            package_cache.get_package, package_cache_instance(), v, _FETCH_EXTERNAL, lambda: _zip_bytes(v))
        return Response(content=data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    if limiter is not None:
        @router.get("/chats/{chat_id}/parts/{part_id}/vehicle/package")
        @limiter.limit(settings.RATE_LIMIT_GENERATE)
        async def vehicle_package(request: Request, chat_id: str, part_id: str, wallet: Wallet):
            return await _serve_package(chat_id, part_id, wallet)
    else:
        @router.get("/chats/{chat_id}/parts/{part_id}/vehicle/package")
        async def vehicle_package(chat_id: str, part_id: str, wallet: Wallet):
            return await _serve_package(chat_id, part_id, wallet)

    return router
