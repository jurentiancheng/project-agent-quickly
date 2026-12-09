#!/usr/bin/env bash
# 一键启动 Demo：mock 模型 + Python 后端 + React 前端（Ctrl-C 一并退出）
#
# 用法：
#   bash scripts/dev.sh                       # 默认全起（后端 :8000，前端自动挑空闲端口）
#   BACKEND_PORT=8010 FRONTEND_PORT=5200 bash scripts/dev.sh
#   bash scripts/dev.sh --no-frontend         # 只起后端（跑自动化联调/curl 用）
#   bash scripts/dev.sh --no-mock-model       # 已有真实模型（backend/.env 指向真实端点）
#   bash scripts/dev.sh --with-mock-model     # 强制用 mock 模型（自动化联调要确定性时）
#
# 模型端点由谁决定（本文件最关键的规则）：
# - 只有在「配置里没有真实端点」时才自动起 mock 模型、并把后端指向它（零配置 Demo 体验）。
# - backend/.env 配了非本机端点（如 https://api.babelark.ai/v1）时一个变量都不注入，
#   让后端自己读 .env，同时不再起 mock 模型。
# - --with-mock-model 是显式选择 mock（e2e 用它保证跑的是确定性假模型，不烧真实 token）。
# - 历史坑：这里以前无条件注入 PI_MODEL_BASE_URL=127.0.0.1:<mock端口>，而
#   backend/scripts/dev.sh 加载 .env 用「已存在变量不覆盖」，真实端点被静默丢弃 →
#   真实 LLM 配置形同虚设，问答全打到 mock。
#
# 设计要点：
# - 端口占用自动向后找空闲端口；前端加 --strictPort，保证打印出来的地址就是真实地址。
# - 就绪横幅里的 model 地址取自 /api/health（后端真实生效值），不取本脚本的变量。
# - 日志统一落在 .dev-logs/（已 gitignore），排查链路先看这里 + runtime/logs/<sid>.jsonl。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

WITH_FRONTEND=1
WITH_MOCK_MODEL=1
FORCE_MOCK_MODEL=0
for arg in "$@"; do
  case "$arg" in
    --no-frontend)   WITH_FRONTEND=0 ;;
    --no-mock-model) WITH_MOCK_MODEL=0 ;;
    --with-mock-model) WITH_MOCK_MODEL=1; FORCE_MOCK_MODEL=1 ;;
    -h|--help)       sed -n '2,24p' "$0"; exit 0 ;;
    *) echo "未知参数：${arg}（可用：--no-frontend --no-mock-model --with-mock-model）" >&2; exit 2 ;;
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

