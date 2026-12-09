# Pi 智能体基座接入规范（选型 + API 契约）

| 项目 | 值 |
|---|---|
| 文档版本 | v1.0（2026-12-09） |
| 状态 | ✅ 可据此开工（后端 t_2778a101 / 前端 t_6ae9546f） |
| 实测环境 | macOS 26.3.1 / Node v22.22.3 / `@earendil-works/pi-coding-agent` **1.8.0** |
| 实测范围 | ✅ RPC 握手、技能发现、MCP 连接、工具调用、流式文本、结束事件（全部跑通，见 §8） |
| 未实测范围 | ⚠️ 真实商业模型（本机无 key，用 OpenAI 兼容 mock 模型替代）；生产容器隔离 |
| 权威依据 | `docs.pi.dev/latest/{rpc,rpc-commands,json,skills,mcp,models,security,cli}.md` + 本仓库 `node_modules/@earendil-works/pi-coding-agent/docs/*.md`（1.8.0 随包文档，比官网更新更准） |

> 一句话：**选 RPC 模式（子进程 + JSONL），不选 TypeScript SDK**。后端 Python 通过 stdin/stdout 驱动一个 `pi --mode rpc` 子进程，把它包成 REST + SSE 暴露给前端。

---

## 1. 选型结论

### 1.1 TL;DR

| 维度 | SDK（`@earendil-works/pi-coding-agent` in-process） | RPC（`pi --mode rpc` 子进程 + JSONL） | 结论 |
|---|---|---|---|
| 宿主语言 | **仅 Node.js / Bun（TypeScript）** | 任意语言（官方给 Python 最小客户端示例） | 我方后端是 **Python/FastAPI** → SDK 直接出局 |
| 能力覆盖 | 最全（可换 ModelRuntime / ResourceLoader / SessionManager，可插 inline extension） | 覆盖本 Demo 所需全部：prompt、事件流、会话管理、模型/思考档位切换、压缩、bash | 本 Demo 无「进程内替换服务」需求 |
| 鉴权 | 同进程读取 `auth.json` / 环境变量 | 同 CLI：`--api-key`、`agent-dir/auth.json`、环境变量、`models.json` | 等价，RPC 用 `--agent-dir` 更易做隔离 |
| 依赖复杂度 | 需要 Node 端再起一个服务当 BFF，Python 得再套一层 HTTP → **两跳** | Python 直接 `subprocess.Popen` → **一跳** | RPC 少一层 |
| 调试便利性 | 断点在 Node 进程内，事件不可直接落文件 | 原始 JSONL 可直接 `tee` 落盘，逐行 `jq` 复盘 | RPC 更适合「讲清楚链路」的 Demo |
| 崩溃隔离 | 一个会话崩 = 整个 Node 服务崩 | 子进程崩只影响该会话，主进程可重启它 | RPC 更稳 |
| Demo 适用性 | 要写 TypeScript 中间层，前后端都得会 Node | 后端一个 80 行 `PiSession` 类搞定 | **RPC** |

### 1.2 结论与理由

**采用 RPC 模式。** 三条决定性理由（按权重）：

1. **语言不匹配是硬约束。** SDK 是 in-process TypeScript 库（`createAgentSession()`），没有 Python 绑定。走 SDK 就必须在 Python 后端之外再起一个 Node 服务，等于给 Demo 加一个"翻译层进程"，收益为零、故障面翻倍。
2. **RPC 已经覆盖 Demo 的全部能力。** 实测跑通：技能发现（`skill:weather-query`）、MCP 连接（`state=connected`，`tools=["get_weather"]`）、模型直接调用 MCP 工具（`mcp__mock_weather__get_weather` 成功返回结构化结果）、`text_delta` 流式文本、`agent_settled` 结束信号。Demo 需要的「技能管理 / MCP 管理 / 问答调用链」都在里面。
3. **RPC 天然对齐前端要的 SSE 契约。** RPC 的事件流本身就是「一条 run 一串有序事件」，后端只做**翻译 + 裁剪**，不需要自己造轮子管理 agent 循环。

### 1.3 什么情况下应改用 SDK（留给未来的判据）

只有出现下面任意一条，才值得为它写一个 Node sidecar：

- 需要**进程内替换** `ResourceLoader`（技能/MCP 不进磁盘，直接从数据库加载）；
- 需要**一个进程里并发跑几十个会话**且要共享模型连接池（RPC 是每会话一个进程）；
- 需要用到 SDK 独有的 `AgentSessionRuntime`（`newSession/switchSession/fork` 安全替换）。

当前 Demo 三条都不需要。

---

## 2. 架构

### 2.1 组件图

```
┌──────────────────────────────────────────────────────────────────────┐
│ 浏览器（React + Vite, :5173）                                         │
│  ┌──────────────┐ ┌──────────────┐ ┌──────────────┐                  │
│  │ 对话页        │ │ 技能管理页    │ │ MCP 管理页    │                  │
│  │ fetch+Stream │ │ REST          │ │ REST          │                  │
│  └──────┬───────┘ └──────┬───────┘ └──────┬───────┘                  │
└─────────┼────────────────┼────────────────┼──────────────────────────┘
          │ SSE(POST)      │ JSON           │ JSON
┌─────────▼────────────────▼────────────────▼──────────────────────────┐
│ FastAPI 后端 :8000  （唯一有状态的一层）                              │
│                                                                       │
│  ┌────────────────┐  ┌──────────────────┐  ┌──────────────────────┐  │
│  │ SessionRegistry │  │ SkillService     │  │ McpService           │  │
│  │ 会话→PiSession  │  │ 读写 skills 目录  │  │ 读写 mcp.json        │  │
│  └───────┬────────┘  └────────┬─────────┘  └──────────┬───────────┘  │
│          │                    │                       │              │
│          │  EventTranslator（Pi 原生事件 → 我方 SSE 事件）           │
│          ▼                    ▼                       ▼              │
│  ┌────────────────────────────────────────────────────────────────┐  │
│  │ PiSession：spawn / stdin 写命令 / stdout 按 LF 切帧 / 超时&重启  │  │
│  └────────────────────────────┬───────────────────────────────────┘  │
└───────────────────────────────┼──────────────────────────────────────┘
                                │ pipe: JSONL（一行一条 JSON）
┌───────────────────────────────▼──────────────────────────────────────┐
│ pi 子进程（每会话一个）                                               │
│   pi --mode rpc --no-session --agent-dir <runtime>/agents/<sid> \    │
│      --provider <p> --model <m> --tools read,bash                    │
│                                                                       │
│   <agent-dir>/models.json   模型/供应商（可指向任意 OpenAI 兼容端点） │
│   <agent-dir>/mcp.json      MCP Server 清单（用户级，无需 project trust）│
│   <agent-dir>/skills/<n>/   SKILL.md（用户级技能，自动发现）          │
└──────────────────────────────────────────────────────────────────────┘
```

