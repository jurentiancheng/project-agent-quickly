# Pi 智能体基座适用性验证报告与对接规范

| 项目 | 值 |
|---|---|
| 文档版本 | v1.0（2026-12-09） |
| 文档状态 | ✅ 已验证：Demo 全链路跑通，结论均有联调证据支撑（见 §4） |
| 验证对象 | `@earendil-works/pi-coding-agent` **1.8.0**（RPC 模式） |
| 验证载体 | 本仓库 `agent-simple`（React 18 前端 + FastAPI 后端 + Pi RPC 子进程） |
| 实测环境 | macOS 26.3.1 (Darwin arm64) / Node **v22.22.3** / npm 10.9.8 / Python **3.13.2** / Pi 1.8.0 |
| 读者 | 后续复用 Pi 做智能体应用的产品/架构/后端/前端同学 |
| 配套文档 | 契约细节 [`docs/pi-integration-spec.md`](pi-integration-spec.md)；后端实现 [`backend/README.md`](../backend/README.md)；前端实现 [`frontend/README.md`](../frontend/README.md)；选型探针 [`spike/README.md`](../spike/README.md) |

> **本文档与 `pi-integration-spec.md` 的分工**：spec 是**开工前的契约**（先设计后实现），本文档是**交付后的验证报告**（用真实运行结果回填结论）。两者冲突时以本文档 §4 的实测证据为准，并回头修订 spec。

---

## 0. 结论速览（TL;DR）

| # | 结论 | 一句话依据 | 详见 |
|---|---|---|---|
| C1 | **Pi 可作为 Web 智能体应用的可落地基座**，Demo 场景（技能调用 + MCP 调用 + 流式回答）全部跑通 | 27/27 端到端断言通过；SSE 10 帧事件序完整；技能脚本真执行返回 `22`；MCP 调用返回 `structuredContent` | §1.2 §4 |
| C2 | **接入方式选 RPC 子进程（JSONL），不选 TypeScript SDK** | 后端是 Python，SDK 无 Python 绑定；RPC 已覆盖 Demo 全部能力，且事件流天然对齐 SSE 契约 | §2.1 |
| C3 | **适用边界清晰**：单机、会话级隔离、技能/MCP 由文件驱动、配置变更靠重启 | RPC **没有** `reload`/`skill*`/`mcp*` 任何管理命令 → 只能「改文件 + 重启子进程 + `mcp list --json` 旁路查询」 | §1.6 §3.7 |
| C4 | **三个硬坑必须先知道，否则一定踩** | ① MCP 默认 `exposure=codemode`，模型「找不到工具」；② `--tools` 白名单会连 MCP 工具一起过滤；③ 工具全名把 server 名的 `-` 归一化成 `_` | §3.4 §5.1 |
| C5 | **当前 Demo 不可直接上生产**：无鉴权、无沙箱、无持久化、无断线续传 | `/api` 仅绑定 `127.0.0.1` 且无任何鉴权中间件；技能可 `bash` 执行；`--no-session` 重启即丢历史 | §1.6 §5.4 |

**一句话结论**：Pi 在「单机、会话级、工具链闭环」的智能体应用上是**低成本高收益的基座**（后端 Pi 适配层仅 3 个文件、共 1156 行，即支撑起三页产品形态）；但它在**多租户、高并发、强隔离**场景需要自建外围（鉴权、沙箱、进程池、持久化），Pi 本身不提供这些。

---

## 1. 验证结论：Pi 作为智能体基座的适用范围

### 1.1 验证目标与方法

| 项 | 内容 |
|---|---|
| 验证目标 | Pi 作为**智能体基座服务**（而非单纯 SDK）在真实 Web 应用中的可用性、边界与接入成本 |
| 验证载体 | 一个最小但完整的 Web 智能体应用：3 个页面（对话 / 技能管理 / MCP 管理）、4 类 REST、1 条 SSE 问答流 |
| 验证方法 | ① 先写契约（spec）→ ② 前后端按契约并行实现 → ③ **真跑**（真 `pi` 子进程 + 真 stdio MCP Server + OpenAI 兼容假模型）→ ④ 自动化断言 + 浏览器取证 → ⑤ 把踩到的坑回填契约 |
| 判定口径 | 只有「跑出真实输出」才算验证通过；文档/代码审查推得的结论一律标注为「推断」或「未验证」 |

**关于「假模型」的说明（重要）**：本机无商用 LLM key，客观链路的验证使用仓库自带的 **OpenAI 兼容 mock 模型**（`backend/tools/mock_model_server.py`，`http://127.0.0.1:8899/v1`）。这意味着：

- ✅ 已验证：`pi` 子进程协议、技能发现、MCP 连接与工具调用、工具结果回传模型、流式文本、结束信号——这些**全部是 Pi 与真实工具/真实协议栈的行为**，与模型是否为商用无关。
- ⚠️ 未验证：商用模型的实际 tool-calling 质量、真实网络延迟、真实 token 计费与限流行为。**接入商用模型时唯一必须满足的硬条件：该模型支持 tool calling**（否则只回文字，不会产生 `skill_invoked`/`mcp_call_*`）。

### 1.2 结论一：适用（已实测跑通的能力清单）

| 能力 | 实测证据（可复现） | 状态 |
|---|---|---|
| RPC 握手与会话状态 | `get_state`/`get_commands` 返回真实结构（spec §8.2） | ✅ |
| 技能发现（用户级，免 project trust） | `<agent-dir>/skills/**/SKILL.md` → `get_commands` 出现 `skill:weather-query` | ✅ |
| 技能**真实执行**（脚本落盘跑） | `bash` 跑 `calc.py "3*7+1"` → `{"expr":"3*7+1","value":22}`、`exit_code:0`、`durationMs:29` | ✅ |
| MCP Server 连接（stdio） | `pi mcp list --json` → `state:"connected"`、`tools:["get_weather","get_air_quality"]` | ✅ |
| 模型直接调用 MCP 工具 | `tool_execution_start mcp__mock_weather__get_weather {"city":"北京"}` → `isError:false` | ✅ |
| 结构化工具结果回传 | `structuredContent:{city:"北京",temp:21,cond:"晴"}` | ✅ |
| 流式文本 | `text_delta` ×3 → `"北京当前 21℃，晴。"` | ✅ |
| 规范化结束信号 | `agent_settled`（`aborted:false`）→ 我方 `done` | ✅ |
| 配置驱动启停（技能/MCP）**真的影响问答链路** | 停用技能后不再发 `skill_invoked`；停用 MCP 后不再有 `mcp_call_*`；恢复后 `connected` | ✅ |
| 无凭证时的失败可判读 | `prompt success:false` + `No API key found...`，**不发** `agent_start` | ✅ |
| 页面级可用 | 三页真实状态：`技能 2 启用 / 0 停用`、`MCP 1/1 在线`、轨迹卡 + 10 帧事件流 | ✅ |

### 1.3 结论二：有条件适用（取决于这些前提）

| 前提 | 为什么是前提 | 若不满足的后果 |
|---|---|---|
| 模型必须支持 tool calling | 技能靠 `bash` 执行、MCP 靠工具调用，二者都走模型 function calling | 只回文字，链路"看起来没通" |
| 需要「技能/MCP 热更新」的场景要接受重启语义 | RPC 无 reload 命令 | 改配置后旧会话仍用旧能力，必须重建子进程 |
| 会话数受「一会话一进程」约束 | 每会话 = 1 个 `pi` 进程 + 若干 MCP server 子进程 | 会话数上百时进程数与内存线性增长，需进程池/共享化改造 |
| 资源走文件系统（agent-dir） | Pi 只认 `<agent-dir>` 下的 `skills/`、`mcp.json`、`models.json` | 若要求「技能/MCP 存数据库、不进磁盘」，只能改用 SDK 的内联 `ResourceLoader` |
| 接受「工具以宿主权限执行」 | Pi 无内置沙箱 | 生产必须有容器/只读挂载/出站白名单（§5.4 P0-2） |

### 1.4 结论三：不建议（当前形态下不适用）

| 场景 | 判定 | 理由 |
|---|---|---|
| 多租户 SaaS（每租户不同技能集、不同密钥） | ❌ 当前不适用 | 无鉴权、无租户隔离模型；需在 Pi 之外自建租户→agent-dir 映射与密钥托管 |
| 单进程内高并发（同机数十上百并发 run） | ❌ 当前不适用 | RPC 一会话一进程且单会话串行；并发需自己设计进程池 |
| 需要进程内替换资源加载器（技能从 DB/API 加载） | ❌ 应改用 SDK | RPC 无此能力（spec §1.3 已给判据） |
| 强合规/等保要求下的代码执行 | ❌ 需先做隔离 | 技能脚本以宿主用户权限执行 |
| 需要长会话断线续传（移动端弱网） | ❌ 未实现 | Demo 无 `Last-Event-ID`，中断只能重试 |

