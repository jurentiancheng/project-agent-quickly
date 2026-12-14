#!/usr/bin/env bash
# 自动化端到端联调（一条命令跑完「技能调用 + MCP 调用 + 启停影响」的断言）
#
# 用法：
#   bash scripts/e2e.sh                       # 用已在跑的栈；没跑就自己拉起（前后端全起）
#   BASE_URL=http://127.0.0.1:5181 bash scripts/e2e.sh   # 指定地址（可指向前端代理）
#   bash scripts/e2e.sh --backend-only        # 只起后端（更快，不验证前端代理那一段）
#
# 退出码 0 = 全部用例通过。断言细节见 scripts/e2e_chain.py。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
LOG_DIR="$REPO/.dev-logs"
mkdir -p "$LOG_DIR"

BACKEND_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --backend-only) BACKEND_ONLY=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "未知参数：$arg" >&2; exit 2 ;;
  esac
done

DEV_ARGS=()
[[ "$BACKEND_ONLY" == "1" ]] && DEV_ARGS+=(--no-frontend)

# 已有一份 dev 栈在跑就用它（endpoints.env 是 scripts/dev.sh 写的真实端口）
BASE_URL="${BASE_URL:-}"
DEV_PID=""
if [[ -z "$BASE_URL" && -f "$LOG_DIR/endpoints.env" ]]; then
  # shellcheck disable=SC1091
  source "$LOG_DIR/endpoints.env"
  if [[ -n "${FRONTEND_URL}" ]] && curl -sf -m 2 -o /dev/null "$FRONTEND_URL/"; then
    BASE_URL="$FRONTEND_URL"
  elif curl -sf -m 2 -o /dev/null "${BACKEND_URL}/api/health"; then
    BASE_URL="$BACKEND_URL"
  fi
fi

if [[ -z "$BASE_URL" ]]; then
  echo "→ 没检测到运行中的服务，自己拉起（bash scripts/dev.sh --with-mock-model ${DEV_ARGS[*]:-}）"
  # 先删掉可能残留的 endpoints.env：否则下面的等待循环会立刻读到"上一次跑完的旧端口"，
  # 断言就打到一个已经关掉的服务上（实测踩到：Connection refused）。
  rm -f "$LOG_DIR/endpoints.env"
  # 自己拉起的栈里，把验收账号设为管理员：技能/MCP 的启停断言需要写权限
  export ADMIN_USERNAMES="e2e_admin${ADMIN_USERNAMES:+,$ADMIN_USERNAMES}"
  # 显式 --with-mock-model：联调断言依赖假模型的确定性输出，且不该烧真实 token。
  # bash 3.2 下 set -u + 空数组直接展开会 unbound，用 +"..." 守卫
  bash scripts/dev.sh --with-mock-model ${DEV_ARGS[@]+"${DEV_ARGS[@]}"} >"$LOG_DIR/e2e_boot.log" 2>&1 &
  DEV_PID=$!
  cleanup() {
    [[ -n "$DEV_PID" ]] && kill "$DEV_PID" 2>/dev/null || true
    [[ -n "$DEV_PID" ]] && kill -9 "$DEV_PID" 2>/dev/null || true
    [[ -n "$DEV_PID" ]] && wait "$DEV_PID" 2>/dev/null || true
    pkill -f "uvicorn app.main:create_app" 2>/dev/null || true
    pkill -f "tools/mock_model_server.py" 2>/dev/null || true
    pkill -f "vite --port" 2>/dev/null || true
  }
  trap cleanup EXIT INT TERM
  for _ in $(seq 1 90); do
    if [[ -f "$LOG_DIR/endpoints.env" ]]; then
      # shellcheck disable=SC1091
      source "$LOG_DIR/endpoints.env"
      [[ -n "${FRONTEND_URL}" ]] && BASE_URL="$FRONTEND_URL" || BASE_URL="${BACKEND_URL}"
      break
    fi
    sleep 1
  done
  [[ -n "$BASE_URL" ]] || { echo "✗ 拉起失败，见 .dev-logs/e2e_boot.log" >&2; tail -40 "$LOG_DIR/e2e_boot.log" >&2 || true; exit 1; }
fi

echo "→ 目标地址：$BASE_URL"
python3 scripts/e2e_chain.py --base "$BASE_URL"