> 为什么全部资源放 `<agent-dir>`：实测 `<agent-dir>/mcp.json` 属**用户级（global）**作用域，`pi mcp list --json` 直接连得上，**完全绕开 project trust**；项目级 `.pi/mcp.json` 在未信任目录下会被静默忽略（实测见 §8.3）。会话维护的是「一套可复现的目录」，不是「一堆 CLI 参数」。

### 2.2 目录布局（后端唯一事实源）

```
runtime/                          # PI_RUNTIME_DIR，默认 <repo>/runtime
├── agents/
│   └── s_01HQ.../                # 每会话一个 agent-dir（删除会话即整目录删除）
│       ├── models.json           # 由 PI_MODEL_* 环境变量生成（见 §3.4）
│       ├── mcp.json              # 由 McpService 维护
│       ├── skills/               # 启用的技能（Pi 自动递归发现 SKILL.md）
│       ├── skills-disabled/      # 停用的技能（挪走即停用，Pi 不会扫到）
│       └── sessions/             # 仅当 PI_PERSIST_SESSION=true 时存在
└── logs/
    └── s_01HQ....jsonl           # 该会话原始 RPC 流水（诊断用，逐行 JSON）
```

### 2.3 会话生命周期

```mermaid
stateDiagram-v2
    [*] --> starting: POST /api/sessions
    starting --> ready: get_state 返回 success
    starting --> degraded: spawn 失败 / PI_DRIVER=mock
    ready --> busy: POST /api/chat（一次 run）
    busy --> ready: agent_settled
    busy --> ready: abort / 超时
    ready --> restarting: 技能或 MCP 变更
    restarting --> ready: 子进程重建完成
    ready --> closed: DELETE /api/sessions
    busy --> closed: DELETE（先 abort）
    closed --> [*]
```

规则（后端必须实现，前端可见）：

| 规则 | 行为 |
|---|---|
| 懒启动 | `POST /api/sessions` 时 spawn；也允许 `POST /api/chat` 传不存在的 sessionId 时 404（不做隐式创建） |
| 串行 | 一个会话同一时刻只允许一个 run；busy 时 `POST /api/chat` → **409 `SESSION_BUSY`** |
| 配置热生效 = 重启 | 技能/MCP 变更后：空闲会话就地重启子进程（`restarting → ready`），busy 会话打 `pendingRestart` 标记，本轮 `done` 之后重启 |
| 空闲回收 | 15 分钟无请求 `SIGTERM`（先关 stdin 再等 5s，再 SIGKILL） |
| 崩溃自愈 | 子进程意外退出 → 下次请求前自动 respawn，并在会话对象上累计 `restarts` 计数 |
| 历史 | `--no-session` 时历史只在子进程内存；重启即丢。Demo 会话历史仅前端展示，后端需保留本轮 SSE 全文以便 `GET /api/sessions/{id}/messages` |

---

## 3. Pi 侧接入规范（后端照抄即可）

### 3.1 启动命令（实测可用）

```bash
pi --mode rpc \
   --no-session \
   --agent-dir <runtime>/agents/<sessionId> \
   --provider <PI_MODEL_PROVIDER> \
   --model <PI_MODEL_ID> \
   --tools read,bash
```

| 参数 | 作用 | 备注 |
|---|---|---|
| `--mode rpc` | JSONL 双向协议 | 必须 |
| `--no-session` | 内存会话，不落盘 | 需要跨进程恢复历史时改 `--session-dir <dir>` |
| `--agent-dir <dir>` | 该进程的配置根（settings/auth/models/resources/sessions） | **隔离关键**：每会话独立，不污染 `~/.pi/agent` |
| `--provider --model` | 选定模型 | 无 key 时 `prompt` 会立即 `success:false`（实测） |
| `--tools read,bash,mcp__*` | 工具白名单 | 技能要执行脚本必须有 `bash`；只读场景可 `--tools read` 或 `--no-tools`。**⚠️ 实测坑（后端 t_2778a101 补充）**：一旦传了 `--tools`，MCP 工具也会被白名单过滤掉 → 必须显式带 `mcp__*`，否则模型侧只有 read/bash，MCP 调用链永远不触发（现象：`mcp list` 显示 connected，但模型请求里没有该工具） |
| ~~`--skill <path>`~~ | 不用 | 技能放 `<agent-dir>/skills/` 自动发现即可 |
| `-a/--approve` | 信任项目级资源 | 本项目全部放 agent-dir，**不需要** |

> 进程约束：`stdout` 只读协议、**只按 `\n` 切帧**；`stderr` 单独收集（日志/告警，不解析为协议）；`stdin` 关闭 = 请求[有序退出]。

### 3.2 协议要点（踩坑清单，均已实测/文档确认）

| # | 规则 | 后果 |
|---|---|---|
| P1 | 每条记录一行 JSON，`\n` 结束；**不能用 Node `readline`**（会把 `U+2028/U+2029` 当行尾），Python 用 `stdout.readline()`（按字节）即可 | 否则把合法 JSON 字符串切断 |
| P2 | 命令带 `id`，响应回同一个 `id`；**按 id 关联，不按顺序** | 并发命令会错配 |
| P3 | `prompt` 的 `success:true` 只代表**已接受**，不代表跑完 | 一次 run 的真正结束是 `agent_settled` |
| P4 | `agent_end` ≠ 结束（可能还有 retry/压缩/排队） | 提前收尾会截断回答 |
| P5 | 无模型/key 时 `prompt` 立刻 `success:false` 且**不发** `agent_start` | 必须据此返回 `MODEL_UNAVAILABLE`（实测文案：`No API key found for the selected model.`） |
| P6 | 运行中再 `prompt` 必须带 `streamingBehavior`（`steer`/`followUp`），否则报错 | Demo 直接 409 拒绝即可 |
| P7 | 必须**持续读 stdout**，停止消费会让子进程阻塞 | 前端断开时要 abort+关流 |
| P8 | 关 `stdin` 请求优雅退出；再 `SIGTERM` 安全 | 不要上来就 `kill -9` |
| P9 | **`--tools` 白名单会连 MCP 工具一起过滤**，必须把 `mcp__*` 写进白名单（或干脆不传 `--tools`） | 否则 MCP 明明 connected，模型却永远看不到工具，表现为"链路没通"（后端实测，见 §3.1） |

