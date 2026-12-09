# 根因报告：Q&A 请求为什么打到了 Mock LLM

- 任务：`t_bf208f8f`（诊断，不改行为）
- 工作区：`/Users/liuxuan/Documents/projects/agent-simple`
- 结论时间：2026-12-09 21:20 CST
- 结论一句话：**`.env` 里的真实配置没错，key 也是真的、能连通；是启动脚本 `scripts/dev.sh` 在拉起后端时用环境变量把 `PI_MODEL_BASE_URL` 硬覆盖成了 mock 模型端口。** 因为 `backend/scripts/dev.sh` 加载 `.env` 时用的是"已存在变量不覆盖"策略，被覆盖后的值生效、`.env` 里的真实端点被静默丢弃。

## 一、判定表

| # | 现象层 | 是否有问题 | 证据强度 |
|---|---|---|---|
| 1 | `scripts/dev.sh` 无条件注入 `PI_MODEL_BASE_URL=127.0.0.1:<mock端口>` | ⚠️ **主因** | 已用 A/B 实验证明 |
| 2 | `--no-mock-model`（文档宣称的"用真实模型"入口）仍然注入 mock 端口 | ⚠️ 严重 | 已实测：`ECONNREFUSED 127.0.0.1:8899` |
| 3 | `PI_DRIVER=auto` 在 pi spawn 失败时静默降级为内置 Mock 驱动 | ⚠️ 隐患（`.env.example` 默认就是 auto） | 已实测：问 `1+1` 答"北京当前21℃，晴。" |
| 4 | 不经 `backend/scripts/dev.sh` 直接起 uvicorn → 完全无 dotenv 加载，全走代码默认值（mock/mock-model/8899） | ⚠️ 隐患 | 代码确认（app 层不读 .env） |
| 5 | `stopReason:"error"` 被 translator 丢弃，模型连接失败表现为"空回答 + stopReason:stop" | ⚠️ 观测缺口（放大前 3 项） | 已实测 |

真实 key / provider / model id 都是正确的：`PI_MODEL_PROVIDER=babelark`、`PI_MODEL_ID=deepseek-v4-1-flash-261017`、`PI_API_KEY` 为真实 key（`sk***eh`），**只有 baseUrl 被打偏**。

## 二、单条问答的完整链路（controller → LLM client）

```
POST /api/chat                       backend/app/api/chat.py:28-52
  └ SessionRegistry.get()            backend/app/services/sessions.py:55
  └ session.reserve_run()            backend/app/pi/session.py:117-125
  └ AgentSession.stream_prompt()     backend/app/pi/session.py:323-367
      ├ 发 session_ready / run_started
      └ self.mode == "live" ? _run_live : _run_mock     session.py:355-357  ← 驱动分叉点
           └ PiProcess.send({type:"prompt"})            session.py:396-398
                └ pi --mode rpc --provider babelark --model deepseek-...   session.py:186-201
                     └ 读 <agent-dir>/models.json 的 providers.<provider>.baseUrl
                          ← 该文件由 _write_models_json() 用 settings.model_base_url 生成
                            session.py:160-184
```

关键点：**`pi` 子进程的 baseUrl 不来自命令行，只来自 `<agent-dir>/models.json`**；而这个文件是后端用 `settings.model_base_url` 现写的。所以 `settings.model_base_url` 一旦偏了，provider 名、model 名、API key 全对也没用——请求会打到那个 baseUrl 上。

`settings.model_base_url` 的来源优先级（实测生效）：

```
scripts/dev.sh 显式 env 注入  >  backend/.env  >  .env.example  >  config.py 内置默认值
   ↑ 永远赢（第 119 行）              ↑ only_unset=1，见第 25 行 → 被跳过
```

## 三、主因定位（含行号）

### 3.1 覆盖点：`scripts/dev.sh`

