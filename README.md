# Pi 智能体基座 Demo（React 前端 + FastAPI 后端）

一个**能跑通完整链路**的最小 Web 智能体应用：用户提问 → Pi 规划 → **技能调用** → **MCP 调用** → 最终回答，
SSE 实时推送每一步事件，右侧「调用轨迹」把技能卡与 MCP 卡按 `callId` 合并展示。

| 层 | 技术 | 入口 |
|---|---|---|
| 前端 | React 18 + Vite 5 + TypeScript（零 UI 库） | [`frontend/README.md`](frontend/README.md) |
| 后端 | FastAPI + `pi --mode rpc` 子进程（JSONL） | [`backend/README.md`](backend/README.md) |
| 契约 | REST / SSE / 页面字段 / 风险 | [`docs/pi-integration-spec.md`](docs/pi-integration-spec.md) |
| 验证报告 | Pi 适用性结论 + 对接规范 + 联调证据 + 快速开始 | [`docs/pi-validation-report.md`](docs/pi-validation-report.md) |
| 选型验证 | 原始 Pi 探针脚本 | [`spike/README.md`](spike/README.md) |

```
agent-simple/
├── scripts/
│   ├── dev.sh            # 一键启动：mock 模型 + 后端 + 前端（自动挑空闲端口，Ctrl-C 全退）
│   ├── e2e.sh            # 自动化端到端联调（没起服务就自己拉起来）
│   ├── e2e_chain.py      # 27 条断言：事件顺序 / seq / 启停影响 / 技能真执行
│   └── verify_real_llm.py # 22 项验收：真实模型是否真的处理了问答、mock 是否 0 参与
├── backend/              # FastAPI：技能管理 / MCP 管理 / 会话 / SSE 问答
├── frontend/             # React 三页：/chat /skills /mcp
├── docs/e2e/             # 本轮联调验收证据（截图 + SSE 抓包 + 用例日志）
└── runtime/              # 运行时：skills / mcp.json / agents/<sid> / logs/<sid>.jsonl
```

---

## 1. 快速开始（一条命令）

```bash
# 仓库根目录
npm install                                   # 装 Pi（@earendil-works/pi-coding-agent@1.8.0）
python3 -m pip install -r backend/requirements.txt
npm --prefix frontend install                  # 首次；scripts/dev.sh 也会自动补

bash scripts/dev.sh                           # 起 mock 模型 + 后端 + 前端
# 输出示例：
#   后端  http://127.0.0.1:8000   (健康 /api/health，文档 /docs)
#   前端  http://127.0.0.1:5175
```

浏览器打开打印出来的前端地址 → `/chat` → 点示例 **「MCP + 技能全链路」** → 发送。
右侧应出现 **「技能 calculator」** 与 **「MCP 已连接服务」** 两张卡，
下方「原始事件流」为 10 帧：`session_ready → run_started → skill_invoked → mcp_call_started →
mcp_call_finished → text_delta ×3 → final_answer → done`。

> 端口策略：`BACKEND_PORT` / `FRONTEND_PORT` / `MODEL_PORT` 可用环境变量指定；
> 被占用时自动向后找空闲端口，前端用 `--strictPort` 保证打印的地址就是真实地址。
> 日志：`.dev-logs/{mock_model,backend,frontend}.log`；真实端口：`.dev-logs/endpoints.env`。

### 不用一键脚本（分步）

```bash
bash backend/scripts/mock_model.sh      # 终端 A：OpenAI 兼容 mock 模型 :8899
bash backend/scripts/dev.sh             # 终端 B：后端 :8000
npm --prefix frontend run dev -- --port 5173   # 终端 C：前端 :5173（VITE_PROXY_TARGET 指向后端）
```

### 接真实模型

只改 `backend/.env` 顶部几行（`PI_DRIVER=live`、`PI_MODEL_PROVIDER/ID/NAME/BASE_URL`、`PI_API_KEY`），
然后 `bash scripts/dev.sh` 即可 —— 脚本会检测到"配置里有真实端点"，**不再起 mock 模型、也不再
注入 `PI_MODEL_BASE_URL`**（历史上这里无条件注入 mock 端口，把真实端点静默盖掉，导致问答全打到 mock）。
`models.json` 里只写 `${PI_API_KEY}` 变量名，key 只经子进程 env 注入。
**模型必须支持 tool calling**，否则不会有 `skill_invoked` / `mcp_call_*`（表现：只回文字）。

自查（三行就能看出"到底打到哪"）：

```bash
curl -s http://127.0.0.1:8000/api/health | python3 -m json.tool | grep -A7 '"model"'
# model.baseUrl         真实请求的端点（pi 只从 models.json 读这个值）
# model.baseUrlSource   env / dotenv / default —— 配了 .env 却显示 env，就是被外部变量压过了
# model.mockEndpoint    true = 打到本地假模型
```

需要强制用假模型（例如 CI 里要确定性输出）时显式加 `--with-mock-model`。

