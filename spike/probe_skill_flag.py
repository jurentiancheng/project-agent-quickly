"""P0 探针 2：验证 --skill / -a 是否能被 RPC 会话发现，以及 `pi mcp list` 的输出形态。"""
import json
import os
import subprocess
import sys

REPO = sys.argv[1]
PI = os.path.join(REPO, "node_modules", ".bin", "pi")
SKILL = os.path.join(REPO, ".pi", "skills", "weather-query")

p = subprocess.Popen(
    [PI, "--mode", "rpc", "--no-session", "-a", "--skill", SKILL],
    cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
)
p.stdin.write(json.dumps({"id": "1", "type": "get_commands"}).encode() + b"\n")
p.stdin.flush()
while True:
    line = p.stdout.readline()
    if not line:
        break
    rec = json.loads(line)
    if rec.get("type") == "response" and rec.get("command") == "get_commands":
        for c in rec["data"]["commands"]:
            print("CMD", c["source"], c["name"], "|", c.get("description", "")[:50])
        break
p.stdin.close()
err = p.stderr.read().decode(errors="replace")
p.wait(timeout=30)
print("=== stderr ===", err[-800:])
