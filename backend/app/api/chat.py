"""问答端点：POST /api/chat 上跑 SSE（规范 §4.5 / §5）。

要点：
- 必须是 POST（要带 body，未来要带 Authorization）；
- 开流前能判定的错误用 HTTP 状态码（404/409），运行中出错用 run_error 事件；
- 反向代理下必须带 X-Accel-Buffering: no，否则整条流会被缓冲（风险 R10）；
- 客户端断开 → 向 Pi 发 abort 并结束（规范 P7 / §5.5）。
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from ..pi.session import RunEmitter
from ..schemas import ChatRequest
from ..services.history import RunRecorder
from .deps import optional_user

router = APIRouter(tags=["chat"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@router.post("/chat")
async def chat(
    payload: ChatRequest,
    request: Request,
    user: Annotated[dict[str, Any] | None, Depends(optional_user)],
) -> StreamingResponse:
    registry = request.app.state.registry
    uid = user["id"] if user else None
    # 重启/空闲回收后也会按需从库里恢复会话，并让 pi 续上原会话上下文
    session = await registry.get_for_user(payload.sessionId, uid)  # 404 SESSION_NOT_FOUND
    session.reserve_run()  # 409 SESSION_BUSY（原子占位）

    db = request.app.state.db
    recorder: RunRecorder | None = None
    if db is not None and uid:
        recorder = RunRecorder(
            db,
            session_id=session.id,
            user_id=uid,
            message=payload.message,
            request_id=payload.requestId,
            model_provider=session.settings.model_provider,
            model_id=session.settings.model_id,
        )

    emitter = RunEmitter("")

    async def event_stream() -> AsyncIterator[str]:
        gen = session.stream_prompt(payload.message, payload.requestId, reserved=True)
        try:
            async for event, data in gen:
                if event == "run_started" and data.get("runId"):
                    emitter.run_id = str(data["runId"])
                if recorder is not None:
                    await recorder.observe(event, data)
                if await request.is_disconnected():
                    await session.abort()
                    break
                yield emitter.frame(event, data)
        finally:
            await gen.aclose()
            if recorder is not None:
                await recorder.finish_if_open()
            if session.busy:
                # 端点异常/断连时兜底释放占位，避免会话永久 busy
                await session.abort()

    return StreamingResponse(event_stream(), media_type="text/event-stream; charset=utf-8", headers=SSE_HEADERS)
