#!/usr/bin/env bash
# 启动 OpenAI 兼容 Mock 模型服务（没有真实 key 时让 pi 跑通完整链路）
# 用法: bash backend/scripts/mock_model.sh [port]
set -euo pipefail

BACKEND="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${1:-${MOCK_MODEL_PORT:-8899}}"

# 让 mock 模型在"计算"类问题里真的去跑技能脚本（演示技能可执行）
export MOCK_CALC_SKILL_DIR="${MOCK_CALC_SKILL_DIR:-$BACKEND/builtin_skills/calculator}"
export MOCK_WEATHER_TOOL="${MOCK_WEATHER_TOOL:-mcp__mock_weather__get_weather}"

exec python3 "$BACKEND/tools/mock_model_server.py" --port "$PORT"
