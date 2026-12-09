#!/usr/bin/env bash
# 最小 curl 冒烟：健康检查 → 技能 → MCP → 建会话 → SSE 问答 → 事件序列校验
# 用法:
#   bash backend/scripts/curl_smoke.sh                      # 默认 http://127.0.0.1:8000
#   API_BASE=http://127.0.0.1:8010 bash backend/scripts/curl_smoke.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
API="${API_BASE:-http://127.0.0.1:8000}"
OUT="${OUT_DIR:-${TMPDIR:-/tmp}/pi-smoke}"
mkdir -p "$OUT"

hr() { printf '\n\033[1m=== %s ===\033[0m\n' "$1"; }

hr "1. 健康检查 GET /api/health"
curl -sS "$API/api/health" | tee "$OUT/health.json" | python3 -m json.tool

hr "2. 技能列表 GET /api/skills"
curl -sS "$API/api/skills" | tee "$OUT/skills.json" >/dev/null
python3 "$HERE/show.py" skills "$OUT/skills.json"

hr "3. MCP Server 列表 GET /api/mcp/servers（状态来自 pi mcp list --json）"
curl -sS "$API/api/mcp/servers" | tee "$OUT/mcp.json" >/dev/null
python3 "$HERE/show.py" mcp "$OUT/mcp.json"

hr "4. 创建会话 POST /api/sessions"
curl -sS -X POST "$API/api/sessions" -H 'Content-Type: application/json' \
  -d '{"title":"curl 冒烟"}' | tee "$OUT/session.json" | python3 -m json.tool
SID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sessionId"])' "$OUT/session.json")"
echo "  sessionId=$SID"

hr "5. SSE 问答 POST /api/chat（/skill:weather-query 触发技能 + MCP 调用）"
curl -sS -N -X POST "$API/api/chat" -H 'Content-Type: application/json' \
  -d "{\"sessionId\":\"$SID\",\"message\":\"/skill:weather-query 北京天气怎么样？\",\"requestId\":\"r_smoke\"}" \
  | tee "$OUT/sse.txt"

hr "6. 事件序列校验 scripts/check_sse.py"
python3 "$HERE/check_sse.py" "$OUT/sse.txt"

hr "7. 会话消息 GET /api/sessions/$SID/messages"
curl -sS "$API/api/sessions/$SID/messages" | python3 -m json.tool

hr "8. 技能停用 → 会话能力收缩（PATCH /api/skills/calculator）"
curl -sS -X PATCH "$API/api/skills/calculator" -H 'Content-Type: application/json' \
  -d '{"enabled":false}' | tee "$OUT/patch_skill.json" >/dev/null
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("  item.enabled =", d["item"]["enabled"], " appliedToSessions =", d.get("appliedToSessions"), " deferred =", d.get("deferredSessions"))' "$OUT/patch_skill.json"
curl -sS "$API/api/skills" | tee "$OUT/skills_after.json" >/dev/null
python3 "$HERE/show.py" enabled "$OUT/skills_after.json"
curl -sS -X PATCH "$API/api/skills/calculator" -H 'Content-Type: application/json' -d '{"enabled":true}' >/dev/null
echo "  已恢复 calculator"

hr "9. MCP 注册 → 连接 → 停用 → 启用 → 删除（POST/PATCH/DELETE /api/mcp/servers）"
BACKEND="$(cd "$HERE/.." && pwd)"
MCP_NAME="mock-weather-2"
curl -sS -X POST "$API/api/mcp/servers" -H 'Content-Type: application/json' \
  -d "{\"name\":\"$MCP_NAME\",\"command\":\"python3\",\"args\":[\"$BACKEND/mcp_servers/mock_weather_mcp.py\"],\"description\":\"CRUD 验证用第二个 MCP Server\"}" \
  | tee "$OUT/mcp_create.json" >/dev/null
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("  注册:", d["item"]["name"], "state =", d["item"]["state"], "applied =", d["appliedToSessions"])' "$OUT/mcp_create.json"

echo "  等待异步连接（最多 20s）..."
for _ in $(seq 1 20); do
  curl -sS "$API/api/mcp/servers" > "$OUT/mcp_after.json"
  STATE="$(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(next((i["state"] for i in d["items"] if i["name"]==sys.argv[2]),"missing"))' "$OUT/mcp_after.json" "$MCP_NAME")"
  if [[ "$STATE" == "connected" ]]; then break; fi
  sleep 1
done
echo "  连接后 state = $STATE"
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));i=next((x for x in d["items"] if x["name"]==sys.argv[2]),None);print("  tools =", [t["fullName"] for t in (i or {}).get("tools") or []])' "$OUT/mcp_after.json" "$MCP_NAME"

curl -sS -X PATCH "$API/api/mcp/servers/$MCP_NAME" -H 'Content-Type: application/json' -d '{"enabled":false}' >/dev/null
curl -sS "$API/api/mcp/servers" > "$OUT/mcp_disabled.json"
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print("  停用后 state =", next((i["state"] for i in d["items"] if i["name"]==sys.argv[2]),"missing"))' "$OUT/mcp_disabled.json" "$MCP_NAME"

curl -sS -X PATCH "$API/api/mcp/servers/$MCP_NAME" -H 'Content-Type: application/json' -d '{"enabled":true}' >/dev/null
echo "  已重新启用 ${MCP_NAME}（状态会在下次 GET 时刷新）"

curl -sS -o /dev/null -w "  DELETE HTTP %{http_code}\n" -X DELETE "$API/api/mcp/servers/$MCP_NAME"
curl -sS "$API/api/mcp/servers" > "$OUT/mcp_deleted.json"
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print("  删除后仍在列表？", any(i["name"]==sys.argv[2] for i in d["items"]))' "$OUT/mcp_deleted.json" "$MCP_NAME"

hr "10. 技能注册 → 列表 → 删除（POST/DELETE /api/skills）"
curl -sS -X POST "$API/api/skills" -H 'Content-Type: application/json' \
  -d '{"name":"echo-demo","description":"回显参数（CRUD 验证用）","body":"# echo-demo\n\n把用户输入原样返回。\n"}' \
  | tee "$OUT/skill_create.json" >/dev/null
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("  注册:", d["item"]["name"], "enabled =", d["item"]["enabled"], "applied =", d["appliedToSessions"])' "$OUT/skill_create.json"
curl -sS -o /dev/null -w "  DELETE HTTP %{http_code}\n" -X DELETE "$API/api/skills/echo-demo"

hr "11. 清理会话 DELETE /api/sessions/$SID"
curl -sS -o /dev/null -w "  HTTP %{http_code}\n" -X DELETE "$API/api/sessions/$SID"

printf '\n\033[1m冒烟完成\033[0m，原始产物在 %s\n' "$OUT"
