"""单个会话：agent-dir 准备 + pi 子进程生命周期 + 一次 run 的事件流。

一个会话一颗子进程（规范 §2.1）。live/mock 两种驱动共用同一套对外接口，
上层 API 层只认 (event, data) 二元组。
"""
from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator

from ..config import Settings
from ..errors import ApiError, error_body
from ..services.mcp import McpService
from ..services.skills import SkillService
from .proc import PiProcess, PiProcessError, PiTimeoutError, build_env
from .translator import EventTranslator, map_error_code

# Mock 驱动固定脚本（规范 §7.1 确定性要求）
MOCK_TEXT = ["北京", "当前", "21℃", "，晴。"]
MOCK_DURATION_MS = 37
MOCK_MCP_DELAY = 0.06


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_session_id() -> str:
    return "s_" + secrets.token_hex(8).upper()[:10]


class RunEmitter:
    """给事件补 seq / runId 并序列化成 SSE 帧（规范 §5.1）。"""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.seq = 0

    def frame(self, event: str, data: dict[str, Any] | None) -> str:
        if event == "__ping__":
            return ": ping\n\n"
        self.seq += 1
        payload: dict[str, Any] = {"seq": self.seq}
        if self.run_id and event != "session_ready":
            payload["runId"] = self.run_id
        payload.update(data or {})
        return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


