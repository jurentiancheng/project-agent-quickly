#!/usr/bin/env python3
"""真实 LLM 端到端验收（脚本化，t_6586a2b4）。

做的事：用**真实配置**（backend/.env 的真实端点）起 `scripts/dev.sh --no-frontend`，
然后从「后端自报 + models.json + 模型进程 + SSE 回包 + mock 痕迹」五个角度证明
这一轮问答真的由真实模型处理、mock 代码没有参与。

用法：
    python3 scripts/verify_real_llm.py                    # 常规验收
    python3 scripts/verify_real_llm.py --skip-chat        # 只验路由（不烧 token）
    python3 scripts/verify_real_llm.py --repo /path/to/wt # 在别的 worktree 上跑（修复前后对照）
    python3 scripts/verify_real_llm.py --expected-endpoint https://api.babelark.ai/v1

退出码：0 = 全部通过；1 = 有检查失败；2 = 前置条件不满足（没配真实端点等）。
报告：.dev-logs/verify_real_llm.report.json（含每条检查的实测值，便于贴证据）。
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MOCK_ANSWER = "北京当前21℃，晴。"  # 内置 MockPiDriver / mock 模型的话术，出现即判失败
LOCAL_HOSTS = {"127.0.0.1", "localhost", "0.0.0.0", "::1"}


# ------------------------------------------------------------------ 小工具
def parse_env_file(path: Path) -> dict[str, str]:
    """与 backend/app/config.py::_parse_env_file 同语义（KEY=VALUE，剥引号，跳过注释）。"""
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if not key.isidentifier():
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out[key] = val
    return out


def is_local_endpoint(url: str) -> bool:
    if not url:
        return True
    low = url.strip().lower()
    if "mock" in low:
        return True
    from urllib.parse import urlparse

    try:
        return (urlparse(low).hostname or "") in LOCAL_HOSTS
    except ValueError:
        return False


TOKEN: str = ""


def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}


def ensure_login(base: str) -> None:
    """后端启用账号体系时先注册一个验收账号；未启用则跳过。"""
    global TOKEN
    import time as _time
    import urllib.error

    user = f"verify_{int(_time.time())}"
    body = json.dumps({"username": user, "password": "verify-pw-123456"}).encode("utf-8")
    req = urllib.request.Request(
        base + "/api/auth/register", data=body, method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            TOKEN = json.loads(resp.read().decode("utf-8")).get("token", "")
        print(f"→ 已登录验收账号 {user}")
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        print(f"→ 账号体系未启用（{exc}），按无鉴权模式继续")


def api_json(base: str, method: str, path: str, payload: Any = None, timeout: float = 180) -> Any:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json", **auth_headers()},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw) if raw.strip() else None


def parse_sse(lines) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name: str | None = None
    data: list[str] = []
    for line in lines:
        line = line.rstrip("\n")
        if line == "":
            if data:
                events.append((name or "message", json.loads("\n".join(data))))
            name, data = None, []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event: "):
            name = line[len("event: "):].strip()
        elif line.startswith("data: "):
            data.append(line[len("data: "):])
    if data:
        events.append((name or "message", json.loads("\n".join(data))))
    return events


def chat_stream(base: str, session_id: str, message: str, timeout: float = 240) -> list[tuple[str, dict[str, Any]]]:
    body = json.dumps({"sessionId": session_id, "message": message}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + "/api/chat",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "text/event-stream", **auth_headers()},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        assert resp.status == 200, resp.status
        return parse_sse(resp.read().decode("utf-8").splitlines(keepends=True))


def port_listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


class Checker:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.items.append({"check": name, "ok": bool(ok), "detail": str(detail)})
        mark = "PASS ✅" if ok else "FAIL ❌"
        print(f"{mark}  {name}" + (f"   [{detail}]" if detail else ""))
        return bool(ok)

    @property
    def failed(self) -> list[dict[str, Any]]:
        return [i for i in self.items if not i["ok"]]


# ------------------------------------------------------------------ 主流程
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="真实 LLM 端到端验收")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--expected-endpoint", default="")
    ap.add_argument("--skip-chat", action="store_true", help="不发起真实问答（省 token，只验路由）")
    ap.add_argument("--timeout", type=int, default=180, help="等待后端就绪的秒数")
    args = ap.parse_args(argv)

    repo = Path(args.repo).resolve()
    backend = repo / "backend"
    log_dir = repo / ".dev-logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    run_log = log_dir / "verify_real_llm.log"
    mock_log = log_dir / "mock_model.log"
    report_path = log_dir / "verify_real_llm.report.json"

    # 期望端点：命令行 > 进程环境变量 > backend/.env（与 backend/scripts/dev.sh 的优先级一致）
    env_file = parse_env_file(backend / ".env")
    expected = (
        args.expected_endpoint
        or os.environ.get("PI_MODEL_BASE_URL", "")
        or env_file.get("PI_MODEL_BASE_URL", "")
    ).strip()

    print(f"仓库        {repo}")
    print(f"期望端点    {expected or '(未配置)'}")
    if is_local_endpoint(expected):
        print("✗ 前置条件不满足：期望端点是空/本机/mock，本轮无法验证「真实模型」", file=sys.stderr)
        print("  请先把 backend/.env 的 PI_MODEL_BASE_URL 指向真实端点，或用 --expected-endpoint 指定", file=sys.stderr)
        return 2
    user_key = env_file.get("PI_API_KEY", "") or os.environ.get("PI_API_KEY", "")
    if not user_key:
        print("⚠ backend/.env 里没有 PI_API_KEY，真实模型可能返回 401", file=sys.stderr)

    # 基线快照：mock 模型的痕迹（进程 + 日志 mtime）
    mock_mtime_before = mock_log.stat().st_mtime_ns if mock_log.exists() else None
    mock_ports_before = {p for p in range(8899, 8910) if port_listening(p)}

    checker = Checker()
    proc: subprocess.Popen[str] | None = None
    report: dict[str, Any] = {
        "repo": str(repo),
        "expectedEndpoint": expected,
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "checks": [],
    }

    try:
        # ---------------------------------------------------------- 起服务
        print(f"\n→ 启动：bash scripts/dev.sh --no-frontend（日志 {run_log.relative_to(repo)}）")
        with run_log.open("w", encoding="utf-8") as fh:
            proc = subprocess.Popen(
                ["bash", "scripts/dev.sh", "--no-frontend"],
                cwd=str(repo),
                stdout=fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # 独立进程组，便于整组回收（dev.sh 自己的 trap 会清理子进程）
                text=True,
            )
        endpoints_file = log_dir / "endpoints.env"
        if endpoints_file.exists():
            endpoints_file.unlink()

        deadline = time.time() + args.timeout
        backend_url = ""
        while time.time() < deadline:
            if proc.poll() is not None:
                print(f"✗ dev.sh 提前退出（code={proc.returncode}），日志尾部：", file=sys.stderr)
                print("\n".join(run_log.read_text(encoding="utf-8").splitlines()[-25:]), file=sys.stderr)
                return 1
            if endpoints_file.exists():
                for line in endpoints_file.read_text(encoding="utf-8").splitlines():
                    if line.startswith("BACKEND_URL="):
                        backend_url = line.split("=", 1)[1].strip()
                if backend_url and port_listening(int(backend_url.rsplit(":", 1)[1])):
                    break
            time.sleep(0.5)
        if not backend_url:
            print(f"✗ {args.timeout}s 内后端没就绪", file=sys.stderr)
            print("\n".join(run_log.read_text(encoding="utf-8").splitlines()[-25:]), file=sys.stderr)
            return 1
        print(f"  后端 {backend_url}")
        ensure_login(backend_url)

        run_text = run_log.read_text(encoding="utf-8", errors="replace")
        health = api_json(backend_url, "GET", "/api/health")
        model = (health.get("model") or {})
        report["health"] = health

        # ------------------------------------------------ 1. 启动链路：没起 mock
        checker.check("启动横幅声明跳过 mock 模型", "跳过 mock 模型" in run_text,
                      next((ln.strip() for ln in run_text.splitlines() if "跳过 mock 模型" in ln), "无此行"))
        checker.check("本次没有启动 mock 模型进程", "mock 模型 启动中" not in run_text)

        # ------------------------------------------------ 2. 后端自报的端点/驱动
        checker.check("health.driver = live", health.get("driver") == "live", str(health.get("driver")))
        checker.check("health.effectiveDriver = live", health.get("effectiveDriver") == "live",
                      str(health.get("effectiveDriver")))
        checker.check("health.model.baseUrl = 真实端点", model.get("baseUrl") == expected,
                      f"{model.get('baseUrl')} (source={model.get('baseUrlSource')})")
        checker.check("端点是本机/mock = False", model.get("mockEndpoint") is False,
                      str(model.get("mockEndpoint")))
        checker.check("realModelConfigured = True", model.get("realModelConfigured") is True,
                      str(model.get("realModelConfigured")))
        checker.check("端点来源可追溯（env/dotenv）", model.get("baseUrlSource") in {"env", "dotenv"},
                      str(model.get("baseUrlSource")))

        # ------------------------------------------- 3. backend.log 里的生效端点
        backend_log = log_dir / "backend.log"
        backend_text = backend_log.read_text(encoding="utf-8", errors="replace") if backend_log.exists() else ""
        effective_line = next((ln.strip() for ln in backend_text.splitlines() if "PI_MODEL_BASE_URL" in ln), "")
        checker.check("backend.log 里生效端点 = 真实端点", expected in effective_line, effective_line or "无此行")
        checker.check("backend.log 里没有把 mock 端口当端点",
                      not re.search(r"PI_MODEL_BASE_URL[^\n]*127\.0\.0\.1:88\d\d", backend_text))

        # ------------------------------------------------ 4. 会话 + models.json
        session = api_json(backend_url, "POST", "/api/sessions", {"title": "真实 LLM 验收"}, timeout=180)
        sid = session.get("sessionId", "")
        report["session"] = {
            "sessionId": sid,
            "driver": session.get("driver"),
            "model": session.get("model"),
            "status": session.get("status"),
        }
        checker.check("会话 driver = live（不是 mock 降级）", session.get("driver") == "live",
                      str(session.get("driver")))
        checker.check("会话没有被标成 degraded 降级", session.get("degradedFrom") in (None, ""),
                      str(session.get("degradedFrom")))

        models_json = repo / "runtime" / "agents" / sid / "models.json" if sid else None
        if models_json is None or not models_json.exists():
            checker.check("models.json 存在（pi 的唯一端点来源）", False, str(models_json))
        else:
            data = json.loads(models_json.read_text(encoding="utf-8"))
            prov = (data.get("providers") or {})
            first_key = next(iter(prov), "")
            provider = prov.get(first_key, {}) if first_key else {}
            report["modelsJson"] = {"provider": first_key, "baseUrl": provider.get("baseUrl")}
            checker.check("models.json baseUrl = 真实端点", provider.get("baseUrl") == expected,
                          f"{first_key}.baseUrl={provider.get('baseUrl')}")
            checker.check("models.json 只存 ${VAR} 不落明文 key",
                          str(provider.get("apiKey", "")).startswith("${"),
                          str(provider.get("apiKey")))

        # ------------------------------------------------ 5. 真实问答
        if args.skip_chat:
            print("→ --skip-chat：跳过真实问答（未消耗 token）")
        else:
            print("\n→ 发起真实问答（POST /api/chat，SSE）…")
            started = time.time()
            events = chat_stream(backend_url, sid, "只回复两个字：收到", timeout=240)
            elapsed = round(time.time() - started, 1)
            names = [n for n, _d in events]
            final = next((d for n, d in events if n == "final_answer"), {})
            text = str(final.get("text", ""))
            usage = final.get("usage") or {}
            done = next((d for n, d in events if n == "done"), {})
            report["chat"] = {
                "elapsedSec": elapsed,
                "events": names,
                "finalText": text,
                "usage": usage,
                "stopReason": done.get("stopReason"),
                "runError": next((d for n, d in events if n == "run_error"), None),
            }
            checker.check("SSE 有 final_answer", bool(final), ",".join(names))
            checker.check("回答非空", bool(text.strip()), text[:60])
            checker.check("回答不是 mock 假话术", MOCK_ANSWER not in text and text != MOCK_ANSWER, text[:60])
            checker.check("usage 表明真实模型计费（output>0）", int(usage.get("output") or 0) > 0, json.dumps(usage))
            checker.check("没有 run_error", "run_error" not in names,
                          str(report["chat"]["runError"]))
            checker.check("done.stopReason = stop", done.get("stopReason") == "stop", str(done.get("stopReason")))
            print(f"  模型回答：{text[:120]}（{elapsed}s，usage={json.dumps(usage)}）")

        # ------------------------------------------------ 6. mock 未参与（痕迹核对）
        mock_mtime_after = mock_log.stat().st_mtime_ns if mock_log.exists() else None
        checker.check("mock 模型日志未被写入（mtime 不变）", mock_mtime_after == mock_mtime_before,
                      f"before={mock_mtime_before} after={mock_mtime_after}")
        mock_ports_after = {p for p in range(8899, 8910) if port_listening(p)}
        checker.check("本次没有新增 mock 端口监听", mock_ports_after <= mock_ports_before,
                      f"before={sorted(mock_ports_before)} after={sorted(mock_ports_after)}")

    finally:
        if proc is not None and proc.poll() is None:
            print("\n→ 停止 Demo ...")
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        report["checks"] = checker.items
        report["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        report["passed"] = not checker.failed
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    total = len(checker.items)
    failed = checker.failed
    print(f"\n结论：{total - len(failed)}/{total} 项通过" + ("" if not failed else f"，{len(failed)} 项失败"))
    print(f"报告：{report_path.relative_to(repo)}")
    if failed:
        print("失败项：" + ", ".join(i["check"] for i in failed), file=sys.stderr)
        return 1
    print("PASS ✅ 真实模型处理了本轮问答，mock 代码未参与")
    return 0


if __name__ == "__main__":
    sys.exit(main())
