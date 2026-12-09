"""P0 探针 6：--agent-dir 下用户级 skills 发现 + MCP 连接后的完整执行链。"""
import json
import os
import select
import subprocess
import sys
import time

REPO = sys.argv[1]
AGENT_DIR = sys.argv[2]
PI = os.path.join(REPO, "node_modules", ".bin", "pi")

p = subprocess.Popen(
    [PI, "--mode", "rpc", "--no-session", "--agent-dir", AGENT_DIR,
     "--provider", "mock", "--model", "mock-model"],
    cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
)


def send(obj):
    p.stdin.write(json.dumps(obj, ensure_ascii=False).encode() + b"\n")
    p.stdin.flush()


send({"id": "c1", "type": "get_commands"})
while True:
    rec = json.loads(p.stdout.readline())
    if rec.get("type") == "response" and rec.get("command") == "get_commands":
        print("COMMANDS:", [c["name"] for c in rec["data"]["commands"]])
        break

send({"id": "p1", "type": "prompt", "message": "北京天气怎么样？"})
deadline = time.time() + 60
while time.time() < deadline:
    r, _, _ = select.select([p.stdout], [], [], 1)
    if not r:
        continue
    line = p.stdout.readline()
    if not line:
        break
    rec = json.loads(line)
    t = rec.get("type")
    if t == "response":
        print("RESPONSE", rec.get("command"), "success=", rec.get("success"))
    elif t == "message_update":
        ae = rec.get("assistantMessageEvent", {})
        if ae.get("type") == "text_delta":
            print("text_delta", ae.get("delta"))
    elif t in ("tool_execution_start", "tool_execution_end"):
        print(t, rec.get("toolName"), "isError=", rec.get("isError"),
              json.dumps(rec.get("args") or rec.get("result"), ensure_ascii=False)[:200])
    elif t == "agent_settled":
        print("agent_settled aborted=", rec.get("aborted"))
        break
p.stdin.close()
try:
    p.wait(timeout=15)
except subprocess.TimeoutExpired:
    p.kill()
print("stderr tail:", p.stderr.read().decode(errors="replace")[-500:])