### 1.5 优势（按对交付的实际价值排序）

1. **接入面极小**：后端适配层只有 3 个核心文件（`pi/proc.py` 进程与协议、`pi/translator.py` 事件翻译、`pi/session.py` 会话编排），即可支撑「技能管理 + MCP 管理 + 流式问答」完整产品形态。
2. **事件流天然契合 SSE**：Pi 的 run 事件本身就是「一条 run 一串有序事件」，后端只做**翻译 + 裁剪**，无需自造 agent 循环、轮次管理与结束判定逻辑。
3. **崩溃隔离好**：子进程崩只影响该会话，主进程可重启它；Node 进程内 SDK 则一崩全崩。
4. **诊断友好**：原始协议流水可逐行落盘（`runtime/logs/<sid>.jsonl`），线上排查可「逐行 `jq` 复盘」，比进程内 SDK 的日志可控。
5. **配置即事实源**：技能 = 目录 + `SKILL.md`，MCP = `mcp.json`，模型 = `models.json`。运维可直接改文件、可版本化、可 diff。
6. **用户级作用域绕开 project trust**：全部资源放 `--agent-dir`，不需要 `-a`，不污染 `~/.pi/agent`（spec §8.2 实测三态对比）。
7. **后端语言自由**：Python/Go/Java 都能驱动，官方也提供 Python 最小客户端示例。

### 1.6 限制与边界（必须写进产品风险清单）

| # | 限制 | 影响面 | 证据 |
|---|---|---|---|
| L1 | **无鉴权/无多租户**：Demo 的 `/api` 无任何鉴权中间件，仅靠绑定 `127.0.0.1` | 安全 | `backend/app/main.py` 无 auth 依赖；健康检查暴露脱敏 env |
| L2 | **无沙箱**：工具（`bash`/`read`/MCP）以宿主权限执行 | 安全 | `--tools read,bash,mcp__*` 是唯一约束 |
| L3 | **会话历史不跨重启**（`--no-session`） | 体验/合规 | 重启子进程即丢内存历史 |
| L4 | **配置热更新 = 重启**：RPC 无 `reload`/`skill*`/`mcp*` 命令 | 运维 | `get_commands` 只暴露 `llama`/`mcp`/`skill:*`；改配置必须重建进程 |
| L5 | **一会话一进程、单会话串行**：busy 时只能 409 | 并发 | 409 `SESSION_BUSY` 契约 |
| L6 | **技能附件仅文本**：`files[]` 只支持文本，二进制资产未定义 | 功能 | spec Q4 待裁决 |
| L7 | **无断线续传**：SSE 中断即本轮作废，重试换新 `requestId` | 体验 | spec §5.5 |
| L8 | **版本漂移风险**：Pi 迭代快，事件字段可能变 | 兼容 | 见 §3.7 升级流程（锁 1.8.0 + 探针回归） |

### 1.7 维度计分卡

> 口径：5 = 开箱可用无需自建；3 = 可用但需自建外围；1 = 不提供。

| 维度 | 分 | 说明 |
|---|---|---|
| 接入成本（Python 宿主） | 5 | subprocess + JSONL，无中间层 |
| 能力覆盖（Demo 所需） | 5 | 技能/MCP/流式/会话全在内 |
| 可观测性 | 5 | 原始 JSONL 流水可落盘复盘 |
| 崩溃隔离 | 4 | 子进程级隔离，但会话级资源仍在主进程 |
| 配置管理 | 4 | 文件即事实源；缺热更新（需重启） |
| 并发能力 | 2 | 一会话一进程、单会话串行 |
| 安全隔离 | 1 | 无沙箱，依赖 `--tools` 白名单 |
| 多租户/鉴权 | 1 | 完全不自带 |
| 生态完备度（MCP/技能规范） | 4 | MCP 规范完整；技能是纯文件约定 |

---

## 2. 选型与架构

### 2.1 SDK vs RPC：决策记录

| 维度 | SDK（进程内 TS 库） | RPC（`pi --mode rpc` 子进程 + JSONL） | 本项目结论 |
|---|---|---|---|
| 宿主语言 | 仅 Node.js / Bun | 任意语言 | 后端是 Python → **SDK 出局** |
| 能力覆盖 | 最全（可换 ModelRuntime/ResourceLoader/SessionManager） | 覆盖 Demo 全部所需 | Demo 无「进程内替换服务」需求 |
| 架构跳数 | Python → Node BFF → Pi = **两跳** | Python → Pi = **一跳** | RPC 更少 |
| 崩溃隔离 | 一会话崩 = 整个 Node 服务崩 | 子进程崩只影响该会话 | RPC 更稳 |
| 调试 | 断点在 Node 进程内，事件不落文件 | JSONL 可直接 `tee` 落盘逐行复盘 | RPC 更适合"讲清链路" |
| 决策 | — | — | **采用 RPC** |

**改用 SDK 的唯一判据**（写死在这里，避免以后拍脑袋）：出现下面任意一条才值得写 Node sidecar——
① 需进程内替换 `ResourceLoader`（技能/MCP 不进磁盘）；② 需单进程并发数十会话并共享模型连接池；③ 需 SDK 独有 `AgentSessionRuntime`（`fork`/安全切换会话）。

### 2.2 参考架构（本项目实测形态）

```
浏览器（React 18 + Vite 5, :5175）
  ├── /chat    对话页：POST + ReadableStream 手工切帧（不能用 EventSource）
  ├── /skills  技能管理：REST + 启停 Switch
  └── /mcp     MCP 管理：REST + 状态徽标 + 重连
        │  SSE(POST /api/chat)      │ JSON
        ▼                           ▼
FastAPI 后端 :8000（唯一有状态层）
  SessionRegistry ── EventTranslator ── SkillService / McpService
        │
        │ pipe: JSONL（一行一条 JSON，只按 \n 切帧）
        ▼
pi 子进程（每会话一个）
  pi --mode rpc --no-session --agent-dir runtime/agents/<sid> \
     --provider <p> --model <m> --tools read,bash,mcp__*
  <agent-dir>/
    ├── models.json   模型与供应商（apiKey 只写 ${PI_API_KEY}）
    ├── mcp.json      MCP Server 清单（用户级，免 trust）
    └── skills/<n>/SKILL.md   技能（自动递归发现）
```

### 2.3 会话生命周期与硬约束

```
[*] --POST /api/sessions--> starting --get_state success--> ready
starting --spawn 失败--> degraded
ready --POST /api/chat--> busy --agent_settled--> ready
ready --技能/MCP 变更--> restarting --重建完成--> ready
ready --DELETE--> closed
```

| 规则 | 行为（已实现） |
|---|---|
| 懒启动 | 建会话时 spawn；`/api/chat` 传未知 sessionId → 404，不做隐式创建 |
| 串行 | 同一会话同时只允许一个 run；busy 时 → **409 `SESSION_BUSY`** |
| 变更即重启 | 空闲会话就地重启；busy 会话打 `pendingRestart`，本轮 `done` 后重启 |
| 空闲回收 | 默认 900s 无请求则优雅退出（关 stdin → 等 → SIGKILL） |
| 崩溃自愈 | 子进程异常退出 → 下次请求前 respawn，累计 `restarts` |
| 单轮超时 | 默认 180s 硬超时 |

---

## 3. 对接规范（后续项目照此实现）

> 本节是**可执行规范**：每条都是本项目实测过的行为，不是推测。带 ⚠️ 的是必须写进代码的硬约束。

### 3.1 RPC 接入步骤（S1–S7）

**S1 安装并锁版本**

```bash
npm install @earendil-works/pi-coding-agent@1.8.0   # 精确版本，不加 ^
node_modules/.bin/pi --version                       # 期望：1.8.0
```

> ⚠️ 必须**精确锁版本**（`package.json` 里写 `"1.8.0"` 而非 `"^1.8.0"`）：Pi 迭代快，事件字段可能变，升级走 §3.7 流程。

**S2 启动命令（实测可用）**

```bash
pi --mode rpc \
   --no-session \
   --agent-dir <runtime>/agents/<sessionId> \
   --provider <PI_MODEL_PROVIDER> \
   --model <PI_MODEL_ID> \
   --tools read,bash,mcp__*
```

| 参数 | 作用 | 备注 |
|---|---|---|
| `--mode rpc` | JSONL 双向协议 | 必须 |
| `--no-session` | 内存会话不落盘 | 要跨重启持久化改 `--session-dir <dir>` |
| `--agent-dir <dir>` | 配置根（settings/auth/models/resources/sessions） | **隔离关键**：每会话独立，不污染 `~/.pi/agent` |
| `--provider/--model` | 选定模型 | 无 key 时 `prompt` 立即 `success:false` |
| `--tools` | 工具白名单 | ⚠️ **一旦传了 `--tools`，MCP 工具也会被过滤**，必须显式写 `mcp__*` |
| ~~`-a/--approve`~~ | 信任项目级资源 | 本项目全放 agent-dir，**不需要** |

