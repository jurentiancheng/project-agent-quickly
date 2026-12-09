"""Pi 原生事件 → 我方 SSE 事件的唯一翻译层（规范 §5.4）。

两条硬断言（本仓库实测踩出来的）：
1. 绝不能用 message_end / agent_end 判定 run 结束 —— 必须等 agent_settled；
2. skill_invoked 是**推导事件**，Pi 没有"技能被选中"这种原生事件：
   - 用户消息以 /skill:<name> 开头 → via="command"
   - 模型调 read 读了 <agent-dir>/skills/<name>/SKILL.md → via="read"
   - 前端必须容忍"技能生效但没触发 skill_invoked"
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

SKILL_COMMAND_PREFIX = "/skill:"
MCP_TOOL_PREFIX = "mcp__"

# 规范 §5.3：outputText / text 必须截断
OUTPUT_TEXT_LIMIT = 2000
FINAL_TEXT_LIMIT = 8000

_NON_WORD = re.compile(r"[^A-Za-z0-9_]")


def normalize_server_name(name: str) -> str:
    """规范 M2：server 名里除字母数字下划线外的字符全部替换成 _。"""
    return _NON_WORD.sub("_", name)


def _content_text(content: Any) -> str:
    """从 message.content（字符串或 block 数组）里取纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in (None, "text"):
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return ""


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


