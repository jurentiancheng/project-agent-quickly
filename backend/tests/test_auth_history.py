"""账号体系 + 会话历史（真实 PG，独立 schema，跑完即删）。

PG 不可用时整体 skip：本地默认读 backend/.env 的 PG_DSN，也可用 TEST_PG_DSN 覆盖。
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.history import redact
from app.services.mcp import McpService

FAKE_PROBE: dict[str, Any] = {
    "servers": [{"name": "mock-weather", "enabled": True, "exposure": "direct", "state": "connected",
                 "tools": ["get_weather"], "transport": "fake"}],
    "errors": [],
    "note": "fake probe",
}


def _dsn() -> str | None:
    dsn = os.environ.get("TEST_PG_DSN")
    if dsn:
        return dsn
    env_file = Path(__file__).resolve().parents[1] / ".env"
    if not env_file.exists():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("PG_DSN="):
            return line.split("=", 1)[1].strip() or None
    return None


DSN = _dsn()
pytestmark = pytest.mark.skipif(not DSN, reason="未配置 PG_DSN，跳过用户/历史用例")


@pytest.fixture()
def schema() -> str:
    name = f"agent_demo_test_{uuid.uuid4().hex[:8]}"
    yield name
    import psycopg2

    conn = psycopg2.connect(DSN, connect_timeout=8)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f"drop schema if exists {name} cascade")
    finally:
        conn.close()


@pytest.fixture()
def client(schema: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = Settings(
        runtime_dir=tmp_path / "runtime",
        driver="mock",
        pi_bin=str(tmp_path / "no-such-pi"),
        model_base_url="",
        pg_dsn=DSN or "",
        pg_schema=schema,
    )
    cfg.ensure_dirs()

    async def fake_run_mcp_list(self: McpService, agent_dir: Path) -> dict[str, Any]:
        return json.loads(json.dumps(FAKE_PROBE))

    monkeypatch.setattr(McpService, "_run_mcp_list", fake_run_mcp_list)
    with TestClient(create_app(cfg)) as c:
        yield c


def _register(client: TestClient, name: str, pw: str = "pw-123456") -> dict[str, str]:
    resp = client.post("/api/auth/register", json={"username": name, "password": pw})
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


# ------------------------------------------------------------------ 账号
def test_register_login_me_logout(client: TestClient) -> None:
    headers = _register(client, "alice")
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["user"]["username"] == "alice"

    dup = client.post("/api/auth/register", json={"username": "alice", "password": "pw-123456"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "USERNAME_TAKEN"

    weak = client.post("/api/auth/register", json={"username": "bob", "password": "123"})
    assert weak.status_code == 400

    bad = client.post("/api/auth/login", json={"username": "alice", "password": "nope"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "INVALID_CREDENTIALS"

    ok = client.post("/api/auth/login", json={"username": "alice", "password": "pw-123456"})
    assert ok.status_code == 200
    token = ok.json()["token"]
    client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_sessions_require_token(client: TestClient) -> None:
    assert client.get("/api/sessions").status_code == 401
    assert client.post("/api/sessions", json={}).status_code == 401


# ------------------------------------------------------------------ 历史
def _chat(client: TestClient, headers: dict[str, str], sid: str, message: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    with client.stream("POST", "/api/chat", headers=headers, json={"sessionId": sid, "message": message}) as resp:
        assert resp.status_code == 200, resp.text
        event = ""
        for line in resp.iter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                frames.append((event, json.loads(line[5:])))
    return frames


def test_run_and_events_are_recorded(client: TestClient) -> None:
    headers = _register(client, "carol")
    sid = client.post("/api/sessions", headers=headers, json={}).json()["sessionId"]
    frames = _chat(client, headers, sid, "北京天气怎么样")
    assert any(e == "final_answer" for e, _ in frames)

    detail = client.get(f"/api/sessions/{sid}/detail", headers=headers).json()
    assert len(detail["messages"]) == 2
    assert detail["messages"][0]["role"] == "user"
    assert detail["messages"][1]["role"] == "assistant"

    assert len(detail["runs"]) == 1
    run = detail["runs"][0]
    assert run["stopReason"] == "stop"
    types = [e["type"] for e in run["events"]]
    assert "agent_call" in types
    assert all(e["status"] in {"ok", "error", "running"} for e in run["events"])

    listed = client.get("/api/sessions", headers=headers).json()["items"]
    assert len(listed) == 1
    assert listed[0]["title"].startswith("北京天气")
    assert listed[0]["runCount"] == 1


def test_sessions_are_isolated_per_user(client: TestClient) -> None:
    alice = _register(client, "alice2")
    sid = client.post("/api/sessions", headers=alice, json={}).json()["sessionId"]
    _chat(client, alice, sid, "你好")

    bob = _register(client, "bob2")
    assert client.get(f"/api/sessions/{sid}/detail", headers=bob).status_code == 404
    assert client.post("/api/chat", headers=bob, json={"sessionId": sid, "message": "hi"}).status_code == 404
    assert client.get("/api/sessions", headers=bob).json()["items"] == []


def test_detail_works_after_process_restart(client: TestClient) -> None:
    """回归：会话只在库里（进程重启/空闲回收）时，详情接口仍要能打开。"""
    headers = _register(client, "erin")
    sid = client.post("/api/sessions", headers=headers, json={}).json()["sessionId"]
    _chat(client, headers, sid, "记住暗号 4242")

    client.app.state.registry.sessions.clear()  # 等价于重启后端

    resp = client.get(f"/api/sessions/{sid}/detail", headers=headers)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["messages"]) == 2


def test_delete_removes_history(client: TestClient) -> None:
    headers = _register(client, "dave")
    sid = client.post("/api/sessions", headers=headers, json={}).json()["sessionId"]
    _chat(client, headers, sid, "你好")
    assert client.delete(f"/api/sessions/{sid}", headers=headers).status_code == 204
    assert client.get(f"/api/sessions/{sid}/detail", headers=headers).status_code == 404


# ------------------------------------------------------------------ 全局配置权限
def test_global_config_requires_login_and_admin(client: TestClient) -> None:
    assert client.get("/api/mcp/servers").status_code == 401
    assert client.post("/api/mcp/servers", json={}).status_code == 401
    assert client.get("/api/skills").status_code == 401
    assert client.post("/api/skills", json={}).status_code == 401

    user = _register(client, "normie")
    body = {"name": "probe-mcp", "command": "python3", "args": ["-c", "pass"]}
    assert client.post("/api/mcp/servers", json=body, headers=user).status_code == 403

    client.app.state.settings.admin_usernames = ("admin",)
    admin = _register(client, "admin")
    created = client.post("/api/mcp/servers", json=body, headers=admin)
    assert created.status_code == 201, created.text
    assert client.delete("/api/mcp/servers/probe-mcp", headers=admin).status_code == 204


def test_mcp_list_masks_env_and_headers(client: TestClient) -> None:
    client.app.state.settings.admin_usernames = ("admin",)
    admin = _register(client, "admin")
    body = {
        "name": "kb-gw",
        "url": "http://127.0.0.1:3009/mcp",
        "headers": {"x-internal-key": "secret-value"},
    }
    assert client.post("/api/mcp/servers", json=body, headers=admin).status_code == 201

    items = client.get("/api/mcp/servers", headers=admin).json()["items"]
    kb = next(i for i in items if i["name"] == "kb-gw")
    assert kb["headers"] == {"x-internal-key": "***"}
    # 真实配置不能被占位符覆盖：PATCH 只改描述后，凭据应仍是原值
    client.patch("/api/mcp/servers/kb-gw", json={"description": "x"}, headers=admin)
    from app.services.mcp import McpService  # noqa: F401  (仅证明走的是同一份服务)
    raw = client.app.state.mcp_svc.load_config()["mcpServers"]["kb-gw"]
    assert raw["headers"]["x-internal-key"] == "secret-value"


# ------------------------------------------------------------------ 录制契约
def test_skill_event_is_recorded(client: TestClient) -> None:
    import asyncio

    from app.services.history import RunRecorder

    headers = _register(client, "erin")
    sid = client.post("/api/sessions", headers=headers, json={}).json()["sessionId"]
    db = client.app.state.db

    async def record() -> None:
        rec = RunRecorder(db, session_id=sid, user_id="u", message="hi", request_id="r1",
                          model_provider="p", model_id="m")
        await rec.observe("run_started", {"runId": "run_skill_probe"})
        await rec.observe("skill_invoked", {"skill": {"name": "calculator", "description": "算术"},
                                            "via": "command"})

    asyncio.run(record())
    detail = client.get(f"/api/sessions/{sid}/detail", headers=headers).json()
    skill_events = [e for r in detail["runs"] for e in r["events"] if e["type"] == "skill"]
    assert len(skill_events) == 1
    assert skill_events[0]["name"] == "calculator"
    assert skill_events[0]["payload"]["description"] == "算术"


def test_messages_are_redacted(client: TestClient) -> None:
    import asyncio

    from app.services.history import RunRecorder

    headers = _register(client, "frank")
    sid = client.post("/api/sessions", headers=headers, json={}).json()["sessionId"]
    secret = "sk-" + "live-" + "0123456789abcdef0123456789abcdef"

    async def record() -> None:
        rec = RunRecorder(client.app.state.db, session_id=sid, user_id="u",
                          message=f"记住 {secret}", request_id="r1", model_provider="p", model_id="m")
        await rec.observe("run_started", {"runId": "run_redact_probe"})

    asyncio.run(record())
    detail = client.get(f"/api/sessions/{sid}/detail", headers=headers).json()
    assert secret not in detail["messages"][0]["content"]


def test_messages_endpoint_returns_history_after_restart(client: TestClient) -> None:
    headers = _register(client, "gina")
    sid = client.post("/api/sessions", headers=headers, json={}).json()["sessionId"]
    _chat(client, headers, sid, "你好")

    client.app.state.registry.sessions.clear()  # 等价于重启后端

    messages = client.get(f"/api/sessions/{sid}/messages", headers=headers).json()["messages"]
    assert len(messages) == 2
    assert messages[0]["role"] == "user"


def test_concurrent_register_same_name_returns_409(client: TestClient) -> None:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from app.errors import ApiError

    auth = client.app.state.auth

    def attempt(_: int) -> str:
        try:
            asyncio.run(auth.register("race_user", "pw-123456"))
            return "ok"
        except ApiError as exc:
            return exc.code
        except Exception as exc:  # noqa: BLE001 - 其他异常（如 500）必须暴露出来
            return f"UNEXPECTED:{type(exc).__name__}"

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(attempt, range(4)))
    assert results.count("ok") == 1
    assert set(results) - {"ok"} == {"USERNAME_TAKEN"}


def test_connection_pool_not_exhausted(client: TestClient) -> None:
    """回归：_run_sync 曾在 try 里 return，导致连接永不还池（8 次请求后全挂）。"""
    for i in range(12):
        # 每次换用户名，避开同用户 5 次/分钟的登录节流
        resp = client.post("/api/auth/login", json={"username": f"nobody{i}", "password": "pw-123456"})
        assert resp.status_code == 401, resp.text


# ------------------------------------------------------------------ 脱敏
def test_redact_masks_secrets() -> None:
    raw = {
        "env": "PI_API_KEY=sk-abcdef1234567890",
        "dsn": "postgresql://postgres:Supremind0717+@10.0.0.1:5432/project",
        "auth": "Bearer abcdefghijklmnop1234",
    }
    out = redact(raw)
    text = json.dumps(out, ensure_ascii=False)
    assert "sk-abcdef1234567890" not in text
    assert "Supremind0717+" not in text
    assert "abcdefghijklmnop1234" not in text