**S3 进程与帧处理（9 条协议铁律）**

| # | 规则 | 违反后果 |
|---|---|---|
| P1 | 每条记录一行 JSON，`\n` 结束；Python 用**二进制** `stdout.readline()`，不要用会切 `U+2028/U+2029` 的通用行读取 | 合法 JSON 被切断 |
| P2 | 命令带 `id`，响应回同一 `id`；**按 id 关联，不按顺序** | 并发命令错配 |
| P3 | `prompt success:true` 只代表**已接受**，不代表跑完 | 提前收尾截断回答 |
| P4 | `agent_end` ≠ 结束（可能还有 retry/压缩/排队）；收尾等 **`agent_settled`** | 回答被截断 |
| P5 | 无模型/key 时 `prompt` 立刻 `success:false` 且**不发** `agent_start` → 映射 `MODEL_UNAVAILABLE` | 误判为协议故障 |
| P6 | 运行中再 `prompt` 必须带 `streamingBehavior`（`steer`/`followUp`），Demo 直接 409 | 命令报错 |
| P7 | 必须**持续读 stdout**，停止消费会让子进程阻塞 | 整轮卡死无报错 |
| P8 | 关 `stdin` 请求优雅退出，再 `SIGTERM`；别上来 `kill -9` | 僵尸进程/MCP 泄漏 |
| P9 | ⚠️ `--tools` 白名单会连 MCP 工具一起过滤，必须含 `mcp__*` | MCP 明明 connected 但模型永远看不到工具 |

**S4 准备 agent-dir 三件套**：`models.json`（模型）、`mcp.json`（MCP 清单）、`skills/`（技能目录）。全部用户级作用域，**免 project trust**。

**S5 写事件翻译层**：严格按 §3.5 的映射表实现，两条断言必须写成单测（① 等 `agent_settled`；② `skill_invoked` 是推导事件）。

**S6 暴露 SSE**：`POST /api/chat`（POST 上跑 SSE，不是 GET——要带 body、未来要带 `Authorization`），响应头必须含：

```
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache
Connection: keep-alive
X-Accel-Buffering: no      ← 反代下必须，否则 nginx 缓冲整条流
```

**S7 状态查询走旁路**：MCP 状态用 `pi --agent-dir <dir> mcp list --json` 取真实结果，**不要自己 ping server**。技能是否加载用 `get_commands` 是否返回 `skill:<name>` 判定，**不要只看文件存在**。

### 3.2 鉴权与密钥配置规范

**配置文件优先级（`backend/scripts/dev.sh` 实现）**：

```
命令行/环境变量  >  backend/.env  >  backend/.env.example  >  代码内置默认
```

> ⚠️ 已知翻车点：加载 `.env` 时若用「无条件 export」，会盖掉命令行传入的 `PI_DRIVER`/`PORT`。正确语义是 **only-unset**（已存在变量不覆盖）。本项目曾因这个 bug 出现过「`PI_DRIVER=live bash dev.sh` 不生效」。

**密钥三条铁律（已实测）**：

| 关注点 | 规范 | 实测结论 |
|---|---|---|
| 是否落盘 | `<agent-dir>/models.json` 里 `apiKey` 只写 **`"${PI_API_KEY}"` 字面量**；真 key 只经**子进程 env 注入** | ✅ 文件里查不到明文 |
| 能否换变量名 | `PI_API_KEY_ENV=MY_LLM_KEY` + `PI_API_KEY=sk-xxx` → `models.json` 写 `${MY_LLM_KEY}` | ✅ 跑通 |
| key 没生效的表现 | `/api/chat` 立即 `run_error`，`code=MODEL_UNAVAILABLE`（Pi 报 `No API key found`，不发 `agent_start`）；`PI_DRIVER=live` 时**不会**掩盖成 mock | ✅ 失败签名稳定 |

**`models.json` 契约**：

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

- `api` 取值：`openai-completions` / `openai-responses` / `anthropic-messages`。
- 健康检查必须**脱敏**回显（本项目 `/api/health` 的 `env.PI_API_KEY` 显示为 `mo***ey`）。
- ⚠️ 接入商用模型时**只改 `.env` 顶部 6 行**（`PI_DRIVER=live`、`PI_MODEL_PROVIDER/ID/NAME/BASE_URL`、`PI_API_KEY`），不要动代码。

**驱动三态（`PI_DRIVER`）**：

| 值 | 行为 |
|---|---|
| `live` | 必须真起 `pi` 子进程；起不来 → 503 |
| `mock` | 不起进程，用内置 `MockPiDriver` 复现同一事件序列（技能/MCP 的增删改查仍真读写目录） |
| `auto`（默认） | 先试 live；spawn 失败或首轮 `MODEL_UNAVAILABLE` → 降级 mock 并在 `/api/health` 标 `degraded` |

### 3.3 技能（Skill）注册规范

**形态**：目录 + `SKILL.md`（YAML frontmatter），可带 `scripts/`、`references/`、`assets/`。

````markdown
---
name: calculator
description: 四则运算与乘方计算。Use when the user asks for arithmetic, 计算, 加减乘除, or a numeric expression.
---

# calculator

做算术时**不要心算**，用脚本算，保证结果可复现：

```bash
python3 scripts/calc.py "1+2*3"
```

- 表达式必须作为**单个参数**传入（用引号包住）。
- 输出一行 JSON：`{"expr": "1+2*3", "value": 7}`。
- 脚本报错时把错误信息原样告诉用户，不要猜测结果。
````

**注册校验（后端强制，前端同规则）**：

| 字段 | 规则 |
|---|---|
| `name` | `^[a-z0-9]+(?:-[a-z0-9]+)*$`，≤64 字符 |
| `description` | ≤1024 字符，且**必须说明"何时用"**——这是模型的**路由信息**，不是注释 |
| `body` | `SKILL.md` 正文（**不含 frontmatter**，由后端拼装） |

**写作要求（决定"技能会不会被正确使用"）**：

1. **写清执行方式**（用哪个脚本、参数怎么传、引号要不要包）；
2. **写清输出契约**（如「输出一行 JSON」）；
3. **写清失败行为**（「报错时原样告知，不要编造」）——这一条直接压制模型幻觉；
4. 需要外部工具时**给回退路径**（`weather-query` 就写了「MCP 不可用则跑本地脚本」）。

**启停语义（Pi 只在启动时扫描）**：

```
<agent-dir>/skills/<name>/          ← 启用
<agent-dir>/skills-disabled/<name>/ ← 停用（挪走即停用）
```

- 停用后**必须重启子进程**才彻底不可见（`get_commands` 不再返回 `skill:<name>`）。
- **可执行技能需要 `bash` 工具**：技能正文是给模型的指令，真正执行靠模型调 `bash` 跑 `scripts/*`。因此 `--tools` 必须含 `read`（读 SKILL.md）+ `bash`（跑脚本）。
- ⚠️ **`skill_invoked` 是推导事件，不是 Pi 原生事件**。Pi 事件流里没有「技能被选中」这种东西，只有两条推导路径：
  - 用户消息以 `/skill:<name>` 开头，**且该技能确实在本会话加载**（`get_commands` 有 `skill:<name>`）→ 发 `skill_invoked{via:"command"}`；
  - 模型调 `read` 读了 `<agent-dir>/skills/<name>/SKILL.md` → 发 `skill_invoked{via:"read"}`。
- ⚠️ **技能被停用/不存在时，手输 `/skill:<name>` 不发 `skill_invoked`**（Pi 不展开、模型拿不到 SKILL.md，发出去就是假事件），只写诊断日志 `skill_command_ignored`。这是本项目联调修掉的真实缺陷（§5.1 坑 2）。
- ⚠️ **前端不得用「有没有 `skill_invoked`」判断技能是否加载**——技能是否加载看 `session_ready.skills`（模型可能不读正文直接答）。

### 3.4 MCP Server 注册与调用规范

**`<agent-dir>/mcp.json`（用户级，免 trust）**：

```json
{
  "mcpServers": {
    "mock-weather": {
      "command": "python3",
      "args": ["/abs/path/mock_weather_mcp.py"],
      "env": { "MOCK_WEATHER_TZ": "Asia/Shanghai" },
      "description": "本地天气查询 MCP 服务（Demo 用）",
      "exposure": "direct",
      "enabled": true
    }
  }
}
```

**7 条硬规则（全部实测踩出来）**：