### 验收「真实模型真的在处理问答」

```bash
python3 scripts/verify_real_llm.py          # 22 项：起 dev.sh（真配置）→ health / models.json / SSE / mock 痕迹
```

结论只看最后一行 `PASS ✅ 真实模型处理了本轮问答，mock 代码未参与`；
每条检查的实测值落在 `.dev-logs/verify_real_llm.report.json`，失败时直接打印是哪一条。
`--skip-chat` 只验路由不烧 token；`--repo <worktree>` 可对修复前基线做对照。

---

### 账号与会话历史（PostgreSQL）

配了 `PG_DSN` 就启用账号体系：打开前端先登录/注册，会话与每轮的调用记录按用户隔离存在 PG 的
`PG_SCHEMA`（默认 `agent_demo`）里，重启后仍可查、可续聊（pi 用 `--session-id` 恢复原生会话上下文）。

```bash
# backend/.env（.gitignore 已覆盖，不要提交）
PG_DSN=postgresql://user:pass@host:5432/dbname
PG_SCHEMA=agent_demo
```

- 表结构由后端启动时自动建（`users / tokens / sessions / messages / runs / events`）
- `ADMIN_USERNAMES=user1,user2`：只有这些人能改全局 MCP / 技能配置（MCP 的 stdio 配置带 `command`，写进去等于让后端起进程）；普通用户只读
- 密码 scrypt 加盐，token 只存 sha256；接口统一 `Authorization: Bearer <token>`
- 留空 `PG_DSN` = 单机模式（无登录、无历史），只用于离线和测试
- 记录粒度：每轮（run）一条 + 工具调用（技能/MCP）与模型调用各若干条事件；落库前对 key、DSN 口令、Bearer 做正则脱敏

## 2. 端到端联调

### 2.1 自动化（一条命令，CI 可用）

```bash
bash scripts/e2e.sh                    # 已在跑就用现有栈；没跑就自己拉起（含前端代理）
bash scripts/e2e.sh --backend-only     # 只起后端，更快
BASE_URL=http://127.0.0.1:5175 bash scripts/e2e.sh   # 指定地址（可指向前端 dev server）
```

最新一次运行（经**前端 dev server 代理**，即浏览器真实链路）：`27/27 项通过`，日志 [`docs/e2e/e2e-run.log`](docs/e2e/e2e-run.log)。

| # | 断言 | 证明什么 |
|---|---|---|
| 1 | `/api/health` 200 + pi 已安装 | 环境就绪 |
| 2 | 建会话拿到 `sessionId` | 会话层通 |
| 3 | 事件顺序 `session_ready→run_started→skill_invoked→mcp_call_started→mcp_call_finished→final_answer→done` | **技能先于 MCP，链路顺序正确** |
| 4 | `seq` 从 1 起连续递增、`done` 是最后一帧 | SSE 帧完整性 |
| 5 | `skill_invoked.skill.name == calculator` 且 `via=command` | 技能真的被调用 |
| 6 | `mcp_call_finished.isError=false` 且 `structuredContent` 非空 | MCP 真的返回数据 |
| 7 | 最终回答含 MCP 查到的 `21` | 回答来自工具结果 |
| 8 | 停用 `calculator` → `session_ready.skills` 不再含它、**不再发 `skill_invoked`** | 技能页启停**影响问答链路** |
| 9 | 停用已连接的 MCP（如 `guanlang-kb`）→ 不再有 `mcp_call_*`，但 `skill_invoked` 仍在 | MCP 页启停**影响问答链路** |
| 10 | 恢复启用后 MCP 重新 `connected` | 启停可逆 |
| 11 | `/skill:calculator 3*7+1` → `skill_invoked=calculator` 且答案含 `22` | 技能脚本**真执行**（bash 跑 `calc.py`） |

> `e2e_chain.py` 只用标准库，既能直连 `:8000` 也能走前端 `/api` 代理；用例结束会把技能/MCP 恢复到启用状态并删会话。

### 2.2 手工（浏览器，验收截图见 `docs/e2e/`）

| 步骤 | 操作 | 预期 |
|---|---|---|
| 1 | 打开 `/chat`，顶部状态条 | `mock/mock-model`、`技能 2 启用 / 0 停用`、`MCP 1／1 在线` |
| 2 | 点「MCP + 技能全链路」→ 发送 | 右侧两张卡（技能 + MCP），事件流 10 帧，回答「北京当前 21℃，晴。」 → [`chat-full-chain.png`](docs/e2e/chat-full-chain.png) |
| 3 | 点「仅技能」→ 发送 | 只有技能卡（calculator），最终回答「3*7+1 的结果是 22。」 |
| 4 | `/skills` 停用 `calculator` → 回 `/chat` 再发 `/skill:calculator 帮我算一下 3*7+1` | 状态条变 `技能 1 启用 / 1 停用`；轨迹**没有**技能卡（只有 MCP 卡） |
| 5 | `/mcp` 停用已连接的 MCP → 再问需要该工具的问题 | 状态条 `MCP 0／1 在线`；轨迹只有技能卡，无 `mcp_call_*` |
| 6 | 两个页面恢复启用 | `MCP 1／1 在线`、`已连接`，工具列 `get_weather / get_air_quality` |

