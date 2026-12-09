"""P0 探针 5：仅用 -a（不传 --skill），看项目 .pi/skills 是否被信任加载。"""
import json
import os
import subprocess
import sys

REPO = sys.argv[1]
PI = os.path.join(REPO, "node_modules", ".bin", "pi")

for extra in (["-a"], []):
    p = subprocess.Popen(
        [PI, "--mode", "rpc", "--no-session", *extra],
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
            names = [c["name"] for c in rec["data"]["commands"]]
            print("flags=%s -> %s" % (extra, names))
            break
    p.stdin.close()
    p.wait(timeout=20)
