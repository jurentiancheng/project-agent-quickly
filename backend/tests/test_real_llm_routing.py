"""端到端回归：真实 LLM 配置在场时，请求必须路由到配置的真实端点，绝不能走 mock。

对应 bug（`t_bf208f8f` 诊断 / `t_2cd4d71f` 修复）：.env 里明明配了真实端点，
问答却打到了本地 mock 模型；且 pi 起不来时 auto 会静默降级成内置假驱动，
用户看到「答非所问但 status=ready」。

`test_provider_selection.py` 钉的是配置解析与驱动判定的**单元语义**；
本文件补上「provider 解析 → models.json → 模型进程 → SSE 回包」这条**真实路由链**：

1. `test_chat_routes_to_configured_real_endpoint`
   用一个假 pi 可执行文件（真实子进程、真实 RPC 协议）替代真实模型：
   它把从 `<agent-dir>/models.json` 读到的 baseUrl 回显进回答。
   断言「模型进程实际读到的端点 == 配置的真实端点」，并且回答里没有 mock 话术。
2. `test_no_mock_fallback_when_real_config_present`
   API 级对照：真实配置 + pi 不可用 → `POST /api/sessions` 必须 503 PI_UNAVAILABLE，
   而不是 201 一个 mock 驱动的会话（修复前行为）。
3. `test_env_file_is_loaded_without_dev_script`
   直起 uvicorn（不走 backend/scripts/dev.sh）也必须读到 backend/.env 的端点（修复前读不到）。
4. `test_explicit_mock_driver_still_works`
   向后兼容：显式 PI_DRIVER=mock 的确定性假回答必须保留。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.config import Settings

REAL_BASE_URL = "https://api.babelark.ai/v1"
MOCK_TEXT = "北京当前21℃，晴。"
ENDPOINT_ECHO_PREFIX = "端点:"

# 假 pi：真子进程 + 真 RPC 协议 + 真从 models.json 取端点。
# 它把读到的 baseUrl 写进 PI_SHIM_RECORD，并在回答里回显 —— 这就是「请求路由」的直接证据。
SHIM_SOURCE = '''#!/usr/bin/env python3
"""假 pi：只为路由回归测试服务（不联网、不模拟模型推理）。"""
import json
import os
import sys
from pathlib import Path


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()


def main():
    args = sys.argv[1:]
    if "--version" in args:            # /api/health 的 `pi --version`
        print("9.9.9-fake-shim")
        return 0
    if "mcp" in args and "list" in args:  # McpService 的 `pi --agent-dir X mcp list --json`
        print(json.dumps({"servers": [], "errors": [], "note": "fake shim"}))
        return 0

    agent_dir = Path(args[args.index("--agent-dir") + 1])
    provider = args[args.index("--provider") + 1] if "--provider" in args else ""
    model = args[args.index("--model") + 1] if "--model" in args else ""
    models = json.loads((agent_dir / "models.json").read_text(encoding="utf-8"))
    prov = models["providers"][provider]

    record = {
        "agentDir": str(agent_dir),
        "provider": provider,
        "model": model,
        "baseUrl": prov["baseUrl"],
        "api": prov["api"],
        "apiKeyRef": prov["apiKey"],
        "apiKeyEnvPresent": bool(os.environ.get("PI_API_KEY")),
        "argv": args,
    }
    rec_path = os.environ.get("PI_SHIM_RECORD", "")
    if rec_path:
        Path(rec_path).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")

    answer = "端点:" + prov["baseUrl"]
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        cmd = json.loads(line)
        ctype, rid = cmd.get("type"), cmd.get("id")
        if ctype == "get_state":
            emit({"type": "response", "id": rid, "success": True, "data": {"sessionId": "fake"}})
        elif ctype == "get_commands":
            emit({"type": "response", "id": rid, "success": True,
                  "data": {"commands": [{"name": "skill:weather-query", "description": "查询天气"}]}})
        elif ctype == "prompt":
            emit({"type": "response", "id": rid, "success": True, "data": {}})
            emit({"type": "agent_start"})
            emit({"type": "message_start"})
            emit({"type": "message_update",
                  "assistantMessageEvent": {"type": "text_delta", "delta": answer}})
            emit({"type": "message_end", "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": answer}],
                "stopReason": "stop",
                "usage": {"input": 11, "output": 7, "totalTokens": 18},
            }})
            emit({"type": "agent_settled", "aborted": False})
        else:
            emit({"type": "response", "id": rid, "success": True, "data": {}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def make_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """落一个可执行的假 pi，并把记录路径通过环境变量传给子进程。"""
    shim = tmp_path / "fake-pi.py"
    shim.write_text(SHIM_SOURCE, encoding="utf-8")
    shim.chmod(0o755)
    record = tmp_path / "shim-record.json"
    monkeypatch.setenv("PI_SHIM_RECORD", str(record))
    return shim, record


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    params: dict[str, Any] = {
        "runtime_dir": tmp_path / "runtime",
        "driver": "auto",
        "model_provider": "babelark",
        "model_id": "deepseek-v4-1-flash-261017",
        "model_name": "deepseek",
        "model_base_url": REAL_BASE_URL,
        "api_key_value": "sk-test-key",
    }
    params.update(overrides)
    settings = Settings(**params)
    settings.ensure_dirs()
    return settings


def parse_sse(lines: list[str]) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name: str | None = None
    data: list[str] = []
    for line in lines:
        if line == "":
            if data:
                events.append((name or "message", json.loads("\n".join(data))))
            name, data = None, []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event: "):
            name = line[len("event: ") :].strip()
        elif line.startswith("data: "):
            data.append(line[len("data: ") :])
    if data:
        events.append((name or "message", json.loads("\n".join(data))))
    return events


def chat(client: TestClient, session_id: str, message: str) -> list[tuple[str, dict[str, Any]]]:
    with client.stream("POST", "/api/chat", json={"sessionId": session_id, "message": message}) as resp:
        assert resp.status_code == 200, resp.read()
        return parse_sse(list(resp.iter_lines()))


# ------------------------------------------------- 1. 端到端路由：配置端点 → 模型进程
def test_chat_routes_to_configured_real_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    shim, record = make_shim(tmp_path, monkeypatch)
    settings = make_settings(tmp_path, pi_bin=str(shim))
    app = create_app(settings)

    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["driver"] == "live"
        assert health["effectiveDriver"] == "live", "配了真实端点就必须是 live，不能是 mock/unavailable"
        assert health["model"]["baseUrl"] == REAL_BASE_URL
        assert health["model"]["mockEndpoint"] is False
        assert health["model"]["realModelConfigured"] is True

        created = client.post("/api/sessions", json={"title": "路由回归"})
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["driver"] == "live"
        assert body["model"]["baseUrl"] == REAL_BASE_URL
        sid = body["sessionId"]

        # models.json 是 pi 唯一的端点来源：这里打偏 = 请求打偏
        models = json.loads((settings.agents_dir / sid / "models.json").read_text(encoding="utf-8"))
        provider = models["providers"]["babelark"]
        assert provider["baseUrl"] == REAL_BASE_URL
        assert "127.0.0.1" not in provider["baseUrl"] and "8899" not in provider["baseUrl"]
        assert provider["apiKey"] == "${PI_API_KEY}"  # 只写变量名，不落明文

        events = chat(client, sid, "只回复两个字：收到")
        names = [n for n, _d in events]
        assert "run_error" not in names, f"真实端点在场不该有 run_error：{events}"
        assert names[-1] == "done"

        final = dict(events)["final_answer"]
        # 回答来自模型进程读到的端点 —— 证明请求真的路由到配置的端点
        assert final["text"] == ENDPOINT_ECHO_PREFIX + REAL_BASE_URL
        assert final["usage"]["output"] > 0
        assert dict(events)["done"]["stopReason"] == "stop"

        deltas = "".join(d.get("delta", "") for n, d in events if n == "text_delta")
        assert MOCK_TEXT not in deltas, "真实配置下绝不能返回 mock 假话术"
        assert MOCK_TEXT not in final["text"]

    rec = json.loads(Path(record).read_text(encoding="utf-8"))
    assert rec["baseUrl"] == REAL_BASE_URL, "模型子进程读到的端点必须是配置的真实端点"
    assert rec["provider"] == "babelark"
    assert rec["model"] == settings.model_id
    assert rec["apiKeyRef"] == "${PI_API_KEY}"
    assert rec["apiKeyEnvPresent"] is True, "key 必须通过环境变量传给子进程"


# --------------------------- 2. 真实配置 + pi 不可用：必须报错，不许静默降级成 mock
def test_no_mock_fallback_when_real_config_present(tmp_path: Path):
    """修复前：auto 一律降级 → 201 一个 driver=mock 的会话，问答返回「北京当前21℃，晴。」。"""
    settings = make_settings(tmp_path, pi_bin=str(tmp_path / "no-such-pi"))
    app = create_app(settings)

    with TestClient(app) as client:
        created = client.post("/api/sessions", json={})
        assert created.status_code == 503, f"真实配置 + pi 不可用必须报错，实际 {created.status_code}: {created.text}"
        assert created.json()["error"]["code"] == "PI_UNAVAILABLE"
        # 失败的会话不能留在注册表里（否则前端还能拿到一个 mock 会话继续问）
        assert client.get("/api/sessions").json()["items"] == []


# ------------------------- 3. 直起 uvicorn 也必须读到 backend/.env（修复前完全读不到）
def test_env_file_is_loaded_without_dev_script(tmp_path: Path):
    import app.config as cfg

    fake_backend = tmp_path / "backend"
    fake_backend.mkdir()
    (fake_backend / ".env").write_text(
        "PI_MODEL_BASE_URL=https://api.babelark.ai/v1\n"
        "PI_MODEL_PROVIDER=babelark\n"
        "PI_MODEL_ID=deepseek-v4-1-flash-261017\n",
        encoding="utf-8",
    )

    snapshot = dict(os.environ)
    try:
        for key in ("PI_MODEL_BASE_URL", "PI_MODEL_PROVIDER", "PI_MODEL_ID"):
            os.environ.pop(key, None)
        os.environ["PI_LOAD_DOTENV"] = "1"
        # 重放一次「首次加载」；修复前连这两个全局都不存在（正是缺 dotenv 支持）
        cfg.__dict__["_dotenv_loaded"] = False
        if hasattr(cfg, "_dotenv_keys"):
            cfg._dotenv_keys.clear()  # noqa: SLF001
        monkeypatch_backend = pytest.MonkeyPatch()
        monkeypatch_backend.setattr(cfg, "BACKEND_ROOT", fake_backend)
        try:
            settings = cfg.Settings.from_env()
        finally:
            monkeypatch_backend.undo()
    finally:
        os.environ.clear()
        os.environ.update(snapshot)
        cfg.__dict__["_dotenv_loaded"] = False
        if hasattr(cfg, "_dotenv_keys"):
            cfg._dotenv_keys.clear()  # noqa: SLF001

    assert settings.model_base_url == REAL_BASE_URL, "直起 uvicorn 也必须读到 .env 的端点"
    assert settings.model_base_url_source == "dotenv"
    assert settings.real_model_configured is True


# --------------------------------------------- 4. 向后兼容：显式 mock 驱动保持确定性
def test_explicit_mock_driver_still_works(tmp_path: Path):
    settings = make_settings(
        tmp_path,
        driver="mock",
        pi_bin=str(tmp_path / "no-such-pi"),
        model_provider="mock",
        model_id="mock-model",
        model_name="Mock Model",
        model_base_url="http://127.0.0.1:8899/v1",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={}).json()["sessionId"]
        events = chat(client, sid, "北京天气怎么样？")
        assert dict(events)["final_answer"]["text"] == MOCK_TEXT