| # | 规则 | 违反后果 |
|---|---|---|
| M1 | ⚠️ **必须显式写 `"exposure": "direct"`**（默认是 `codemode`） | 工具不声明给模型，模型只能写 codemode 脚本间接调，表现为「工具未找到」 |
| M2 | ⚠️ 工具全名 = `mcp__<server>__<tool>`，**server 名里除字母数字下划线外的字符全替换成 `_`**：`mock-weather` → `mcp__mock_weather__get_weather` | 用连字符名字调用 → `Tool ... not found` |
| M3 | server 名只允许字母/数字/`_`/`-`；仅 `-` 与 `_` 不同的两个 server 视为同一个 | 注册冲突 |
| M4 | 连接在**会话启动时**完成；改 `mcp.json` 后必须**新建/重启会话**（RPC 无热更新命令） | 配了不生效 |
| M5 | 状态查询用 `pi --agent-dir <dir> mcp list --json`，**`--json` 必须紧跟 `mcp list`** | `pi -a mcp list --json` → `Error: Unknown option: --json`（`mcp list` 被当 prompt） |
| M6 | stdio 支持 `command/args/env/cwd`；HTTP 支持 `url/headers/oauth/auth`；**不支持旧 SSE 传输** | — |
| M7 | 停 stdio server：关 stdin → `SIGTERM` → `SIGKILL`（对 `npx`/`uvx` 包装进程也有效） | 进程泄漏 |

**`mcp list --json` 真实结构**：

```json
{
  "servers": [{
    "name": "mock-weather", "scope": "global", "source": "<agent-dir>/mcp.json",
    "enabled": true, "exposure": "direct",
    "transport": "python3 /abs/mock_weather_mcp.py",
    "state": "connected", "tools": ["get_weather", "get_air_quality"]
  }],
  "errors": [], "note": "…"
}
```

- 后端把 `state` **直接映射**给前端（`connected` / `disabled` / `error` / `connecting`），**不要自己 ping**。
- `error` 有值时透出（含连接错误与 stdio server 的 stderr 尾部）；`note` 透传（如「项目未被信任」）便于排障。
- 注册后前端**必须再拉一次 GET** 拿真实 `state`（连接是异步的，注册响应里可能还是 `connecting`）。
- ⚠️ **停用 ≠ 删除**：保留条目、`state=disabled`。

**MCP Server 侧实现要求**（最小 stdio server 需实现 `initialize` / `tools/list` / `tools/call` 三个方法；本项目 `backend/mcp_servers/mock_weather_mcp.py` 零第三方依赖实现）。

### 3.5 事件规范（SSE 契约）

**帧格式**：每帧一条 `event:` + 一条 `data:`，`\n\n` 结束；心跳为注释帧 `: ping`（15s 一次，**不计入**事件序列）。`data` 必须是**单行 JSON**。

**三条不变量（必须写进测试）**：

1. `seq` 从 1 起单调递增、流内唯一；
2. `final_answer` 至多一次且在 `done` 之前；
3. `done` 必须是**最后一帧**。

**事件清单**：

| event | data 字段 | 出现时机 |
|---|---|---|
| `session_ready` | `sessionId, model{provider,id}, skills[{name}], mcpServers[{name,state}]` | 每轮第一帧 |
| `run_started` | `runId, requestId, at` | 第二轮 |
| `text_delta` | `delta` | 流式文本增量（0..n） |
| `thinking_delta` | `delta` | 思考增量（可选，可折叠） |
| `skill_invoked` | `skill{name,description}, via:"command"\|"read"` | 技能被使用（推导，见 §3.3） |
| `mcp_call_started` | `callId, server, tool, fullName, args` | MCP 工具开始执行 |
| `mcp_call_finished` | `callId, server, tool, isError, durationMs, outputText, structuredContent?` | MCP 工具返回 |
| `final_answer` | `messageId, text, stopReason, usage{input,output,totalTokens}` | 最终回答 |
| `run_error` | `code, message, retryable` | 运行期失败 |
| `done` | `runId, stopReason:"stop"\|"aborted"\|"error", messageCount` | **最后一帧** |

**Pi 原生事件 → 我方事件映射**（`backend/app/pi/translator.py` 唯一依据）：

| Pi 原生 `type` | 判据 | 我方事件 |
|---|---|---|
| `agent_start` | — | 内部（不发） |
| `message_start/end` | `role in (system,user)` | 内部入消息表 |
| `message_update` | `assistantMessageEvent.type == "text_delta"` | `text_delta`（原样透传） |
| `message_update` | `… == "thinking_delta"` | `thinking_delta` |
| `message_update` | `… == "toolcall_end"` | 内部记 `toolCall{id,name,arguments}`（补 `mcp_call_started.args`） |
| `tool_execution_start` | `toolName` 以 `mcp__` 开头 | `mcp_call_started` |
| `tool_execution_start` | `toolName == "read"` 且 `path` 在 `<agent-dir>/skills/` 内 | `skill_invoked`（`via:"read"`） |
| `tool_execution_start` | 其他（`bash`/`grep`…） | **不发**（只写日志，避免噪音） |
| `tool_execution_end` | 对应上的 MCP 调用 | `mcp_call_finished`（`details.{server,tool}` 是最可靠反解） |
| `message_end` | `role == "assistant"` 且 `stopReason == "stop"` | `final_answer`（`content[].filter(t=="text").join("")`） |
| `message_end` | `stopReason == "toolUse"` | 不发（中间轮） |
| `agent_settled` | — | `done`（`aborted` → `stopReason:"aborted"`） |
| `response` 且 `success:false` | — | `run_error` + `done` |
| 子进程退出 / JSONL 解析失败 | — | `run_error(PI_PROTOCOL_ERROR)` + `done` |

**截断规范**：`outputText` ≤2000 字符、`text` ≤8000 字符，超出记 `truncated:true` 并把全文写日志文件。理由：卡片放不下长文本，整段塞进 SSE 会拖慢首帧。

**前端消费方式**：必须用 `fetch` + `ReadableStream` **手工按 `\n\n` 切帧**（`EventSource` 不支持 POST body 与自定义 header）；跳过 `: ping` 心跳；`AbortController` 支持中断；轨迹卡按 `callId` 合并 `started`/`finished`。

### 3.6 错误码约定

统一错误体：

```json
{ "error": { "code": "SESSION_BUSY", "message": "会话正在执行，请稍候或先中断", "retryable": true } }
```

| code | HTTP | 含义 | 前端处置 |
|---|---|---|---|
| `SESSION_NOT_FOUND` | 404 | sessionId 不存在 | 提示重建会话 |
| `SESSION_BUSY` | 409 | 该会话有 run 在跑 | 提示"正在执行"，解禁输入 |
| `SKILL_INVALID` | 400 | name/description 不合规 | 表单高亮 + 显示规则 |
| `SKILL_EXISTS` | 409 | 同名技能已注册 | 提示改名（**不自动改名重试**） |
| `MCP_INVALID` | 400 | server 配置非法 | 表单高亮 |
| `MCP_NOT_FOUND` | 404 | server 不存在 | 刷新列表 |
| `PI_UNAVAILABLE` | 503 | 子进程起不来（记录 stderr 尾 500 字） | 提示环境问题 |
| `MODEL_UNAVAILABLE` | 502 | Pi 返回模型/凭证错误（P5） | 提示配置模型 |
| `PI_PROTOCOL_ERROR` | 502 | JSONL 解析失败/子进程异常退出 | 提示重试 + 附诊断 |

**时序原则**：**能提前判定用状态码，运行中出错用 `run_error` 事件**（不要在同一场景两处都报）。

### 3.7 Pi 版本升级与兼容性检查

| 步骤 | 动作 |
|---|---|
| 1 | 改 `package.json` 精确版本号（如 `1.8.0` → `1.9.x`）并 `npm install` |
| 2 | 跑 `spike/` 下的 7 个脚本（6 个探针 + 1 个 mock MCP server：`bootstrap.sh` / `probe_rpc.py` / `probe_commands.py` / `probe_skill_flag.py` / `probe_agentdir.py` / `mock_model.py` / `mock_mcp_server.py`），**少任何一行输出就说明漂移** |
| 3 | 跑 `cd backend && python3 -m pytest`（覆盖 §3.5 映射与两条断言） |
| 4 | 跑 `bash scripts/e2e.sh`（27 断言） |
| 5 | 对比 `/api/health.pi.version` 与事件字段 diff；有字段变化同步改 §3.5 表与 `translator.py` |

**版本兼容性现状（实测）**：Node **≥22**（v22.22.3）、Python **≥3.11**（3.13.2）、macOS 26.3.1 arm64 均已跑通。Pi 的**随包 `docs/*.md` 比官网更准**（官网文档可能落后于已发布版本），排障优先看 `node_modules/@earendil-works/pi-coding-agent/docs/`。

### 3.8 安全基线（生产前必须满足）

