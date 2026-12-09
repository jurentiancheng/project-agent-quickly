"""本地 Mock MCP Server（stdio 传输）：演示 MCP 调用链路的真实可执行服务。

不依赖第三方包，实现 initialize / tools/list / tools/call。
被 backend/app/services/mcp.py 播种进 runtime/mcp.json，pi 启动会话时自动连上。

手工验证：
    echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python3 mock_weather_mcp.py
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone

TOOLS = [
    {
        "name": "get_weather",
        "description": "查询指定城市当前的天气（温度与天气现象）",
        "inputSchema": {
            "type": "object",
            "properties": {"city": {"type": "string", "description": "城市名，如 北京"}},
            "required": ["city"],
        },
    },
    {
        "name": "get_air_quality",
        "description": "查询指定城市的空气质量（AQI 与等级）",
        "inputSchema": {
            "type": "object",
            "properties": {"city": {"type": "string", "description": "城市名，如 北京"}},
            "required": ["city"],
        },
    },
]

# 固定数据：前端断言与截图可复用（规范 §7.1 确定性要求）
WEATHER = {"北京": (21, "晴"), "上海": (24, "多云"), "深圳": (27, "阵雨")}
AIR = {"北京": (78, "良"), "上海": (52, "优"), "深圳": (41, "优")}


def _now() -> str:
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).isoformat(timespec="seconds")


def _tool_result(payload: dict) -> dict:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": False,
    }


def call_tool(name: str, args: dict) -> dict:
    city = str(args.get("city") or "北京")
    if name == "get_weather":
        temp, cond = WEATHER.get(city, (20, "晴"))
        return _tool_result({"city": city, "temp": temp, "cond": cond, "observedAt": _now()})
    if name == "get_air_quality":
        aqi, level = AIR.get(city, (60, "良"))
        return _tool_result({"city": city, "aqi": aqi, "level": level, "observedAt": _now()})
    return {
        "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
        "isError": True,
    }


def send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    sys.stderr.write(f"mock-weather MCP server started (pid={os.getpid()})\n")
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            sys.stderr.write(f"bad json: {raw[:120]}\n")
            continue
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {
                        "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "mock-weather", "version": "0.1.0"},
                    },
                }
            )
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            name = params.get("name") or ""
            args = params.get("arguments") or {}
            send({"jsonrpc": "2.0", "id": mid, "result": call_tool(name, args)})
        elif method in ("notifications/initialized", "initialized"):
            continue
        elif mid is not None:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            )


if __name__ == "__main__":
    main()
