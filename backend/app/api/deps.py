"""FastAPI 依赖：Authorization: Bearer 解析当前用户。

- 配了 PG_DSN（多用户模式）：缺令牌/令牌失效 → 401。
- 没配 PG_DSN（单机/测试模式）：返回 None，会话不带归属（历史与会话库同时关闭）。
"""
from __future__ import annotations

from typing import Any

from fastapi import Request

from ..errors import ApiError


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError("UNAUTHORIZED", "缺少访问令牌")
    return token.strip()


async def optional_user(request: Request) -> dict[str, Any] | None:
    auth = getattr(request.app.state, "auth", None)
    if auth is None:
        return None
    return await auth.resolve(bearer_token(request))


async def require_admin(request: Request) -> dict[str, Any] | None:
    """全局配置（MCP / 技能）写入口：单机模式放行，多用户模式只放管理员。

    MCP 的 stdio 配置带 command，写进去等于让后端起任意进程，所以不能只要求登录。
    """
    user = await optional_user(request)
    if user is None:
        return None
    if not request.app.state.settings.is_admin(user.get("username")):
        raise ApiError("FORBIDDEN", "仅管理员可修改全局 MCP / 技能配置")
    return user
