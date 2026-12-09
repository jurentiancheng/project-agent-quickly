# Pi 智能体后端（FastAPI + RPC）

按 `docs/pi-integration-spec.md` 实现的最小可用后端：**Pi 走 RPC 模式**（`pi --mode rpc` 子进程 + JSONL），
上层暴露 REST（技能管理 / MCP 管理 / 会话）与 SSE 问答流。

| 项目 | 值 |
|---|---|
| 运行时 | Python 3.11+（本机 3.13.2 实测） |
| 依赖 | fastapi / uvicorn / pydantic / PyYAML（见 `requirements.txt`） |
| Pi | `@earendil-works/pi-coding-agent` 1.8.0（`../node_modules/.bin/pi`） |
| 事实源 | `docs/pi-integration-spec.md`（REST/SSE 契约、事件映射、12 条风险） |

---

## 1. 目录结构

```
backend/
├── app/
│   ├── main.py               # create_app(settings) 装配 + 错误处理 + 空闲回收
│   ├── config.py             # 全部配置来自环境变量（Settings.from_env）
│   ├── errors.py             # {"error":{"code","message","retryable"}} 统一错误体
│   ├── schemas.py            # 请求体 schema
│   ├── api/                  # 路由：health / sessions / skills / mcp / chat(SSE)
│   ├── pi/
│   │   ├── proc.py           # PiProcess：spawn、按 id 关联响应、常驻 LF 读循环、优雅退出
│   │   ├── translator.py     # EventTranslator：Pi 原生事件 → 我方 SSE 事件（§5.4）
│   │   └── session.py        # AgentSession：agent-dir 准备 + 一次 run 的事件流 + mock 驱动
│   └── services/
│       ├── skills.py         # 技能 CRUD + skills/ ↔ skills-disabled/ 移动
│       ├── mcp.py            # mcp.json 读写 + `pi mcp list --json` 取真实状态
│       └── sessions.py       # 会话注册表：配置热生效重启、空闲回收
├── builtin_skills/           # 内置技能（首次启动播种进 runtime/skills）
│   ├── weather-query/        # 天气：优先调 MCP 工具，回退本地脚本
│   └── calculator/           # 计算器：真的跑 scripts/calc.py（安全求值，不用 eval）
├── mcp_servers/mock_weather_mcp.py   # 本地 stdio MCP Server（get_weather / get_air_quality）
├── tools/
│   ├── mock_model_server.py  # OpenAI 兼容 mock 模型（无 key 也能跑通全链路）
│   └── probe_live.py         # 诊断探针：直接用某个 agent-dir 跑一次 pi RPC
├── scripts/
│   ├── dev.sh                # 起服务（读 .env）
│   ├── mock_model.sh         # 起 mock 模型
│   ├── curl_smoke.sh         # 最小 curl 冒烟（含事件序列断言）
│   ├── check_sse.py          # SSE 抓包校验器
│   └── show.py               # 冒烟输出的格式化助手
└── tests/                    # 39 个测试（translator 单测 + REST + SSE mock 链路）
```

运行时目录（`PI_RUNTIME_DIR`，默认 `<repo>/runtime`）：

```
runtime/
├── skills/                   # 已启用技能（唯一事实源，Pi 从这里发现）
├── skills-disabled/          # 已停用技能（挪走即停用）
├── skills.registry.json      # 注册来源与时间
├── mcp.json                  # 全局 MCP 配置（会话启动时复制进各自 agent-dir）
├── agents/<sessionId>/       # 每会话一个 agent-dir（models.json / mcp.json / skills/）
├── agents/_mcp_probe/        # `pi mcp list --json` 的探针目录（无会话时也能查状态）
└── logs/<sessionId>.jsonl    # 原始 RPC 流水（逐行 JSON，排查链路问题的第一现场）
```

---

## 2. 启动

```bash
# 0) 依赖与 Pi（仓库根目录）
npm install @earendil-works/pi-coding-agent@1.8.0
python3 -m pip install -r backend/requirements.txt

# 1) 配置（可选）
cp backend/.env.example backend/.env      # 默认 PI_DRIVER=auto + 本地 mock 模型
                                          # 不建也能跑：dev.sh 会自动用 .env.example 兜底（环境变量优先于它）

# 2) 起 mock 模型（没有真实 API key 时用它，让 pi 能跑完整链路）
bash backend/scripts/mock_model.sh        # 监听 127.0.0.1:8899/v1

# 3) 起后端（另开一个终端）
bash backend/scripts/dev.sh               # http://127.0.0.1:8000 ，文档 /docs
```

不想用脚本时等价命令：

