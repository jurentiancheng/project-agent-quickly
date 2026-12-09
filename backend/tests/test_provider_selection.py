"""回归测试：真实 LLM 配置在场时，绝不允许静默走 mock。

对应 bug：`scripts/dev.sh` 无条件把 `PI_MODEL_BASE_URL` 注入成 mock 端口，
`.env` 里的真实端点被「已存在变量不覆盖」的加载策略静默丢弃，问答全打到 mock。

这里钉住四件事：
1. 端点判定的口径（`is_mock_endpoint` / `real_model_configured`）与来源标注；
2. 驱动选择：auto + 真实配置 → live，且**不允许**降级到内置 Mock 驱动；
3. `models.json` 的 baseUrl 必须等于 `settings.model_base_url`（pi 只认这个文件）；
4. 模型侧连接失败必须变成 `run_error`，不能伪装成一次正常的空回答。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.errors import ApiError
from app.pi.session import AgentSession
from app.pi.translator import EventTranslator
from app.services.mcp import McpService
from app.services.skills import SkillService

REAL_BASE_URL = "https://api.babelark.ai/v1"
MOCK_BASE_URL = "http://127.0.0.1:8899/v1"


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """真实模型配置 + 一个必然 spawn 失败的 pi_bin（不真的起子进程）。"""
    params: dict[str, Any] = {
        "runtime_dir": tmp_path / "runtime",
        "driver": "auto",
        "pi_bin": str(tmp_path / "no-such-pi"),
        "model_provider": "babelark",
        "model_id": "deepseek-v4-1-flash-261017",
        "model_name": "deepseek",
        "model_base_url": REAL_BASE_URL,
        "model_base_url_source": "env",
        "api_key_value": "sk-test-key",
    }
    params.update(overrides)
    settings = Settings(**params)
    settings.ensure_dirs()
    return settings


def build_session(settings: Settings, driver: str = "live") -> AgentSession:
    return AgentSession(
        "s_PROVIDER",
        settings,
        SkillService(settings),
        McpService(settings),
        driver=driver,
    )


# ---------------------------------------------------------------- 端点判定口径
def test_external_endpoint_counts_as_real_config():
    s = Settings(model_provider="babelark", model_base_url=REAL_BASE_URL)
    assert s.is_mock_endpoint(REAL_BASE_URL) is False
    assert s.real_model_configured is True


@pytest.mark.parametrize(
    "url",
    ["", MOCK_BASE_URL, "http://localhost:8899/v1", "http://0.0.0.0:9000/v1", "http://mock-llm.internal/v1"],
)
def test_local_or_mock_endpoint_is_not_real_config(url: str):
    s = Settings(model_provider="babelark", model_base_url=url)
    assert s.is_mock_endpoint(url) is True
    assert s.real_model_configured is False


def test_provider_mock_is_not_real_config():
    s = Settings(model_provider="mock", model_base_url=REAL_BASE_URL)
    assert s.real_model_configured is False


def test_from_env_records_endpoint_source(monkeypatch: pytest.MonkeyPatch):
    for key, val in {
        "PI_DRIVER": "live",
        "PI_MODEL_PROVIDER": "babelark",
        "PI_MODEL_ID": "deepseek-v4-1-flash-261017",
        "PI_MODEL_BASE_URL": REAL_BASE_URL,
    }.items():
        monkeypatch.setenv(key, val)
    s = Settings.from_env()
    assert s.model_base_url == REAL_BASE_URL
    # 来源必须标成 env：baseUrl 打偏时这一行就是第一现场
    assert s.model_base_url_source == "env"
    assert s.real_model_configured is True


# ------------------------------------------------------------------ 驱动选择
def test_auto_with_real_config_resolves_live(tmp_path: Path):
    settings = make_settings(tmp_path, driver="auto")
    session = build_session(settings, driver="live")
    assert session.mode == "live"
    assert session._allow_degrade is False


def test_auto_with_real_config_never_degrades_to_mock(tmp_path: Path):
    """核心回归：pi 起不来时，有真实配置必须报错，绝不能退回 MockPiDriver。"""
    settings = make_settings(tmp_path, driver="auto")
    session = build_session(settings, driver="live")
    with pytest.raises(ApiError) as exc:
        import asyncio

        asyncio.run(session.start())
    assert exc.value.code == "PI_UNAVAILABLE"
    assert session.mode == "live"
    assert session.degraded_from is None
    assert session.degrade_reason is None


def test_auto_without_real_config_may_degrade(tmp_path: Path):
    """零配置 Demo 的向后兼容：配置本来就是 mock 端点时，降级不改变事实。"""
    settings = make_settings(
        tmp_path,
        driver="auto",
        model_provider="mock",
        model_id="mock-model",
        model_base_url=MOCK_BASE_URL,
        model_base_url_source="default",
    )
    session = build_session(settings, driver="live")
    assert session._allow_degrade is True

    import asyncio

    asyncio.run(session.start())
    assert session.mode == "mock"
    assert session.degraded_from == "live"
    assert session.degrade_reason


def test_explicit_allow_degrade_overrides_policy(tmp_path: Path):
    settings = make_settings(tmp_path, driver="auto", allow_degrade=True)
    session = build_session(settings, driver="live")
    assert session._allow_degrade is True


def test_mock_driver_stays_mock(tmp_path: Path):
    settings = make_settings(tmp_path, driver="mock")
    session = build_session(settings, driver="mock")
    assert session.mode == "mock"
    assert session.degraded_from is None


# --------------------------------------------------- models.json 端点一致性
def test_models_json_uses_configured_base_url(tmp_path: Path):
    import json

    settings = make_settings(tmp_path)
    session = build_session(settings)
    session.agent_dir.mkdir(parents=True, exist_ok=True)
    session._write_models_json()

    data = json.loads((session.agent_dir / "models.json").read_text(encoding="utf-8"))
    provider = data["providers"]["babelark"]
    assert provider["baseUrl"] == settings.model_base_url == REAL_BASE_URL
    assert "127.0.0.1" not in provider["baseUrl"]


# ------------------------------------------- 模型连接失败必须变成 run_error
def _translator(tmp_path: Path) -> EventTranslator:
    skills_root = tmp_path / "skills"
    skills_root.mkdir(parents=True, exist_ok=True)
    return EventTranslator(skills_root, [], "你好")


def test_model_connect_error_surfaces_as_run_error(tmp_path: Path):
    """Pi 真实日志：message_end(stopReason=error) → auto_retry_start ×3 → auto_retry_end → settled。

    修复前 translator 把 stopReason=error 直接丢弃，前端只看到 done{stopReason:stop} 的"空回答"。
    """
    tr = _translator(tmp_path)
    err = "Connection error.: connect ECONNREFUSED 127.0.0.1:8899"
    events: list[tuple[str, dict[str, Any]]] = []

    for _attempt in range(3):
        events += tr.feed({"type": "message_end", "message": {"role": "assistant", "stopReason": "error", "errorMessage": err}})
        events += tr.feed({"type": "auto_retry_start", "attempt": 1, "maxAttempts": 3, "errorMessage": err})
    events += tr.feed({"type": "auto_retry_end", "success": False, "attempt": 3, "finalError": err})
    events += tr.feed({"type": "agent_settled", "aborted": False})

    run_errors = [d for n, d in events if n == "run_error"]
    assert len(run_errors) == 1, f"run_error 必须恰好一条，实际 {len(run_errors)}"
    assert run_errors[0]["code"] == "MODEL_UNAVAILABLE"
    assert "ECONNREFUSED" in run_errors[0]["message"]
    assert tr.stop_reason == "error"
    assert tr.final_emitted is False
    assert all(n != "final_answer" for n, _d in events)


def test_model_error_without_retry_surfaces_at_settle(tmp_path: Path):
    tr = _translator(tmp_path)
    assert tr.feed({"type": "message_end", "message": {"role": "assistant", "stopReason": "error", "errorMessage": "401 invalid api key"}}) == []
    out = tr.feed({"type": "agent_settled", "aborted": False})
    assert [n for n, _d in out] == ["run_error"]
    assert out[0][1]["code"] == "MODEL_UNAVAILABLE"
    assert tr.stop_reason == "error"


# --------------------------------------------------------- health 可观测性
def test_health_exposes_base_url(client, settings: Settings):
    body = client.get("/api/health").json()
    model = body["model"]
    assert "baseUrl" in model and model["baseUrl"] == settings.model_base_url
    assert model["mockEndpoint"] is True  # 测试夹具里 model_base_url=""
    assert model["realModelConfigured"] is False
    assert body["env"]["PI_MODEL_BASE_URL_SOURCE"] == settings.model_base_url_source
    assert "effectiveDriver" in body
