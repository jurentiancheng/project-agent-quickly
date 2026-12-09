#!/usr/bin/env bash
# 一键启动 Demo：mock 模型 + Python 后端 + React 前端（Ctrl-C 一并退出）
#
# 用法：
#   bash scripts/dev.sh                       # 默认全起（后端 :8000，前端自动挑空闲端口）
#   BACKEND_PORT=8010 FRONTEND_PORT=5200 bash scripts/dev.sh
#   bash scripts/dev.sh --no-frontend         # 只起后端（跑自动化联调/curl 用）
#   bash scripts/dev.sh --no-mock-model       # 已有真实模型（backend/.env 指向真实端点）
#
# 设计要点：
# - 端口占用自动向后找空闲端口；前端加 --strictPort，保证打印出来的地址就是真实地址。
# - 环境变量优先于 backend/.env（backend/scripts/dev.sh 已按"已存在变量不覆盖"加载）。
# - 日志统一落在 .dev-logs/（已 gitignore），排查链路先看这里 + runtime/logs/<sid>.jsonl。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

WITH_FRONTEND=1
WITH_MOCK_MODEL=1
for arg in "$@"; do
  case "$arg" in
    --no-frontend)   WITH_FRONTEND=0 ;;
    --no-mock-model) WITH_MOCK_MODEL=0 ;;
    -h|--help)       sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "未知参数：${arg}（可用：--no-frontend --no-mock-model）" >&2; exit 2 ;;
  esac
done

BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
MODEL_PORT="${MODEL_PORT:-8899}"
LOG_DIR="$REPO/.dev-logs"
mkdir -p "$LOG_DIR"

free_port() { # $1=起始端口 → 打印第一个空闲端口
  local p="$1"
  while lsof -nP -iTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1; do
    p=$((p + 1))
  done
  printf '%s' "$p"
}

# ---------------------------------------------------------------- 依赖预检
fail() { echo "✗ $*" >&2; exit 1; }

[[ -x "$REPO/node_modules/.bin/pi" ]] || fail "缺少 Pi：在仓库根目录执行 npm install"
command -v python3 >/dev/null || fail "缺少 python3"
python3 -c 'import fastapi, uvicorn, yaml' 2>/dev/null \
  || fail "缺少后端依赖：python3 -m pip install -r backend/requirements.txt"
if [[ "$WITH_FRONTEND" == "1" && ! -d "$REPO/frontend/node_modules" ]]; then
  echo "→ 首次运行，安装前端依赖（npm install）..."
  npm --prefix frontend install --no-audit --no-fund
fi

# ---------------------------------------------------------------- 端口
BACKEND_PORT="$(free_port "$BACKEND_PORT")"
PIDS=()
NAMES=()

cleanup() {
  local code=$?
  trap - EXIT INT TERM
  echo
  echo "→ 停止 Demo ..."
  for pid in "${PIDS[@]:-}"; do
    [[ -n "${pid:-}" ]] && kill "$pid" 2>/dev/null || true
  done
  sleep 1
  for pid in "${PIDS[@]:-}"; do
    [[ -n "${pid:-}" ]] && kill -9 "$pid" 2>/dev/null || true
  done
  # 后端会 spawn pi 子进程 / mock 模型是独立进程，兜底清掉本仓库起的
  pkill -f "$REPO/node_modules/.bin/pi --mode rpc" 2>/dev/null || true
  exit "$code"
}
trap cleanup EXIT INT TERM

start() { # $1=名字 $2=日志后缀，其余为命令
  local name="$1" log="$2" pid
  shift 2
  "$@" >"$LOG_DIR/$log" 2>&1 &
  pid=$!
  PIDS+=("$pid")
  NAMES+=("$name")
  echo "→ ${name} 启动中（pid ${pid}，日志 .dev-logs/${log}）"
}

wait_http() { # $1=url $2=超时秒 $3=说明
  local url="$1" deadline=$((SECONDS + ${2:-40}))
  while ((SECONDS < deadline)); do
    curl -sf -m 2 -o /dev/null "$url" && return 0
    sleep 1
  done
  echo "✗ ${3} 在 ${2:-40}s 内没起来（${url}）" >&2
  return 1
}

