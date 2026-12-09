"""会话注册表：创建 / 查询 / 删除 / 配置变更重启 / 空闲回收。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from ..config import Settings
from ..errors import ApiError
from ..pi.session import AgentSession, new_session_id
from .mcp import McpService
from .skills import SkillService


class SessionRegistry:
    def __init__(self, settings: Settings, skills_svc: SkillService, mcp_svc: McpService) -> None:
        self.settings = settings
        self.skills_svc = skills_svc
        self.mcp_svc = mcp_svc
        self.sessions: dict[str, AgentSession] = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ 驱动选择
    def driver_mode(self) -> str:
        """auto 先按 live 起；起不来由 AgentSession 自己降级到 mock。"""
        return "mock" if self.settings.driver == "mock" else "live"

    # -------------------------------------------------------------------- 创建
    async def create(self, title: str | None = None, client_id: str | None = None) -> AgentSession:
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
            )
            self.sessions[sid] = session
        try:
            await session.start()
        except Exception:
            self.sessions.pop(sid, None)
            raise
        return session

    # -------------------------------------------------------------------- 查询
    def get(self, session_id: str) -> AgentSession:
        session = self.sessions.get(session_id)
        if session is None:
            raise ApiError("SESSION_NOT_FOUND", f"会话不存在：{session_id}")
        return session

    def list_public(self) -> list[dict[str, Any]]:
        return [s.to_public(detail=True) for s in self.sessions.values()]

    # -------------------------------------------------------------------- 删除
    async def delete(self, session_id: str) -> None:
        session = self.get(session_id)
        self.sessions.pop(session_id, None)
        await session.close()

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
