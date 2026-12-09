#!/usr/bin/env python3
"""诊断探针：用指定 agent-dir 直接跑一次 pi RPC，打印原始事件。

用途：后端链路"看起来没调 MCP 工具"时，先用它确认是 pi 侧没声明工具，还是后端的翻译层问题。

用法:
    python3 backend/tools/probe_live.py --agent-dir /tmp/xxx --prompt "北京天气怎么样？"
    python3 backend/tools/probe_live.py --agent-dir /tmp/xxx --commands      # 只看 get_commands
"""
from __future__ import annotations

import argparse
import json
import os
import select
import subprocess
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_PI = os.path.join(REPO, "node_modules", ".bin", "pi")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-dir", required=True)
    ap.add_argument("--prompt", default="北京天气怎么样？")
    ap.add_argument("--provider", default="mock")
    ap.add_argument("--model", default="mock-model")
    ap.add_argument("--tools", default="read,bash")
    ap.add_argument("--commands", action="store_true")
    ap.add_argument("--pi", default=DEFAULT_PI)
    ap.add_argument("--timeout", type=float, default=90)
    args = ap.parse_args()

    argv = [args.pi, "--mode", "rpc", "--no-session", "--agent-dir", args.agent_dir,
            "--provider", args.provider, "--model", args.model]
    if args.tools:
        argv += ["--tools", args.tools]
    print("argv:", " ".join(argv))
    proc = subprocess.Popen(
        argv, cwd=args.agent_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=dict(os.environ),
    )
    assert proc.stdin and proc.stdout

    def send(obj: dict) -> None:
        proc.stdin.write(json.dumps(obj, ensure_ascii=False).encode() + b"\n")
        proc.stdin.flush()

    send({"id": "c1", "type": "get_commands"})
    while True:
        rec = json.loads(proc.stdout.readline())
        if rec.get("type") == "response" and rec.get("command") == "get_commands":
            print("COMMANDS:", [c["name"] for c in rec["data"]["commands"]])
            break
    if args.commands:
        proc.stdin.close()
        proc.wait(timeout=15)
        return 0

    send({"id": "p1", "type": "prompt", "message": args.prompt})
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        ready, _, _ = select.select([proc.stdout], [], [], 1.0)
        if not ready:
            continue
        line = proc.stdout.readline()
        if not line:
            break
        rec = json.loads(line)
        rtype = rec.get("type")
        if rtype == "response":
            print("RESPONSE", rec.get("command"), "success=", rec.get("success"), rec.get("error") or "")
        elif rtype == "message_update":
            ev = rec.get("assistantMessageEvent") or {}
            if ev.get("type") == "text_delta":
                print("text_delta", ev.get("delta"))
            elif ev.get("type") == "toolcall_end":
                print("toolcall_end", json.dumps(ev.get("toolCall"), ensure_ascii=False)[:200])
        elif rtype in ("tool_execution_start", "tool_execution_end"):
            print(rtype, rec.get("toolName"), "isError=", rec.get("isError"),
                  json.dumps(rec.get("args") or rec.get("result"), ensure_ascii=False)[:300])
        elif rtype == "agent_settled":
            print("agent_settled aborted=", rec.get("aborted"))
            break
    proc.stdin.close()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
    err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
    print("stderr tail:", err[-800:])
    return 0


if __name__ == "__main__":
    sys.exit(main())
