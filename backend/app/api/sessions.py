"""会话相关 REST 端点（规范 §4.2）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from ..schemas import SessionCreateRequest

router = APIRouter(tags=["sessions"])


@router.post("/sessions", status_code=201)
async def create_session(payload: SessionCreateRequest, request: Request) -> JSONResponse:
    registry = request.app.state.registry
    session = await registry.create(title=payload.title, client_id=payload.clientId)
    return JSONResponse(status_code=201, content=session.to_public(detail=True))


@router.get("/sessions")
async def list_sessions(request: Request) -> dict[str, Any]:
    return {"items": request.app.state.registry.list_public()}


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, request: Request) -> dict[str, Any]:
    session = request.app.state.registry.get(session_id)
    # 刷新 MCP 真实状态（3s 缓存，避免每次请求都 spawn 一次 pi mcp list）
    try:
        session.mcp_servers = await session._query_mcp()  # noqa: SLF001 - 同包内受控调用
    except Exception:  # noqa: BLE001 - 状态刷新失败不影响主流程
        pass
    return session.to_public(detail=True)


@router.post("/sessions/{session_id}/reset")
async def reset_session(session_id: str, request: Request) -> dict[str, Any]:
    session = request.app.state.registry.get(session_id)
    if session.busy:
        from ..errors import ApiError

        raise ApiError("SESSION_BUSY", "会话正在执行，请稍候或先中断")
    if session.proc is not None and session.proc.alive:
        await session.proc.send({"id": "reset-1", "type": "new_session"}, timeout=30)
    session.messages.clear()
    session.touch()
    return {"sessionId": session.id, "status": session.status, "messageCount": 0}


@router.get("/sessions/{session_id}/messages")
async def get_messages(session_id: str, request: Request) -> dict[str, Any]:
    session = request.app.state.registry.get(session_id)
    return {"messages": session.messages}


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str, request: Request) -> Response:
    await request.app.state.registry.delete(session_id)
    return Response(status_code=204)
