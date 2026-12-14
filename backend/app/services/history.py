"""会话历史落库：把 SSE 帧录成 runs / events / messages，并提供查询。

分工：
- `RunRecorder` 挂在 /api/chat 的 SSE 生成器上，逐帧观察，**绝不抛错打断对话**。
- 查询函数给 /api/sessions 用：会话列表、会话详情（轮次 + 工具/模型调用）、单轮事件。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from ..db import Database
from ..errors import ApiError

MAX_PAYLOAD_BYTES = 64 * 1024

# 落库前统一脱敏：key、token、数据库口令都不能进历史
_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"sk-[A-Za-z0-9_-]{6,}"), "sk-***"),
    (re.compile(r"(PI_API_KEY\s*[=:]\s*)\S+"), r"\1***"),
    (re.compile(r"((?:postgres(?:ql)?|mysql|redis)://[^:\s/]+:)[^@\s]+(@)"), r"\1***\2"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._-]{12,}"), r"\1***"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "***"),
]


def redact(value: Any) -> Any:
    """递归脱敏字符串，其余类型原样返回。"""
    if isinstance(value, str):
        out = value
        for pattern, repl in _REDACTIONS:
            out = pattern.sub(repl, out)
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    return value


def _payload(data: Any) -> str:
    text = json.dumps(redact(data), ensure_ascii=False, default=str)
    if len(text.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        return json.dumps(
            {"truncated": True, "preview": text[: MAX_PAYLOAD_BYTES // 2]}, ensure_ascii=False
        )
    return text


class RunRecorder:
    """一轮问答的录制器。run_id 来自 run_started 帧，所以按需惰性建行。"""

    def __init__(
        self,
        db: Database,
        *,
        session_id: str,
        user_id: str,
        message: str,
        request_id: str | None,
        model_provider: str,
        model_id: str,
    ) -> None:
        self.db = db
        self.session_id = session_id
        self.user_id = user_id
        self.message = message
        self.request_id = request_id
        self.model_provider = model_provider
        self.model_id = model_id
        self.run_id: str | None = None
        self.seq = 0
        self.started = time.monotonic()
        self.error_code: str | None = None
        self.error_message: str | None = None
        self.usage: dict[str, Any] = {}
        self._user_seq: int | None = None
        self._call_rows: dict[str, tuple[int | None, Any]] = {}
        self.run_started_monotonic: float | None = None

    # ------------------------------------------------------------------ 内部
    async def _ensure_run(self) -> None:
        if self.run_id is None:
            return
        await self.db.execute(
            """insert into runs (id, session_id, request_id, model_provider, model_id)
               values (%s, %s, %s, %s, %s) on conflict (id) do nothing""",
            (self.run_id, self.session_id, self.request_id, self.model_provider, self.model_id),
        )

    async def _ensure_user_message(self) -> None:
        if self._user_seq is not None:
            return
        row = await self.db.fetchone(
            "select coalesce(max(seq), 0) as seq, count(*) as n from messages where session_id = %s",
            (self.session_id,),
        )
        seq = int((row or {}).get("seq") or 0) + 1
        await self.db.execute(
            "insert into messages (session_id, seq, role, content) values (%s, %s, 'user', %s)",
            (self.session_id, seq, redact(self.message)),
        )
        self._user_seq = seq
        if int((row or {}).get("n") or 0) == 0:
            first_line = (self.message.strip().splitlines() or [""])[0][:30]
            title = first_line or "新会话"
            await self.db.execute(
                "update sessions set title = %s, updated_at = now() where id = %s and title = '新会话'",
                (title, self.session_id),
            )

    async def _add_event(
        self, etype: str, name: str | None, status: str | None, duration_ms: int | None, data: Any
    ) -> int | None:
        if self.run_id is None:
            return None
        await self._ensure_run()
        self.seq += 1
        row = await self.db.fetchone(
            """insert into events (run_id, seq, type, name, status, duration_ms, payload)
               values (%s, %s, %s, %s, %s, %s, %s::jsonb)
               on conflict (run_id, seq) do nothing returning id""",
            (self.run_id, self.seq, etype, name, status, duration_ms, _payload(data)),
        )
        return int(row["id"]) if row else None

    # ------------------------------------------------------------------ 观察
    async def observe(self, event: str, data: dict[str, Any]) -> None:
        """逐帧调用；任何异常都吞掉并只打印，避免影响用户对话。"""
        try:
            await self._observe(event, data)
        except Exception as exc:  # noqa: BLE001 - 录制失败不能打断 SSE
            print(f"[history] 录制失败 event={event}: {exc}", flush=True)

    async def _observe(self, event: str, data: dict[str, Any]) -> None:
        if event == "run_started":
            self.run_id = str(data.get("runId") or "") or None
            self.run_started_monotonic = time.monotonic()
            await self._ensure_run()
            await self._ensure_user_message()
            return
        if event == "skill_invoked":
            skill = data.get("skill")
            if isinstance(skill, dict):
                name, description = skill.get("name"), skill.get("description")
            else:
                name, description = skill or data.get("name"), data.get("description")
            await self._add_event(
                "skill", str(name or "未知技能"), "ok", None,
                {"via": data.get("via"), "description": description},
            )
            return
        if event == "mcp_call_started":
            row_id = await self._add_event(
                "mcp_call",
                f"{data.get('server')}.{data.get('tool')}",
                "running",
                None,
                {"callId": data.get("callId"), "args": data.get("args")},
            )
            if data.get("callId"):
                self._call_rows[str(data["callId"])] = (row_id, data.get("args"))
            return
        if event == "mcp_call_finished":
            call_id = str(data.get("callId") or "")
            row_id, started_args = self._call_rows.pop(call_id, (None, None))
            payload = {
                "callId": call_id,
                "server": data.get("server"),
                "tool": data.get("tool"),
                "args": started_args,
                "output": data.get("outputText") or data.get("result"),
                "truncated": data.get("truncated"),
            }
            if row_id is not None:
                await self.db.execute(
                    """update events set status = %s, duration_ms = %s, payload = %s::jsonb
                        where id = %s""",
                    (
                        "error" if data.get("isError") else "ok",
                        data.get("durationMs"),
                        _payload(payload),
                        row_id,
                    ),
                )
            else:
                await self._add_event(
                    "mcp_call",
                    f"{data.get('server')}.{data.get('tool')}",
                    "error" if data.get("isError") else "ok",
                    data.get("durationMs"),
                    payload,
                )
            return
        if event == "assistant":
            extra = data.get("usage") or {}
            if extra.get("input") or extra.get("output"):
                self.usage = extra
            await self._add_event(
                "agent_call",
                (data.get("model") or {}).get("id") if isinstance(data.get("model"), dict) else None,
                "ok",
                data.get("durationMs"),
                {
                    "usage": extra,
                    "stopReason": data.get("stopReason"),
                    "responseId": data.get("responseId"),
                    "textPreview": (data.get("text") or "")[:400],
                },
            )
            return
        if event == "run_error":
            self.error_code = str(data.get("code") or "RUN_ERROR")
            self.error_message = str(redact(str(data.get("message") or "")))
            await self._add_event("error", self.error_code, "error", None, data)
            return
        if event == "final_answer":
            extra = data.get("usage") or {}
            if extra:
                self.usage = extra
            agent_ms = (
                int((time.monotonic() - self.run_started_monotonic) * 1000)
                if self.run_started_monotonic
                else None
            )
            await self._add_event(
                "agent_call",
                self.model_provider,
                "ok",
                agent_ms,
                {
                    "model": {"provider": self.model_provider, "id": self.model_id},
                    "usage": extra,
                    "stopReason": data.get("stopReason"),
                    "messageId": data.get("messageId"),
                    "truncated": data.get("truncated"),
                },
            )
            text = str(data.get("text") or "")
            row = await self.db.fetchone(
                "select coalesce(max(seq), 0) as seq from messages where session_id = %s",
                (self.session_id,),
            )
            seq = int((row or {}).get("seq") or 0) + 1
            await self.db.execute(
                "insert into messages (session_id, seq, role, content) values (%s, %s, 'assistant', %s)",
                (self.session_id, seq, redact(text)),
            )
            await self.db.execute(
                "update sessions set message_count = %s, updated_at = now() where id = %s",
                (seq, self.session_id),
            )
            return
        if event == "done":
            await self._finish(str(data.get("stopReason") or "stop"))
            return

    async def finish_if_open(self, stop_reason: str = "aborted") -> None:
        """断连/异常收尾：run 还没结束就补一个结束时间，避免详情里永远 running。"""
        if self.run_id is None:
            return
        try:
            row = await self.db.fetchone("select ended_at from runs where id = %s", (self.run_id,))
            if row is not None and row.get("ended_at") is None:
                await self._finish(stop_reason)
        except Exception as exc:  # noqa: BLE001
            print(f"[history] 收尾失败: {exc}", flush=True)

    async def _finish(self, stop_reason: str) -> None:
        if self.run_id is None:
            return
        duration_ms = int((time.monotonic() - self.started) * 1000)
        await self.db.execute(
            """update runs set ended_at = now(), stop_reason = %s, duration_ms = %s,
                      input_tokens = %s, output_tokens = %s, error_code = %s, error_message = %s
                where id = %s""",
            (
                stop_reason,
                duration_ms,
                int(self.usage.get("input") or 0),
                int(self.usage.get("output") or 0),
                self.error_code,
                self.error_message,
                self.run_id,
            ),
        )
        await self.db.execute("update sessions set updated_at = now() where id = %s", (self.session_id,))


# ---------------------------------------------------------------------- 查询
async def list_sessions(db: Database, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = await db.fetchall(
        """select s.id, s.title, s.created_at, s.updated_at, s.message_count,
                  coalesce(sum(r.input_tokens), 0) as input_tokens,
                  coalesce(sum(r.output_tokens), 0) as output_tokens,
                  count(r.id) as run_count
             from sessions s left join runs r on r.session_id = s.id
            where s.user_id = %s
            group by s.id
            order by s.updated_at desc
            limit %s""",
        (user_id, limit),
    )
    return [_session_row(r) for r in rows]


def _session_row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "sessionId": r["id"],
        "title": r["title"],
        "createdAt": r["created_at"].isoformat(),
        "updatedAt": r["updated_at"].isoformat(),
        "messageCount": int(r["message_count"] or 0),
        "runCount": int(r["run_count"] or 0),
        "tokens": {"input": int(r["input_tokens"] or 0), "output": int(r["output_tokens"] or 0)},
    }


async def load_session(db: Database, user_id: str, session_id: str) -> dict[str, Any]:
    """取会话并校验归属；不存在与不属于当前用户统一 404。"""
    row = await db.fetchone(
        "select id, title, created_at, updated_at, message_count from sessions where id = %s and user_id = %s",
        (session_id, user_id),
    )
    if not row:
        raise ApiError("SESSION_NOT_FOUND", f"会话不存在：{session_id}")
    return row


async def session_messages(db: Database, user_id: str, session_id: str) -> list[dict[str, Any]]:
    """只读消息列表：不碰注册表，避免一个 GET 顺手拉起 pi 进程。"""
    await load_session(db, user_id, session_id)
    rows = await db.fetchall(
        "select seq, role, content, created_at from messages where session_id = %s order by seq",
        (session_id,),
    )
    return [
        {"seq": r["seq"], "role": r["role"], "content": r["content"], "at": r["created_at"].isoformat()}
        for r in rows
    ]


async def session_detail(db: Database, user_id: str, session_id: str) -> dict[str, Any]:
    session = await load_session(db, user_id, session_id)
    messages = await db.fetchall(
        "select seq, role, content, created_at from messages where session_id = %s order by seq",
        (session_id,),
    )
    runs = await db.fetchall(
        """select id, request_id, started_at, ended_at, stop_reason, model_provider, model_id,
                  input_tokens, output_tokens, duration_ms, error_code, error_message
             from runs where session_id = %s order by started_at""",
        (session_id,),
    )
    events = await db.fetchall(
        """select e.run_id, e.seq, e.type, e.name, e.status, e.duration_ms, e.payload, e.created_at
             from events e join runs r on r.id = e.run_id
            where r.session_id = %s order by e.run_id, e.seq""",
        (session_id,),
    )
    by_run: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        by_run.setdefault(e["run_id"], []).append(
            {
                "seq": e["seq"],
                "type": e["type"],
                "name": e["name"],
                "status": e["status"],
                "durationMs": e["duration_ms"],
                "payload": e["payload"],
                "at": e["created_at"].isoformat(),
            }
        )
    return {
        "sessionId": session["id"],
        "title": session["title"],
        "createdAt": session["created_at"].isoformat(),
        "updatedAt": session["updated_at"].isoformat(),
        "messages": [
            {
                "seq": m["seq"],
                "role": m["role"],
                "content": m["content"],
                "at": m["created_at"].isoformat(),
            }
            for m in messages
        ],
        "runs": [
            {
                "runId": r["id"],
                "requestId": r["request_id"],
                "startedAt": r["started_at"].isoformat(),
                "endedAt": r["ended_at"].isoformat() if r["ended_at"] else None,
                "stopReason": r["stop_reason"],
                "model": {"provider": r["model_provider"], "id": r["model_id"]},
                "usage": {"input": r["input_tokens"], "output": r["output_tokens"]},
                "durationMs": r["duration_ms"],
                "error": (
                    {"code": r["error_code"], "message": r["error_message"]} if r["error_code"] else None
                ),
                "events": by_run.get(r["id"], []),
            }
            for r in runs
        ],
    }
