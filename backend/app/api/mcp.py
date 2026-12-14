"""MCP Server 管理端点（规范 §4.4）。

列表状态**必须**来自 `pi mcp list --json` 的真实查询，不是本地配置里的乐观值。
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from ..schemas import McpServerCreateRequest, McpServerPatchRequest
from ..services.mcp import MASKED_SECRET
from .deps import optional_user, require_admin

router = APIRouter(tags=["mcp"])

# 读：登录即可（全局配置对所有用户可见，凭据另行打码）；写：仅管理员（stdio command 等于任意进程执行）
ReadUser = Annotated[dict[str, Any] | None, Depends(optional_user)]
Admin = Annotated[dict[str, Any] | None, Depends(require_admin)]


def _mask(item: dict[str, Any]) -> dict[str, Any]:
    """env / headers 的值是凭据，回显一律打码。"""
    for key in ("env", "headers"):
        value = item.get(key)
        if isinstance(value, dict) and value:
            item[key] = {k: MASKED_SECRET for k in value}
    return item


@router.get("/mcp/servers")
async def list_servers(request: Request, user: ReadUser) -> dict[str, Any]:
    state = request.app.state
    mcp_svc = state.mcp_svc
    probe = await mcp_svc.probe(state.settings.probe_agent_dir)
    items = [_mask(i) for i in mcp_svc.merge_state(mcp_svc.list_config(), probe)]
    return {"items": items, "errors": probe.get("errors") or [], "piNote": probe.get("note")}


@router.post("/mcp/servers", status_code=201)
async def create_server(payload: McpServerCreateRequest, request: Request, admin: Admin) -> JSONResponse:
    state = request.app.state
    body = payload.model_dump()
    item = state.mcp_svc.add(body)
    state.mcp_svc.sync_to(state.settings.probe_agent_dir)
    applied, deferred = await state.registry.apply_config_change()
    # 状态是异步连接的，这里回连接中的初值，前端应再 GET 一次
    item["state"] = "connecting" if item["enabled"] else "disabled"
    item["tools"] = []
    item["error"] = None
    return JSONResponse(
        status_code=201,
        content={"item": _mask(item), "appliedToSessions": applied, "deferredSessions": deferred},
    )


@router.patch("/mcp/servers/{name}")
async def patch_server(
    name: str, payload: McpServerPatchRequest, request: Request, admin: Admin
) -> dict[str, Any]:
    state = request.app.state
    item = state.mcp_svc.update(name, payload.model_dump(exclude_none=True))
    state.mcp_svc.sync_to(state.settings.probe_agent_dir)
    applied, deferred = await state.registry.apply_config_change()
    probe = await state.mcp_svc.probe(state.settings.probe_agent_dir, force=True)
    merged = state.mcp_svc.merge_state([item], probe)
    return {
        "item": _mask(merged[0]) if merged else _mask(item),
        "appliedToSessions": applied,
        "deferredSessions": deferred,
    }


@router.delete("/mcp/servers/{name}")
async def delete_server(name: str, request: Request, admin: Admin) -> Response:
    state = request.app.state
    state.mcp_svc.delete(name)
    state.mcp_svc.sync_to(state.settings.probe_agent_dir)
    await state.registry.apply_config_change()
    return Response(status_code=204)


@router.post("/mcp/servers/{name}/reconnect")
async def reconnect_server(name: str, request: Request) -> dict[str, Any]:
    """RPC 无 reconnect 命令：用「重启会话子进程」实现（规范 §4.4）。"""
    state = request.app.state
    state.mcp_svc._require(name)  # noqa: SLF001 - 不存在则 404
    applied, deferred = await state.registry.apply_config_change()
    probe = await state.mcp_svc.probe(state.settings.probe_agent_dir, force=True)
    items = state.mcp_svc.merge_state(state.mcp_svc.list_config(), probe)
    item = next((i for i in items if i["name"] == name), None)
    return {"item": item, "appliedToSessions": applied, "deferredSessions": deferred}