```bash
cd backend
PI_DRIVER=live PI_MODEL_BASE_URL=http://127.0.0.1:8899/v1 \
  python3 -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

### 接真实模型（拿到 LLM key 后，只改 `.env` 一处）

```bash
cp backend/.env.example backend/.env
# 编辑 backend/.env，把这 5 行换掉（其余保持默认）：
#   PI_DRIVER=live                     # live 最直接；auto 也安全（有真实端点时不会悄悄降级 mock）
#   PI_MODEL_PROVIDER=<提供商名，任意字符串，如 openai / deepseek / qwen>
#   PI_MODEL_ID=<模型 id，如 gpt-4o-mini / deepseek-chat>
#   PI_MODEL_NAME="<展示名>"
#   PI_MODEL_BASE_URL=<OpenAI 兼容端点，如 https://api.openai.com/v1>
#   PI_API_KEY=<你的 key>
bash backend/scripts/dev.sh            # 重启后生效
curl -s http://127.0.0.1:8000/api/health   # 看 driver/model，PI_API_KEY 只显示脱敏值
```

三条保证（已实测）：

| 关注点 | 结论 |
|---|---|
| key 会不会被写进文件 | **不会**。`<agent-dir>/models.json` 里写的是 `"apiKey": "${PI_API_KEY}"` 字面量，真 key 只经子进程 env 注入 |
| 能不能换 env 变量名 | 能。`PI_API_KEY_ENV=MY_LLM_KEY` + `PI_API_KEY=sk-xxx` → `models.json` 写 `${MY_LLM_KEY}`，pi 从 env 取值（实测跑通） |
| key 没生效时什么现象 | `/api/chat` 立即返回 `run_error`，code=`MODEL_UNAVAILABLE`（pi 报 `No API key found`，不发 `agent_start`）；`PI_DRIVER=live` 时不会掩盖成 mock |

> 选模型时注意：**必须选支持 tool calling 的模型**，否则技能脚本（`bash`）和 MCP 工具都不会被调用，
> 表现为「只回文字、没有 `skill_invoked`/`mcp_call_*` 事件」。


### 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `PI_DRIVER` | `auto` | `live` 必起真进程；`mock` 不起进程（前端联调）；`auto` 先试 live，只有「没配真实端点」或 `PI_ALLOW_DEGRADE=1` 时才允许降级到内置 Mock 驱动 |
| `PI_ALLOW_DEGRADE` | `0` | 显式允许降级到内置 Mock 驱动（那个驱动只回一句写死话术）。**默认关**：有真实端点时宁可报 `PI_UNAVAILABLE`，也不要"答非所问但看着成功" |
| `PI_RUNTIME_DIR` | `<repo>/runtime` | 会话/技能/日志根目录 |
| `PI_BIN` | `<repo>/node_modules/.bin/pi` | pi 可执行文件，找不到则退到 `PATH` |
| `PI_MODEL_PROVIDER` / `PI_MODEL_ID` / `PI_MODEL_NAME` | `mock` / `mock-model` / `Mock Model` | 写入 `<agent-dir>/models.json` |
| `PI_MODEL_BASE_URL` | `http://127.0.0.1:8899/v1` | 任意 OpenAI 兼容端点 |
| `PI_MODEL_API` | `openai-completions` | `openai-completions` / `openai-responses` / `anthropic-messages` |
| `PI_API_KEY` / `PI_API_KEY_ENV` | `mock-key` / `PI_API_KEY` | 子进程 env 注入，`models.json` 只存变量名 |
| `PI_TOOLS` | `read,bash,mcp__*` | **必须带 `mcp__*`**，否则 MCP 工具被白名单过滤（见 §6 坑 1） |
| `PI_TIMEOUT_SEC` | 180 | 单轮硬超时 |
| `PI_IDLE_TIMEOUT_SEC` | 900 | 空闲回收（0 关闭） |
| `PI_MCP_PROBE_TIMEOUT_SEC` | 60 | `pi mcp list --json` 超时 |
| `PI_HEARTBEAT_SEC` | 15 | SSE `: ping` 间隔 |
| `PI_SESSION_CWD` | 空 | 子进程 cwd，默认各会话 agent-dir |

---

## 3. 测试

```bash
# 单元 + REST + SSE（mock 驱动，不 spawn pi，约 4s）
cd backend && python3 -m pytest          # 39 passed

# 端到端冒烟（真 pi 子进程 + 真 MCP Server + mock 模型）
bash backend/scripts/mock_model.sh &                     # 终端 A
bash backend/scripts/dev.sh &                            # 终端 B
bash backend/scripts/curl_smoke.sh                       # 终端 C
```

`curl_smoke.sh` 会依次验证：健康检查 → 技能列表 → MCP 列表（真实状态）→ 建会话 →
`/skill:weather-query 北京天气怎么样？` 的 SSE 流 → 事件序列断言 → `/messages` →
技能停用/恢复 → **MCP 注册→连接→停用→启用→删除** → **技能注册→删除** → 删除会话。
产物落在 `$TMPDIR/pi-smoke/`（`health.json` / `sse.txt` / `mcp_*.json` / ...）。
全流程退出码 0 即通过（脚本内部已断言 `state=connected`、`tools` 非空、删除后不在列表）。