### 3.3 技能（Skills）

- 形态：目录 + `SKILL.md`（YAML frontmatter：`name`、`description`，可选 `disable-model-invocation`）。可带 `scripts/`、`references/`、`assets/`。
- 发现路径（本方案）：`<agent-dir>/skills/**/SKILL.md`（用户级，递归）。
- **启用/停用语义**：把目录在 `skills/` ↔ `skills-disabled/` 之间移动。Pi 只在启动时扫描，所以停用后**重启子进程**才彻底不可见（`get_commands` 不再返回 `skill:<name>`）。
- **可执行技能需要 `bash`**：技能正文是给模型的指令，真正执行靠模型调 `bash` 跑 `scripts/*.sh`。因此 `--tools` 必须含 `read`（读 SKILL.md）与 `bash`（跑脚本）。
- 校验（后端注册时强制）：`name` 匹配 `^[a-z0-9]+(?:-[a-z0-9]+)*$`，≤64 字符；`description` ≤1024 且**必须说明"何时用"**（这是路由信息）。
- 观察真实加载：`get_commands` 返回 `{"source":"skill","name":"skill:<name>"}`（实测 §8.2）。这是「技能真的被 Pi 看见」的唯一判据，不要只看文件存在。

### 3.4 模型配置（`<agent-dir>/models.json`）

```json
{
  "$schema": "https://pi.dev/schemas/models.schema.json",
  "providers": {
    "<provider>": {
      "baseUrl": "https://<openai-compatible>/v1",
      "api": "openai-completions",
      "apiKey": "${PI_API_KEY}",
      "models": [{ "id": "<model-id>", "name": "<显示名>", "contextWindow": 128000, "maxTokens": 8192 }]
    }
  }
}
```

- `api` 取值：`openai-completions` / `openai-responses` / `anthropic-messages`（Demo 只用第一个）。
- `apiKey` 支持 `${ENV}` 插值 → **后端不落明文 key**，只写变量名。
- 本机无真实 key 时用 mock 模型（§8.1 的 `spike/mock_model.py`），前端链路照样能跑通。

### 3.5 MCP Server

`<agent-dir>/mcp.json`（用户级，无需 trust）：

```json
{
  "mcpServers": {
    "mock-weather": {
      "command": "python3",
      "args": ["/abs/path/mock_mcp_server.py"],
      "env": { "KEY": "demo" },
      "description": "本地天气查询服务（Demo 用）",
      "exposure": "direct"
    }
  }
}
```

硬规则（都是实测踩出来的）：

| # | 规则 | 证据 |
|---|---|---|
| M1 | **必须显式写 `"exposure": "direct"`**。默认是 `codemode` —— 工具不会声明给模型，模型只能写 codemode 脚本间接调，表现为「工具未找到」 | §8.4 失败样本 vs §8.5 成功样本，同一条 prompt、同一个模型，只改 exposure |
| M2 | 工具全名 = `mcp__<server>__<tool>`，**server 名里除字母数字下划线外的字符全部替换成 `_`**。`mock-weather` → `mcp__mock_weather__get_weather` | §8.4：用连字符名字调用 → `Tool ... not found` |
| M3 | server 名只允许字母/数字/`_`/`-`；仅 `-` 与 `_` 不同的两个 server 视为同一个 | 随包 `docs/mcp.md` |
| M4 | 连接在**会话启动时**完成；改 `mcp.json` 后必须**新建/重启**会话（RPC 无热更新命令，实测 `get_commands` 无 reload） | §8.6 |
| M5 | 状态查询用 `pi --agent-dir <dir> mcp list --json`（**可以带 `--json`，但必须紧跟 `mcp list`**；把 `-a` 放在 `mcp` 前会被当成 prompt） | §8.3 |
| M6 | stdio 支持 `command/args/env/cwd`；HTTP 支持 `url/headers/oauth/auth`；**不支持旧 SSE 传输** | 随包 `docs/mcp.md` |
| M7 | 停止 stdio server：关 stdin → SIGTERM → SIGKILL（对 `npx`/`uvx` 包装的进程也有效） | 同上 |

`mcp list --json` 的真实结构（实测）：

```json
{
  "servers": [{
    "name": "mock-weather",
    "scope": "global",
    "source": "<agent-dir>/mcp.json",
    "enabled": true,
    "exposure": "direct",
    "transport": "python3 /abs/mock_mcp_server.py",
    "state": "connected",
    "tools": ["get_weather"]
  }],
  "errors": [],
  "note": "…"
}
```

后端把 `state` 直接映射给前端（`connected/disabled/error`），**不要自己 ping server** 判断在线。

---

## 4. 后端 REST API 契约

约定：`http://127.0.0.1:8000`，前缀 `/api`，UTF-8，JSON。时间戳 ISO-8601 带时区（`2026-12-09T19:40:00+08:00`）。错误统一体：

```json
{ "error": { "code": "SESSION_BUSY", "message": "会话正在执行，请稍候或先中断", "retryable": true } }
```

| code | HTTP | 含义 |
|---|---|---|
| `SESSION_NOT_FOUND` | 404 | sessionId 不存在 |
| `SESSION_BUSY` | 409 | 该会话有 run 在跑 |
| `SKILL_INVALID` | 400 | name/description 不合规 |
| `SKILL_EXISTS` | 409 | 同名技能已注册 |
| `MCP_INVALID` | 400 | server 配置非法（缺 command/url、命名不合规） |
| `MCP_NOT_FOUND` | 404 | server 不存在 |
| `PI_UNAVAILABLE` | 503 | 子进程起不来（记录 stderr 尾 500 字） |
| `MODEL_UNAVAILABLE` | 502 | Pi 返回模型/凭证错误（P5） |
| `PI_PROTOCOL_ERROR` | 502 | JSONL 解析失败/子进程异常退出 |

### 4.1 健康检查

`GET /api/health` → `200`

