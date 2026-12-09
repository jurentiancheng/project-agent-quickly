"""技能管理端点（规范 §4.3）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from ..schemas import SkillCreateRequest, SkillPatchRequest

router = APIRouter(tags=["skills"])


@router.get("/skills")
async def list_skills(request: Request) -> dict[str, Any]:
    skills_svc = request.app.state.skills_svc
    return {"items": skills_svc.list_items()}


@router.post("/skills", status_code=201)
async def create_skill(payload: SkillCreateRequest, request: Request) -> JSONResponse:
    skills_svc = request.app.state.skills_svc
    registry = request.app.state.registry
    item = skills_svc.create(
        name=payload.name,
        description=payload.description,
        body=payload.body,
        files=[f.model_dump() for f in payload.files],
    )
    applied, deferred = await registry.apply_config_change()
    return JSONResponse(status_code=201, content={"item": item, "appliedToSessions": applied, "deferredSessions": deferred})


@router.patch("/skills/{name}")
async def patch_skill(name: str, payload: SkillPatchRequest, request: Request) -> dict[str, Any]:
    skills_svc = request.app.state.skills_svc
    registry = request.app.state.registry
    item = skills_svc.set_enabled(name, payload.enabled)
    applied, deferred = await registry.apply_config_change()
    return {"item": item, "appliedToSessions": applied, "deferredSessions": deferred}


@router.delete("/skills/{name}", status_code=204)
async def delete_skill(name: str, request: Request) -> Response:
    skills_svc = request.app.state.skills_svc
    registry = request.app.state.registry
    skills_svc.delete(name)
    await registry.apply_config_change()
    return Response(status_code=204)