| 行 | 代码 | 说明 |
|---|---|---|
| 20 | `WITH_MOCK_MODEL=1` | 默认就起 mock 模型 |
| 110 | `MODEL_BASE="http://127.0.0.1:${MODEL_PORT}/v1"` | **无条件**赋值，不在 if 里 |
| 111-113 | `if [[ "$WITH_MOCK_MODEL" == "1" ]]; then ... MODEL_BASE=...` | 只在起 mock 时重算，但 110 行已经赋过值 |
| **119** | `start "后端" "backend.log" env PORT="$BACKEND_PORT" PI_MODEL_BASE_URL="$MODEL_BASE" bash backend/scripts/dev.sh` | **覆盖点：把 mock 端口作为环境变量硬塞给后端** |

### 3.2 为什么 `.env` 里的真实端点没生效：`backend/scripts/dev.sh`

| 行 | 代码 | 说明 |
|---|---|---|
| 25 | `if [[ "$only_unset" == "1" ]] && printenv "$key" >/dev/null 2>&1; then continue; fi` | 变量已存在（被 dev.sh 注入）→ 跳过 `.env` 里的同名项 |
| 40 | `load_env_file .env 1` | `.env` 以 only_unset=1 加载 |

> 讽刺点：`backend/README.md:254` 专门记录过"以前用 0 会无条件覆盖，改成 only_unset=1"这个修复；但外层 `scripts/dev.sh` 的注入又把这条修复反向抵消了。`docs/pi-validation-report.md:822` 甚至把"它会把 mock 模型端口通过 PI_MODEL_BASE_URL 传给后端"当成卖点写进了文档。

### 3.3 生成物直接对账

同一时刻、同一份 `.env`，只改启动方式：

| 启动方式 | `<agent-dir>/models.json` 的 `baseUrl` | 实际请求去向 |
|---|---|---|
| `bash scripts/dev.sh` | `http://127.0.0.1:8898/v1` | mock 模型（`backend/tools/mock_model_server.py`） |
| `bash backend/scripts/dev.sh`（直起） | `https://api.babelark.ai/v1` | 真实模型，回答"收到" |

两份 `models.json` 的 provider / model id / apiKey 完全相同，**只有 baseUrl 不同**——这就是本次问题的全部差异。

## 四、复现步骤（已实测，可原样重跑）

### 实验 A：走 `scripts/dev.sh` → 打到 mock

```bash
# 1) 起栈（自动挑端口；这里固定端口便于对账）
cd /Users/liuxuan/Documents/projects/agent-simple
BACKEND_PORT=8011 MODEL_PORT=8898 bash scripts/dev.sh --no-frontend
# 输出自己就写了：✅ Demo 已就绪    后端驱动：live（model http://127.0.0.1:8898/v1）

# 2) 看健康检查：provider/key 全是真的
curl -s http://127.0.0.1:8011/api/health
# {"status":"ok","driver":"live","model":{"provider":"babelark","id":"deepseek-v4-1-flash-261017"},
#  "env":{"PI_API_KEY":"sk***eh", ...}}      ← 注意：health 不返回 baseUrl，所以看不出问题

# 3) 建会话，看 pi 真正读的 models.json
SID=$(curl -s -X POST http://127.0.0.1:8011/api/sessions -H 'Content-Type: application/json' \
      -d '{"title":"repro"}' | python3 -c 'import json,sys;print(json.load(sys.stdin)["sessionId"])')
cat runtime/agents/$SID/models.json
# "babelark": { "baseUrl": "http://127.0.0.1:8898/v1",   ← 打偏的证据
#               "apiKey": "${PI_API_KEY}", "models":[{"id":"deepseek-v4-1-flash-261017",...}] }

# 4) 发问答，并在 mock 服务日志里抓到它
curl -sN -X POST http://127.0.0.1:8011/api/chat -H 'Content-Type: application/json' \
  -d "{\"sessionId\":\"$SID\",\"message\":\"REPRO-bf208f8f\"}"
grep REPRO-bf208f8f .dev-logs/mock_model.log
# [mock-model] req: tools=4 [...] | user='REPRO-bf208f8f' | tool_outputs=0   ← 请求进了 mock
```

### 实验 B（对照组）：直起后端 → 打到真实模型