```json
{
  "status": "ok",
  "driver": "live",
  "pi": { "installed": true, "version": "1.8.0", "path": "<repo>/node_modules/.bin/pi" },
  "model": { "provider": "mock", "id": "mock-model" },
  "sessions": { "active": 1, "busy": 0 },
  "skills": { "enabled": 3, "disabled": 1 },
  "mcp": { "servers": 1, "connected": 1 }
}
```

`status`：`ok` | `degraded`（Pi 不可用但在 mock 驱动下可服务）。

### 4.2 会话

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/sessions` | 创建会话并 spawn 子进程 |
| GET | `/api/sessions/{id}` | 会话状态 |
| POST | `/api/sessions/{id}/reset` | 清空对话（Pi `new_session`），保留配置 |
| DELETE | `/api/sessions/{id}` | 关流 + 杀子进程 + 删 agent-dir |

**POST /api/sessions**

```json
// 请求（全部可选）
{ "title": "北京天气试用", "clientId": "web-dev" }
```

```json
// 201
{
  "sessionId": "s_01HQ8Z3K2M",
  "status": "ready",
  "createdAt": "2026-12-09T19:40:00+08:00",
  "model": { "provider": "mock", "id": "mock-model", "name": "Mock Model" },
  "skills": [ { "name": "weather-query", "description": "查询指定城市当天天气。" } ],
  "mcpServers": [ { "name": "mock-weather", "state": "connected", "tools": ["get_weather"] } ],
  "pi": { "pid": 51234, "restarts": 0 }
}
```

> `skills` 与 `mcpServers` 必须来自**真实查询**（`get_commands` + `mcp list --json`），不是后端本地清单——这是"配置真的生效了"的证明。

**GET /api/sessions/{id}**

```json
{
  "sessionId": "s_01HQ8Z3K2M",
  "status": "busy",
  "messageCount": 6,
  "lastActivityAt": "2026-12-09T19:45:12+08:00",
  "pendingRestart": false,
  "pi": { "pid": 51234, "restarts": 0, "uptimeSec": 312 },
  "skills": [{ "name": "weather-query", "enabled": true }],
  "mcpServers": [{ "name": "mock-weather", "state": "connected" }]
}
```

`status`：`starting` | `ready` | `busy` | `restarting` | `closed` | `degraded`。

**GET /api/sessions/{id}/messages** → 本轮已产生的消息（与 SSE 事件**同构**，见 §5.3）

```json
{
  "messages": [
    { "role": "user", "text": "北京天气怎么样？", "at": "…" },
    { "role": "assistant", "text": "北京当前21℃，晴。", "at": "…" },
    { "role": "tool", "server": "mock-weather", "tool": "get_weather", "args": { "city": "北京" }, "isError": false, "outputText": "{\"city\":\"北京\",\"temp\":21,\"cond\":\"晴\"}" }
  ]
}
```

### 4.3 技能

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/skills` | 列表（含 `enabled`） |
| POST | `/api/skills` | 注册（写 `SKILL.md`） |
| PATCH | `/api/skills/{name}` | 启停 |
| DELETE | `/api/skills/{name}` | 删除 |

**GET /api/skills** → `200`

```json
{
  "items": [
    { "name": "weather-query", "description": "查询指定城市当天天气。Use when the user asks about weather.",
      "enabled": true, "source": "builtin", "files": ["SKILL.md", "scripts/get.sh"],
      "registeredAt": "2026-12-09T19:30:00+08:00" },
    { "name": "calculator", "description": "四则运算。", "enabled": false, "source": "builtin", "files": ["SKILL.md"] }
  ]
}
```

**POST /api/skills**

```json
{ "name": "calculator",
  "description": "执行四则运算。Use when the user asks for arithmetic.",
  "body": "# calculator\n\n用 scripts/calc.py 计算：\n\n```bash\npython3 scripts/calc.py \"1+2*3\"\n```\n",
  "files": [{ "path": "scripts/calc.py", "content": "import sys…" }] }
```

- `body` = `SKILL.md` 正文（**不含 frontmatter**，后端拼装）。
- 201 返回 `{ "item": {...} }`，`enabled` 默认 `true`。
- 校验失败 → `SKILL_INVALID`（含具体字段）。
- 同名且已存在 → `SKILL_EXISTS`（不自动改名，见风险 R6）。

**PATCH /api/skills/{name}**

```json
{ "enabled": false }
```

```json
// 200
{ "item": { "name": "calculator", "enabled": false },
  "appliedToSessions": ["s_01HQ8Z3K2M"],
  "deferredSessions": [] }
```

> 后端语义：目录移动到 `skills-disabled/`，然后重启 `appliedToSessions`；busy 会话进 `deferredSessions`（本轮结束后重启）。

### 4.4 MCP Server

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/mcp/servers` | 列表（**来自 `pi mcp list --json`**） |
| POST | `/api/mcp/servers` | 注册 |
| PATCH | `/api/mcp/servers/{name}` | 启停 / 改 exposure |
| DELETE | `/api/mcp/servers/{name}` | 删除 |
| POST | `/api/mcp/servers/{name}/reconnect` | 重建会话以重连（Demo 用重启会话实现） |

**GET /api/mcp/servers** → `200`

```json
{
  "items": [
    { "name": "mock-weather", "transport": "stdio", "command": "python3 /abs/mock_mcp_server.py",
      "enabled": true, "exposure": "direct", "state": "connected",
      "tools": [ { "name": "get_weather", "fullName": "mcp__mock_weather__get_weather" } ],
      "error": null }
  ],
  "errors": [],
  "piNote": null
}
```

- `state` 枚举：`connected` | `disabled` | `error` | `connecting`。
- `error` 有值时前端直接展示（`mcp list` 会带连接错误与 stdio server 的 stderr 尾部）。
- `piNote` 透传 `mcp list --json` 的 `note`（如项目未被信任），便于排障。

**POST /api/mcp/servers**

```json
{ "name": "mock-weather",
  "command": "python3", "args": ["/abs/mock_mcp_server.py"], "env": { "KEY": "demo" },
  "description": "本地天气查询服务（Demo 用）",
  "exposure": "direct", "enabled": true }
```

- 远程 HTTP：`{ "name": "docs", "url": "https://example.com/mcp", "headers": { "Authorization": "Bearer ${DOCS_TOKEN}" } }`。
- `exposure` 默认值**由后端强制写 `direct`**（不交给前端决定，M1）。`PATCH` 才允许改。
- 201 返回 `{ "item": {...}, "appliedToSessions": [...] }`；状态以随后 `mcp list --json` 的真实结果为准（连接是异步的，注册后前端应轮询一次 GET）。