抓包可单独复检（三种 profile）：

```bash
python3 backend/scripts/check_sse.py /tmp/pi-smoke/sse.txt             # 全链路：技能 + MCP
python3 backend/scripts/check_sse.py /tmp/sse_calc.txt skill-only      # 只有技能调用（如 calculator）
python3 backend/scripts/check_sse.py /tmp/sse_mock.txt mock            # mock 驱动（同一套事件契约）
```

链路有疑问时用诊断探针，直接看 pi 的原始事件：

```bash
python3 backend/tools/probe_live.py --agent-dir runtime/agents/<sid> --prompt "北京天气怎么样？"
python3 backend/tools/probe_live.py --agent-dir runtime/agents/<sid> --commands   # 只看技能是否被 Pi 看见
```

---

## 4. API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 驱动 / pi 版本 / 模型 / 技能计数 / MCP 连接数 / 脱敏 env |
| POST | `/api/sessions` | 建会话并 spawn 子进程（`skills`/`mcpServers` 来自真实查询） |
| GET | `/api/sessions/{id}` | 会话状态（含 `pendingRestart` / `restarts`） |
| GET | `/api/sessions/{id}/messages` | 本轮消息（与 SSE 同构：user / tool / assistant） |
| POST | `/api/sessions/{id}/reset` | 清空对话（Pi `new_session`），保留配置 |
| DELETE | `/api/sessions/{id}` | 关流 + 杀子进程 + 删 agent-dir |
| GET/POST | `/api/skills` | 列表 / 注册（`body` 不含 frontmatter，后端拼装） |
| PATCH/DELETE | `/api/skills/{name}` | 启停（目录移动 + 会话重启）/ 删除 |
| GET/POST | `/api/mcp/servers` | 列表（状态来自 `pi mcp list --json`）/ 注册（强制 `exposure:"direct"`） |
| PATCH/DELETE | `/api/mcp/servers/{name}` | 启停 / 改 exposure / 删除 |
| POST | `/api/mcp/servers/{name}/reconnect` | 重启会话子进程以重连 |
| POST | `/api/chat` | **SSE**：`session_ready → run_started → (skill_invoked) → (mcp_call_started/finished) → text_delta* → final_answer → done` |

错误体统一 `{"error":{"code","message","retryable"}}`，code 与规范 §4 对齐
（`SESSION_NOT_FOUND` 404 / `SESSION_BUSY` 409 / `SKILL_INVALID` 400 / `SKILL_EXISTS` 409 /
`MCP_INVALID` 400 / `MCP_NOT_FOUND` 404 / `PI_UNAVAILABLE` 503 / `MODEL_UNAVAILABLE` 502 /
`PI_PROTOCOL_ERROR` 502）。

最小 curl：

```bash
curl -s http://127.0.0.1:8000/api/health
SID=$(curl -s -X POST http://127.0.0.1:8000/api/sessions -H 'Content-Type: application/json' -d '{}' \
      | python3 -c 'import json,sys;print(json.load(sys.stdin)["sessionId"])')
curl -N -X POST http://127.0.0.1:8000/api/chat -H 'Content-Type: application/json' \
  -d "{\"sessionId\":\"$SID\",\"message\":\"/skill:weather-query 北京天气怎么样？\",\"requestId\":\"r_1\"}"
```

---

## 5. 实测链路（本机 2026-12-09，Pi 1.8.0 / Python 3.13.2）

真实 pi 子进程 + 本地 stdio MCP Server + OpenAI 兼容 mock 模型，一次问答的 SSE 帧：

```
session_ready  {"skills":[{"name":"calculator"},{"name":"weather-query"}],
                "mcpServers":[{"name":"mock-weather","state":"connected"}],"driver":"live"}
run_started    {"runId":"run_47b55d1f","requestId":"r_smoke"}
skill_invoked  {"skill":{"name":"weather-query",...},"via":"command"}
mcp_call_started  {"callId":"call_mock_1","server":"mock-weather","tool":"get_weather",
                   "fullName":"mcp__mock_weather__get_weather","args":{"city":"北京"}}
mcp_call_finished {"callId":"call_mock_1","isError":false,"durationMs":3,
                   "outputText":"{\"city\": \"北京\", \"temp\": 21, \"cond\": \"晴\", ...}",
                   "structuredContent":{"city":"北京","temp":21,"cond":"晴"}}
text_delta ×3  → "北京当前 21℃，晴。"
final_answer   {"text":"北京当前 21℃，晴。","stopReason":"stop"}
done           {"stopReason":"stop","messageCount":3}
```