| 项 | 要求 | 当前 Demo 状态 |
|---|---|---|
| 工具白名单 | `--tools read,bash,mcp__*`（只读场景可 `--tools read` 或 `--no-tools`） | ✅ 已配置 |
| 配置隔离 | 每会话独立 `--agent-dir`，不污染 `~/.pi/agent` | ✅ 已实现 |
| 工作目录 | `cwd` 指向专用目录（`PI_SESSION_CWD`） | ✅ 支持（默认 agent-dir） |
| 密钥 | 不落盘，仅 env 注入，健康检查脱敏 | ✅ 已实现 |
| 接口鉴权 | 需要 token/网关鉴权 | ❌ **缺失**（仅绑 127.0.0.1） |
| 沙箱 | 容器 + 只读挂载 + 出站白名单 | ❌ **缺失**（`pi-sandbox` 镜像官方有 Dockerfile） |
| 技能来源管控 | 注册审批 + 只允许受控技能 | ❌ 缺失（任意技能可 `bash`） |

---

## 4. 联调证据

> 所有证据均可复现：`bash scripts/dev.sh` 起栈 → `bash scripts/e2e.sh` 跑断言。原始文件全部落在 `docs/e2e/`。

### 4.1 环境与版本（实测）

```
$ uname -sm                  → Darwin arm64
$ sw_vers -productVersion    → 26.3.1
$ node -v                    → v22.22.3
$ npm -v                     → 10.9.8
$ python3 -V                 → Python 3.13.2
$ node_modules/.bin/pi --version → 1.8.0
```

健康检查（`GET /api/health`，真实响应，key 已脱敏）：

```json
{"status":"ok","driver":"live",
 "pi":{"installed":true,"version":"1.8.0","path":".../node_modules/.bin/pi"},
 "model":{"provider":"mock","id":"mock-model"},
 "sessions":{"active":0,"busy":0},"skills":{"enabled":2,"disabled":0},
 "mcp":{"servers":1,"connected":1},
 "env":{"PI_DRIVER":"auto","PI_MODEL_PROVIDER":"mock","PI_MODEL_ID":"mock-model",
        "PI_API_KEY":"mo***ey","PI_TOOLS":"read,bash,mcp__*"},
 "mcpErrors":[],"piNote":null}
```

> 注意语义：`driver:"live"` 表示**真的起了 `pi` 子进程**（`PI_DRIVER=auto` 试 live 成功）；`model:"mock/mock-model"` 表示模型指向本地 OpenAI 兼容假端点。二者不矛盾——这正是"协议与链路用真 Pi、模型用假模型"的形态。

### 4.2 端到端测试结果：27/27 通过

`bash scripts/e2e.sh`（经**前端 dev server 代理** `:5175`，即浏览器真实链路），完整日志见 [`docs/e2e/e2e-run-quickstart-verify.log`](e2e/e2e-run-quickstart-verify.log)：

| 用例组 | 断言数 | 关键断言 | 结果 |
|---|---|---|---|
| 1 健康检查 | 2 | `/api/health` 200、`pi` 已安装 | ✅ |
| 2 建会话 | 1 | `POST /api/sessions` 拿到 `sessionId` | ✅ |
| 3 全链路问答（技能 + MCP） | 10 | 事件顺序正确、有 `text_delta`、`seq` 从 1 单调递增、`session_ready` 含 `weather-query`、MCP 已连接、`skill_invoked` 是 `weather-query`（`via=command`）、MCP 调用真实发生、`structuredContent` 非空且非 error、最终回答带 MCP 查到的气温、`done` 是最后一帧 | ✅ |
| 4 停用技能 → 链路不应再有 `skill_invoked` | 6 | PATCH 成功、`GET /api/skills` 反映停用、会话里技能已卸载（Pi 侧真相）、停用后不再发 `skill_invoked`、整轮仍能正常结束、恢复启用成功 | ✅ |
| 5 停用 MCP → 链路不应再有 `mcp_call_*` | 5 | PATCH 成功、状态变非 `connected`、不再有 `mcp_call_started`、技能仍生效、恢复后重新 `connected` | ✅ |
| 6 仅技能链路（脚本真跑） | 3 | `skill_invoked=calculator`、**技能脚本真实执行（答案含 22）**、无 MCP 调用 | ✅ |
| **合计** | **27** | — | **27/27 PASS** |

真实输出尾部：

```
结论：27/27 项通过，用时 13.2s
PASS ✅ 技能调用与 MCP 调用均真实发生，启停操作确实影响问答链路
```

四次运行的实际耗时：`10.7s`（首轮联调）、`4.3s`（热栈复跑）、`13.2s`（本次记录，含会话重建与子进程重启开销）、`27/27` 稳定通过（无 flaky）。

**启停真的影响链路（这是"配置不是摆设"的铁证）**——同一 `e2e` 日志中三种事件序列并存：

| 场景 | 事件序列 |
|---|---|
| 正常全链路 | `session_ready → run_started → skill_invoked → mcp_call_started → mcp_call_finished → text_delta×3 → final_answer → done` |
| 停用 `weather-query` | `session_ready → run_started → mcp_call_started → mcp_call_finished → text_delta×3 → final_answer → done`（**无 skill_invoked**，技能卡消失） |
| 停用 `mock-weather` | `session_ready → run_started → skill_invoked → text_delta×9 → final_answer → done`（**无 mcp_call_\***，MCP 卡消失） |

### 4.3 SSE 抓包：10 帧完整链路（本次复现，原始抓包）

文件：[`docs/e2e/sse-quickstart-verify.txt`](e2e/sse-quickstart-verify.txt)（经前端代理 `:5175`，`2026-12-09 20:47:13`，会话 `s_C09E61DB1C`）

```
event: session_ready
data: {"seq":1,"sessionId":"s_C09E61DB1C","model":{"provider":"mock","id":"mock-model"},
       "skills":[{"name":"calculator"},{"name":"weather-query"}],
       "mcpServers":[{"name":"mock-weather","state":"connected"}],"driver":"live"}

event: run_started
data: {"seq":2,"runId":"run_7cda9bad","requestId":"r_quickstart_verify","at":"2026-12-09T20:47:13+08:00"}

event: skill_invoked
data: {"seq":3,"runId":"run_7cda9bad",
       "skill":{"name":"weather-query","description":"查询指定城市当前天气与空气质量。Use when the user asks about weather…"},
       "via":"command"}

event: mcp_call_started
data: {"seq":4,"runId":"run_7cda9bad","callId":"call_mock_1","server":"mock-weather","tool":"get_weather",
       "fullName":"mcp__mock_weather__get_weather","args":{"city":"北京"}}

event: mcp_call_finished
data: {"seq":5,"runId":"run_7cda9bad","callId":"call_mock_1","isError":false,"durationMs":1,
       "outputText":"{\"city\": \"北京\", \"temp\": 21, \"cond\": \"晴\", …}",
       "truncated":false,
       "structuredContent":{"city":"北京","temp":21,"cond":"晴","observedAt":"2026-12-09T20:47:13+08:00"}}

event: text_delta ×3   → "北京当前" / " 21℃" / "，晴。"

event: final_answer
data: {"seq":9,"runId":"run_7cda9bad","messageId":"msg_1","text":"北京当前 21℃，晴。","stopReason":"stop","truncated":false}

event: done
data: {"seq":10,"runId":"run_7cda9bad","stopReason":"stop","messageCount":3}
```

**判读要点**：① `seq` 1..10 连续无空洞；② `session_ready` 的 `skills`/`mcpServers` 是**真实查询结果**而非后端本地清单；③ 技能先于 MCP（模型先读/展开技能，再调工具）；④ `final_answer` 唯一且在 `done` 之前；⑤ `done` 是最后一帧。

### 4.4 技能调用证据：脚本真执行（Pi 原始 RPC 流水）

文件：`runtime/logs/s_A92EF6EC07.jsonl`（该会话的 Pi 原始协议流水，**绕过我方后端，直接是 Pi 的行为**）

```json
{"type":"message_update","assistantMessageEvent":{"type":"toolcall_end","contentIndex":0,
 "toolCall":{"type":"toolCall","id":"call_mock_1","name":"bash",
 "arguments":{"command":"python3 \".../builtin_skills/calculator/scripts/calc.py\" \"3*7+1\""}}}}

{"type":"tool_execution_start","toolCallId":"call_mock_1","toolName":"bash",
 "args":{"command":"python3 \".../calculator/scripts/calc.py\" \"3*7+1\""}}

{"type":"tool_execution_end","toolCallId":"call_mock_1","toolName":"bash",
 "result":{"content":[{"type":"text","text":"{\"expr\": \"3*7+1\", \"value\": 22}\n"}],
           "structuredContent":{"output":"{\"expr\": \"3*7+1\", \"value\": 22}\n","truncated":false,"exit_code":0,"wall_time_seconds":0}},
 "isError":false,"durationMs":29}
```

→ 证明：技能不是"嘴炮"，模型真的调 `bash` 跑了落盘脚本，`exit_code:0`、结构化输出 `value:22`，最终回答「3*7+1 的结果是 22。」。该会话事件类型分布（`grep` 实测）：`agent_start×1 / message_start×5 / toolcall_end×1 / tool_execution_start×1 / tool_execution_end×1 / agent_settled×1`。