**PATCH /api/mcp/servers/{name}**

```json
{ "enabled": false, "exposure": "direct", "description": "…" }
```

实现：改 `mcp.json` 对应字段 → 重启会话 → 重新 `mcp list --json` 返回真实状态。**停用 ≠ 删除**：保留条目、`state=disabled`。

### 4.5 问答（SSE）

`POST /api/chat` — **POST 上跑 SSE**，不是 GET（必须能带 body，且未来要带 `Authorization`）。

```json
// 请求
{ "sessionId": "s_01HQ8Z3K2M", "message": "北京天气怎么样？", "requestId": "r_7f3a" }
```

响应头：

```
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache
Connection: keep-alive
X-Accel-Buffering: no          ← 反向代理下必须，否则 nginx 会缓冲整条流
```

状态码：`200` 开流；`404 SESSION_NOT_FOUND`；`409 SESSION_BUSY`；`503 PI_UNAVAILABLE`；`502 MODEL_UNAVAILABLE`（模型错误也可以在开流后用 `run_error` 事件报，二选一——本规范要求：**能提前判定用状态码，运行中出错用事件**）。

---

## 5. SSE 事件契约

### 5.1 帧格式

每帧一条 `event:` + 一条 `data:`，`\n\n` 结束；心跳为注释帧 `: ping`（15s 一次，不计入事件序列）：

```
event: text_delta
data: {"seq":3,"delta":"北京"}

```

- 所有 `data` 是**单行 JSON**（不要格式化换行）。
- 每个事件带 `seq`（从 1 递增，**流内唯一**）和 `runId`，便于前端排序与去重。
- 三条不变量：`seq` 单调递增；`final_answer` 至多一次且在 `done` 之前；`done` 必须是最后一帧。

### 5.2 事件清单

| event | data 字段 | 出现时机 |
|---|---|---|
| `session_ready` | `sessionId, model{provider,id}, skills[{name}], mcpServers[{name,state}]` | 每轮第一帧 |
| `run_started` | `runId, requestId, at` | 第二轮 |
| `text_delta` | `delta` | 流式文本增量（0..n） |
| `thinking_delta` | `delta` | 思考增量（可选，前端可折叠） |
| `skill_invoked` | `skill{name,description}, via:"command"\|"read", callId?` | 技能被使用（见 §5.4 推导规则） |
| `mcp_call_started` | `callId, server, tool, fullName, args` | MCP 工具开始执行 |
| `mcp_call_finished` | `callId, server, tool, isError, durationMs, outputText, structuredContent?` | MCP 工具返回 |
| `final_answer` | `messageId, text, stopReason, usage{input,output,totalTokens}` | 最终回答 |
| `run_error` | `code, message, retryable` | 运行期失败（模型报错、子进程崩溃） |
| `done` | `runId, stopReason:"stop"\|"aborted"\|"error", messageCount` | **最后一帧** |

### 5.3 事件示例（一次完整问答，实测链路的真实形状）

```
event: session_ready
data: {"seq":1,"sessionId":"s_01HQ8Z3K2M","model":{"provider":"mock","id":"mock-model"},"skills":[{"name":"weather-query"}],"mcpServers":[{"name":"mock-weather","state":"connected"}]}

event: run_started
data: {"seq":2,"runId":"run_91","requestId":"r_7f3a","at":"2026-12-09T19:45:10+08:00"}

event: mcp_call_started
data: {"seq":3,"runId":"run_91","callId":"call_mock_1","server":"mock-weather","tool":"get_weather","fullName":"mcp__mock_weather__get_weather","args":{"city":"北京"}}

event: mcp_call_finished
data: {"seq":4,"runId":"run_91","callId":"call_mock_1","server":"mock-weather","tool":"get_weather","isError":false,"durationMs":37,"outputText":"{\"city\": \"北京\", \"temp\": 21, \"cond\": \"晴\"}"}

event: text_delta
data: {"seq":5,"runId":"run_91","delta":"北京"}

event: text_delta
data: {"seq":6,"runId":"run_91","delta":"当前"}

event: text_delta
data: {"seq":7,"runId":"run_91","delta":"21℃"}

event: text_delta
data: {"seq":8,"runId":"run_91","delta":"，晴。"}

event: final_answer
data: {"seq":9,"runId":"run_91","messageId":"msg_12","text":"北京当前21℃，晴。","stopReason":"stop","usage":{"input":412,"output":9,"totalTokens":421}}

event: done
data: {"seq":10,"runId":"run_91","stopReason":"stop","messageCount":8}
```

`outputText` 与 `text` 都**必须截断**（建议 `outputText` ≤ 2000 字符、`text` ≤ 8000），超出部分记 `truncated:true` 并写日志文件——前端卡片放不下长文本，整段塞进 SSE 会拖慢首帧。

### 5.4 Pi 原生事件 → 我方事件的映射（后端 EventTranslator 的唯一依据）

| Pi 原生记录（`type`） | 判据 | 我方事件 |
|---|---|---|
| `agent_start` | — | 内部：本轮开始（不发） |
| `message_start` / `message_end` | `message.role == "system"\|"user"` | 内部：入消息表（user 的 `text` 从 `content[].text` 取） |
| `message_update` | `assistantMessageEvent.type == "text_delta"` | `text_delta`（`delta` 原样透传） |
| `message_update` | `…type == "thinking_delta"` | `thinking_delta` |
| `message_update` | `…type == "toolcall_end"` | 内部：记 `toolCall.{id,name,arguments}`（**不单独发事件**，用它补 `mcp_call_started` 的 `args`） |
| `tool_execution_start` | `toolName` 以 `mcp__` 开头 | `mcp_call_started`（`server/tool` 优先取 `result.details`，start 阶段可从名字反解） |
| `tool_execution_start` | `toolName == "read"` 且 `args.path` 落在 `<agent-dir>/skills/` 内 | `skill_invoked`（`via:"read"`，skill.name = path 相对 `skills/` 的首段目录名） |
| `tool_execution_start` | 其他（`bash`/`grep`…） | **不发**（可写日志；Demo 前端不展示非 MCP 工具，避免噪音） |
| `tool_execution_end` | 对应上面的 MCP 调用 | `mcp_call_finished`（`details.server` / `details.tool` 是最可靠反解，见 §8.5） |
| `tool_execution_end` | `toolName == "bash"` 且本轮已发过 `skill_invoked` | 内部：作为该技能的「执行结果」，可附加到 `skill_invoked` 的后续日志（可选） |
| `message_end` | `message.role == "assistant"` 且 `stopReason == "stop"` | `final_answer`（`message.content[].filter(t=="text").join("")`） |
| `message_end` | `message.role == "assistant"` 且 `stopReason == "toolUse"` | 不发（中间轮） |
| `auto_retry_start` / `auto_retry_end` | — | 内部日志（可选发 `run_error` with `retryable:true`） |
| `compaction_start` / `compaction_end` | — | 内部日志 |
| `agent_settled` | — | `done`（`aborted` → `stopReason:"aborted"`） |
| `response` 且 `success:false` | — | `run_error` + `done`（`code` 映射见 §4 错误码） |
| 子进程退出 / JSONL 解析失败 | — | `run_error`（`PI_PROTOCOL_ERROR`）+ `done` |

