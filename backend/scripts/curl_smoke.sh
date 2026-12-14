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

hr "5. SSE 问答 POST /api/chat（/skill:calculator 触发技能 + 已配置 MCP 调用）"
curl -sS -N -X POST "$API/api/chat" -H 'Content-Type: application/json' \
  -d "{\"sessionId\":\"$SID\",\"message\":\"/skill:calculator 帮我算一下 3*7+1，并查询管廊沉降控制值\",\"requestId\":\"r_smoke\"}" \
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

# MCP 的 POST/PATCH/DELETE 覆盖在 backend/tests/test_api_skills_mcp.py（这里原来建的是一个已删除的内置天气 Server）
hr "9. MCP Server 列表已在上方第 3 步校验（CRUD 见 pytest）"

hr "10. 技能注册 → 列表 → 删除（POST/DELETE /api/skills）"
curl -sS -X POST "$API/api/skills" -H 'Content-Type: application/json' \
  -d '{"name":"echo-demo","description":"回显参数（CRUD 验证用）","body":"# echo-demo\n\n把用户输入原样返回。\n"}' \
  | tee "$OUT/skill_create.json" >/dev/null
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("  注册:", d["item"]["name"], "enabled =", d["item"]["enabled"], "applied =", d["appliedToSessions"])' "$OUT/skill_create.json"
curl -sS -o /dev/null -w "  DELETE HTTP %{http_code}\n" -X DELETE "$API/api/skills/echo-demo"

hr "11. 清理会话 DELETE /api/sessions/$SID"
curl -sS -o /dev/null -w "  HTTP %{http_code}\n" -X DELETE "$API/api/sessions/$SID"

printf '\n\033[1m冒烟完成\033[0m，原始产物在 %s\n' "$OUT"