class AgentSession:
    def __init__(
        self,
        session_id: str,
        settings: Settings,
        skills_svc: SkillService,
        mcp_svc: McpService,
        *,
        title: str | None = None,
        driver: str = "live",
        client_id: str | None = None,
        user_id: str | None = None,
        resumed: bool = False,
    ) -> None:
        self.id = session_id
        self.user_id = user_id
        self.resumed = resumed
        self.settings = settings
        self.skills_svc = skills_svc
        self.mcp_svc = mcp_svc
        self.title = title or "未命名会话"
        self.client_id = client_id

        self.mode = "mock" if driver == "mock" else "live"
        self.degraded_from: str | None = None
        self.degrade_reason: str | None = None
        self.status = "starting"
        self.busy = False
        self.restarts = 0
        self.pending_restart = False
        self.abort_requested = False

        self.created_at = now_iso()
        self.last_activity = time.monotonic()
        self.last_activity_at = self.created_at
        self.started_at = time.monotonic()

        self.messages: list[dict[str, Any]] = []
        self.skills: list[dict[str, Any]] = []
        self.mcp_servers: list[dict[str, Any]] = []
        self.proc: PiProcess | None = None
        self._started = False

    # ------------------------------------------------------------------ 基本信息
    @property
    def agent_dir(self) -> Path:
        return self.settings.agents_dir / self.id

    @property
    def model_info(self) -> dict[str, Any]:
        if self.mode == "mock" and self.degraded_from is None:
            return {"provider": "mock-driver", "id": "mock-driver", "name": "Mock Driver"}
        return {
            "provider": self.settings.model_provider,
            "id": self.settings.model_id,
            "name": self.settings.model_name,
            # 真实请求会打到这个端点（pi 只从 models.json 的 baseUrl 取），一并暴露便于对账
            "baseUrl": self.settings.model_base_url,
        }

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None

    def touch(self) -> None:
        self.last_activity = time.monotonic()
        self.last_activity_at = now_iso()

    def reserve_run(self) -> None:
        """原子占位：busy 直接 409，避免两个并发 chat 都通过"先检查后执行"。"""
        if self.status == "closed":
            raise ApiError("SESSION_NOT_FOUND", f"会话不存在：{self.id}")
        if self.busy:
            raise ApiError("SESSION_BUSY", "会话正在执行，请稍候或先中断")
        self.busy = True
        self.status = "busy"
        self.touch()

    # -------------------------------------------------------------------- 启动
    async def start(self) -> None:
        self.status = "starting"
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        self._write_models_json()
        self.mcp_svc.sync_to(self.agent_dir)
        self.skills_svc.sync_to(self.agent_dir)

        if self.mode == "live":
            try:
                await self._spawn()
            except (PiProcessError, PiTimeoutError) as exc:
                if self.degraded_from is None and self._allow_degrade:
                    self.mode = "mock"
                    self.degraded_from = "live"
                    self.degrade_reason = str(exc)
                    self.status = "degraded"
                    self.skills = await self._query_skills()
                    self.mcp_servers = await self._query_mcp()
                    self._started = True
                    return
                self.status = "degraded"
                raise ApiError("PI_UNAVAILABLE", f"pi 子进程启动失败：{exc}") from exc

        self.skills = await self._query_skills()
        self.mcp_servers = await self._query_mcp()
        self.status = "degraded" if self.degraded_from else "ready"
        self._started = True
        self.started_at = time.monotonic()

    @property
    def _allow_degrade(self) -> bool:
        """pi 起不来时能否降级到内置 Mock 驱动。

        只有两种情况允许：
        1. 显式开了 `PI_ALLOW_DEGRADE=1`；
        2. 驱动是 auto **且真实模型压根没配**（跑的是 mock 端点，降级不改变事实）。
        真实 LLM 配置在场时一律不许降级 —— 否则用户会收到「答非所问但 status=ready」，
        这正是本次 bug 最恶劣的表现。
        """
        if self.settings.allow_degrade:
            return True
        return self.settings.driver == "auto" and not self.settings.real_model_configured

    def _write_models_json(self) -> None:
        if not self.settings.model_base_url:
            return
        data = {
            "$schema": "https://pi.dev/schemas/models.schema.json",
            "providers": {
                self.settings.model_provider: {
                    "baseUrl": self.settings.model_base_url,
                    "api": self.settings.model_api,
                    # 规范 §3.4：只写变量名，后端不落明文 key
                    "apiKey": "${" + self.settings.api_key_env + "}",
                    "models": [
                        {
                            "id": self.settings.model_id,
                            "name": self.settings.model_name,
                            "contextWindow": self.settings.model_context_window,
                            "maxTokens": self.settings.model_max_tokens,
                        }
                    ],
                }
            },
        }
        (self.agent_dir / "models.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def _argv(self) -> list[str]:
        if not self.settings.pi_bin:
            raise PiProcessError("未找到 pi 可执行文件，请设置 PI_BIN 或先执行 npm install")
        argv = [
            self.settings.pi_bin,
            "--mode",
            "rpc",
            # 会话落盘到 runtime/pi-sessions：进程重启、用户下次进来都能续上下文
            "--session-id",
            self.id,
            "--session-dir",
            str(self.settings.pi_sessions_dir),
            "--agent-dir",
            str(self.agent_dir),
        ]
        if self.settings.model_base_url:
            argv += ["--provider", self.settings.model_provider, "--model", self.settings.model_id]
        if self.settings.tools:
            argv += ["--tools", self.settings.tools]
        return argv

    async def _spawn(self) -> None:
        self.proc = PiProcess(
            self._argv(),
            cwd=self.settings.session_cwd or str(self.agent_dir),
            env=build_env({self.settings.api_key_env: self.settings.api_key_value}),
            log_path=self.settings.logs_dir / f"{self.id}.jsonl",
        )
        await self.proc.start()
        # 握手：确认子进程真的在按协议应答
        await self.proc.send({"id": "boot-1", "type": "get_state"}, timeout=30)

    # ------------------------------------------------------------------ 关闭/重启
    async def _stop_proc(self) -> None:
        if self.proc is not None:
            await self.proc.stop()
            self.proc = None

    async def restart(self) -> bool:
        """配置热生效 = 重启子进程；busy 会话打 pendingRestart 标记。"""
        if self.busy:
            self.pending_restart = True
            return False
        self.status = "restarting"
        await self._stop_proc()
        self.pending_restart = False
        self.restarts += 1
        await self.start()
        return True

    async def close(self) -> None:
        await self._stop_proc()
        self.status = "closed"
        shutil.rmtree(self.agent_dir, ignore_errors=True)

    async def abort(self) -> None:
        self.abort_requested = True
        if self.proc is not None and self.proc.alive:
            try:
                await self.proc.send({"id": f"abort-{secrets.token_hex(3)}", "type": "abort"}, timeout=10)
            except (PiProcessError, PiTimeoutError):
                pass

    # -------------------------------------------------------------- 能力真实查询
    async def _query_skills(self) -> list[dict[str, Any]]:
        """live 用 get_commands 真实查询（skill:<name> 才是"Pi 真看见了"）；mock 用目录清单。"""
        if self.mode == "live" and self.proc is not None and self.proc.alive:
            try:
                resp = await self.proc.send(
                    {"id": f"cmd-{secrets.token_hex(3)}", "type": "get_commands"}, timeout=30
                )
            except (PiProcessError, PiTimeoutError):
                return self._skills_from_dir()
            commands = ((resp.get("data") or {}).get("commands")) or []
            out: list[dict[str, Any]] = []
            for cmd in commands:
                name = str(cmd.get("name") or "")
                if not name.startswith("skill:"):
                    continue
                skill_name = name[len("skill:") :]
                out.append(
                    {
                        "name": skill_name,
                        "description": str(cmd.get("description") or self._skill_desc(skill_name)),
                        "source": "skill",
                    }
                )
            return out
        return self._skills_from_dir()

    def _skills_from_dir(self) -> list[dict[str, Any]]:
        out = []
        skills_root = self.agent_dir / "skills"
        if not skills_root.exists():
            return out
        for path in sorted(skills_root.iterdir()):
            if (path / "SKILL.md").exists():
                out.append({"name": path.name, "description": self._skill_desc(path.name)})
        return out

    def _skill_desc(self, name: str) -> str:
        try:
            return self.skills_svc.get(name).get("description") or ""
        except ApiError:
            return ""

    async def _query_mcp(self) -> list[dict[str, Any]]:
        probe = await self.mcp_svc.probe(self.agent_dir, force=True)
        items = self.mcp_svc.merge_state(self.mcp_svc.list_config(), probe)
        return [
            {"name": i["name"], "state": i.get("state"), "enabled": i.get("enabled"), "tools": [t["name"] for t in i.get("tools") or []]}
            for i in items
        ]

    def mcp_tool_names(self) -> list[dict[str, Any]]:
        """给 mock 驱动用：真实存在的 server + tool 名。"""
        return [s for s in self.mcp_servers if s.get("enabled", True)]

    # ------------------------------------------------------------------ 状态输出
    def to_public(self, *, detail: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "sessionId": self.id,
            "title": self.title,
            "status": self.status,
            "createdAt": self.created_at,
            "model": self.model_info,
            "driver": self.mode,
            "skills": [{"name": s["name"], "description": s.get("description", "")} for s in self.skills],
            "mcpServers": self.mcp_servers,
            "pi": {"pid": self.pid, "restarts": self.restarts},
            "messageCount": len(self.messages),
            "lastActivityAt": self.last_activity_at,
            "userId": self.user_id,
            "resumed": self.resumed,
        }
        if detail:
            data["pendingRestart"] = self.pending_restart
            data["pi"]["uptimeSec"] = int(time.monotonic() - self.started_at)
            data["degradedFrom"] = self.degraded_from
            data["degradeReason"] = self.degrade_reason
            data["skills"] = [{"name": s["name"], "enabled": True} for s in self.skills]
        return data

    # ------------------------------------------------------------------ 问答流
    async def stream_prompt(
        self, message: str, request_id: str | None = None, *, reserved: bool = False
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """一次 run 的事件流。yield (event, data)，由 API 层补 seq 并转 SSE 帧。"""
        if self.busy and not reserved:
            raise ApiError("SESSION_BUSY", "会话正在执行，请稍候或先中断")
        if self.status == "closed":
            raise ApiError("SESSION_NOT_FOUND", f"会话不存在：{self.id}")

        self.busy = True
        self.status = "busy"
        self.abort_requested = False
        self.touch()
        run_id = "run_" + secrets.token_hex(4)

        try:
            yield (
                "session_ready",
                {
                    "sessionId": self.id,
                    "model": {"provider": self.model_info["provider"], "id": self.model_info["id"]},
                    "skills": [{"name": s["name"]} for s in self.skills],
                    "mcpServers": [{"name": s["name"], "state": s.get("state")} for s in self.mcp_servers],
                    "driver": self.mode,
                },
            )
            yield (
                "run_started",
                {"runId": run_id, "requestId": request_id, "at": now_iso()},
            )
            self.messages.append({"role": "user", "text": message, "at": now_iso()})

            generator = (
                self._run_live(message, run_id) if self.mode == "live" else self._run_mock(message, run_id)
            )
            async for ev in generator:
                yield ev
        finally:
            self.busy = False
            if self.status != "closed":
                self.status = "degraded" if self.degraded_from else "ready"
            self.touch()
            if self.pending_restart:
                self.pending_restart = False
                asyncio.create_task(self._deferred_restart())

    async def _deferred_restart(self) -> None:
        try:
            await self.restart()
        except Exception:  # noqa: BLE001 - 后台重启失败不应影响前台
            self.status = "degraded"

    # -------------------------------------------------------------------- live
    async def _run_live(self, message: str, run_id: str) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        if self.proc is None or not self.proc.alive:
            # 崩溃自愈：下次请求前自动 respawn（规范 §2.3）
            try:
                await self._spawn()
                self.restarts += 1
                self.skills = await self._query_skills()
                self.mcp_servers = await self._query_mcp()
            except (PiProcessError, PiTimeoutError) as exc:
                yield ("run_error", error_body("PI_UNAVAILABLE", f"pi 子进程不可用：{exc}", True))
                yield ("done", {"runId": run_id, "stopReason": "error", "messageCount": len(self.messages)})
                return

        translator = EventTranslator(self.agent_dir / "skills", self.mcp_servers, message)
        translator.set_skills(self.skills)
        for ev in translator.initial_events():
            yield ev

        assert self.proc is not None
        try:
            resp = await self.proc.send(
                {"id": f"p-{secrets.token_hex(4)}", "type": "prompt", "message": message}, timeout=45
            )
        except (PiProcessError, PiTimeoutError) as exc:
            yield ("run_error", error_body("PI_PROTOCOL_ERROR", f"发送 prompt 失败：{exc}", True))
            yield ("done", {"runId": run_id, "stopReason": "error", "messageCount": len(self.messages)})
            return

        if not resp.get("success"):
            raw = str(resp.get("error") or "prompt 被拒绝")
            code = map_error_code(raw)
            yield ("run_error", error_body(code, raw, code == "MODEL_UNAVAILABLE"))
            yield ("done", {"runId": run_id, "stopReason": "error", "messageCount": len(self.messages)})
            return

        deadline = time.monotonic() + self.settings.run_timeout_sec
        settled = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                yield (
                    "run_error",
                    error_body("PI_PROTOCOL_ERROR", f"本轮超过 {self.settings.run_timeout_sec}s 硬超时", True),
                )
                break
            try:
                rec = await self.proc.next_event(timeout=min(self.settings.heartbeat_sec, remaining))
            except PiTimeoutError:
                yield ("__ping__", {})
                continue
            except PiProcessError as exc:
                yield ("run_error", error_body("PI_PROTOCOL_ERROR", str(exc), True))
                break

            for ev in translator.feed(rec):
                yield ev
            if rec.get("type") == "agent_settled":
                settled = True
                break

        self.messages.extend(translator.messages)
        self.touch()
        stop_reason = translator.stop_reason if settled else "error"
        if self.abort_requested and settled:
            stop_reason = "aborted"
        yield ("done", {"runId": run_id, "stopReason": stop_reason, "messageCount": len(self.messages)})

    # -------------------------------------------------------------------- mock
    async def _run_mock(self, message: str, run_id: str) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        translator = EventTranslator(self.agent_dir / "skills", self.mcp_servers, message)
        translator.set_skills(self.skills)
        for ev in translator.initial_events():
            yield ev
            await asyncio.sleep(MOCK_MCP_DELAY)
        if self.abort_requested:
            yield ("done", {"runId": run_id, "stopReason": "aborted", "messageCount": len(self.messages)})
            return

        server = next((s for s in self.mcp_tool_names() if s.get("tools")), None)
        if server is not None:
            tool = server["tools"][0]
            call_id = "call_mock_1"
            args = {"city": "北京"}
            yield (
                "mcp_call_started",
                {
                    "callId": call_id,
                    "server": server["name"],
                    "tool": tool,
                    "fullName": f"mcp__{server['name'].replace('-', '_')}__{tool}",
                    "args": args,
                },
            )
            await asyncio.sleep(MOCK_MCP_DELAY)
            output = json.dumps({"city": "北京", "temp": 21, "cond": "晴"}, ensure_ascii=False)
            yield (
                "mcp_call_finished",
                {
                    "callId": call_id,
                    "server": server["name"],
                    "tool": tool,
                    "isError": False,
                    "durationMs": MOCK_DURATION_MS,
                    "outputText": output,
                },
            )
            self.messages.append(
                {
                    "role": "tool",
                    "server": server["name"],
                    "tool": tool,
                    "args": args,
                    "isError": False,
                    "outputText": output,
                }
            )
            await asyncio.sleep(MOCK_MCP_DELAY)

        for delta in MOCK_TEXT:
            if self.abort_requested:
                break
            yield ("text_delta", {"delta": delta})
            await asyncio.sleep(MOCK_MCP_DELAY)

        text = "".join(MOCK_TEXT)
        self.messages.append({"role": "assistant", "text": text, "at": now_iso()})
        yield (
            "final_answer",
            {
                "messageId": f"msg_{len(self.messages)}",
                "text": text,
                "stopReason": "stop",
                "usage": {"input": 412, "output": 9, "totalTokens": 421},
            },
        )
        stop_reason = "aborted" if self.abort_requested else "stop"
        yield ("done", {"runId": run_id, "stopReason": stop_reason, "messageCount": len(self.messages)})


def session_env_preview(settings: Settings) -> dict[str, str]:
    """给 /api/health 用：脱敏后的关键环境变量。"""
    key = settings.api_key_value or ""
    masked = (key[:2] + "***" + key[-2:]) if len(key) > 4 else "***"
    return {
        "PI_DRIVER": settings.driver,
        "PI_MODEL_PROVIDER": settings.model_provider,
        "PI_MODEL_ID": settings.model_id,
        # endpoint 是排障最关键的一行：配了真实端点却打到 mock 就是这里对不上
        "PI_MODEL_BASE_URL": settings.model_base_url or "(未配置)",
        "PI_MODEL_BASE_URL_SOURCE": settings.model_base_url_source,
        "PI_ALLOW_DEGRADE": "1" if settings.allow_degrade else "0",
        "PI_API_KEY": masked,
        "PI_RUNTIME_DIR": str(settings.runtime_dir),
        "PI_BIN": settings.pi_bin or "",
        "PI_TOOLS": settings.tools,
    }


__all__ = ["AgentSession", "RunEmitter", "new_session_id", "now_iso", "session_env_preview"]