**两条必须写进代码的断言**（都是本仓库实测过的坑）：

1. **不能用 `message_end` 判定 run 结束**：`agent_end` 之后仍可能出现新的 `turn_start`（实测：工具轮 → 文本轮之间 `turn_end` 后又来 `turn_start`）。收尾一律等 `agent_settled`。
2. **`skill_invoked` 是推导事件，不是 Pi 原生事件**。Pi 事件流里没有"技能被选中"这种东西：技能是否被用，只体现在「模型调 `read` 读了 `SKILL.md`」或「用户显式发 `/skill:<name>`」。因此：
   - 用户消息以 `/skill:<name>` 开头，**且该技能确实在本会话加载**（`get_commands` 出现 `skill:<name>`，或 `<agent-dir>/skills/<name>/SKILL.md` 存在）→ 发 `skill_invoked{via:"command"}` 并把 `<name>` 从 message 里保留（Pi 会展开它）；
   - **技能被停用/不存在时，手输 `/skill:<name>` 不发 `skill_invoked`**（Pi 不展开命令、模型拿不到 SKILL.md，发出去就是假事件；后端只写诊断日志 `skill_command_ignored`）。2026-12-09 联调实测：修复前技能页停用 `weather-query` 后轨迹里仍有「技能 weather-query（描述为空）」卡片；
   - 否则按 `read` 路径推导（上表）；
   - **前端必须容忍「技能生效但没触发 `skill_invoked`」**（模型可能不读技能正文直接答），不要用「有没有这个事件」判断技能是否加载——技能是否加载看 `session_ready.skills`。

### 5.5 前端消费方式（不能用 `EventSource`）

```ts
// POST + ReadableStream 手工切帧：EventSource 不支持 POST body 和自定义 header
const res = await fetch(`${API}/api/chat`, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ sessionId, message, requestId }),
  signal: abortRef.current.signal,
});
if (!res.ok) { /* 解析 error.code，409/404/503 分别提示 */ return; }

const reader = res.body!.getReader();
const decoder = new TextDecoder('utf-8');
let buf = '';
for (;;) {
  const { value, done } = await reader.read();
  if (done) break;
  buf += decoder.decode(value, { stream: true });
  const frames = buf.split('\n\n');
  buf = frames.pop() ?? '';            // 最后一段不完整，留到下一轮
  for (const frame of frames) {
    if (frame.startsWith(':')) continue;               // 心跳
    let event = 'message'; let data = '';
    for (const line of frame.split('\n')) {
      if (line.startsWith('event: ')) event = line.slice(7).trim();
      else if (line.startsWith('data: ')) data += line.slice(6);
    }
    if (data) dispatch(event, JSON.parse(data));
  }
}
```

- 断线重连：本 Demo 不做续传（不实现 `Last-Event-ID`），前端提示「本轮已中断，可重试」；重试时带**新的 `requestId`**。
- 用户点「停止」→ `AbortController.abort()`；后端在 `request.is_disconnected()` 时向 Pi 发 `abort` 命令。
- React 严格模式：建会话/发首轮要 `useRef` 守卫，否则 dev 下双跑（建出两个会话）。

---

## 6. 前端页面与字段

### 6.1 页面一：对话页 `/chat`

| 区块 | 字段 | 数据来源 |
|---|---|---|
| 顶部会话条 | 会话 id、模型 `provider/id`、技能数、MCP 在线数、状态徽标 | `POST /api/sessions` / `GET /api/sessions/{id}` |
| 消息列表 | `role`(user/assistant)、`text`、`at` | SSE `text_delta` + `final_answer` |
| 调用轨迹（右侧时间线） | 每条：类型（skill / mcp）、名称、`args`/`outputText`、`isError`、`durationMs` | SSE `skill_invoked` / `mcp_call_started` / `mcp_call_finished` |
| 输入区 | 输入框、发送、停止、重试 | `POST /api/chat` |
| 状态提示 | `run_error.code/message`、`MODEL_UNAVAILABLE` 的可操作引导 | SSE `run_error` |

交互细则：

- 发送即禁用输入，`done` 或 `run_error` 后解禁；`abort` 后 500ms 内必须解禁（不能等后端）。
- 中文输入法：Enter 发送要加 `isComposing` 守卫，否则拼音选词上屏会误发。
- 轨迹卡片按 `callId` 合并 `started/finished`（同一个 `callId` 只渲染一张卡，finished 后改状态）。
- `mcp_call_finished.isError=true` 用红色标记但**不中断**对话展示（模型会自己处理）。

### 6.2 页面二：技能管理 `/skills`

| 列 | 字段 | 说明 |
|---|---|---|
| 名称 | `name` | 等宽字体 |
| 用途 | `description` | 截断 2 行，tooltip 全文 |
| 状态 | `enabled` | Switch：调 `PATCH /api/skills/{name}` |
| 来源 | `source` | `builtin` / `registered` |
| 文件 | `files[]` | 展开查看 |
| 操作 | — | 删除（二次确认） |

注册抽屉字段：`name`、`description`、`body`（多行）、可选 `files[]`。前端做与后端一致的 name 正则校验并显示规则。

### 6.3 页面三：MCP 管理 `/mcp`