### 2.3 验收证据（`docs/e2e/`）

| 文件 | 内容 |
|---|---|
| [`chat-full-chain.png`](docs/e2e/chat-full-chain.png) | 一次问答：技能卡 + MCP 卡 + 10 帧原始事件流（1440×900） |
| [`skills-page.png`](docs/e2e/skills-page.png) / [`mcp-page.png`](docs/e2e/mcp-page.png) | 技能页 / MCP 页真实状态（`已启用`、`已连接`、工具 fullName） |
| [`sse-full-chain.txt`](docs/e2e/sse-full-chain.txt) | 原始 SSE 抓包（经前端代理，含 event/data 全帧） |
| [`e2e-run.log`](docs/e2e/e2e-run.log) | 自动化用例输出：27/27 通过 |
| `runtime/logs/<sessionId>.jsonl` | Pi RPC 原始流水（`tool_execution_start/end` 可见 bash 跑 `calc.py`） |

---

## 3. 联调问题记录（本轮发现并修复，均已复测）

| # | 现象 | 根因 | 修复 | 复测 |
|---|---|---|---|---|
| 1 | 示例问题「MCP + 技能全链路」只出现 MCP 卡，**没有技能卡** | 示例文案没带 `pi` 的技能命令前缀，Pi 不会展开技能，`skill_invoked` 无处推导 | `frontend/src/pages/ChatPage.tsx` 的 `SUGGESTIONS` 改成 `/skill:weather-query …`、`/skill:calculator …` | 技能卡+MCP 卡同时出现 |
| 2 | 技能页**停用** `weather-query` 后，轨迹里仍出现「技能 weather-query（描述为空）」假卡 | `EventTranslator.initial_events()` 只看消息前缀，不看技能是否真的加载 | 新增 `skill_loaded()`（`get_commands` 真实结果 / agent-dir 兜底），未加载只写 `skill_command_ignored` 诊断日志；同步改规范 §5.4 与单测 | 停用后 `skill_invoked` 消失、`session_ready.skills` 同步变化 |
| 3 | 第二轮问 `3*7+1` 被答成「北京当前 21℃，晴。」（上一轮天气结果） | `tools/mock_model_server.py` 的 `tool_outputs()` 把**历史轮**的 tool 消息也算进本轮 | 只取最后一条 user 消息之后的 tool 输出（按轮切分），补 `tests/test_mock_model.py` | 第二轮回答「3*7+1 的结果是 22。」 |
| 4 | `PI_DRIVER=live bash dev.sh` 不生效，被 `backend/.env` 覆盖 | `backend/scripts/dev.sh` 加载 `.env` 时用 `only_unset=0`（无条件 export），与 README 宣称的「环境变量优先」相反 | 改为 `only_unset=1` | `PI_DRIVER` 等命令行覆盖生效 |
| 5 | 一键脚本启动即报 `log: unbound variable` 并退出 | 变量紧贴**全角标点**（`$log）`、`$arg（`、`$url）`），bash 把多字节字符并进变量名 | 全部改 `${var}` 写法（已写进 `backend/README.md` 踩坑清单） | `bash scripts/dev.sh` 冷启动通过 |
| 6 | 前端 `:5173` 被本机其它项目占用 | 端口冲突 | 一键脚本自动挑空闲端口 + `--strictPort`，并写 `.dev-logs/endpoints.env` 供 `e2e.sh` 复用 | 实际跑在 `:5175` 正常 |

---

## 4. 已知限制

- 会话历史**不跨重启**（`--no-session`），持久化需改 `--session-dir`（规范 Q3）。
- 不做 SSE 断线续传（无 `Last-Event-ID`），中断后前端提示重试（规范 §5.5）。
- 不做容器隔离：仅 `--tools read,bash,mcp__*` 白名单 + 独立 agent-dir + 专用 cwd 控风险（规范 Q5）。
- 技能附件只支持文本文件（规范 Q4）。
- 真实商用 LLM key 未在本机验证：链路形态已用 OpenAI 兼容 mock 模型跑通（关键坑：**模型必须支持 tool calling**）。
- 本仓库不是 git 仓库（无 `.git`），因此无 PR / CI；验收依据是脚本输出与 `docs/e2e/` 证据。

---

## 5. 常用命令

```bash
bash scripts/dev.sh                  # 一键启动
bash scripts/e2e.sh                  # 自动化端到端联调（27 项断言）
cd backend && python3 -m pytest      # 后端单测（43 passed）
bash backend/scripts/curl_smoke.sh   # 后端 curl 冒烟（需先起 mock 模型 + 后端）
npm --prefix frontend run typecheck  # 前端类型检查
npm --prefix frontend run build      # 前端构建
```
