"""技能 / MCP / 健康检查 REST 端点测试。"""
from __future__ import annotations

import json
from pathlib import Path

from app.config import Settings


def test_health_reports_skills_and_mcp(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["driver"] == "mock"
    assert body["skills"]["enabled"] >= 1  # 内置技能只剩 calculator
    assert body["mcp"]["connected"] == 1
    assert "env" in body and body["env"]["PI_DRIVER"] == "mock"


def test_builtin_skills_seeded(client):
    items = client.get("/api/skills").json()["items"]
    names = {i["name"] for i in items}
    assert {"calculator"} <= names
    assert "weather-query" not in names  # 内置技能只保留 calculator
    calc = next(i for i in items if i["name"] == "calculator")
    assert calc["enabled"] is True
    assert calc["source"] == "builtin"
    assert "SKILL.md" in calc["files"]
    assert calc["description"]


def test_create_skill_writes_skill_md(client, settings: Settings):
    payload = {
        "name": "hello-world",
        "description": "打招呼。Use when the user says hello.",
        "body": "# hello-world\n\n调用 scripts/hi.sh。\n",
        "files": [{"path": "scripts/hi.sh", "content": "echo hi\n"}],
    }
    resp = client.post("/api/skills", json=payload)
    assert resp.status_code == 201, resp.text
    item = resp.json()["item"]
    assert item["name"] == "hello-world"
    assert item["enabled"] is True
    assert "scripts/hi.sh" in item["files"]

    md = (settings.skills_dir / "hello-world" / "SKILL.md").read_text(encoding="utf-8")
    assert md.startswith("---\nname: hello-world\n")
    assert "description: 打招呼" in md


def test_create_skill_rejects_bad_name(client):
    resp = client.post(
        "/api/skills",
        json={"name": "Bad Name", "description": "x", "body": ""},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "SKILL_INVALID"


def test_create_skill_rejects_missing_description(client):
    resp = client.post("/api/skills", json={"name": "no-desc", "description": "", "body": ""})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "SKILL_INVALID"


def test_duplicate_skill_conflicts(client):
    payload = {"name": "dup-skill", "description": "去重测试。", "body": ""}
    assert client.post("/api/skills", json=payload).status_code == 201
    resp = client.post("/api/skills", json=payload)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "SKILL_EXISTS"


def test_disable_and_enable_moves_directory(client, settings: Settings):
    resp = client.patch("/api/skills/calculator", json={"enabled": False})
    assert resp.status_code == 200
    assert resp.json()["item"]["enabled"] is False
    assert not (settings.skills_dir / "calculator").exists()
    assert (settings.skills_disabled_dir / "calculator" / "SKILL.md").exists()

    items = client.get("/api/skills").json()["items"]
    calc = next(i for i in items if i["name"] == "calculator")
    assert calc["enabled"] is False

    resp = client.patch("/api/skills/calculator", json={"enabled": True})
    assert resp.json()["item"]["enabled"] is True
    assert (settings.skills_dir / "calculator" / "SKILL.md").exists()


def test_delete_skill(client):
    client.post("/api/skills", json={"name": "tmp-skill", "description": "临时。", "body": ""})
    assert client.delete("/api/skills/tmp-skill").status_code == 204
    names = {i["name"] for i in client.get("/api/skills").json()["items"]}
    assert "tmp-skill" not in names
    assert client.delete("/api/skills/tmp-skill").status_code == 404


# ------------------------------------------------------------------------ MCP
def test_list_mcp_servers_from_probe(client):
    body = client.get("/api/mcp/servers").json()
    assert body["items"], body
    item = body["items"][0]
    assert item["name"] == "mock-weather"
    assert item["state"] == "connected"
    assert item["tools"][0]["fullName"] == "mcp__mock_weather__get_weather"


def test_add_mcp_server_forces_direct_exposure(client, settings: Settings):
    payload = {
        "name": "extra-server",
        "command": "python3",
        "args": ["/abs/extra.py"],
        "env": {"A": "b"},
        "description": "测试用",
        "exposure": "codemode",  # 前端传了也不采信（规范 M1）
    }
    resp = client.post("/api/mcp/servers", json=payload)
    assert resp.status_code == 201, resp.text
    cfg = json.loads(settings.mcp_config_path.read_text(encoding="utf-8"))
    assert cfg["mcpServers"]["extra-server"]["exposure"] == "direct"
    assert cfg["mcpServers"]["extra-server"]["args"] == ["/abs/extra.py"]


def test_add_mcp_server_requires_command_or_url(client):
    resp = client.post("/api/mcp/servers", json={"name": "bad-server"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "MCP_INVALID"


def test_add_mcp_server_rejects_bad_name(client):
    resp = client.post("/api/mcp/servers", json={"name": "bad name!", "command": "x"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "MCP_INVALID"


def test_patch_mcp_server_disable(client, settings: Settings):
    client.post("/api/mcp/servers", json={"name": "kb-gw", "url": "http://127.0.0.1:3009/mcp"})
    resp = client.patch("/api/mcp/servers/kb-gw", json={"enabled": False})
    assert resp.status_code == 200
    cfg = json.loads(settings.mcp_config_path.read_text(encoding="utf-8"))
    assert cfg["mcpServers"]["kb-gw"]["enabled"] is False
    # 停用 ≠ 删除：条目仍在
    assert "kb-gw" in cfg["mcpServers"]


def test_delete_mcp_server(client):
    client.post("/api/mcp/servers", json={"name": "to-delete", "command": "python3"})
    assert client.delete("/api/mcp/servers/to-delete").status_code == 204
    names = [i["name"] for i in client.get("/api/mcp/servers").json()["items"]]
    assert "to-delete" not in names


def test_reconnect_unknown_server_404(client):
    resp = client.post("/api/mcp/servers/nope/reconnect")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "MCP_NOT_FOUND"


def test_session_config_change_reports_applied_sessions(client):
    sid = client.post("/api/sessions", json={"title": "配置热生效"}).json()["sessionId"]
    resp = client.patch("/api/skills/calculator", json={"enabled": False})
    body = resp.json()
    assert sid in body["appliedToSessions"]
    session = client.get(f"/api/sessions/{sid}").json()
    assert "calculator" not in {s["name"] for s in session["skills"]}


def test_unknown_session_404(client):
    resp = client.get("/api/sessions/s_nope")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "SESSION_NOT_FOUND"


def test_skill_paths_are_under_runtime(client, settings: Settings):
    item = client.get("/api/skills").json()["items"][0]
    assert Path(item["path"]).is_relative_to(settings.runtime_dir)