| 列 | 字段 | 说明 |
|---|---|---|
| 名称 | `name` | — |
| 传输 | `transport` | stdio 显示 `command args`，http 显示 url |
| 状态 | `state` | `connected` 绿 / `disabled` 灰 / `error` 红（`error` 文本 tooltip） |
| 工具数 | `tools.length` | 展开显示 `fullName` |
| Exposure | `exposure` | 徽标；`direct` 才能被模型直接调用（默认值，不建议前端改） |
| 操作 | — | 启停 Switch、删除、重连 |

注册抽屉：`name`、类型（stdio/http）、`command`+`args` 或 `url`、`env`（KV 编辑器）、`description`。注册成功后**必须再拉一次 GET** 取 `state`（连接是异步的，注册响应里可能还是 `connecting`）。

---

## 7. 风险与降级

| # | 风险 | 影响 | 降级/对策 | 责任 |
|---|---|---|---|---|
| R1 | 无可用模型凭证（`No API key found…`） | 问答整条链路不可用 | 后端 `PI_DRIVER=mock`，用 `spike/mock_model.py` 起假模型；`/api/health.status=degraded` 明示 | 后端 |
| R2 | MCP 默认 `exposure=codemode` | 模型「找不到工具」，看起来像接入失败 | 注册时后端强制写 `direct`（M1），并有一条集成测试断言 `mcp.json` 里存在 `"exposure":"direct"` | 后端 |
| R3 | 工具名 `/` 归一化（`-`→`_`） | 前端按名字反查失败 | 一律用 `tool_execution_end.result.details.{server,tool}` 反解，不用字符串拼接 | 后端 |
| R4 | 项目级 `.pi/*` 需 project trust，未信任时静默忽略 | mcp/skills「配了不生效」 | 全部资源放 `--agent-dir`（用户级）；不依赖 `-a` | 后端 |
| R5 | RPC 无热更新（无 reload / skill / mcp 管理命令） | 改配置后旧会话仍是旧能力 | 变更 → 重启子进程；busy 会话 `pendingRestart`，`done` 后立即重启 | 后端 |
| R6 | 重名注册 | 产生两个同名技能/会话重复 | 一律返回既有条目（409 `SKILL_EXISTS`/`MCP_INVALID`），**不自动改名重试** | 后端 |
| R7 | 子进程 stdout 阻塞 / 未持续读 | 整轮卡死无报错 | `asyncio.create_task` 常驻读；前端断开时 abort + 关流；单轮硬超时 180s | 后端 |
| R8 | Pi 无沙箱，工具以宿主权限执行（技能要 `bash` 才能跑脚本） | Demo 机器有真实执行风险 | `--tools read,bash` 限定；`cwd` 指向专用目录；只注册受控技能；生产改容器（`pi-sandbox` 镜像，官方文档有 Dockerfile） | 双方 |
| R9 | 版本漂移（Pi 迭代快：1.8.0 已在手） | 事件字段变化 | `package.json` 锁定 `1.8.0`；`/api/health.pi.version` 暴露版本；升级前跑 `spike/` 里的 5 个探针 | 后端 |
| R10 | SSE 被反代缓冲 | 首帧迟迟不到，看起来像「没有流式」 | 响应头 `X-Accel-Buffering: no` + `Cache-Control: no-cache` | 后端 |
| R11 | 并发：RPC 单会话串行 | 双击发送产生两个 run | 后端 409；前端发送即禁用 | 双方 |
| R12 | 中文/编码：`U+2028` 不能当分隔符 | 偶发 JSON 解析失败 | Python 用二进制 `readline()`；不要用 `splitlines()` 全量切 | 后端 |

### 7.1 Mock 模式规范（前后端并行开发的关键）

`PI_DRIVER` 三态：

| 值 | 行为 |
|---|---|
| `live` | 必须真起 pi 子进程；起不来 → 503 |
| `mock` | **不启动 pi**，由后端内置 `MockPiDriver` 复现 §5.3 的完整事件序列（含 skill_invoked / mcp_call_started / mcp_call_finished / final_answer），技能与 MCP 的增删改查走同一套 Service（真实读写目录与 mcp.json，只是不启动进程） |
| `auto`（默认） | 先试 live；`spawn` 失败或首轮 `MODEL_UNAVAILABLE` → 自动切 mock 并在 `/api/health` 标 `degraded`，同时 `run_error` 里注明 `degradedFrom:"live"` |

Mock 的确定性要求（否则前端测试无法写断言）：

- 固定脚本：第 1 轮 `mcp_call_*` → `text_delta` ×4 → `final_answer`；`message` 含「技能」时优先发 `skill_invoked`。
- 时间与 `durationMs` 用固定值（如 37ms）；`seq` 从 1 起；`usage` 固定。
- 事件时序加 60ms 间隔，便于肉眼确认流式。
- Mock 数据与 `spike/mock_model.py` 保持同一份语义（同一问句 → 同一回答），前端截图可复用。

---

## 8. 实测证据（本机 2026-12-09，Node v22.22.3，Pi 1.8.0）

复现脚本全部落在 `spike/`（见 `spike/README.md`），可直接跑。

### 8.1 安装与版本

```
$ npm install --ignore-scripts @earendil-works/pi-coding-agent   # added 121 packages in 7s
$ ./node_modules/.bin/pi --version
1.8.0
```

### 8.2 RPC 握手 + 技能发现（`spike/probe_commands.py`）

```
$ pi --mode rpc --no-session            →  get_commands 返回：['llama', 'mcp']        （项目 .pi/skills 未信任，不加载）
$ pi --mode rpc --no-session -a         →  get_commands 返回：['llama','mcp','skill:weather-query']
$ pi --mode rpc --no-session --agent-dir <agent>  →  ['llama','mcp','skill:weather-query']  ← 用户级技能，无需 trust
```

`get_state`（无模型时）真实返回片段：

```json
{"id":"1","type":"response","command":"get_state","success":true,
 "data":{"model":{"id":"unknown","provider":"unknown"},"thinkingLevel":"off","isStreaming":false,
         "sessionId":"01a25a94-47c0-77c1-a82b-18d21b5da7b8","messageCount":0}}
```

### 8.3 MCP 状态查询（`pi mcp list --json`）

未信任项目：

```json
{"servers":[],"errors":[],
 "note":"<repo>/.pi/mcp.json is ignored because the project is not trusted. Start pi in the project to trust it."}
```

`--agent-dir` 下的用户级 `mcp.json`（同一份配置换个位置）：