### 4.5 MCP 调用证据：真实工具调用与结构化回传

文件：`runtime/logs/s_A9AEC5C26D.jsonl`

```json
{"type":"tool_execution_start","toolCallId":"call_mock_1",
 "toolName":"mcp__mock_weather__get_weather","args":{"city":"北京"}}

{"type":"tool_execution_end","toolCallId":"call_mock_1",
 "toolName":"mcp__mock_weather__get_weather",
 "result":{"content":[{"type":"text","text":"{\"city\": \"北京\", \"temp\": 21, \"cond\": \"晴\", …}"}],
           "details":{"server":"mock-weather","tool":"get_weather"},
           "structuredContent":{…"temp":21…}}}
```

→ 证明：① 模型看到的工具名就是归一化后的 `mcp__mock_weather__get_weather`（server 名 `mock-weather` 的 `-` → `_`）；② `details.{server,tool}` 是反解工具归属的最可靠来源（**不要拼字符串**）；③ `structuredContent` 可被后端直接转成前端卡片字段。

`pi mcp list --json` 真实状态（用于页面"在线/工具数"）：

```json
{"servers":[{"name":"mock-weather","scope":"global","source":"<agent-dir>/mcp.json",
  "enabled":true,"exposure":"direct","transport":"python3 /abs/mock_weather_mcp.py",
  "state":"connected","tools":["get_weather","get_air_quality"]}],"errors":[],"note":"…"}
```

### 4.6 单元 / REST / SSE 测试：43 passed

```
$ cd backend && python3 -m pytest
43 passed, 1 warning in 4.27s
```

覆盖：`EventTranslator` 映射单测（含两条断言：等 `agent_settled`、`skill_invoked` 为推导事件）、REST 全端点、SSE mock 链路、mock 模型跨轮隔离。

### 4.7 浏览器取证（三页真实状态）

| 截图 | 内容（本次复现实测读取的页面文本） |
|---|---|
| [`quickstart-chat-full-chain.png`](e2e/quickstart-chat-full-chain.png) | 状态条：`会话 s_xxx / ready / 模型 mock/mock-model / 技能 2 / MCP 在线 1 / 上一轮：正常结束`；消息区：用户 `/skill:weather-query …` → Pi「北京当前 21℃，晴。」；轨迹区 **2 条**：`技能 weather-query`（触发方式：显式 /skill 调用）+ `MCP mock-weather.get_weather`（2ms，`mcp__mock_weather__get_weather`）；**原始事件流（10 帧）** |
| [`quickstart-skills-page.png`](e2e/quickstart-skills-page.png) | `2 启用 / 0 停用`；`calculator`、`weather-query` 均 `已启用`，来源 `builtin`，各 `2 个` 文件 |
| [`quickstart-mcp-page.png`](e2e/quickstart-mcp-page.png) | `1 在线 / 1 个`；`mock-weather` 状态 `已连接`，工具 `2 个`，Exposure `direct` |

### 4.8 证据索引

| 文件 | 内容 | 由谁产生 |
|---|---|---|
| `docs/e2e/e2e-run-quickstart-verify.log` | 27 断言完整输出（本次复现，13.2s） | 本报告作者 |
| `docs/e2e/e2e-run.log` | 27 断言完整输出（首轮联调，10.7s） | 联调任务 |
| `docs/e2e/sse-quickstart-verify.txt` | 经前端代理的 10 帧原始 SSE（本次复现） | 本报告作者 |
| `docs/e2e/sse-full-chain.txt` | 经前端代理的 10 帧原始 SSE（首轮） | 联调任务 |
| `docs/e2e/quickstart-*.png` | 三页截图（本次复现） | 本报告作者 |
| `docs/e2e/chat-full-chain.png` / `skills-page.png` / `mcp-page.png` | 三页截图（首轮） | 联调任务 |
| `runtime/logs/<sessionId>.jsonl` | Pi 原始 RPC 流水（技能/MCP 调用第一现场） | Pi 子进程 |

---

## 5. 问题与建议

### 5.1 开发中踩到的坑（12 条，按"会不会致命"排序）

#### A. 协议/配置类（不踩过一定浪费时间）

| # | 现象 | 根因 | 修复/对策 |
|---|---|---|---|
| 1 | MCP 明明 `connected`，模型却永远不调用工具，报 `Tool ... not found` | `mcp.json` 未写 `exposure`，默认 `codemode`（工具不声明给模型） | **注册时后端强制写 `"exposure":"direct"`**，`PATCH` 才允许改（§3.4 M1） |
| 2 | 工具名带 `-` 调用必失败 | 工具全名归一化：`mock-weather` → `mcp__mock_weather__…` | 反解统一用 `tool_execution_end.result.details.{server,tool}`，**不拼字符串**（§3.4 M2） |
| 3 | `--tools read,bash` 后 MCP 全失效 | **`--tools` 白名单会连 MCP 工具一起过滤** | 白名单必须含 `mcp__*`（§3.1 P9） |
| 4 | 项目级 `.pi/mcp.json`「配了不生效」 | 未信任项目下项目级资源被**静默忽略** | 全部资源放 `--agent-dir`（用户级），不依赖 `-a` |
| 5 | `pi -a mcp list --json` 报 `Unknown option: --json` | `-a` 被当位置参数，把 `mcp list` 吃成 prompt | 正确写法 `pi mcp list --json`（§3.4 M5） |
| 6 | 回答问题被截断 | 用 `message_end` / `agent_end` 当结束信号 | 一律等 **`agent_settled`**（§3.1 P4） |

#### B. 联调中发现的真实缺陷（均已修复并复测）

| # | 现象 | 根因 | 修复 | 复测 |
|---|---|---|---|---|
| 7 | 示例问题「MCP + 技能全链路」只出 MCP 卡，**没有技能卡** | 示例文案没带 `/skill:<name>` 前缀，Pi 不展开技能，`skill_invoked` 无从推导 | 前端 `SUGGESTIONS` 改为 `/skill:weather-query …`、`/skill:calculator …` | 技能卡 + MCP 卡同时出现 |
| 8 | 技能页**停用**后，轨迹仍出现「技能 weather-query（描述为空）」**假卡** | `EventTranslator.initial_events()` 只看消息前缀，不看技能是否真的加载 | 新增 `skill_loaded()` 校验（`get_commands` 真实结果 / agent-dir 兜底），未加载只写 `skill_command_ignored` 诊断日志；同步改契约 §5.4 与单测 | 停用后 `skill_invoked` 消失、`session_ready.skills` 同步变化 |
| 9 | 第二轮问 `3*7+1` 被答成「北京当前 21℃，晴。」 | mock 模型 `tool_outputs()` 把**历史轮**的 tool 消息也算进本轮 | 只取最后一条 `user` 之后的消息（按轮切分），补单测 | 第二轮回答「3*7+1 的结果是 22。」 |

#### C. 工程/脚本类（跨平台必踩）

| # | 现象 | 根因 | 修复 |
|---|---|---|---|
| 10 | `bash dev.sh` 立即报 `log: unbound variable` 退出 | 变量紧贴**全角标点**（`$log）`、`$arg（`），bash 把多字节字符并进变量名 | 全部改 `${var}` 写法 |
| 11 | `PI_DRIVER=live bash dev.sh` 不生效，被 `.env` 覆盖 | 加载 `.env` 用「无条件 export」 | 改为 only-unset（已存在变量不覆盖）（§3.2） |
| 12 | 前端 `:5173` 被本机其它项目占用，起不来 | 端口冲突 | 一键脚本自动挑空闲端口 + `--strictPort`，并把真实端口写 `.dev-logs/endpoints.env` 供 `e2e.sh` 复用 |

> 另有 3 个后端脚本级坑（无 `.env` 时 `set -u` 崩、`.env.example` 值含空格被当命令、`check_sse.py` 把 MCP 事件写死导致仅技能流程误报）已在后端任务中修复，记录见 `backend/README.md` §6。

### 5.2 版本兼容性观察

| 项 | 观察 | 建议 |
|---|---|---|
| Pi 版本 | 1.8.0 行为与随包 `docs/*.md` 一致；官网文档可能滞后 | **锁精确版本**；升级跑 §3.7 五步 |
| Node | v22.22.3 可用（要求 ≥22） | 用 `.nvmrc`/engines 固定大版本 |
| Python | 3.13.2 实测；代码要求 ≥3.11（用了 PEP 604 联合类型等新语法） | 生产镜像固定小版本 |
| 平台 | macOS 26.3.1 arm64 实测 | Linux x86/arm 未在本仓库验证（**未验证项**，见 §5.5 U3） |
| RPC 能力面 | 无 `reload`/`skill*`/`mcp*` 命令；`get_commands` 只暴露 `llama`/`mcp`/`skill:*` | 把「配置变更 = 重启子进程」写进架构假设，不要等 Pi 提供热更新 |
| 事件字段 | `structuredContent`、`details.{server,tool}` 是本项目依赖的关键字段 | 升级时重点 diff 这三处 |

