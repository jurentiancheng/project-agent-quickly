"""FastAPI 应用装配。

启动：`uvicorn app.main:create_app --factory --port 8000`（见 backend/README.md）
测试：`create_app(Settings(runtime_dir=tmp_path, driver="mock"))`
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api import auth as auth_api
from .api import chat, health, mcp, sessions, skills
from .config import Settings, get_settings
from .db import Database
from .errors import ApiError
from .services.auth import AuthService
from .services.mcp import McpService
from .services.sessions import SessionRegistry
from .services.skills import SkillService

API_PREFIX = "/api"


async def _idle_reaper(registry: SessionRegistry, interval: int = 30) -> None:
    while True:
        try:
            await asyncio.sleep(interval)
            await registry.reap_idle()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 回收失败不应拖垮服务
            continue


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.ensure_dirs()

    skills_svc = SkillService(settings)
    mcp_svc = McpService(settings)
    # 没配 PG_DSN 时退化为单机模式（无用户/无历史），配了就必须连得上
    db = Database(settings.pg_dsn, settings.pg_schema) if settings.pg_dsn else None
    auth_svc = AuthService(db) if db is not None else None
    registry = SessionRegistry(settings, skills_svc, mcp_svc, db)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.ensure_dirs()
        if db is not None:
            try:
                await db.init()
            except Exception as exc:  # noqa: BLE001 - 起不来就别假装能登录
                raise RuntimeError(f"连接 PostgreSQL 失败（PG_DSN / schema {settings.pg_schema}）：{exc}") from exc
        # 首次启动播种内置技能与默认 MCP Server
        skills_svc.ensure_builtins()
        mcp_svc.ensure_defaults()
        mcp_svc.sync_to(settings.probe_agent_dir)
        reaper = asyncio.create_task(_idle_reaper(registry))
        app.state.ready = True
        try:
            yield
        finally:
            reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reaper
            await registry.close_all()
            if db is not None:
                # 连接池必须显式释放：反复 create_app()（测试/热重载）会累积连接打满 PG
                with contextlib.suppress(Exception):
                    db.close()

    app = FastAPI(
        title="Pi Agent Backend",
        version="1.0.0",
        description="Pi 智能体基座 Demo 后端：技能管理 / MCP 管理 / SSE 问答",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.skills_svc = skills_svc
    app.state.mcp_svc = mcp_svc
    app.state.registry = registry
    app.state.db = db
    app.state.auth = auth_svc

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    for router in (auth_api.router, health.router, sessions.router, skills.router, mcp.router, chat.router):
        app.include_router(router, prefix=API_PREFIX)

    # ------------------------------------------------------------ 错误处理
    @app.exception_handler(ApiError)
    async def _api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content=exc.body())

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        payload: dict[str, Any] = {
            "error": {
                "code": "BAD_REQUEST",
                "message": "请求参数不合法",
                "retryable": False,
                "details": {"errors": exc.errors()},
            }
        }
        return JSONResponse(status_code=400, content=payload)

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "service": "pi-agent-backend",
            "docs": "/docs",
            "health": "/api/health",
            "endpoints": [
                "GET  /api/health",
                "POST /api/sessions",
                "GET  /api/sessions/{id}",
                "GET  /api/sessions/{id}/messages",
                "POST /api/sessions/{id}/reset",
                "DEL  /api/sessions/{id}",
                "GET  /api/skills",
                "POST /api/skills",
                "PATCH /api/skills/{name}",
                "DEL  /api/skills/{name}",
                "GET  /api/mcp/servers",
                "POST /api/mcp/servers",
                "PATCH /api/mcp/servers/{name}",
                "DEL  /api/mcp/servers/{name}",
                "POST /api/mcp/servers/{name}/reconnect",
                "POST /api/chat  (SSE)",
            ],
        }

    return app