```json
{"servers":[{"name":"mock-weather","scope":"global","source":"<agent>/mcp.json","enabled":true,
             "exposure":"direct","transport":"python3 <abs>/mock_mcp_server.py",
             "state":"connected","tools":["get_weather"]}],"errors":[],"note":"…"}
```

> 参数顺序坑：`pi -a mcp list --json` → `Error: Unknown option: --json`（`-a` 被当成位置参数把 `mcp list` 吃成 prompt）；`pi mcp list --json` 才对。

### 8.4 失败样本：exposure 默认 + 连字符工具名（两个坑同时暴露）

```
tool_execution_start mcp__mock-weather__get_weather {"city": "北京"}
tool_execution_end   mcp__mock-weather__get_weather isError=true
                     {"content":[{"type":"text","text":"Tool mcp__mock-weather__get_weather not found"}],"details":{}}
```

同时踩两坑：`exposure` 未设（默认 `codemode`，模型不该直接调）+ server 名带 `-`（实际注册名是 `mcp__mock_weather__...`）。

### 8.5 成功样本：`exposure:"direct"` + 正确工具名（完整链路）

```
COMMANDS: ['llama', 'mcp', 'skill:weather-query']
RESPONSE prompt success=True
tool_execution_start mcp__mock_weather__get_weather {"city": "北京"}
tool_execution_end   mcp__mock_weather__get_weather isError=False
                     {"content":[{"type":"text","text":"{\"city\": \"北京\", \"temp\": 21, \"cond\": \"晴\"}"}],
                      "details":{"server":"mock-weather","tool":"get_weather"},
                      "structuredContent":{...}}
text_delta 北京 / 当前 / 21℃ / ，晴。
agent_settled aborted=False
```

→ 证明：**技能被发现、MCP 连接、模型直接调用 MCP 工具、结构化结果回传、流式文本、settled 收尾**六件事全部可用；`details.{server,tool}` 是反解工具名的最可靠来源（§5.4）。

### 8.6 无模型时的失败签名

```
RESPONSE prompt success=False err="No API key found for the selected model. …"
（无 agent_start，无 message_* ，stderr：Warning: No models available …）
```

→ 后端据此返回 `MODEL_UNAVAILABLE` / 切 mock，**不要**当成「协议坏了」。

### 8.7 RPC 命令面（决定「能力边界」）

`docs/rpc-commands.md` 全量命令里**没有** `reload` / `skill*` / `mcp*` 任何一条；`get_commands` 只暴露内置 `llama`、`mcp` 两个 extension command 与 `skill:*`。技能与 MCP 的管理**只能**通过「文件 + 重启子进程 + `pi mcp list --json` 旁路查询」实现——这是本规范 §3.3/§3.5 的由来。

---

## 9. 未验证 / 待裁决

| # | 事项 | 现状 | 需要谁 |
|---|---|---|---|
| Q1 | 真实商业模型（供应商 + key）未接 | 全部链路用 OpenAI 兼容 mock 模型验证通过 | Nexus / 用户 |
| Q2 | Demo 是否允许 `bash` 工具 | 技能脚本执行依赖 `bash`（§3.3）；只读则示例技能退化为纯文本 | Nexus 裁决 |
| Q3 | 会话历史是否需要跨重启持久化 | 当前 `--no-session`（进程内），重启即丢；要持久化改 `--session-dir` | Nexus 裁决 |
| Q4 | 技能注册是否支持多文件/二进制资产 | 本规范已定 `files[]`（文本）；二进制未定 | 后端按需 |
| Q5 | 生产容器隔离（`pi-sandbox`）是否本期做 | Demo 不做，仅限定 `--tools` 与专用 `cwd` | Nexus 裁决 |

---

## 10. 开工清单

**后端（t_2778a101）— ✅ 已实现并实测（见 `backend/README.md`）**

- [x] `PiSession`：spawn（§3.1 参数）、常驻 LF 读循环、`id` 关联响应、`agent_settled` 收尾、超时/崩溃重启、stdin 关闭式优雅退出 → `backend/app/pi/proc.py`、`session.py`
- [x] `EventTranslator`：严格按 §5.4 表实现；两条断言（等 `agent_settled`、`skill_invoked` 是推导）写成单测 → `backend/app/pi/translator.py`、`tests/test_translator.py`
- [x] `SkillService`：`<agent-dir>/skills/` 读写 + `skills-disabled/` 移动 + `get_commands` 验证生效 → `backend/app/services/skills.py`
- [x] `McpService`：写 `mcp.json`（**强制 `exposure:"direct"`**）+ `pi mcp list --json` 取状态 + 重启会话 → `backend/app/services/mcp.py`
- [x] REST 全部端点（§4），错误码对齐 → `backend/app/api/*.py`
- [x] `POST /api/chat` SSE（§5.1/5.2），含 `X-Accel-Buffering: no`、心跳、busy 409、断连 abort → `backend/app/api/chat.py`
- [x] `MockPiDriver`（§7.1）+ `PI_DRIVER=auto` 降级 → `backend/app/pi/session.py::_run_mock`
- [x] `.env.example`（`PI_DRIVER`/`PI_RUNTIME_DIR`/`PI_MODEL_PROVIDER`/`PI_MODEL_ID`/`PI_API_KEY`/`PI_TIMEOUT_SEC`）+ README 启动与 curl 冒烟 → `backend/.env.example`、`backend/README.md`、`backend/scripts/curl_smoke.sh`
- [x] 自测：`curl -N` 能看到 §5.3 那种完整事件序列；技能停用后 `session_ready.skills` 里消失 → `bash backend/scripts/curl_smoke.sh`（结论 PASS）

> **补充实测坑（P9）**：`--tools read,bash` 会把 MCP 工具也过滤掉，必须 `--tools read,bash,mcp__*`。

**前端（t_6ae9546f）**

- [ ] 三页路由（`/chat`、`/skills`、`/mcp`）+ `VITE_API_BASE`
- [ ] SSE 客户端（§5.5 代码骨架，含 `seq` 去重、`\n\n` 切帧、心跳跳过、AbortController）
- [ ] 调用轨迹卡片按 `callId` 合并；`isError` 高亮
- [ ] 技能/MCP 表格 + 启停 + 注册抽屉（name 正则与后端一致）
- [ ] `409/404/503/MODEL_UNAVAILABLE` 的独立提示文案
- [ ] 中文 IME `isComposing` 守卫；严格模式 `useRef` 守卫
- [ ] 对着 `PI_DRIVER=mock` 能完整演示（不依赖真实模型）