```bash
env -u PI_MODEL_BASE_URL PORT=8022 bash backend/scripts/dev.sh
# models.json → "baseUrl": "https://api.babelark.ai/v1"
# POST /api/chat "只回复两个字：收到"
# → final_answer text="收到", usage={"input":1436,"output":3,"totalTokens":1439}
# → .dev-logs/mock_model.log 行数不变（0 次命中）    ← 真实 key 完全可用
```

**结论：真实凭据、provider、模型名、网络全都正常。唯一变量是 `PI_MODEL_BASE_URL`。**

### 实验 C：`PI_DRIVER=auto` 静默降级（兜底路径）

```bash
env PI_DRIVER=auto PI_BIN=/nonexistent/pi PORT=8033 bash backend/scripts/dev.sh
curl -s http://127.0.0.1:8033/api/health
# {"status":"degraded","driver":"mock","pi":{"installed":false}}
# 建会话：status=degraded, driver=mock, degradedFrom=live, model 仍显示 babelark/deepseek-...
# 问 "1+1 等于几？" → final_answer text="北京当前21℃，晴。"  stopReason="stop"
```

即：模型压根没参与，返回的是 `session.py:25` 写死的 `MOCK_TEXT`；`stopReason` 依然是 `stop`，**前端不报错、看不出异常，只是答非所问**。而 `.env.example:3` 的默认值就是 `PI_DRIVER=auto`。

### 实验 D：`--no-mock-model` 也仍然被打偏（最容易被踩）

```bash
BACKEND_PORT=8044 MODEL_PORT=8899 bash scripts/dev.sh --no-frontend --no-mock-model
# 输出：✅ Demo 已就绪  后端驱动：live（model http://127.0.0.1:8899/v1）  ← 但它并没有起 mock 服务
# models.json → baseUrl = "http://127.0.0.1:8899/v1"，而 8899 无人监听
```

问答结果是**静默失败**：

```json
event: session_ready  {... "driver":"live"}
event: run_started    {"seq":2,"runId":"run_d025f20d"}
event: done           {"seq":3,"stopReason":"stop","messageCount":1}     ← 没有 final_answer，也没有 run_error
```

pi 侧 JSONL（`runtime/logs/s_00F75A3E09.jsonl`）里才有真相：

```json
{"type":"turn_end","message":{"role":"assistant","content":[],"provider":"babelark",
 "model":"deepseek-v4-1-flash-261017","stopReason":"error",
 "errorMessage":"Connection error.: connect ECONNREFUSED 127.0.0.1:8899"}}
{"type":"auto_retry_end","success":false,"attempt":3,
 "finalError":"Connection error.: connect ECONNREFUSED 127.0.0.1:8899"}
```

（provider 是 `babelark`、model 是 `deepseek-...`，却在连 `127.0.0.1:8899` —— 一眼可见 baseUrl 被打偏。）

## 五、触发 mock 的精确条件

按影响面排序，满足任一条即走 mock：

| 路径 | 精确条件 | 代码位置 |
|---|---|---|
| **A. 主因：baseUrl 被覆盖** | 用 `bash scripts/dev.sh` 起后端（默认行为）→ 环境变量 `PI_MODEL_BASE_URL=http://127.0.0.1:${MODEL_PORT}/v1` 存在 → `.env` 的 `PI_MODEL_BASE_URL` 被跳过 → `settings.model_base_url` = mock 端点 | `scripts/dev.sh:110,119` + `backend/scripts/dev.sh:25,40` → `config.py:145` |
| B. 同上但更糟 | 加 `--no-mock-model`：仍然注入同一 URL，且 mock 服务没起 → 连接被拒、静默空回答 | `scripts/dev.sh:110`（无条件赋值） |
| C. 内置 Mock 驱动 | `PI_DRIVER=auto`（`.env.example` 默认）且 `pi` spawn 失败（缺 pi、`PI_BIN` 错、超时）→ `mode="mock"`, `degradedFrom="live"`，返回写死话术 | `session.py:135-148`、`157-158`、`25` |
| D. 完全无配置 | 不经 `backend/scripts/dev.sh` 起进程（Docker/systemd/IDE 直跑 uvicorn）→ app 层不加载 `.env`（全仓无 `python-dotenv` 引用，`requirements.txt` 也没有）→ 全走 `config.py` 默认值：`mock` / `mock-model` / `127.0.0.1:8899` / `mock-key` | `config.py:66,71-80,145,150-158` |
| E. 显式 mock | `PI_DRIVER=mock` | `sessions.py:24-26` |

