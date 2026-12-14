#!/usr/bin/env python3
"""OpenAI 兼容的 Mock 模型服务：让 pi 在没有真实 key 的情况下跑通完整事件链。

用途：`PI_DRIVER=live` 时把模型指向本服务（PI_MODEL_BASE_URL=http://127.0.0.1:8899/v1），
就能用**真实 pi 子进程 + 真实 MCP Server** 演示「MCP 工具调用 → 流式文本 → settled」。

行为（确定性，方便断言）：
- 第一轮：问题含「天气/气温/weather」→ 调 MCP 工具 get_weather；含「计算/算术/+*-/」且配了
  MOCK_CALC_SKILL_DIR → 调 bash 跑技能脚本；否则直接回文本。
- 第二轮（已收到 tool 结果）：根据工具输出拼最终中文回答。

启动：
    python3 backend/tools/mock_model_server.py --port 8899
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CITY_HINTS = ["北京", "上海", "深圳", "广州", "杭州", "成都"]
DEFAULT_CITY = "北京"


def sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def pick_city(text: str) -> str:
    for city in CITY_HINTS:
        if city in text:
            return city
    return DEFAULT_CITY


def last_user_text(messages: list[dict]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "".join(
                    str(b.get("text", "")) for b in content if isinstance(b, dict)
                )
    return ""


def tool_outputs(messages: list[dict]) -> list[str]:
    """只取「最后一条 user 消息之后」的 tool 结果（= 本轮的工具输出）。

    多轮对话里历史 tool 消息会随上下文一起送来。若全量取用，第二轮会复用上一轮的结果：
    联调实测「/skill:calculator 3*7+1」被答成「北京当前 21℃，晴。」（上一轮 MCP 天气的返回值），
    属于典型的上下文串味，必须按轮切分。
    """
    start = 0
    for idx in range(len(messages) - 1, -1, -1):
        if messages[idx].get("role") == "user":
            start = idx + 1
            break
    outs: list[str] = []
    for msg in messages[start:]:
        if msg.get("role") == "tool":
            content = msg.get("content")
            if isinstance(content, str):
                outs.append(content)
            elif isinstance(content, list):
                outs.append(
                    "".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
                )
    return outs


class MockModelConfig:
    def __init__(self, args: argparse.Namespace) -> None:
        self.weather_tool = args.weather_tool or os.environ.get(
            "MOCK_WEATHER_TOOL", "mcp__mock_weather__get_weather"
        )
        self.calc_skill_dir = args.calc_skill_dir or os.environ.get("MOCK_CALC_SKILL_DIR", "")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    config: MockModelConfig

    def log_message(self, fmt: str, *a: object) -> None:  # noqa: A003
        sys.stderr.write("[mock-model] " + (fmt % a) + "\n")

    # ------------------------------------------------------------------ helpers
    def _chunk_base(self, model: str) -> dict:
        return {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "model": model}

    def _write(self, payload: str) -> None:
        data = payload.encode("utf-8")
        self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
        self.wfile.flush()

    # --------------------------------------------------------------------- POST
    def do_POST(self) -> None:  # noqa: N802
        if not self.path.rstrip("/").endswith("chat/completions"):
            self.send_error(404)
            return
        length = int(self.headers.get("content-length", 0) or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self.send_error(400)
            return
        model = body.get("model", "mock-model")
        messages = body.get("messages") or []
        tool_names = [
            (t.get("function") or {}).get("name")
            for t in (body.get("tools") or [])
            if isinstance(t, dict)
        ]
        tool_names = [n for n in tool_names if n]
        user_text = last_user_text(messages)
        outputs = tool_outputs(messages)
        self.log_message(
            "req: tools=%d %s | user=%r | tool_outputs=%d",
            len(tool_names),
            tool_names[:8],
            user_text[:80],
            len(outputs),
        )

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        base = self._chunk_base(model)
        has_tool_result = bool(outputs)

        if not has_tool_result:
            call = self._decide_tool_call(user_text, tool_names)
            if call is not None:
                name, args = call
                self.log_message("tool_call -> %s %s", name, json.dumps(args, ensure_ascii=False))
                self._write(
                    sse(
                        {
                            **base,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": ""},
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )
                )
                self._write(
                    sse(
                        {
                            **base,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_mock_1",
                                                "type": "function",
                                                "function": {"name": name, "arguments": ""},
                                            }
                                        ]
                                    },
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )
                )
                self._write(
                    sse(
                        {
                            **base,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "function": {
                                                    "arguments": json.dumps(args, ensure_ascii=False)
                                                },
                                            }
                                        ]
                                    },
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )
                )
                self._write(
                    sse(
                        {
                            **base,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                        }
                    )
                )
                self._write("data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
                return

        answer = self._compose_answer(user_text, outputs)
        self.log_message("final text: %s", answer)
        for piece in self._chunks(answer):
            self._write(
                sse(
                    {
                        **base,
                        "choices": [
                            {"index": 0, "delta": {"content": piece}, "finish_reason": None}
                        ],
                    }
                )
            )
        self._write(
            sse({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        )
        self._write("data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    # ------------------------------------------------------------------ 决策逻辑
    def _decide_tool_call(self, text: str, tool_names: list[str]) -> tuple[str, dict] | None:
        weather_tool = next((n for n in tool_names if n == self.config.weather_tool), None) or next(
            (n for n in tool_names if "weather" in n), None
        )
        if weather_tool and re.search(r"天气|气温|weather|下雨|温度", text, re.I):
            return weather_tool, {"city": pick_city(text)}
        if self.config.calc_skill_dir and "bash" in tool_names:
            expr = self._extract_expr(text)
            if expr:
                script = os.path.join(self.config.calc_skill_dir, "scripts", "calc.py")
                return "bash", {"command": f'python3 "{script}" "{expr}"'}
        if tool_names and re.search(r"查询|检索|搜索|知识库", text):
            # 任意 MCP 服务：优先 search 类工具，参数按最常见的 query 传
            tool = next((n for n in tool_names if "search" in n.lower()), tool_names[0])
            return tool, {"query": text[-40:]}
        return None

    @staticmethod
    def _extract_expr(text: str) -> str | None:
        """从（可能已被技能正文污染的）消息里抽一个真正的算术表达式。

        注意：/skill:<name> 被 pi 展开后，user 消息里会带上整段 SKILL.md 正文，
        里面可能有 "+ - * / // % **" 这类运算符清单 —— 所以必须要求"数字 运算符 数字"。
        """
        candidates = re.findall(r"\d+(?:\s*(?:\*\*|[+\-*/%])\s*\d+)+", text)
        if not candidates:
            return None
        return candidates[-1].strip()

    @staticmethod
    def _compose_answer(user_text: str, outputs: list[str]) -> str:
        for out in outputs:
            try:
                data = json.loads(out)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(data, dict) and "temp" in data:
                return f"{data.get('city', '')}当前 {data['temp']}℃，{data.get('cond', '')}。"
            if isinstance(data, dict) and "value" in data:
                return f"{data.get('expr', '')} 的结果是 {data['value']}。"
        for out in outputs:
            text = (out or "").strip()
            if text:
                return f"工具返回：{text[:200]}"
        return "我已经收到你的问题，但没有可用工具返回数据，请检查技能与 MCP 配置。"

    @staticmethod
    def _chunks(text: str, size: int = 4) -> list[str]:
        return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def main() -> None:
    parser = argparse.ArgumentParser(description="OpenAI 兼容 mock 模型服务")
    parser.add_argument("--port", type=int, default=int(os.environ.get("MOCK_MODEL_PORT", "8899")))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--weather-tool", default="")
    parser.add_argument("--calc-skill-dir", default="")
    args = parser.parse_args()
    Handler.config = MockModelConfig(args)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    sys.stderr.write(
        f"[mock-model] listening on http://{args.host}:{args.port}/v1 "
        f"weather_tool={Handler.config.weather_tool} calc_dir={Handler.config.calc_skill_dir or '-'}\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
