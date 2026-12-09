"""P0 探针：验证 pi RPC 模式的真实行为（不是按文档猜）。

用法: python3 probe_rpc.py <repo_dir>
结论会写入 docs/pi-integration-spec.md 的「实测证据」一节。
"""
import json
import os
import subprocess
import sys

REPO = sys.argv[1]
PI = os.path.join(REPO, "node_modules", ".bin", "pi")


def run(proc, cmd):
    proc.stdin.write(json.dumps(cmd).encode() + b"\n")
    proc.stdin.flush()


def main():
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    p = subprocess.Popen(
        [PI, "--mode", "rpc", "--no-session"],
        cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=env,
    )
    run(p, {"id": "1", "type": "get_state"})
    run(p, {"id": "2", "type": "get_commands"})

    records = []
    while True:
        line = p.stdout.readline()
        if not line:
            break
        rec = json.loads(line)
        records.append(rec)
        if rec.get("type") == "response" and rec.get("command") == "get_commands":
            break
    p.stdin.close()
    err = p.stderr.read().decode(errors="replace")
    p.wait(timeout=30)

    print("=== records ===")
    print(json.dumps(records, ensure_ascii=False, indent=2)[:6000])
    print("=== stderr (tail) ===")
    print(err[-1500:])


if __name__ == "__main__":
    main()