补充：`_allow_degrade` 只在 `driver == "auto"` 时为真（`session.py:156-158`），所以 `PI_DRIVER=live` 时 spawn 失败会抛 `PI_UNAVAILABLE`（这段是对的，不背锅）。

## 六、为什么这个问题很难被肉眼发现（观测缺口）

1. **`/api/health` 不暴露 baseUrl**：`session_env_preview()` 只回 `PI_DRIVER / PI_MODEL_PROVIDER / PI_MODEL_ID / PI_API_KEY / PI_RUNTIME_DIR / PI_BIN / PI_TOOLS`（`session.py:515-527`）。provider 显示 `babelark`、key 显示 `sk***eh`，看起来"配置全对"，恰恰把出问题的那个字段藏了。
2. **`model_info` 只回 provider + id**（`session.py:100-107`），前端状态条同样看不到 baseUrl。
3. **`stopReason:"error"` 被静默吞掉**：`translator.py:188-223` 里 `stop` / `length` / `maxTokens` / `None` / `aborted` 都有分支，`error` 直接落到 `return []`，于是"模型连不上"最终表现为 `done{stopReason:"stop"}`，前端显示成一次正常但空/错答案的回合。
4. mock 服务不校验 model 名（`backend/tools/mock_model_server.py` 对任何 model 都回 200），所以"provider=babelark 却答出 mock 话术"不会报错，只会答非所问。

## 七、给修复任务（`t_2cd4d71f`）的落点建议

> 本次任务只做诊断，未改动任何行为。以下为建议，供修复卡决策。

1. `scripts/dev.sh:110-119`：把 `PI_MODEL_BASE_URL` 改为**仅当用户没配真实端点时才注入**（例如 `: "${PI_MODEL_BASE_URL:=...}"` 只在未设置时赋值，且注入前先 `load .env` 判断）；`--no-mock-model` 时不要注入任何 baseUrl。
2. `config.py` 增加 `model_base_url_source`（env/.env/default）并在 `/api/health` 暴露**脱敏后的 baseUrl + 来源**，让"配置对不上"立刻可见。
3. `translator.py`：把 `stopReason == "error"` 映射成 `run_error`（`MODEL_UNAVAILABLE` / `PI_PROTOCOL_ERROR`），不要再静默成 `stop`。
4. `session.py` 的 `auto` 降级：至少要求显式开关（如 `PI_ALLOW_DEGRADE=1`）才允许降级，否则返回 `PI_UNAVAILABLE`——避免"答非所问但看着成功"。
5. `.env.example` 默认值不要用 `auto`，或改成 `live` + 明确注释。
6. 回归测试：断言 `models.json` 的 `baseUrl` 与 `settings.model_base_url` 一致；断言 `--no-mock-model` 时 baseUrl 不含 `127.0.0.1`。

## 八、证据文件索引

| 文件 | 内容 |
|---|---|
| `docs/diag-bf208f8f/A-mock_model.log` | 实验 A：mock 服务真实收到问答请求的日志（含 marker 行） |
| `docs/diag-bf208f8f/A-backend.log` | 实验 A：后端启动头，`PI_DRIVER=live PI_MODEL=babelark/deepseek-...` |
| `docs/diag-bf208f8f/{A,B,C,D}-devsh-console.log` | 四个实验的启动台输出（就绪行里直接打印了被覆盖的 model 地址） |
| `.dev-logs/` | 原样恢复为诊断前的日志（我用 `.dev-logs.repro-bf208f8f/` 保留了本次复现产物） |

> 说明：诊断期间启动的临时进程（8011/8022/8033/8044、mock 8898）已全部停止，未做任何代码改动。
