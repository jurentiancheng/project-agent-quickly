"""测试夹具：mock 驱动 + 临时 runtime 目录 + 假 MCP 探针（不 spawn 真 pi）。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.mcp import McpService

FAKE_PROBE: dict[str, Any] = {
    "servers": [
        {
            "name": "mock-weather",
            "scope": "global",
            "source": "<agent>/mcp.json",
            "enabled": True,
            "exposure": "direct",
            "transport": "python3 mock_weather_mcp.py",
            "state": "connected",
            "tools": ["get_weather", "get_air_quality"],
        }
    ],
    "errors": [],
    "note": "fake probe",
}


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    cfg = Settings(
        runtime_dir=tmp_path / "runtime",
        driver="mock",
        pi_bin=str(tmp_path / "no-such-pi"),  # 不 spawn 真 pi
        model_base_url="",
    )
    cfg.ensure_dirs()

    async def fake_run_mcp_list(self: McpService, agent_dir: Path) -> dict[str, Any]:
        return json.loads(json.dumps(FAKE_PROBE))

    monkeypatch.setattr(McpService, "_run_mcp_list", fake_run_mcp_list)
    return cfg


@pytest.fixture
def app(settings: Settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client