- 技能是可执行的：`/skill:calculator 帮我算 3*7+1 是多少` → 模型调 `bash` 跑
  `builtin_skills/calculator/scripts/calc.py` → `final_answer: "3*7+1 的结果是 22。"`
- MCP 状态、技能发现都来自真实查询（`get_commands` 的 `skill:<name>`、`pi mcp list --json`），
  不是后端本地清单。

---

## 6. 踩坑记录（都是实测）

1. **`--tools` 会连 MCP 工具一起过滤**。写 `--tools read,bash` 时，`pi mcp list` 显示 connected，
   但模型请求里只有 `read`/`bash`，MCP 永远不被调用。必须 `--tools read,bash,mcp__*`
   （已写进 `config.py` 默认值与 `.env.example`，并回填到规范 §3.1/P9）。
   排查手法：`logs/<sid>.jsonl` + `tools/probe_live.py`，或看 mock 模型日志里 `tools=[...]`。
2. **`exposure` 默认是 `codemode`**，模型"找不到工具"。后端注册时强制写 `direct`，`PATCH` 才允许改。
3. **工具全名归一化**：`mock-weather` → `mcp__mock_weather__get_weather`。反解优先用
   `tool_execution_end.result.details.{server,tool}`，不要拼字符串。
4. **RPC 没有 reload/skill/mcp 命令**：改技能或 MCP 后必须重启子进程（空闲就地重启，busy 会话
   `pendingRestart` 在本轮 `done` 后重启）。
5. **`prompt success:true` 只代表已接受**；一次 run 的结束只有一个信号：`agent_settled`。
6. **无 key 时** `prompt` 立即 `success:false`（`No API key found ...`）且不发 `agent_start`
   → 映射成 `MODEL_UNAVAILABLE`。注意 `PI_DRIVER=auto` **不再**无条件降级 mock：
   只有配置的是 mock 端点、或显式 `PI_ALLOW_DEGRADE=1` 才降级（否则报 `PI_UNAVAILABLE`）。
7. **`${PI_API_KEY}` 插值读的是 pi 子进程 env**：后端 spawn 时显式注入 `PI_API_KEY`，
   手工跑 `probe_live.py` 时要自己 `export PI_API_KEY=...`，否则会看到假的 "No API key found"。
8. **`.env` 不要直接 `source`**（`dev.sh` 已改成逐行解析）。三个实测翻车点：
   ① `set -u` + 没建 `.env` → `$PI_MODEL_PROVIDER: unbound variable` 直接退出；
   ② `PI_MODEL_NAME=Mock Model`（值里有空格未加引号）→ bash 把 `Model` 当命令执行；
   ③ `echo "$NAME（中文）"` 里变量紧贴全角括号 → 变量名被吞成 `NAME（`，报 unbound。
   排查口诀：脚本里变量一律写 `${VAR}`；打印中文时别让变量和全角标点直接相邻。
9. **`dev.sh` 的「环境变量 > .env」原来不成立**：加载 `.env` 用了 `only_unset=0`，无条件 `export`
   会盖掉命令行传入的 `PI_DRIVER/PORT/PI_MODEL_BASE_URL`。改成 `only_unset=1`（已存在变量不覆盖）。
   配套注意：已有的 env 变量会**静默**压过 `.env` 的同名项，所以 `dev.sh` 现在会对
   `PI_DRIVER/PI_MODEL_PROVIDER/PI_MODEL_ID/PI_MODEL_BASE_URL` 打一条 `⚠ ... 被外部环境变量覆盖` 告警，
   并把 `.env` 路径通过 `PI_CONFIG_ENV_FILE` 传给后端，`/api/health` 的 `model.baseUrlSource`
   才能区分 `dotenv` 与 `env`（排障第一现场）。
10. **停用技能后仍发 `skill_invoked` 是假事件**（联调实测）：用户手输 `/skill:<name>` 时 Pi 不会展开，
    模型也拿不到 SKILL.md。`EventTranslator.initial_events()` 现在先校验 `skill_loaded()`，
    未加载只写诊断日志 `skill_command_ignored`；规范 §5.4 已同步。
11. **mock 模型的 `tool_outputs()` 曾跨轮串味**：把历史轮的 `tool` 消息也算进本轮，
    第二问 `3*7+1` 被答成上一轮的天气结果。现在只取最后一条 user 之后的消息（`tests/test_mock_model.py` 覆盖）。

---

## 7. 明确的边界（本期不做）

- 会话历史不跨重启（`--no-session`）；要持久化改 `--session-dir`（规范 Q3）。
- 不做 SSE 断线续传（无 `Last-Event-ID`）；前端重试带新 `requestId`。
- 不做容器隔离（`pi-sandbox`）：仅用 `--tools` 白名单 + 独立 agent-dir + 专用 cwd 控风险（规范 Q5）。
- 技能附件只支持文本文件（规范 Q4）。
