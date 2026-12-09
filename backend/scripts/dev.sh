#!/usr/bin/env bash
# 本地起服务（开发用）：加载配置 → 前台启动 uvicorn
# 用法:
#   cp backend/.env.example backend/.env   # 可选：不建也能跑（自动用 .env.example 默认值）
#   bash backend/scripts/dev.sh            # 默认 :8000
#
# 配置优先级：命令行/环境变量 > .env > .env.example > 代码内置默认值
# （.env.example 只在变量未被设置时兜底，所以 `PI_DRIVER=live bash dev.sh` 不会被覆盖）
set -euo pipefail

BACKEND="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(dirname "$BACKEND")"
cd "$BACKEND"

# 逐行解析 env 文件（不用 source：避免把配置当命令执行，也不再受引号/空格影响）
# $1=文件  $2=1 表示"仅在该变量尚未设置时赋值"
load_env_file() {
  local file="$1" only_unset="${2:-0}" line key val
  [[ -f "$file" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "${line// }" || "$line" == \#* ]] && continue
    key="${line%%=*}"
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    if [[ "$only_unset" == "1" ]] && printenv "$key" >/dev/null 2>&1; then
      continue
    fi
    val="${line#*=}"
    case "$val" in
      \"*\") val="${val:1:${#val}-2}" ;;
      \'*\') val="${val:1:${#val}-2}" ;;
    esac
    export "$key=$val"
  done <"$file"
}

# 只读取一个键的值（不导出），用于「配了却被外部变量压过」的告警
peek_env_file() { # $1=键名 $2=文件
  local key="$1" file="$2" line val
  [[ -f "$file" ]] || return 0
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
  printf ''
}

# 外部环境变量优先是设计如此，但"配了 .env 却被外层覆盖"必须看得见（曾经静默丢失真实端点）
warn_if_shadowed() { # $1=键名 $2=文件
  local key="$1" file="$2" file_val env_val
  [[ -n "$file" ]] || return 0
  file_val="$(peek_env_file "$key" "$file")"
  env_val="${!key:-}"
  [[ -n "$file_val" && -n "$env_val" && "$env_val" != "$file_val" ]] || return 0
  echo "⚠ ${key} 被外部环境变量覆盖：生效=${env_val}（${file} 里是 ${file_val}）" >&2
}

ENV_FILE=""
if [[ -f .env ]]; then
  # only_unset=1：已存在的环境变量优先（`PI_DRIVER=live bash dev.sh` 不会被 .env 覆盖）。
  # 原实现用 0 会无条件覆盖，README 里宣称的"环境变量 > .env"其实不成立（联调时发现）。
  ENV_FILE=".env"
elif [[ -f .env.example ]]; then
  echo "提示：未找到 .env，使用 .env.example 的默认值（mock 模型 http://127.0.0.1:8899/v1）" >&2
  ENV_FILE=".env.example"
fi
if [[ -n "$ENV_FILE" ]]; then
  load_env_file "$ENV_FILE" 1
  # 告诉后端"这些值来自哪个文件"，/api/health 才能区分 dotenv 与外部 env（排障关键）
  export PI_CONFIG_ENV_FILE="$BACKEND/$ENV_FILE"
  for _key in PI_DRIVER PI_MODEL_PROVIDER PI_MODEL_ID PI_MODEL_BASE_URL; do
    warn_if_shadowed "$_key" "$ENV_FILE"
  done
  unset _key
fi

export PI_BIN="${PI_BIN:-$REPO/node_modules/.bin/pi}"

# 相对路径统一按仓库根解析（README 约定的 runtime/ 布局），避免 dev.sh 的 cwd 影响落点
case "${PI_RUNTIME_DIR:-}" in
  "")   export PI_RUNTIME_DIR="$REPO/runtime" ;;
  /*)   : ;;
  *)    export PI_RUNTIME_DIR="$REPO/${PI_RUNTIME_DIR#./}" ;;
esac

PORT="${PORT:-8000}"
PI_VERSION="$("$PI_BIN" --version 2>/dev/null | tail -1 || true)"

echo "PI_DRIVER=${PI_DRIVER:-auto}  PI_MODEL=${PI_MODEL_PROVIDER:-mock}/${PI_MODEL_ID:-mock-model}  runtime=${PI_RUNTIME_DIR}"
echo "模型端点 PI_MODEL_BASE_URL=${PI_MODEL_BASE_URL:-（未配置）}"
echo "pi=${PI_BIN} (${PI_VERSION:-未安装})"

exec python3 -m uvicorn app.main:create_app --factory --host "${HOST:-127.0.0.1}" --port "$PORT" --log-level "${LOG_LEVEL:-info}"