### 5.3 性能与稳定性观察（只报实测数字）

| 指标 | 实测值 | 说明 |
|---|---|---|
| 一键冷启动到就绪（`endpoints.env` 写出） | **≈5s** | mock 模型 + 后端 + 前端三进程，依赖已安装 |
| e2e 全量 27 断言 | **4.3s–13.2s** | 热栈 4.3s；含会话重建/子进程重启时 13.2s |
| 单次 MCP 工具调用 | **1–11ms** | 本地 stdio mock server，不含模型推理时间 |
| 单次技能脚本执行（`bash calc.py`） | **29ms**（`wall_time_seconds:0`） | 含进程拉起 |
| 后端单测全量 | **4.27s** / 43 用例 | mock 驱动，不 spawn pi |
| 稳定性 | 四次 e2e 连续 27/27，无 flaky；停用/恢复可逆 | 未见子进程泄漏（停栈后 8000/8899/5175 均释放） |
| 资源形态 | **每会话 1 个 `pi` 进程 + 每 MCP server 1 个子进程** | 会话数线性放大进程数，是并发上限的根源 |

**明确未测量的项（不要当成结论）**：

- 真实模型端到端延迟（假模型无网络、无推理），首字延迟/TPS 无数据；
- 长时间稳定性（>1h 连续 run、内存增长曲线）无数据；
- 并发压测（同时 N 会话）无数据；
- 上下文变长后的压缩行为（`compaction_start/end` 只做了日志透传，未验证策略效果）。

### 5.4 后续产品化建议（分级）

**P0（上生产前必须解决）**

1. **接口鉴权与租户隔离**：当前 `/api` 无任何鉴权，仅靠绑定 `127.0.0.1`。需要 token/网关鉴权 + 租户 → agent-dir 映射 + 租户级密钥托管。
2. **执行沙箱**：容器化 `pi` 子进程（官方有 `pi-sandbox` Dockerfile），只读挂载技能目录、限制出站网络、限定 `cwd`。当前技能可 `bash` 执行任意命令。
3. **会话持久化 + 断线续传**：`--session-dir` 落盘 + SSE `Last-Event-ID`，移动端弱网必需。
4. **真实商用模型联调 + 多模型路由**：验证 tool-calling 质量、限流/重试、成本归集（必须选支持 tool calling 的模型）。

**P1（可用性/可运维性）**

1. **进程池与会话亲和**：一会话一进程的模型在并发上不划算，建议 idle 会话进程回收（已有 900s）+ 热点会话进程复用。
2. **run 级可观测性**：把 `runtime/logs/<sid>.jsonl` 接入结构化日志与 traceId，做「一次 run 一个 trace」。
3. **技能/MCP 注册的审批与版本化**：谁能注册技能 = 谁能执行代码，需要审批流 + 签名/白名单。
4. **事件契约的自动化守护**：把 §3.5 的三条不变量与 27 断言进 CI（本仓库无 git、无 CI，是当前验收的短板）。

**P2（体验）**

1. 思考过程折叠、工具结果富渲染（结构化表格而不是 JSON 文本）；
2. 技能市场/模板（把 `SKILL.md` 写作要求固化成模板校验）；
3. 多模态资产（图片/PDF 作为技能附件，当前仅文本）。

### 5.5 待裁决 / 未验证清单（诚实边界）

| # | 事项 | 现状 | 影响 |
|---|---|---|---|
| U1 | 真实商用模型（供应商 + key）未接 | 全部链路用 OpenAI 兼容假模型验证通过 | 延迟、成本、tool-calling 质量未知 |
| U2 | 生产容器隔离未做 | 仅 `--tools` 白名单 + 独立 agent-dir + 专用 cwd | 存在宿主机执行风险 |
| U3 | Linux 部署未验证 | 只在 macOS 26.3.1 arm64 跑通 | 生产多为 Linux，需复测 |
| U4 | 会话历史跨重启持久化 | 当前 `--no-session`，重启即丢 | 需 `--session-dir`（spec Q3） |
| U5 | 技能附件是否支持二进制 | 仅文本 `files[]` | 多模态技能受限（spec Q4） |
| U6 | 仓库非 git、无 CI/PR | 验收依据是脚本输出与 `docs/e2e` 证据 | 变更无审计链路 |

---

## 6. 快速开始（按本文档可复现 Demo）

> 目标：新同学从零到"看到技能卡 + MCP 卡 + 10 帧事件流"。**本章节已由本文档作者按原文逐步执行一次并通过**，复现记录见 §6.4。

### 6.1 前置条件

| 依赖 | 版本要求 | 实测版本 | 检查命令 |
|---|---|---|---|
| Node.js | ≥22 | v22.22.3 | `node -v` |
| Python | ≥3.11 | 3.13.2 | `python3 -V` |
| npm | 随 Node | 10.9.8 | `npm -v` |
| 操作系统 | macOS / Linux | macOS 26.3.1 arm64 | `uname -sm` |
| 空闲端口 | 8000 / 8899 / 5173（可自动避让） | 实际用到 8000 / 8899 / **5175** | — |

### 6.2 步骤

```bash
# ① 进入仓库根目录
cd agent-simple

# ② 安装依赖（三项，首次需要）
npm install                                     # Pi 1.8.0（@earendil-works/pi-coding-agent）
python3 -m pip install -r backend/requirements.txt
npm --prefix frontend install

# ③ 一键启动（mock 模型 + 后端 + 前端；自动挑空闲端口，Ctrl-C 全退）
bash scripts/dev.sh
```

启动成功会打印（实测输出）：

```
✅ Demo 已就绪    后端驱动：live（model http://127.0.0.1:8899/v1）

   后端      http://127.0.0.1:8000      (健康 /api/health，文档 /docs)
   前端      http://127.0.0.1:5175
   日志      .dev-logs/{mock_model,backend,frontend}.log
   链路流水  runtime/logs/<sessionId>.jsonl
```

```bash
# ④ 浏览器打开打印出来的前端地址（本机为 http://127.0.0.1:5175）
#    进入 /chat → 点示例「MCP + 技能全链路」→ 发送
#    预期：右侧同时出现「技能 weather-query」+「MCP mock-weather.get_weather」两张卡，
#          下方「原始事件流（10 帧）」，回答「北京当前 21℃，晴。」

# ⑤ 另开一个终端，跑自动化断言（无需手动操作）
bash scripts/e2e.sh
# 预期尾部：结论：27/27 项通过 …

# ⑥ 收尾：回到 ③ 的终端按 Ctrl-C（或 pkill -f scripts/dev.sh）
```

> **为什么要用 `scripts/dev.sh` 而不是分步起**：它会把 mock 模型端口通过 `PI_MODEL_BASE_URL` 传给后端、把后端地址通过 `VITE_PROXY_TARGET` 传给前端，并处理端口占用。分步起也可以（见 `README.md` §1），但要自己保证这三个变量对齐。
>
> **为什么前端可能不是 5173**：5173 是本机其它项目的常用端口，脚本检测到占用会自动后移并加 `--strictPort`，**以打印出来的地址为准**（该地址同时写入 `.dev-logs/endpoints.env`）。

### 6.3 验收判据（逐条可勾选）

| # | 判据 | 怎么看 |
|---|---|---|
| ✅1 | 后端健康：`status:"ok"`、`pi.installed:true`、`pi.version:"1.8.0"` | `curl -s http://127.0.0.1:8000/api/health` |
| ✅2 | 技能 2 个启用、MCP 1 个在线 | 同上（`skills.enabled:2`、`mcp.connected:1`）或看左侧状态条 |
| ✅3 | 对话出现**两张**轨迹卡（技能 + MCP） | `/chat` 右侧「调用轨迹」 |
| ✅4 | 「原始事件流」显示 **10 帧** | `/chat` 右侧底部（可展开） |
| ✅5 | 最终回答为「北京当前 21℃，晴。」（温度来自 MCP 返回值） | 消息区 |
| ✅6 | `bash scripts/e2e.sh` 输出 `27/27 项通过` | 终端 |
| ✅7 | 停用 `weather-query` 后重问 → 轨迹**没有**技能卡 | `/skills` 关掉开关 → 回 `/chat` 重发 `/skill:weather-query …` |
| ✅8 | 停用 `mock-weather` 后重问 → 轨迹**没有** MCP 卡 | `/mcp` 关掉开关 → 回 `/chat` 重发 |
| ✅9 | 恢复启用后 MCP 重新显示 `已连接` | `/mcp` 打开开关、`/skills` 打开开关 |

### 6.4 本文档作者的复现记录（2026-12-09 20:42–20:47 +0800）

