"""SSE 问答流测试（mock 驱动，事件序列是确定性的）。"""
from __future__ import annotations

import json
from typing import Any

import pytest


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


def chat_events(client, session_id: str, message: str, request_id: str = "r_test"):
    with client.stream(
        "POST",
        "/api/chat",
        json={"sessionId": session_id, "message": message, "requestId": request_id},
    ) as resp:
        assert resp.status_code == 200, resp.read()
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers["x-accel-buffering"] == "no"
        return parse_sse(list(resp.iter_lines()))


def test_create_session_returns_real_capabilities(client):
    resp = client.post("/api/sessions", json={"title": "北京天气试用"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["sessionId"].startswith("s_")
    assert body["status"] in {"ready", "degraded"}
    assert {s["name"] for s in body["skills"]} >= {"weather-query", "calculator"}
    assert body["mcpServers"][0]["name"] == "mock-weather"


def test_chat_sse_full_chain(client):
    sid = client.post("/api/sessions", json={}).json()["sessionId"]
    events = chat_events(client, sid, "北京天气怎么样？")
    names = [e[0] for e in events]

    assert names[0] == "session_ready"
    assert names[1] == "run_started"
    assert "mcp_call_started" in names
    assert "mcp_call_finished" in names
    assert "final_answer" in names
    assert names[-1] == "done"

    # seq 单调递增、从 1 开始
    seqs = [d["seq"] for _n, d in events]
    assert seqs == list(range(1, len(events) + 1))

    # runId 一致（session_ready 除外）
    run_ids = {d.get("runId") for n, d in events if n != "session_ready"}
    assert len(run_ids) == 1 and None not in run_ids

    started = dict(events)["mcp_call_started"]
    assert started["server"] == "mock-weather"
    assert started["fullName"] == "mcp__mock_weather__get_weather"

    finished = dict(events)["mcp_call_finished"]
    assert finished["isError"] is False
    assert json.loads(finished["outputText"])["temp"] == 21

    final = dict(events)["final_answer"]
    assert final["text"] == "北京当前21℃，晴。"
    assert dict(events)["done"]["stopReason"] == "stop"


def test_chat_with_skill_command_emits_skill_invoked(client):
    sid = client.post("/api/sessions", json={}).json()["sessionId"]
    events = chat_events(client, sid, "/skill:weather-query 北京天气怎么样？")
    names = [e[0] for e in events]
    assert "skill_invoked" in names
    payload = dict(events)["skill_invoked"]
    assert payload["skill"]["name"] == "weather-query"
    assert payload["via"] == "command"
    # 推导事件必须晚于 run_started
    assert names.index("skill_invoked") > names.index("run_started")


def test_chat_unknown_session_404(client):
    resp = client.post("/api/chat", json={"sessionId": "s_nope", "message": "hi"})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "SESSION_NOT_FOUND"


def test_chat_busy_conflict(client, app):
    sid = client.post("/api/sessions", json={}).json()["sessionId"]
    session = app.state.registry.get(sid)
    session.reserve_run()  # 模拟"正在执行"
    try:
        resp = client.post("/api/chat", json={"sessionId": sid, "message": "hi"})
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "SESSION_BUSY"
    finally:
        session.busy = False
        session.status = "ready"


def test_messages_endpoint_mirrors_sse(client):
    sid = client.post("/api/sessions", json={}).json()["sessionId"]
    chat_events(client, sid, "北京天气怎么样？")
    body = client.get(f"/api/sessions/{sid}/messages").json()
    roles = [m["role"] for m in body["messages"]]
    assert roles[0] == "user"
    assert "tool" in roles
    assert roles[-1] == "assistant"
    tool_msg = next(m for m in body["messages"] if m["role"] == "tool")
    assert tool_msg["server"] == "mock-weather"
    assert tool_msg["tool"] == "get_weather"


def test_disabled_skill_disappears_from_session_ready(client):
    sid = client.post("/api/sessions", json={}).json()["sessionId"]
    first = chat_events(client, sid, "你好")[0][1]
    assert "calculator" in {s["name"] for s in first["skills"]}

    assert client.patch("/api/skills/calculator", json={"enabled": False}).status_code == 200
    second = chat_events(client, sid, "你好")[0][1]
    assert "calculator" not in {s["name"] for s in second["skills"]}
    assert "weather-query" in {s["name"] for s in second["skills"]}


def test_session_reset_and_delete(client):
    sid = client.post("/api/sessions", json={}).json()["sessionId"]
    chat_events(client, sid, "北京天气怎么样？")
    assert client.post(f"/api/sessions/{sid}/reset").status_code == 200
    assert client.get(f"/api/sessions/{sid}/messages").json()["messages"] == []
    assert client.delete(f"/api/sessions/{sid}").status_code == 204
    assert client.get(f"/api/sessions/{sid}").status_code == 404


def test_sse_frames_are_single_line_json(client):
    sid = client.post("/api/sessions", json={}).json()["sessionId"]
    with client.stream(
        "POST", "/api/chat", json={"sessionId": sid, "message": "北京天气"}
    ) as resp:
        for line in resp.iter_lines():
            if line.startswith("data: "):
                json.loads(line[len("data: ") :])  # 不能是格式化多行 JSON


@pytest.mark.parametrize("message", ["你好", "帮我查下上海天气"])
def test_mock_chain_is_deterministic(client, message):
    sid = client.post("/api/sessions", json={}).json()["sessionId"]
    events = chat_events(client, sid, message)
    finished = [d for n, d in events if n == "mcp_call_finished"]
    assert finished and finished[0]["durationMs"] == 37
