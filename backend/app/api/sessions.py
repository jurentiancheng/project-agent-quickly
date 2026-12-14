"""会话端点：创建 / 列表 / 详情（含工具与模型调用记录）/ 重置 / 删除。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from ..errors import ApiError
from ..schemas import SessionCreateRequest
from ..services import history
from .deps import optional_user

router = APIRouter(tags=["sessions"])

User = Annotated[dict[str, Any] | None, Depends(optional_user)]


def _uid(user: dict[str, Any] | None) -> str | None:
    return user["id"] if user else None


@router.post("/sessions", status_code=201)
async def create_session(payload: SessionCreateRequest, request: Request, user: User) -> JSONResponse:
    session = await request.app.state.registry.create(
        title=payload.title, client_id=payload.clientId, user_id=_uid(user)
    )
    return JSONResponse(status_code=201, content=session.to_public(detail=True))


@router.get("/sessions")
async def list_sessions(request: Request, user: User) -> dict[str, Any]:
    registry = request.app.state.registry
    db = request.app.state.db
    uid = _uid(user)
    if db is None or not uid:
        return {"items": registry.list_public()}
    rows = await history.list_sessions(db, uid)
    live = {s.id: s for s in registry.sessions.values()}
    for row in rows:
        session = live.get(row["sessionId"])
        row["live"] = session is not None
        row["status"] = session.status if session else "closed"
        row["model"] = session.model_info if session else None
    return {"items": rows, "authEnabled": True}


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, request: Request, user: User) -> dict[str, Any]:
    registry = request.app.state.registry
    db = request.app.state.db
    uid = _uid(user)
    if db is not None and uid:
        row = await history.load_session(db, uid, session_id)
        session = registry.sessions.get(session_id)
        if session is not None:
            return session.to_public(detail=True)
        return {
            "sessionId": row["id"],
            "title": row["title"],
            "status": "closed",
            "createdAt": row["created_at"].isoformat(),
            "lastActivityAt": row["updated_at"].isoformat(),
            "messageCount": row["message_count"],
            "live": False,
        }
    session = registry.get(session_id)
    return session.to_public(detail=True)


@router.get("/sessions/{session_id}/detail")
async def get_detail(session_id: str, request: Request, user: User) -> dict[str, Any]:
    db = request.app.state.db
    uid = _uid(user)
    if db is not None and uid:
        # 归属由 session_detail 的 user_id 过滤保证；不要用内存注册表校验——
        # 进程重启/空闲回收后会话只在库里，内存查不到会误报 404。
        return await history.session_detail(db, uid, session_id)
    # 单机模式没有历史库：用内存会话兜底，形状与库模式保持一致
    session = request.app.state.registry.get(session_id)
    return {
        "sessionId": session.id,
        "title": session.title,
        "createdAt": session.last_activity_at,
        "updatedAt": session.last_activity_at,
        "messages": [
            {"seq": i, "role": m["role"], "content": m["text"], "at": m["at"]}
            for i, m in enumerate(session.messages, start=1)
        ],
        "runs": [],
    }


@router.post("/sessions/{session_id}/reset")
async def reset_session(session_id: str, request: Request, user: User) -> dict[str, Any]:
    session = await request.app.state.registry.get_for_user(session_id, _uid(user))
    if session.busy:
        raise ApiError("SESSION_BUSY", "会话正在执行，请稍候或先中断")
    if session.proc is not None and session.proc.alive:
        await session.proc.send({"id": "reset-1", "type": "new_session"}, timeout=30)
    session.messages.clear()
    session.touch()
    db = request.app.state.db
    if db is not None and _uid(user):
        await db.execute("delete from messages where session_id = %s", (session_id,))
        await db.execute(
            "update sessions set message_count = 0, updated_at = now() where id = %s", (session_id,)
        )
    return {"sessionId": session.id, "status": session.status, "messageCount": 0}


@router.get("/sessions/{session_id}/messages")
async def get_messages(session_id: str, request: Request, user: User) -> dict[str, Any]:
    db = request.app.state.db
    uid = _uid(user)
    if db is not None and uid:
        # 库里有完整历史；走注册表会拿到空列表（恢复出来的会话不 hydrate 消息）
        return {"messages": await history.session_messages(db, uid, session_id)}
    session = await request.app.state.registry.get_for_user(session_id, uid)
    return {"messages": session.messages}


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str, request: Request, user: User) -> Response:
    await request.app.state.registry.delete(session_id, _uid(user))
    return Response(status_code=204)