| 步骤 | 实际执行 | 结果 |
|---|---|---|
| 依赖 | 仓库内 `node_modules` / `frontend/node_modules` / 后端依赖**已存在** | ⚠️ 步骤 ② 的三条安装命令**本次未从零执行**（依赖已在位）；从零安装路径依据 `README.md` 与 `dev.sh` 的预检逻辑，未复测 |
| ③ 启动 | `rm -f .dev-logs/endpoints.env && bash scripts/dev.sh` | **5s** 后写出 `endpoints.env`：后端 `:8000` / 前端 `:5175` / 模型 `:8899` |
| 健康检查 | `curl /api/health` | `status:ok`、`driver:live`、`pi 1.8.0`、`skills 2/0`、`mcp 1/1`、`PI_API_KEY: mo***ey` |
| ⑤ 自动化 | `bash scripts/e2e.sh` | **27/27 通过，13.2s**，日志存 [`docs/e2e/e2e-run-quickstart-verify.log`](e2e/e2e-run-quickstart-verify.log) |
| ④ 浏览器 | 打开 `http://127.0.0.1:5175/chat` → 点「MCP + 技能全链路」 | 轨迹 **2 条**（`技能 weather-query` via=command、`MCP mock-weather.get_weather` 2ms）、**原始事件流 10 帧**、回答「北京当前 21℃，晴。」；截图 [`quickstart-chat-full-chain.png`](e2e/quickstart-chat-full-chain.png) |
| 页面状态 | `/skills`、`/mcp` | `2 启用 / 0 停用`、`1 在线`、`mock-weather：已连接`、Exposure `direct`；截图 `quickstart-skills-page.png` / `quickstart-mcp-page.png` |
| 单测 | `cd backend && python3 -m pytest` | **43 passed, 4.27s** |
| SSE 抓包 | 经 `:5175` 代理 `curl -N POST /api/chat` | 10 帧，顺序与 §4.3 一致；存 [`docs/e2e/sse-quickstart-verify.txt`](e2e/sse-quickstart-verify.txt) |
| 收尾 | 停栈后检查 8000/8899/5175 | 三个端口**全部释放**，无残留 `pi --mode rpc` 进程 |

**判据 7/8/9（页面启停手工验证，2026-12-09 20:51–20:52）**：

| 判据 | 手工操作 | 实测结果 |
|---|---|---|
| 7 停用技能 → 无技能卡 | `/skills` 关 `weather-query` 开关（`aria-checked` 由 `true` 变 `false`）→ 回 `/chat` 发 `/skill:weather-query 北京天气怎么样？` | 轨迹 **1 条**，只有 `MCP mock-weather.get_weather`（3ms），**无技能卡**；回答仍正确「北京当前 21℃，晴。」 |
| 8 停用 MCP → 无 MCP 卡 | 先恢复技能 → `/mcp` 关 `mock-weather` 开关（页面提示「已停用；已应用到会话 s_03AE1661DE」、`0 在线`）→ 回 `/chat` 重发 | 轨迹 **1 条**，只有 `技能 weather-query`（显式 /skill 调用），**无 `mcp_call_*`**；模型如实回答「我已经收到你的问题，但没有可用工具返回数据，请检查技能与 MCP 配置。」（**没有编造温度**） |
| 9 恢复可逆 | `/mcp` 打开开关 → `/skills` 确认 | `已启用；已应用到会话 s_03AE1661DE, s_139D536E53`；状态条 `技能 2 启用 / 0 停用`、`MCP 1／1 在线`、`已连接`、工具 `2 个`、Exposure `direct` |

**结论：本文档 §6.2 的步骤 ③④⑤ 与 §6.3 的 9 条判据全部按文档走通。**

### 6.5 常见失败与定位（按现象查）

| 现象 | 最可能原因 | 定位命令 |
|---|---|---|
| 前端打开了但提示"后端未启动 / 代理连不上" | 后端未起或端口不一致 | `.dev-logs/backend.log` 尾部；`curl :8000/api/health` |
| 有回答但**没有技能卡** | 消息没带 `/skill:<name>` 前缀（Pi 不展开技能） | 手输 `/skill:weather-query …` 再试 |
| 有回答但**没有 MCP 卡** | ① `mcp.json` 缺 `exposure:"direct"`；② `--tools` 缺 `mcp__*`；③ MCP 未 `connected` | `pi --agent-dir runtime/agents/<sid> mcp list --json`；`grep PI_TOOLS backend/.env` |
| 报 `MODEL_UNAVAILABLE` | 模型无 key / 模型不支持 tool calling / baseUrl 错 | `.dev-logs/backend.log`；`/api/health` 的 `model` 与 `driver` |
| 回答被截断 | 客户端没等 `done` | 看事件流最后一帧是否 `done` |
| `unbound variable` | 脚本变量紧贴全角标点 | 改 `${var}`（见 §5.1 坑 10） |
| 端口被占用 | 本机其它项目占 5173/8000 | 用打印出来的真实地址；或 `BACKEND_PORT=8010 FRONTEND_PORT=5200 bash scripts/dev.sh` |

### 6.6 接真实模型（只改一处）

```bash
cp backend/.env.example backend/.env      # 若已有 .env 则直接编辑
# 改这 6 行：
#   PI_DRIVER=live
#   PI_MODEL_PROVIDER=<任意标识，如 deepseek>
#   PI_MODEL_ID=<模型 id，如 deepseek-chat>
#   PI_MODEL_NAME="<展示名>"
#   PI_MODEL_BASE_URL=<OpenAI 兼容端点，如 https://api.deepseek.com/v1>
#   PI_API_KEY=<你的 key>
bash scripts/dev.sh --no-mock-model       # 不再起假模型
curl -s http://127.0.0.1:8000/api/health  # 确认 model 已是真实模型、driver=live
```

⚠️ 三个必须：**必须是 OpenAI 兼容端点**；**模型必须支持 tool calling**；**`PI_DRIVER=live`（不要 `auto`）**，否则真模型不可用时会静默降级 mock，掩盖问题。

---

## 附录 A：Pi 相关命令速查

```bash
# 版本与状态
node_modules/.bin/pi --version
pi mcp list --json                                   # MCP 真实状态（--json 必须紧跟 mcp list）
pi --agent-dir <dir> mcp list --json                 # 指定 agent-dir 查
# 诊断探针（本项目）
python3 backend/tools/probe_live.py --agent-dir runtime/agents/<sid> --prompt "北京天气怎么样？"
python3 backend/tools/probe_live.py --agent-dir runtime/agents/<sid> --commands   # 只看技能是否被 Pi 看见
# ⚠️ probe_live.py 的 --tools 默认是 `read,bash`（不含 mcp__*）；要验证 MCP 链路必须显式：
python3 backend/tools/probe_live.py --agent-dir runtime/agents/<sid> --tools "read,bash,mcp__*"
# 选型回归探针（Pi 升级后必跑）
bash spike/bootstrap.sh && python3 spike/probe_agentdir.py . spike/.agent
```

## 附录 B：错误码 × 事件 × 页面 对照

| 场景 | HTTP | SSE 事件 | 前端呈现 |
|---|---|---|---|
| 会话不存在 | 404 `SESSION_NOT_FOUND` | — | 提示重建会话 |
| 双击发送 | 409 `SESSION_BUSY` | — | 提示"正在执行"，输入解禁 |
| 无 key/模型错 | 502 `MODEL_UNAVAILABLE` | 或 `run_error{code:"MODEL_UNAVAILABLE",retryable:false}` | 配置引导文案 |
| 子进程崩溃 | 503 `PI_UNAVAILABLE` | `run_error{code:"PI_PROTOCOL_ERROR"}` + `done{stopReason:"error"}` | 可重试提示 |
| 用户点停止 | — | `done{stopReason:"aborted"}` | 500ms 内解禁输入 |
| MCP 单次工具失败 | — | `mcp_call_finished{isError:true}` | 红色卡片但**不中断**对话 |

## 附录 C：文件地图（想知道"结论从哪来"时查这里）

| 结论 | 代码/文档位置 |
|---|---|
| 启动命令与工具白名单 | `backend/app/config.py`（`tools` 默认 `read,bash,mcp__*`）、`backend/app/pi/proc.py` |
| 事件映射与两条断言 | `backend/app/pi/translator.py`、`backend/tests/test_translator.py` |
| 会话编排 / 重启 / mock 驱动 | `backend/app/pi/session.py` |
| 技能注册与启停 | `backend/app/services/skills.py`、`backend/builtin_skills/*/SKILL.md` |
| MCP 注册与状态查询 | `backend/app/services/mcp.py`、`runtime/mcp.json`、`backend/mcp_servers/mock_weather_mcp.py` |
| 27 断言用例 | `scripts/e2e_chain.py` |
| 前端 SSE 切帧与轨迹合并 | `frontend/src/api.ts`、`frontend/src/pages/ChatPage.tsx` |
| 契约全文（REST/SSE/页面/风险） | `docs/pi-integration-spec.md` |


