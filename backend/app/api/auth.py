"""账号端点：注册 / 登录 / 当前用户 / 退出。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from ..api.deps import bearer_token, optional_user
from ..errors import ApiError
from ..schemas import LoginRequest, RegisterRequest

router = APIRouter(tags=["auth"])


def _svc(request):
    svc = getattr(request.app.state, "auth", None)
    if svc is None:
        raise ApiError("AUTH_DISABLED", "当前部署未配置 PG_DSN，账号体系未启用")
    return svc


@router.post("/auth/register", status_code=201)
async def register(payload: RegisterRequest, request: Request) -> dict[str, Any]:
    return await _svc(request).register(
        payload.username, payload.password, payload.displayName or ""
    )


@router.post("/auth/login")
async def login(payload: LoginRequest, request: Request) -> dict[str, Any]:
    return await _svc(request).login(payload.username, payload.password)


@router.get("/auth/me")
async def me(user: Annotated[dict[str, Any] | None, Depends(optional_user)]) -> dict[str, Any]:
    if user is None:
        raise ApiError("UNAUTHORIZED", "当前部署未启用账号体系")
    return {"user": user}


@router.post("/auth/logout", status_code=204)
async def logout(
    request: Request, token: Annotated[str, Depends(bearer_token)]
) -> None:
    await _svc(request).logout(token)
