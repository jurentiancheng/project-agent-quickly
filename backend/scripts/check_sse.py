#!/usr/bin/env python3
"""校验一次问答的 SSE 抓包是否满足验收标准（技能调用 + MCP 调用链路可见）。

用法:
  python3 backend/scripts/check_sse.py <sse抓包文件>              # 全链路（技能 + MCP）
  python3 backend/scripts/check_sse.py <sse抓包文件> skill-only   # 只要求技能调用（如 calculator）
  python3 backend/scripts/check_sse.py <sse抓包文件> mock          # mock 驱动前端联调
"""
from __future__ import annotations

import json
import sys

CORE = ["session_ready", "run_started", "skill_invoked", "text_delta", "final_answer", "done"]
MCP = ["mcp_call_started", "mcp_call_finished"]

# profile -> 必须出现的事件
PROFILES: dict[str, list[str]] = {
    "full": CORE[:3] + MCP + CORE[3:],
    "skill-only": CORE,
}


def parse(path: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    name: str | None = None
    data: list[str] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if line == "":
                if data:
                    events.append((name or "message", json.loads("\n".join(data))))
                name, data = None, []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event: "):
                name = line[7:].strip()
            elif line.startswith("data: "):
                data.append(line[6:])
    if data:
        events.append((name or "message", json.loads("\n".join(data))))
    return events


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: check_sse.py <sse-dump-file> [full|skill-only|mock]")
        return 2
    profile = sys.argv[2] if len(sys.argv) > 2 else "full"
    if profile == "mock":
        # mock 驱动跑的是同一套事件契约（含 MCP 事件）
        profile = "full"
    if profile not in PROFILES:
        print(f"未知 profile：{profile}（可选：{', '.join(PROFILES)}）")
        return 2
    required_events = PROFILES[profile]
    events = parse(sys.argv[1])
    if not events:
        print("FAIL: 没有解析到任何 SSE 帧")
        return 1
    names = [e[0] for e in events]
    steps: list[str] = []
    ok = True

    for required in required_events:
        hit = required in names
        ok &= hit
        steps.append(f"  {'✅' if hit else '❌'} {required}")

    seqs = [d.get("seq") for _n, d in events]
    seq_ok = seqs == list(range(1, len(events) + 1))
    ok &= seq_ok
    steps.append(f"  {'✅' if seq_ok else '❌'} seq 单调递增 1..{len(events)}")

    done_last = names[-1] == "done"
    ok &= done_last
    steps.append(f"  {'✅' if done_last else '❌'} done 是最后一帧")

    finals = [d for n, d in events if n == "final_answer"]
    final_ok = len(finals) == 1
    ok &= final_ok
    steps.append(f"  {'✅' if final_ok else '❌'} final_answer 恰好一次")

    if finals:
        print("\n最终回答：", finals[0].get("text"))
    for n in ("skill_invoked", "mcp_call_started", "mcp_call_finished"):
        for name, data in events:
            if name == n:
                print(f"{name}: {json.dumps(data, ensure_ascii=False)}")

    print("\n事件序列（前 12 条）：", " → ".join(names[:12]))
    print("\n".join(steps))
    label = "技能调用与 MCP 调用链路完整可见" if profile == "full" else "技能调用链路完整可见"
    print("\n结论:", f"PASS ✅ {label}" if ok else "FAIL ❌ (profile=%s)" % profile)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
