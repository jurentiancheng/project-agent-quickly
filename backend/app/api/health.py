"""健康检查 /api/health（规范 §4.1）。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Request

from ..config import Settings
from ..pi.proc import build_env
from ..pi.session import session_env_preview

router = APIRouter(tags=["health"])

_version_cache: dict[str, Any] = {"at": 0.0, "value": None}


async def pi_version(settings: Settings) -> str | None:
    """带 60s 缓存的 `pi --version`（风险 R9：版本漂移要在 health 里可见）。"""
    if not settings.pi_bin:
        return None
    now = time.monotonic()
    if _version_cache["value"] is not None and now - _version_cache["at"] < 60:
        return str(_version_cache["value"])
    try:
        proc = await asyncio.create_subprocess_exec(
            settings.pi_bin,
            "--version",
            env=build_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=20)
    except (OSError, FileNotFoundError, asyncio.TimeoutError):
        return None
    raw = stdout.decode("utf-8", "replace").strip().splitlines()
    value = raw[-1].strip() if raw else None
    _version_cache.update({"at": now, "value": value})
    return value


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    state = request.app.state
    settings: Settings = state.settings
    registry = state.registry
    skills_svc = state.skills_svc
    mcp_svc = state.mcp_svc

    version = await pi_version(settings)
    installed = bool(settings.pi_bin) and version is not None
    names = skills_svc.names()

    probe = await mcp_svc.probe(settings.probe_agent_dir)
    merged = mcp_svc.merge_state(mcp_svc.list_config(), probe)
    connected = sum(1 for item in merged if item.get("state") == "connected")

    sessions = registry.stats()
    degraded = (not installed) or any(s.status == "degraded" for s in registry.sessions.values())
    # driver = 配置意图（live/mock）。以前这里在「pi 没装」时把 live 改写成 mock，
    # 恰好把「配了真实模型但走不到」这件事藏了起来；现在用 effectiveDriver 明确表达后果。
    driver = "mock" if settings.driver == "mock" else "live"
    effective_driver = driver
    if not installed and driver == "live":
        can_degrade = settings.allow_degrade or (
            settings.driver == "auto" and not settings.real_model_configured
        )
        effective_driver = "mock" if can_degrade else "unavailable"

    return {
        "status": "degraded" if degraded else "ok",
        "driver": driver,
        "effectiveDriver": effective_driver,
        "pi": {"installed": installed, "version": version, "path": settings.pi_bin},
        "model": {
            "provider": settings.model_provider,
            "id": settings.model_id,
            "name": settings.model_name,
            # 排障要点：baseUrl 是 models.json 里真正的端点，provider/model 名对也可能打偏
            "baseUrl": settings.model_base_url,
            "baseUrlSource": settings.model_base_url_source,
            "mockEndpoint": settings.is_mock_endpoint(settings.model_base_url),
            "realModelConfigured": settings.real_model_configured,
            "allowDegrade": settings.allow_degrade,
        },
        "sessions": sessions,
        "auth": {
            "enabled": state.auth is not None,
            "schema": settings.pg_schema if settings.pg_dsn else None,
        },
        "skills": {"enabled": len(names["enabled"]), "disabled": len(names["disabled"])},
        "mcp": {"servers": len(merged), "connected": connected},
        "env": session_env_preview(settings),
        "mcpErrors": probe.get("errors") or [],
        "piNote": probe.get("note"),
    }