# ---------------------------------------------------------------- 模型端点
# 取「后端真正会用的端点」：进程环境变量 > backend/.env > backend/.env.example
# （与 backend/scripts/dev.sh 的加载顺序完全一致，否则判断和实际会打架）
env_file_value() { # $1=键名 → 打印第一个命中值；只在第一个存在的文件里找（同 if/elif 语义）
  local key="$1" file line val
  for file in "$REPO/backend/.env" "$REPO/backend/.env.example"; do
    [[ -f "$file" ]] || continue
    while IFS= read -r line || [[ -n "$line" ]]; do
      line="${line%$'\r'}"
      [[ -z "${line// }" || "$line" == \#* ]] && continue
      [[ "${line%%=*}" == "$key" ]] || continue
      val="${line#*=}"
      case "$val" in
        \"*\") val="${val:1:${#val}-2}" ;;
        \'*\') val="${val:1:${#val}-2}" ;;
      esac
      printf '%s' "$val"
      return 0
    done <"$file"
    return 0
  done
  printf ''
}

configured_endpoint() {
  if [[ -n "${PI_MODEL_BASE_URL:-}" ]]; then
    printf '%s' "$PI_MODEL_BASE_URL"
    return 0
  fi
  env_file_value PI_MODEL_BASE_URL
}

is_local_endpoint() { # 空 / 127.0.0.1 / localhost / 带 mock → 「没有真实端点」
  local url lower
  url="${1:-}"
  [[ -z "$url" ]] && return 0
  lower="$(printf '%s' "$url" | tr '[:upper:]' '[:lower:]')"
  case "$lower" in
    *mock*|*127.0.0.1*|*localhost*|*0.0.0.0*|*"::1"*) return 0 ;;
  esac
  return 1
}

CONFIGURED_BASE="$(configured_endpoint)"
MODEL_BASE=""   # 非空 = 本次把后端指向本地 mock 模型
USE_MOCK_MODEL=0
if [[ "$FORCE_MOCK_MODEL" == "1" ]]; then
  USE_MOCK_MODEL=1
  echo "→ 显式指定 mock 模型（--with-mock-model），后端将被指向本地假模型"
elif [[ "$WITH_MOCK_MODEL" == "1" ]] && is_local_endpoint "$CONFIGURED_BASE"; then
  USE_MOCK_MODEL=1
fi

if [[ "$USE_MOCK_MODEL" == "1" ]]; then
  MODEL_PORT="$(free_port "$MODEL_PORT")"
  MODEL_BASE="http://127.0.0.1:${MODEL_PORT}/v1"
  start "mock 模型" "mock_model.log" env MOCK_MODEL_PORT="$MODEL_PORT" bash backend/scripts/mock_model.sh
  wait_tcp "$MODEL_PORT" 20 "mock 模型"
elif [[ "$WITH_MOCK_MODEL" == "1" ]]; then
  echo "→ 配置里已有真实模型端点，跳过 mock 模型：${CONFIGURED_BASE}"
else
  echo "⚠ --no-mock-model：未启动 mock 模型，且配置里也没有真实端点（${CONFIGURED_BASE:-未配置}）" >&2
  echo "  请把 backend/.env 的 PI_MODEL_BASE_URL 指向真实端点，否则调用模型会失败。" >&2
fi

# ---------------------------------------------------------------- 后端
# 只有真的起了 mock 模型才注入端点；否则一个变量都不加，后端按 .env 自己解析
if [[ -n "$MODEL_BASE" ]]; then
  start "后端" "backend.log" env PORT="$BACKEND_PORT" PI_MODEL_BASE_URL="$MODEL_BASE" bash backend/scripts/dev.sh
else
  start "后端" "backend.log" env PORT="$BACKEND_PORT" bash backend/scripts/dev.sh
fi

if ! wait_http "http://127.0.0.1:${BACKEND_PORT}/api/health" 60 "后端"; then
  echo "---- 后端日志尾部 ----" >&2
  tail -30 "$LOG_DIR/backend.log" >&2 || true
  exit 1
fi
HEALTH="$(curl -s "http://127.0.0.1:${BACKEND_PORT}/api/health")"
# 就绪信息一律以 /api/health 为准（后端真实生效值），避免"脚本说的"和"实际打的"不一致
HEALTH_TSV="$(printf '%s' "$HEALTH" | python3 -c '
import json, sys
d = json.load(sys.stdin)
m = d.get("model") or {}
print("\t".join([
    str(d.get("driver") or ""),
    str(d.get("effectiveDriver") or d.get("driver") or ""),
    str(m.get("baseUrl") or ""),
    str(m.get("baseUrlSource") or ""),
]))
')"
IFS=$'\t' read -r DRIVER EFFECTIVE_DRIVER EFFECTIVE_BASE BASE_SOURCE <<<"$HEALTH_TSV" || true
# 后端真实端点优先（mock 模式 / 真实端点都适用），兜底用脚本自己的判断
MODEL_BASE="${EFFECTIVE_BASE:-$MODEL_BASE}"
EFFECTIVE_DRIVER="${EFFECTIVE_DRIVER:-$DRIVER}"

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

✅ Demo 已就绪    后端驱动：${EFFECTIVE_DRIVER}（model ${MODEL_BASE:-未配置}  ← ${BASE_SOURCE:-未知来源}）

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
