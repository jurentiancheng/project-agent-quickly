#!/usr/bin/env python3
"""端到端联调用例：一条问答必须跑通「提问 → Pi 规划 → 技能调用 → MCP 调用 → 最终回答」，
并且验证技能页 / MCP 页的启停**真的**影响问答链路。

只用标准库（urllib），既能直连后端 :8000，也能走前端 dev server 的 /api 代理
（证明前后端联调链路本身是通的）。

用法：
    python3 scripts/e2e_chain.py                                   # 默认 http://127.0.0.1:8000
    python3 scripts/e2e_chain.py --base http://127.0.0.1:5181      # 走前端代理
    python3 scripts/e2e_chain.py --timeout 180
退出码 0 = 全部通过。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append((name, bool(ok), detail))
    mark = "✅" if ok else "❌"
    print(f"  {mark} {name}" + (f" —— {detail}" if detail and not ok else ""))
    return ok


def http(base: str, method: str, path: str, body: dict | None = None, timeout: int = 120) -> tuple[int, bytes]:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def json_of(base: str, method: str, path: str, body: dict | None = None, timeout: int = 120):
    status, raw = http(base, method, path, body, timeout)
    try:
        return status, json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return status, {"_raw": raw.decode("utf-8", "replace")[:400]}


def chat(base: str, session_id: str, message: str, request_id: str, timeout: int = 180) -> list[tuple[str, dict]]:
    """POST /api/chat 并把 SSE 帧解析成 [(event, data), ...]。"""
    status, raw = http(
        base,
        "POST",
        "/api/chat",
        {"sessionId": session_id, "message": message, "requestId": request_id},
        timeout=timeout,
    )
    if status != 200:
        return [("http_error", {"status": status, "body": raw.decode("utf-8", "replace")[:400]})]
    text = raw.decode("utf-8", "replace")
    events: list[tuple[str, dict]] = []
    for block in text.split("\n\n"):
        name = None
        data_line = None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[len("event: ") :].strip()
            elif line.startswith("data: "):
                data_line = line[len("data: ") :].strip()
        if not name:
            continue  # `: ping` 心跳
        try:
            payload = json.loads(data_line) if data_line else {}
        except json.JSONDecodeError:
            payload = {"_raw": data_line}
        events.append((name, payload))
    return events


def names(events: list[tuple[str, dict]]) -> list[str]:
    return [n for n, _ in events]


def first(events: list[tuple[str, dict]], event: str) -> dict:
    for name, data in events:
        if name == event:
            return data
    return {}


def order_ok(seq_names: list[str], expected: list[str]) -> bool:
    """expected 是否为 seq_names 的子序列（顺序正确、允许中间夹杂 text_delta）。"""
    it = iter(seq_names)
    return all(any(x == want for x in it) for want in expected)


def wait_mcp_state(base: str, want: str, timeout: int = 40) -> str:
    deadline = time.time() + timeout
    state = "?"
    while time.time() < deadline:
        _, body = json_of(base, "GET", "/api/mcp/servers", timeout=60)
        for item in body.get("items", []):
            if item.get("name") == "mock-weather":
                state = str(item.get("state"))
                if state == want:
                    return state
        time.sleep(1.5)
    return state


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000", help="后端或前端 dev server 的根地址")
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    base = args.base
    started = time.time()
    print(f"端到端联调用例 base={base}")

    session_id = None
    restored = False
    try:
        # ---------------------------------------------------------------- 0 健康检查
        print("\n[1/6] 健康检查")
        status, health = json_of(base, "GET", "/api/health")
        check("GET /api/health 200", status == 200, f"status={status}")
        check("pi 已安装", bool(health.get("pi", {}).get("installed")), str(health.get("pi")))
        provider = (health.get("model") or {}).get("provider")
        # 用「端点是不是 mock」判断该不该做强断言，而不是只看 provider 名：
        # 配了真实 provider 名却指向本地假模型时（--with-mock-model / 零配置 Demo）也要断言。
        model_meta = health.get("model") or {}
        mock_endpoint = model_meta.get("mockEndpoint")
        if mock_endpoint is None:  # 老后端没有这个字段时的兜底
            mock_endpoint = provider == "mock"
        print(f"      驱动={health.get('driver')} 模型={provider}/{(health.get('model') or {}).get('id')}"
              f" 端点={model_meta.get('baseUrl')}（来源 {model_meta.get('baseUrlSource')}）")

        # ---------------------------------------------------------------- 1 建会话
        print("\n[2/6] 建会话")
        status, body = json_of(base, "POST", "/api/sessions", {"clientId": "e2e"})
        session_id = body.get("sessionId")
        check("POST /api/sessions 拿到 sessionId", status in (200, 201) and bool(session_id), f"status={status} body={body}")

        # ---------------------------------------------------------------- 2 全链路
        print("\n[3/6] 全链路问答（技能 + MCP）")
        events = chat(base, session_id, "/skill:weather-query 北京天气怎么样？请用技能和 MCP 工具查询", "e2e_full", args.timeout)
        seq_names = names(events)
        print(f"      事件序列：{' → '.join(seq_names)}")
        expected = ["session_ready", "run_started", "skill_invoked", "mcp_call_started",
                    "mcp_call_finished", "final_answer", "done"]
        check("事件顺序正确", order_ok(seq_names, expected), f"实际={seq_names}")
        check("有 text_delta 流式片段", seq_names.count("text_delta") >= 1, f"text_delta={seq_names.count('text_delta')}")
        seqs = [d.get("seq") for _, d in events if isinstance(d.get("seq"), int)]
        check("seq 从 1 起单调递增", seqs == list(range(1, len(seqs) + 1)), f"seqs={seqs}")

        ready = first(events, "session_ready")
        skill_names = [s.get("name") for s in ready.get("skills", [])]
        check("session_ready 里有 weather-query 技能", "weather-query" in skill_names, str(skill_names))
        servers = {s.get("name"): s.get("state") for s in ready.get("mcpServers", [])}
        check("session_ready 里 MCP 已连接", servers.get("mock-weather") == "connected", str(servers))

        skill_ev = first(events, "skill_invoked")
        check("skill_invoked 是 weather-query（via=command）",
              skill_ev.get("skill", {}).get("name") == "weather-query" and skill_ev.get("via") == "command",
              json.dumps(skill_ev, ensure_ascii=False)[:200])
        mcp_start = first(events, "mcp_call_started")
        mcp_end = first(events, "mcp_call_finished")
        check("MCP 调用真实发生（server/tool 正确）",
              mcp_start.get("server") == "mock-weather" and mcp_start.get("tool") == "get_weather",
              json.dumps(mcp_start, ensure_ascii=False)[:200])
        check("MCP 返回结构化内容且非 error",
              mcp_end.get("isError") is False and bool(mcp_end.get("structuredContent")),
              json.dumps(mcp_end, ensure_ascii=False)[:200])
        final = first(events, "final_answer")
        check("最终回答带 MCP 查到的气温", "21" in str(final.get("text", "")), str(final.get("text"))[:120])
        check("done 是最后一帧", seq_names[-1] == "done", f"last={seq_names[-1] if seq_names else None}")

        # ---------------------------------------------------------------- 3 技能停用
        print("\n[4/6] 技能页停用 weather-query → 链路里不应再有 skill_invoked")
        status, body = json_of(base, "PATCH", "/api/skills/weather-query", {"enabled": False})
        check("PATCH 停用成功", status == 200 and (body.get("item") or {}).get("enabled") is False, f"status={status}")
        _, skills = json_of(base, "GET", "/api/skills")
        enabled = {i["name"]: i["enabled"] for i in skills.get("items", [])}
        check("GET /api/skills 反映停用", enabled.get("weather-query") is False, str(enabled))

        events_off = chat(base, session_id, "/skill:weather-query 北京天气怎么样？", "e2e_skill_off", args.timeout)
        off_names = names(events_off)
        print(f"      事件序列：{' → '.join(off_names)}")
        ready_off = first(events_off, "session_ready")
        off_loaded = [s.get("name") for s in ready_off.get("skills", [])]
        check("会话里技能已卸载（Pi 侧真相）", "weather-query" not in off_loaded, str(off_loaded))
        check("停用后不再发 skill_invoked", "skill_invoked" not in off_names, f"实际={off_names}")
        check("停用后整轮仍能正常结束", off_names[-1] == "done", f"last={off_names[-1] if off_names else None}")

        status, body = json_of(base, "PATCH", "/api/skills/weather-query", {"enabled": True})
        check("恢复启用成功", status == 200 and (body.get("item") or {}).get("enabled") is True, f"status={status}")

        # ---------------------------------------------------------------- 4 MCP 停用
        print("\n[5/6] MCP 页停用 mock-weather → 链路里不应再有 mcp_call_*")
        status, body = json_of(base, "PATCH", "/api/mcp/servers/mock-weather", {"enabled": False})
        check("PATCH 停用成功", status == 200 and (body.get("item") or {}).get("enabled") is False, f"status={status}")
        check("MCP 状态变为非 connected", wait_mcp_state(base, "disabled") != "connected", "")

        events_mcp_off = chat(base, session_id, "/skill:weather-query 北京天气怎么样？", "e2e_mcp_off", args.timeout)
        mcp_off_names = names(events_mcp_off)
        print(f"      事件序列：{' → '.join(mcp_off_names)}")
        check("停用后不再有 mcp_call_started", "mcp_call_started" not in mcp_off_names, f"实际={mcp_off_names}")
        check("技能仍生效（skill_invoked 还在）", "skill_invoked" in mcp_off_names, f"实际={mcp_off_names}")

        status, _ = json_of(base, "PATCH", "/api/mcp/servers/mock-weather", {"enabled": True})
        state = wait_mcp_state(base, "connected")
        check("恢复启用后重新 connected", state == "connected", f"state={state}")

        # ---------------------------------------------------------------- 5 技能真执行
        print("\n[6/6] 仅技能链路（calculator 真跑脚本）")
        events_calc = chat(base, session_id, "/skill:calculator 帮我算一下 3*7+1 是多少", "e2e_calc", args.timeout)
        calc_names = names(events_calc)
        print(f"      事件序列：{' → '.join(calc_names)}")
        calc_skill = first(events_calc, "skill_invoked")
        check("skill_invoked 是 calculator", calc_skill.get("skill", {}).get("name") == "calculator",
              json.dumps(calc_skill, ensure_ascii=False)[:160])
        calc_final = str(first(events_calc, "final_answer").get("text", ""))
        if mock_endpoint:
            check("技能脚本真实执行（答案含 22）", "22" in calc_final, calc_final[:120])
        else:
            print(f"      （真实模型端点，跳过「答案含 22」强断言）回答：{calc_final[:80]}")
        check("仅技能链路没有 MCP 调用", "mcp_call_started" not in calc_names, f"实际={calc_names}")

        restored = True
    finally:
        # 恢复现场：技能与 MCP 必须回到启用状态，会话清理掉
        if not restored:
            try:
                http(base, "PATCH", "/api/skills/weather-query", {"enabled": True}, timeout=30)
                http(base, "PATCH", "/api/mcp/servers/mock-weather", {"enabled": True}, timeout=30)
                print("\n⚠️ 用例中途失败，已把技能/MCP 恢复到启用状态")
            except Exception as exc:  # noqa: BLE001
                print(f"\n⚠️ 恢复现场失败：{exc}")
        if session_id:
            try:
                http(base, "DELETE", f"/api/sessions/{session_id}", timeout=30)
            except Exception:  # noqa: BLE001
                pass

    failed = [c for c in CHECKS if not c[1]]
    print(f"\n结论：{len(CHECKS) - len(failed)}/{len(CHECKS)} 项通过，用时 {time.time() - started:.1f}s")
    if failed:
        print("失败项：")
        for name, _, detail in failed:
            print(f"  ❌ {name} —— {detail}")
        return 1
    print("PASS ✅ 技能调用与 MCP 调用均真实发生，启停操作确实影响问答链路")
    return 0


if __name__ == "__main__":
    sys.exit(main())
