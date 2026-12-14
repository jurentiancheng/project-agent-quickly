"""MCP 服务：全局 mcp.json 读写 + `pi mcp list --json` 取真实连接状态。

硬规则（规范 §3.5，全是实测踩出来的）：
M1 注册时后端强制写 "exposure": "direct"（默认 codemode 会让模型"找不到工具"）
M2 工具全名 mcp__<server>__<tool>，server 名里的非字母数字下划线字符归一化成 _
M3 server 名只允许字母/数字/_/-
M4 改配置后必须重启会话子进程（RPC 无热更新）
M5 状态查询用 `pi mcp list --json`（--json 必须紧跟 `mcp list`）
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from ..config import Settings
from ..errors import ApiError
from ..pi.proc import build_env
from ..pi.translator import normalize_server_name

SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
# 列表接口回显的凭据占位符；写回时会被过滤掉，不会覆盖真实值
MASKED_SECRET = "***"
SERVER_NAME_MAX = 64
EXPOSURES = {"direct", "codemode", "deferred", "hidden"}

class McpService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._probe_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    # ------------------------------------------------------------------ 配置文件
    def load_config(self) -> dict[str, Any]:
        path = self.settings.mcp_config_path
        if not path.exists():
            return {"mcpServers": {}}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"mcpServers": {}}
        if not isinstance(data, dict):
            return {"mcpServers": {}}
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            data["mcpServers"] = {}
        return data

    def save_config(self, cfg: dict[str, Any]) -> None:
        path = self.settings.mcp_config_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.invalidate_cache()

    def ensure_defaults(self) -> None:
        """首次启动落一份空配置（不覆盖用户已有配置）；MCP 由用户在页面上自己加。"""
        if self.settings.mcp_config_path.exists():
            return
        self.save_config({"mcpServers": {}})

    def invalidate_cache(self) -> None:
        self._probe_cache.clear()

    # -------------------------------------------------------------------- 读取
    def _entry(self, name: str, raw: dict[str, Any]) -> dict[str, Any]:
        transport = "http" if raw.get("url") else "stdio"
        command = None
        if transport == "stdio":
            command = " ".join([str(raw.get("command") or "")] + [str(a) for a in raw.get("args") or []])
        return {
            "name": name,
            "transport": transport,
            "command": command,
            "url": raw.get("url"),
            "args": raw.get("args") or [],
            "env": raw.get("env") or {},
            "headers": raw.get("headers") or {},
            "description": raw.get("description"),
            "enabled": bool(raw.get("enabled", True)),
            "exposure": raw.get("exposure") or "codemode",
            "configured": True,
        }

    def list_config(self) -> list[dict[str, Any]]:
        servers = self.load_config().get("mcpServers") or {}
        return [self._entry(name, raw or {}) for name, raw in servers.items() if isinstance(raw, dict)]

    def _require(self, name: str) -> dict[str, Any]:
        servers = self.load_config().setdefault("mcpServers", {})
        raw = servers.get(name)
        if not isinstance(raw, dict):
            raise ApiError("MCP_NOT_FOUND", f"MCP Server 不存在：{name}")
        return raw

    # -------------------------------------------------------------------- 写入
    def _validate(self, name: str, payload: dict[str, Any], *, creating: bool) -> None:
        problems: list[str] = []
        if not SERVER_NAME_RE.match(name or ""):
            problems.append("name 只允许字母、数字、下划线与中划线")
        if len(name or "") > SERVER_NAME_MAX:
            problems.append(f"name 长度不能超过 {SERVER_NAME_MAX}")
        has_command = bool(payload.get("command"))
        has_url = bool(payload.get("url"))
        if creating and not (has_command or has_url):
            problems.append("stdio 服务器必须给 command，HTTP 服务器必须给 url")
        if has_command and has_url:
            problems.append("command 与 url 只能二选一")
        exposure = payload.get("exposure")
        if exposure is not None and exposure not in EXPOSURES:
            problems.append(f"exposure 只能是 {sorted(EXPOSURES)} 之一")
        if problems:
            raise ApiError("MCP_INVALID", "；".join(problems), details={"field_errors": problems})

    @staticmethod
    def _strip_masked(mapping: dict[str, str]) -> dict[str, str]:
        """把列表接口打码回来的 *** 过滤掉，避免把占位符写进真实配置。"""
        return {k: v for k, v in mapping.items() if v != MASKED_SECRET}

    def add(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        self._validate(name, payload, creating=True)
        cfg = self.load_config()
        servers = cfg.setdefault("mcpServers", {})
        if name in servers and not (payload.get("replace") is True):
            raise ApiError("MCP_INVALID", f"同名 MCP Server 已存在：{name}")
        entry: dict[str, Any] = {}
        if payload.get("command"):
            entry["command"] = payload["command"]
            if payload.get("args"):
                entry["args"] = list(payload["args"])
            if payload.get("env"):
                entry["env"] = self._strip_masked(dict(payload["env"]))
            if payload.get("cwd"):
                entry["cwd"] = payload["cwd"]
        if payload.get("url"):
            entry["url"] = payload["url"]
            if payload.get("headers"):
                entry["headers"] = self._strip_masked(dict(payload["headers"]))
        if payload.get("description"):
            entry["description"] = payload["description"]
        # M1：不采信前端，强制 direct
        entry["exposure"] = "direct"
        entry["enabled"] = bool(payload.get("enabled", True))
        servers[name] = entry
        self.save_config(cfg)
        return self._entry(name, entry)

    def update(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        raw = self._require(name)
        self._validate(name, {**raw, **{k: v for k, v in payload.items() if v is not None}}, creating=False)
        for key in ("command", "url", "description", "cwd"):
            if payload.get(key) is not None:
                raw[key] = payload[key]
        for key in ("args", "env", "headers"):
            value = payload.get(key)
            if value is None:
                continue
            if key in ("env", "headers") and isinstance(value, dict):
                stripped = self._strip_masked(value)
                if value and not stripped:
                    continue  # 前端把打码值原样回传，视为没改
                value = stripped
            raw[key] = value
        if payload.get("exposure") is not None:
            raw["exposure"] = payload["exposure"]
        if payload.get("enabled") is not None:
            raw["enabled"] = bool(payload["enabled"])
        cfg = self.load_config()
        cfg.setdefault("mcpServers", {})[name] = raw
        self.save_config(cfg)
        return self._entry(name, raw)

    def delete(self, name: str) -> None:
        cfg = self.load_config()
        servers = cfg.setdefault("mcpServers", {})
        if name not in servers:
            raise ApiError("MCP_NOT_FOUND", f"MCP Server 不存在：{name}")
        del servers[name]
        self.save_config(cfg)

    def sync_to(self, agent_dir: Path) -> None:
        """把全局 mcp.json 复制进会话 agent-dir（用户级作用域，绕开 project trust）。"""
        agent_dir.mkdir(parents=True, exist_ok=True)
        cfg = self.load_config()
        (agent_dir / "mcp.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    # --------------------------------------------------------------- 真实状态查询
    async def probe(self, agent_dir: Path, *, ttl: float = 3.0, force: bool = False) -> dict[str, Any]:
        key = str(agent_dir)
        now = time.monotonic()
        cached = self._probe_cache.get(key)
        if cached and not force and cached[0] > now:
            return cached[1]
        payload = await self._run_mcp_list(agent_dir)
        self._probe_cache[key] = (now + ttl, payload)
        return payload

    async def _run_mcp_list(self, agent_dir: Path) -> dict[str, Any]:
        pi_bin = self.settings.pi_bin
        errors: list[str] = []
        if not pi_bin:
            return {"servers": [], "errors": ["未找到 pi 可执行文件（PI_BIN）"], "note": None, "raw": None}
        argv = [pi_bin, "--agent-dir", str(agent_dir), "mcp", "list", "--json"]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(agent_dir),
                env=build_env(),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (OSError, FileNotFoundError) as exc:
            return {"servers": [], "errors": [f"无法执行 pi：{exc}"], "note": None, "raw": None}
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self.settings.mcp_probe_timeout_sec
            )
        except asyncio.TimeoutError:
            proc.kill()
            return {
                "servers": [],
                "errors": [f"pi mcp list 超时（{self.settings.mcp_probe_timeout_sec}s）"],
                "note": None,
                "raw": None,
            }
        text = stdout.decode("utf-8", "replace").strip()
        data: dict[str, Any] | None = None
        if text:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                # 可能前后混了日志行，取第一行能解析的 JSON
                for line in text.splitlines():
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            data = json.loads(line)
                            break
                        except json.JSONDecodeError:
                            continue
        if not isinstance(data, dict):
            tail = stderr.decode("utf-8", "replace")[-300:]
            errors.append(f"pi mcp list 输出无法解析：{text[:200]} {tail}".strip())
            return {"servers": [], "errors": errors, "note": None, "raw": None}
        data.setdefault("servers", [])
        data.setdefault("errors", [])
        return data

    def merge_state(self, config_items: list[dict[str, Any]], probe: dict[str, Any]) -> list[dict[str, Any]]:
        """把 mcp.json 的配置项与 `pi mcp list --json` 的真实状态合并成 API 输出。"""
        by_name = {str(s.get("name")): s for s in probe.get("servers") or [] if isinstance(s, dict)}
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in config_items:
            live = by_name.get(item["name"])
            merged = dict(item)
            if live is not None:
                seen.add(item["name"])
                merged["state"] = str(live.get("state") or ("connected" if live.get("enabled") else "disabled"))
                merged["exposure"] = live.get("exposure") or merged["exposure"]
                merged["tools"] = [
                    {"name": t, "fullName": f"mcp__{normalize_server_name(item['name'])}__{t}"}
                    for t in (live.get("tools") or [])
                ]
                merged["error"] = None
                merged["scope"] = live.get("scope")
                merged["source"] = live.get("source")
                if live.get("transport"):
                    merged["transportDetail"] = live.get("transport")
            else:
                merged["tools"] = []
                if not item["enabled"]:
                    merged["state"] = "disabled"
                    merged["error"] = None
                else:
                    merged["state"] = "error"
                    merged["error"] = "pi mcp list 未返回该 server 的状态（可能连接失败或 pi 未就绪）"
            items.append(merged)
        # pi 侧有、本地配置没有的（例如项目级遗留）也一并展示
        for name, live in by_name.items():
            if name in seen:
                continue
            items.append(
                {
                    "name": name,
                    "transport": live.get("transport") and "stdio" or "http",
                    "command": live.get("transport"),
                    "enabled": bool(live.get("enabled")),
                    "exposure": live.get("exposure"),
                    "state": live.get("state"),
                    "tools": [
                        {"name": t, "fullName": f"mcp__{normalize_server_name(name)}__{t}"}
                        for t in (live.get("tools") or [])
                    ],
                    "error": None,
                    "configured": False,
                }
            )
        return items
