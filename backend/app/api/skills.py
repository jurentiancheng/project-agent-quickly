"""技能管理端点（规范 §4.3）。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from ..schemas import SkillCreateRequest, SkillPatchRequest
from .deps import optional_user, require_admin

router = APIRouter(tags=["skills"])

# 技能的 body 里可以含脚本，等同于后端执行能力：读登录可见，写仅管理员
ReadUser = Annotated[dict[str, Any] | None, Depends(optional_user)]
Admin = Annotated[dict[str, Any] | None, Depends(require_admin)]


@router.get("/skills")
async def list_skills(request: Request, user: ReadUser) -> dict[str, Any]:
    skills_svc = request.app.state.skills_svc
    return {"items": skills_svc.list_items()}


@router.post("/skills", status_code=201)
async def create_skill(payload: SkillCreateRequest, request: Request, admin: Admin) -> JSONResponse:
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
async def patch_skill(
    name: str, payload: SkillPatchRequest, request: Request, admin: Admin
) -> dict[str, Any]:
    skills_svc = request.app.state.skills_svc
    registry = request.app.state.registry
    item = skills_svc.set_enabled(name, payload.enabled)
    applied, deferred = await registry.apply_config_change()
    return {"item": item, "appliedToSessions": applied, "deferredSessions": deferred}


@router.delete("/skills/{name}", status_code=204)
async def delete_skill(name: str, request: Request, admin: Admin) -> Response:
    skills_svc = request.app.state.skills_svc
    registry = request.app.state.registry
    skills_svc.delete(name)
    await registry.apply_config_change()
    return Response(status_code=204)