wait_tcp() { # $1=port $2=超时秒 $3=说明（mock 模型只实现 chat/completions，不能用 HTTP 探活）
  local port="$1" deadline=$((SECONDS + ${2:-20}))
  while ((SECONDS < deadline)); do
    nc -z 127.0.0.1 "$port" >/dev/null 2>&1 && return 0
    sleep 1
  done
  echo "✗ $3 在 ${2:-20}s 内没监听 $port" >&2
  return 1
}

# ---------------------------------------------------------------- mock 模型
MODEL_BASE="http://127.0.0.1:${MODEL_PORT}/v1"
if [[ "$WITH_MOCK_MODEL" == "1" ]]; then
  MODEL_PORT="$(free_port "$MODEL_PORT")"
  MODEL_BASE="http://127.0.0.1:${MODEL_PORT}/v1"
  start "mock 模型" "mock_model.log" env MOCK_MODEL_PORT="$MODEL_PORT" bash backend/scripts/mock_model.sh
  wait_tcp "$MODEL_PORT" 20 "mock 模型"
fi

# ---------------------------------------------------------------- 后端
start "后端" "backend.log" env PORT="$BACKEND_PORT" PI_MODEL_BASE_URL="$MODEL_BASE" bash backend/scripts/dev.sh

if ! wait_http "http://127.0.0.1:${BACKEND_PORT}/api/health" 60 "后端"; then
  echo "---- 后端日志尾部 ----" >&2
  tail -30 "$LOG_DIR/backend.log" >&2 || true
  exit 1
fi
HEALTH="$(curl -s "http://127.0.0.1:${BACKEND_PORT}/api/health")"
DRIVER="$(printf '%s' "$HEALTH" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d.get("driver"))')"

# ---------------------------------------------------------------- 前端
FRONTEND_URL=""
if [[ "$WITH_FRONTEND" == "1" ]]; then
  FRONTEND_PORT="$(free_port "$FRONTEND_PORT")"
  start "前端" "frontend.log" env \
    VITE_PROXY_TARGET="http://127.0.0.1:${BACKEND_PORT}" \
    VITE_PORT="$FRONTEND_PORT" \
    npm --prefix frontend run dev -- --port "$FRONTEND_PORT" --strictPort --host 127.0.0.1
  if ! wait_http "http://127.0.0.1:${FRONTEND_PORT}/" 60 "前端"; then
    echo "---- 前端日志尾部 ----" >&2
    tail -30 "$LOG_DIR/frontend.log" >&2 || true
    exit 1
  fi
  FRONTEND_URL="http://127.0.0.1:${FRONTEND_PORT}"
fi

# ---------------------------------------------------------------- 就绪
cat >"$LOG_DIR/endpoints.env" <<EOF2
BACKEND_URL=http://127.0.0.1:${BACKEND_PORT}
FRONTEND_URL=${FRONTEND_URL}
MODEL_BASE=${MODEL_BASE}
EOF2

cat <<EOF

✅ Demo 已就绪    后端驱动：${DRIVER}（model ${MODEL_BASE}）

   后端      http://127.0.0.1:${BACKEND_PORT}      (健康 /api/health，文档 /docs)
   前端      ${FRONTEND_URL:-未启动}
   日志      .dev-logs/{mock_model,backend,frontend}.log
   链路流水  runtime/logs/<sessionId>.jsonl

   自动化联调  bash scripts/e2e.sh
   手工联调    打开前端 → /chat → 点「MCP + 技能全链路」→ 右侧应同时出现
               「技能 weather-query」与「MCP mock-weather.get_weather」两张卡

   按 Ctrl-C 结束全部进程
EOF

# ---------------------------------------------------------------- 守护
while true; do
  for i in "${!PIDS[@]}"; do
    if ! kill -0 "${PIDS[$i]}" 2>/dev/null; then
      echo "✗ ${NAMES[$i]} 已退出，见 .dev-logs/（其余进程一并停止）" >&2
      exit 1
    fi
  done
  sleep 2
done