class EventTranslator:
    """有状态的翻译器：一条 run 一个实例。"""

    def __init__(
        self,
        skills_root: str | Path,
        mcp_servers: list[dict[str, Any]] | None = None,
        user_message: str = "",
    ) -> None:
        self.skills_root = Path(str(skills_root)).resolve()
        self.mcp_servers = mcp_servers or []
        self.user_message = user_message

        self.final_emitted = False
        self.stop_reason = "stop"
        # 模型侧硬失败（连接被拒 / 401 / 超时）：必须变成 run_error，不能伪装成正常空回答
        self.model_error: str | None = None
        self.error_emitted = False
        self.usage: dict[str, Any] = {}
        self.message_count = 0
        # 逐轮累积：pi 的 text_delta 是增量的，final_answer 用 message_end 的权威内容
        self.text_parts: list[str] = []
        self.tool_calls: dict[str, dict[str, Any]] = {}
        self.skill_names: list[str] = []
        # 供 GET /api/sessions/{id}/messages 复用的结构化消息
        self.messages: list[dict[str, Any]] = []
        # 诊断日志（不进 SSE）
        self.logs: list[str] = []
        # 当前会话已加载技能（来自 get_commands 的真实查询结果）
        self._skills_cache: list[dict[str, Any]] = []

    def set_skills(self, skills: list[dict[str, Any]]) -> None:
        self._skills_cache = skills or []

    # ------------------------------------------------------------------ 入口
    def initial_events(self) -> list[tuple[str, dict[str, Any]]]:
        """run_started 之后、模型事件之前要发的推导事件。

        只有「会话里真的加载了这个技能」才发 skill_invoked：
        技能被停用后用户仍可能手输 `/skill:<name>`，此时 Pi 不会展开命令、模型也拿不到
        SKILL.md —— 那就不是「技能被调用」。若照发，前端轨迹会出现一张「已停用技能仍在被调用」
        的假卡片（联调实测踩到）。未加载时只写诊断日志。
        """
        events: list[tuple[str, dict[str, Any]]] = []
        name = self.command_skill_name()
        if name:
            if not self.skill_loaded(name):
                self.logs.append(f"skill_command_ignored {name}（未加载：技能已停用或不存在）")
                return events
            self.skill_names.append(name)
            events.append(
                (
                    "skill_invoked",
                    {
                        "skill": {"name": name, "description": self._skill_description(name)},
                        "via": "command",
                    },
                )
            )
        return events

    def skill_loaded(self, name: str) -> bool:
        """技能是否真的在本会话的 agent-dir 里（= Pi 能不能看见它）。

        `_skills_cache` 来自 `get_commands` 的真实查询；缓存为空（查询失败）时退到
        `<agent-dir>/skills/<name>/SKILL.md` 是否存在 —— 两者都是「Pi 侧的真相」。
        """
        if any(str(s.get("name") or "") == name for s in self._skills_cache):
            return True
        try:
            return (Path(self.skills_root) / name / "SKILL.md").exists()
        except OSError:
            return False

    def command_skill_name(self) -> str | None:
        text = (self.user_message or "").lstrip()
        if not text.startswith(SKILL_COMMAND_PREFIX):
            return None
        rest = text[len(SKILL_COMMAND_PREFIX) :]
        name = re.split(r"[\s/]", rest, maxsplit=1)[0].strip()
        return name or None

    # ------------------------------------------------------------------ 主流程
    def feed(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        rtype = rec.get("type")
        handler = getattr(self, f"_on_{rtype}", None)
        if handler is None:
            return []
        return handler(rec) or []

    # -------------------------------------------------------------- 事件处理
    def _on_agent_start(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        self.logs.append("agent_start")
        return []

    def _on_agent_end(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        # P4：agent_end ≠ 结束，只记日志
        self.logs.append(f"agent_end willRetry={rec.get('willRetry')}")
        return []

    def _on_turn_start(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        return []

    def _on_turn_end(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        return []

    def _on_message_start(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        return []

    def _on_message_update(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        if rec.get("usage"):
            self.usage = rec["usage"] or self.usage
        ev = rec.get("assistantMessageEvent") or {}
        etype = ev.get("type")
        if etype == "text_delta":
            delta = ev.get("delta") or ""
            if delta:
                self.text_parts.append(delta)
                return [("text_delta", {"delta": delta})]
            return []
        if etype == "thinking_delta":
            delta = ev.get("delta") or ""
            return [("thinking_delta", {"delta": delta})] if delta else []
        if etype == "toolcall_end":
            call = ev.get("toolCall") or {}
            self.tool_calls[call.get("id", "")] = {
                "name": call.get("name"),
                "arguments": call.get("arguments"),
            }
        return []

    def _on_message_end(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        message = rec.get("message") or {}
        role = message.get("role")
        if role == "user":
            # 用户消息由 Session 在 run 开始时落表，这里不重复记
            return []
        if role != "assistant":
            return []
        stop_reason = message.get("stopReason")
        text = _content_text(message.get("content"))
        if stop_reason == "error":
            # 硬断言 3：模型连不上（ECONNREFUSED / 401 / 超时）绝不能变成「一次正常的空回答」。
            # Pi 会自己重试 3 次，这里只记录；真正的 run_error 在 auto_retry_end（重试耗尽）
            # 或 agent_settled（没有重试）时发一次，避免刷出多条。
            self.model_error = str(message.get("errorMessage") or "模型调用失败")
            self.stop_reason = "error"
            self.logs.append(f"model_error {self.model_error}")
            return []
        if stop_reason == "toolUse":
            # 中间轮：只有工具调用，不发 final_answer（规范 §5.4）
            self.logs.append("assistant toolUse turn")
            return []
        if stop_reason in {"stop", "length", "maxTokens", None} and not self.final_emitted:
            self.final_emitted = True
            self.stop_reason = "stop"
            clipped, truncated = _truncate(text, FINAL_TEXT_LIMIT)
            if truncated:
                self.logs.append(f"final_answer 截断，原长 {len(text)}")
            self.message_count += 1
            self.messages.append(
                {"role": "assistant", "text": clipped, "at": _ts(message.get("timestamp"))}
            )
            usage = message.get("usage") or self.usage or {}
            return [
                (
                    "final_answer",
                    {
                        "messageId": f"msg_{self.message_count}",
                        "text": clipped,
                        "stopReason": "stop",
                        "truncated": truncated,
                        "usage": {
                            "input": usage.get("input", 0),
                            "output": usage.get("output", 0),
                            "totalTokens": usage.get("totalTokens", 0),
                        },
                    },
                )
            ]
        if stop_reason == "aborted":
            self.stop_reason = "aborted"
        return []

    def _on_tool_execution_start(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        tool_name = rec.get("toolName") or ""
        args = rec.get("args") or {}
        call_id = rec.get("toolCallId") or ""
        if tool_name.startswith(MCP_TOOL_PREFIX):
            server, tool = self._resolve_mcp_tool(tool_name)
            return [
                (
                    "mcp_call_started",
                    {
                        "callId": call_id,
                        "server": server,
                        "tool": tool,
                        "fullName": tool_name,
                        "args": args,
                    },
                )
            ]
        if tool_name == "read":
            skill = self._skill_from_path(args.get("path") if isinstance(args, dict) else None)
            if skill:
                self.skill_names.append(skill)
                return [
                    (
                        "skill_invoked",
                        {
                            "skill": {
                                "name": skill,
                                "description": self._skill_description(skill),
                            },
                            "via": "read",
                        },
                    )
                ]
            return []
        # bash / grep 等：Demo 前端不展示非 MCP 工具，只记日志（规范 §5.4）
        self.logs.append(f"tool_execution_start {tool_name}")
        return []

    def _on_tool_execution_end(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        tool_name = rec.get("toolName") or ""
        result = rec.get("result") or {}
        details = result.get("details") if isinstance(result, dict) else None
        details = details or {}
        if tool_name.startswith(MCP_TOOL_PREFIX):
            # R3：details.{server,tool} 是最可靠反解，不用字符串拼接
            if details.get("server") or details.get("tool"):
                server, tool = details.get("server"), details.get("tool")
            else:
                server, tool = self._resolve_mcp_tool(tool_name)
            output_text = _content_text(result.get("content")) if isinstance(result, dict) else ""
            clipped, truncated = _truncate(output_text, OUTPUT_TEXT_LIMIT)
            if truncated:
                self.logs.append(f"mcp output 截断，原长 {len(output_text)}")
            data = {
                "callId": rec.get("toolCallId") or "",
                "server": server,
                "tool": tool,
                "isError": bool(rec.get("isError")),
                "durationMs": rec.get("durationMs", 0) or 0,
                "outputText": clipped,
                "truncated": truncated,
            }
            structured = result.get("structuredContent") if isinstance(result, dict) else None
            if isinstance(structured, dict) and "structuredContent" in structured:
                # pi 会把整个 MCP CallToolResult 塞进 structuredContent，这里拆一层，
                # 前端拿到的就是真正的结构化结果
                structured = structured["structuredContent"]
            if structured is not None:
                data["structuredContent"] = structured
            self.messages.append(
                {
                    "role": "tool",
                    "server": server,
                    "tool": tool,
                    "args": (self.tool_calls.get(rec.get("toolCallId") or "") or {}).get(
                        "arguments"
                    ),
                    "isError": data["isError"],
                    "outputText": clipped,
                }
            )
            return [("mcp_call_finished", data)]
        if tool_name == "bash" and self.skill_names:
            # 技能脚本执行结果：挂在日志里（规范 §5.4 可选）
            out = _content_text(result.get("content")) if isinstance(result, dict) else ""
            self.logs.append(f"skill script output ({self.skill_names[-1]}): {out[:300]}")
        return []

    def _on_auto_retry_start(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        self.logs.append(
            f"auto_retry_start {rec.get('attempt')}/{rec.get('maxAttempts')} "
            f"error={rec.get('errorMessage')}"
        )
        return []

    def _on_auto_retry_end(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        """重试耗尽：这才是模型侧失败的终局，发一次 run_error。"""
        if rec.get("success") is False:
            self.model_error = str(rec.get("finalError") or self.model_error or "模型调用失败")
            self.stop_reason = "error"
            return self._emit_model_error()
        return []

    def _on_agent_settled(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        self.stop_reason = "aborted" if rec.get("aborted") else "stop"
        if self.model_error and not rec.get("aborted"):
            # 没有重试、或重试结束但没发过 run_error：在收尾这一帧补上
            self.stop_reason = "error"
            return self._emit_model_error()
        return []

    def _emit_model_error(self) -> list[tuple[str, dict[str, Any]]]:
        if self.error_emitted or not self.model_error:
            return []
        self.error_emitted = True
        return [
            (
                "run_error",
                {
                    "code": map_error_code(self.model_error),
                    "message": self.model_error,
                    "retryable": True,
                },
            )
        ]

    def _on_response(self, rec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        # 迟到/主动的 response 记录（例如 parse 错误）：转成 run_error
        if rec.get("success") is False:
            return [
                (
                    "run_error",
                    {
                        "code": map_error_code(str(rec.get("error") or "")),
                        "message": str(rec.get("error") or "未知协议错误"),
                        "retryable": True,
                    },
                )
            ]
        return []

    # ------------------------------------------------------------------ 工具
    def _resolve_mcp_tool(self, full_name: str) -> tuple[str | None, str | None]:
        if not full_name.startswith(MCP_TOOL_PREFIX):
            return None, None
        rest = full_name[len(MCP_TOOL_PREFIX) :]
        for server in self.mcp_servers:
            name = str(server.get("name") or "")
            if not name:
                continue
            norm = normalize_server_name(name)
            if rest == norm:
                return name, None
            if rest.startswith(norm + "__"):
                return name, rest[len(norm) + 2 :]
        if "__" in rest:
            server, tool = rest.rsplit("__", 1)
            return server, tool
        return rest or None, None

    def _skill_from_path(self, path: Any) -> str | None:
        if not isinstance(path, str) or not path:
            return None
        try:
            resolved = Path(path)
            if not resolved.is_absolute():
                resolved = (self.skills_root / resolved)
            resolved = resolved.resolve()
            rel = resolved.relative_to(self.skills_root)
        except (ValueError, OSError):
            return None
        parts = rel.parts
        return parts[0] if parts else None

    def _skill_description(self, name: str) -> str:
        for skill in self._skills_cache:
            if skill.get("name") == name:
                return str(skill.get("description") or "")
        return ""


def map_error_code(raw: str) -> str:
    """把 Pi 的 error 文案映射成规范 §4 的错误码。"""
    low = raw.lower()
    if (
        "api key" in low
        or "no model" in low
        or "not logged in" in low
        or "401" in low
        # 连不上 / 连错端点：这是模型不可用，不是协议错误（本次 bug 的典型表现）
        or "connection" in low
        or "econnrefused" in low
        or "enotfound" in low
        or "connect " in low
        or "timeout" in low
    ):
        return "MODEL_UNAVAILABLE"
    if "parse" in low or "json" in low:
        return "PI_PROTOCOL_ERROR"
    return "PI_PROTOCOL_ERROR"


def _ts(value: Any) -> str | None:
    """Pi 的时间戳是毫秒整数，转 ISO-8601（带本地时区）。"""
    if not isinstance(value, (int, float)):
        return None
    from datetime import datetime

    return datetime.fromtimestamp(value / 1000).astimezone().isoformat(timespec="seconds")
