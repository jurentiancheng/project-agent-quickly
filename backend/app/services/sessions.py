"""会话注册表：创建 / 查询 / 删除 / 配置变更重启 / 空闲回收。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from ..config import Settings
from ..errors import ApiError
from ..pi.session import AgentSession, new_session_id
from .history import load_session
from .mcp import McpService
from .skills import SkillService


class SessionRegistry:
    def __init__(
        self,
        settings: Settings,
        skills_svc: SkillService,
        mcp_svc: McpService,
        db: object | None = None,
    ) -> None:
        self.settings = settings
        self.skills_svc = skills_svc
        self.mcp_svc = mcp_svc
        self.db = db
        self.sessions: dict[str, AgentSession] = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ 驱动选择
    def driver_mode(self) -> str:
        """auto 先按 live 起；起不来由 AgentSession 自己降级到 mock。"""
        return "mock" if self.settings.driver == "mock" else "live"

    # -------------------------------------------------------------------- 创建
    async def create(
        self,
        title: str | None = None,
        client_id: str | None = None,
        user_id: str | None = None,
    ) -> AgentSession:
        async with self._lock:
            sid = new_session_id()
            while sid in self.sessions:
                sid = new_session_id()
            session = AgentSession(
                sid,
                self.settings,
                self.skills_svc,
                self.mcp_svc,
                title=title,
                driver=self.driver_mode(),
                client_id=client_id,
                user_id=user_id,
            )
            self.sessions[sid] = session
        try:
            await session.start()
        except Exception:
            self.sessions.pop(sid, None)
            raise
        if self.db is not None and user_id:
            await self.db.execute(  # type: ignore[attr-defined]
                "insert into sessions (id, user_id, title) values (%s, %s, %s) on conflict (id) do nothing",
                (sid, user_id, title or "新会话"),
            )
        return session

    # -------------------------------------------------------------------- 查询
    def get(self, session_id: str, user_id: str | None = None) -> AgentSession:
        session = self.sessions.get(session_id)
        if session is None:
            raise ApiError("SESSION_NOT_FOUND", f"会话不存在：{session_id}")
        if user_id and session.user_id and session.user_id != user_id:
            # 越权与不存在同码，不泄露会话是否存在
            raise ApiError("SESSION_NOT_FOUND", f"会话不存在：{session_id}")
        return session

    async def get_for_user(self, session_id: str, user_id: str | None) -> AgentSession:
        """取会话；进程里没有（重启/空闲回收）就从库里恢复，并让 pi 续上原会话。"""
        session = self.sessions.get(session_id)
        if session is not None:
            return self.get(session_id, user_id)
        if self.db is None or not user_id:
            raise ApiError("SESSION_NOT_FOUND", f"会话不存在：{session_id}")
        row = await load_session(self.db, user_id, session_id)  # type: ignore[arg-type]
        async with self._lock:
            session = AgentSession(
                session_id,
                self.settings,
                self.skills_svc,
                self.mcp_svc,
                title=row["title"],
                driver=self.driver_mode(),
                user_id=user_id,
                resumed=True,
            )
            self.sessions[session_id] = session
        try:
            await session.start()
        except Exception:
            self.sessions.pop(session_id, None)
            raise
        return session

    def list_public(self) -> list[dict[str, Any]]:
        return [s.to_public(detail=True) for s in self.sessions.values()]

    # -------------------------------------------------------------------- 删除
    async def delete(self, session_id: str, user_id: str | None = None) -> None:
        session = self.sessions.get(session_id)
        if session is not None:
            self.get(session_id, user_id)
            self.sessions.pop(session_id, None)
            await session.close()
        elif self.db is not None and user_id:
            await load_session(self.db, user_id, session_id)  # type: ignore[arg-type]
        else:
            raise ApiError("SESSION_NOT_FOUND", f"会话不存在：{session_id}")
        if self.db is not None:
            await self.db.execute("delete from sessions where id = %s", (session_id,))  # type: ignore[attr-defined]

    async def close_all(self) -> None:
        for session in list(self.sessions.values()):
            try:
                await session.close()
            except Exception:  # noqa: BLE001 - 关闭阶段尽量不抛
                pass
        self.sessions.clear()

    # ------------------------------------------------------------ 配置变更热生效
    async def apply_config_change(self) -> tuple[list[str], list[str]]:
        """技能/MCP 变更后：空闲会话就地重启，busy 会话打 pendingRestart（规范 R5）。"""
        applied: list[str] = []
        deferred: list[str] = []
        for session in list(self.sessions.values()):
            if session.busy:
                session.pending_restart = True
                deferred.append(session.id)
                continue
            try:
                await session.restart()
                applied.append(session.id)
            except ApiError:
                deferred.append(session.id)
        return applied, deferred

    # -------------------------------------------------------------------- 回收
    async def reap_idle(self) -> list[str]:
        idle_limit = self.settings.idle_timeout_sec
        if idle_limit <= 0:
            return []
        now = time.monotonic()
        closed: list[str] = []
        for session in list(self.sessions.values()):
            if session.busy:
                continue
            if now - session.last_activity >= idle_limit:
                self.sessions.pop(session.id, None)
                await session.close()
                closed.append(session.id)
        return closed

    def stats(self) -> dict[str, int]:
        return {
            "active": len(self.sessions),
            "busy": sum(1 for s in self.sessions.values() if s.busy),
        }
