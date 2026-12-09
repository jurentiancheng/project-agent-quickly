#!/usr/bin/env bash
# 生成一个可复现的 pi agent-dir（用户级作用域，无需 project trust）
# 用法: bash spike/bootstrap.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$HERE")"
AG="$HERE/.agent"
PORT="${MOCK_MODEL_PORT:-8899}"

mkdir -p "$AG/skills"
rm -rf "$AG/skills/weather-query"
cp -R "$HERE/skills/weather-query" "$AG/skills/"

cat > "$AG/models.json" <<JSON
{
  "\$schema": "https://pi.dev/schemas/models.schema.json",
  "providers": {
    "mock": {
      "baseUrl": "http://127.0.0.1:${PORT}/v1",
      "api": "openai-completions",
      "apiKey": "mock-key",
      "models": [
        { "id": "mock-model", "name": "Mock Model", "contextWindow": 32000, "maxTokens": 4096 }
      ]
    }
  }
}
JSON

cat > "$AG/mcp.json" <<JSON
{
  "mcpServers": {
    "mock-weather": {
      "command": "python3",
      "args": ["${HERE}/mock_mcp_server.py"],
      "description": "本地天气查询服务（Demo 用）",
      "exposure": "direct",
      "env": { "KEY": "demo" }
    }
  }
}
JSON

echo "agent-dir 已生成: $AG"
echo "  启动 mock 模型: python3 $HERE/mock_model.py ${PORT} 'mcp__mock_weather__get_weather' &"
echo "  跑完整链路:     python3 $HERE/probe_agentdir.py $REPO $AG"
