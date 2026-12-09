# 修复报告：真实 LLM 配置被启动脚本覆盖（问答一律打到 mock）

- 任务：`t_2cd4d71f`（修复）｜上游诊断 `t_bf208f8f`｜根因报告 [`docs/diagnosis-mock-llm-bf208f8f.md`](diagnosis-mock-llm-bf208f8f.md)
- 工作区：`/Users/liuxuan/Documents/projects/agent-simple`
- 结论：**真实配置本身一直是对的，是 `scripts/dev.sh` 无条件把 `PI_MODEL_BASE_URL` 注入成 mock 端口，
  而 `backend/scripts/dev.sh` 用「已存在变量不覆盖」加载 `.env`，真实端点被静默丢弃。**
  本次在启动链路、配置解析、驱动选择、事件翻译、可观测性五处做最小改动，并用运行时 A/B 复核。

## 一、改了什么（按链路顺序）

| # | 文件 | 改动 | 为什么 |
|---|---|---|---|
| 1 | `scripts/dev.sh` | 新增 `configured_endpoint()` / `is_local_endpoint()` / `env_file_value()`：**只有配置里没有真实端点时才起 mock 模型并注入 `PI_MODEL_BASE_URL`**；配置了非本机端点则一个变量都不注入，且不再起 mock 模型 | 直接消除根因。旧代码第 110 行无条件给 `MODEL_BASE` 赋值、第 119 行强行 `env PI_MODEL_BASE_URL=...` |
| 2 | `scripts/dev.sh` | 新增显式开关 `--with-mock-model`；就绪横幅的 `model` / 驱动改为读 `/api/health`（后端真实生效值），不再读脚本变量 | 「脚本说的」和「实际打的」必须同源；e2e 要确定性输出时显式选 mock |
| 3 | `scripts/e2e.sh` | 自启动栈时显式传 `--with-mock-model`；启动前 `rm -f endpoints.env` | 联调断言依赖假模型确定性、且不该烧真实 token；顺带修掉「读到上一次残留端口 → Connection refused」的实测坑 |
| 4 | `backend/scripts/dev.sh` | 加载 `.env` 后对 `PI_DRIVER/PI_MODEL_PROVIDER/PI_MODEL_ID/PI_MODEL_BASE_URL` 做**被外部变量覆盖**告警；导出 `PI_CONFIG_ENV_FILE` 标记来源；启动头打印 `PI_MODEL_BASE_URL` | 同一种事故形态（配了 `.env` 却被外层压过）以后必须看得见 |
| 5 | `backend/app/config.py` | 自带极简 dotenv 加载（`load_dotenv()`，默认不覆盖真实 env，`PI_LOAD_DOTENV=0` 可关）；新增 `model_base_url_source`（env/dotenv/default）、`allow_degrade`、`is_mock_endpoint()`、`real_model_configured` | ①直起 uvicorn 以前完全读不到 `.env`，全走代码默认值；②「端点到底是哪来的」要能被查询 |
| 6 | `backend/app/pi/session.py` | `_allow_degrade` 收紧：仅 `PI_ALLOW_DEGRADE=1`，或「auto 且真实模型没配」才允许降级到内置 Mock 驱动；记录 `degrade_reason`；`model_info` / `session_env_preview` 暴露 `baseUrl`、来源、`PI_ALLOW_DEGRADE` | 旧逻辑 `auto` 一律降级 → 真实模型不可用时答「北京当前21℃，晴。」且 `stopReason=stop`，前端完全看不出异常 |
| 7 | `backend/app/pi/translator.py` | `stopReason="error"` 不再丢弃：记 `modelError`，在 `auto_retry_end(success=false)` 或 `agent_settled` 发**恰好一条** `run_error`；`stop_reason` 变 `error`；`map_error_code` 把连接类错误（ECONNREFUSED/ENOTFOUND/connection/timeout）归为 `MODEL_UNAVAILABLE` | 旧行为：连接被拒 → 无 `final_answer`、无 `run_error`，只剩 `done{stopReason:"stop"}`，即「静默空回答」 |
| 8 | `backend/app/api/health.py` | `model` 增加 `baseUrl/baseUrlSource/mockEndpoint/realModelConfigured/allowDegrade`，新增 `effectiveDriver`；不再把「pi 没装」的 live 谎报成 mock | 诊断报告 §6 列的观测缺口：`health` 恰恰藏了出问题的那个字段 |
| 9 | `backend/.env.example` | 新增 `PI_ALLOW_DEGRADE=0` 及注释，修正 `PI_DRIVER=auto` 的语义说明 | 默认值即文档 |
| 10 | `README.md` / `backend/README.md` | 「接真实模型」不再要求 `--no-mock-model`；补 `/api/health` 三行自查法；环境变量表补 `PI_ALLOW_DEGRADE`；坑 6/9 按新语义改写 | 文档要和代码一致（旧文档还把「dev.sh 把 mock 端口传给后端」当卖点） |
| 11 | `backend/tests/test_provider_selection.py` | 新增 17 条回归测试（端点判定/来源、驱动选择、降级策略、`models.json` 一致性、连接失败 → `run_error`、`health` 字段） | 钉住「有真实配置时绝不静默走 mock」 |
| 12 | `backend/tests/conftest.py` | `os.environ.setdefault("PI_LOAD_DOTENV", "0")` | 单测不受本机真实 `.env` 影响 |

`PI_MODEL_PROVIDER/ID/NAME/API_KEY` 的写法、`models.json` 只存 `${PI_API_KEY}` 变量名、SSE 事件契约、
REST 路由与前端字段**完全未变**（向后兼容）。

## 二、修复后的行为矩阵

| 配置 | mock 模型 | 后端生效端点 | 驱动 | 模型不可用时 |
|---|---|---|---|---|
| `backend/.env` 指向真实端点（本次实测） | **不起** | `settings.model_base_url`（来自 `.env`） | `live` | `run_error MODEL_UNAVAILABLE` + `done{error}` |
| 无 `.env` / `.env` 仍是 mock 端点 | 起，注入其端口 | mock 端口 | `live`（->假模型） | auto 可降级（仅此场景） |
| `--with-mock-model` | 强制起 | mock 端口 | `live`（->假模型） | 同上，e2e 用这个 |
| `--no-mock-model` + 无真实端点 | 不起 | 代码默认值 | `live` | 启动即打 `⚠` 提示，问答 `run_error` |
| `PI_DRIVER=mock` | 不起 | — | 内置 Mock 驱动 | — |
| `PI_ALLOW_DEGRADE=1` + 真实端点 | 不起 | 真实端点 | `live`，spawn 失败降级 | 会话 `degradedFrom=live` + `degradeReason` |

## 三、实测证据（本机，真实 key）

### 3.1 主路径：走 `scripts/dev.sh`（旧代码必打偏的那条路径）

```
→ 配置里已有真实模型端点，跳过 mock 模型：https://api.babelark.ai/v1
driver            = live          effectiveDriver   = live
model.baseUrl     = https://api.babelark.ai/v1
model.baseUrlSource = dotenv      # 来自 backend/.env，不是被谁注入的
model.mockEndpoint  = False       model.realModelConfigured = True

runtime/agents/<sid>/models.json:
provider = babelark | baseUrl = https://api.babelark.ai/v1 | apiKey = ${PI_API_KEY}

POST /api/chat「只回复两个字：收到」
→ text_delta "收到" → final_answer text="收到" usage={input:1426, output:2}
→ done stopReason="stop"
mock 模型日志 mtime 未变（本轮根本没起 mock 服务）
```

对照诊断报告 §3.3：同一条命令在修复前 `models.json baseUrl=http://127.0.0.1:8898/v1`、mock 服务收到请求。

### 3.2 失败路径：端点不可达时不再「静默空回答」

```
PI_MODEL_BASE_URL=http://no-such-host.invalid/v1 bash scripts/dev.sh --no-frontend
→ model.baseUrl=http://no-such-host.invalid/v1 source=env mockEndpoint=False

event: run_error
data: {"seq":3,"code":"MODEL_UNAVAILABLE","message":"Connection error.: getaddrinfo ENOTFOUND no-such-host.invalid","retryable":true}
event: done
data: {"seq":4,"stopReason":"error","messageCount":1}
```

修复前同样场景只有 `done{stopReason:"stop"}`（诊断报告 §4 实验 D），前端显示成一次正常但空的回合。

### 3.3 向后兼容：显式 mock + 全链路联调

```
bash scripts/e2e.sh --backend-only
→ 后端驱动：live（model http://127.0.0.1:8899/v1  ← env）
→ 结论：27/27 项通过，用时 4.1s
PASS ✅ 技能调用与 MCP 调用均真实发生，启停操作确实影响问答链路
```

（`e2e_chain.py` 顺带修了一处：用 `model.mockEndpoint` 而不是 provider 名来决定要不要做「答案含 22」
强断言 —— 以前「provider=babelark 但指向假模型」会跳过该断言。）

backend 启动头也如实打出了新的告警：

```
⚠ PI_MODEL_BASE_URL 被外部环境变量覆盖：生效=http://127.0.0.1:8899/v1（.env 里是 https://api.babelark.ai/v1）
```

## 四、测试

| 套件 | 结果 |
|---|---|
| `python3 -m pytest -q`（backend，43 条老用例） | 43 passed（无改动即通过，向后兼容） |
| 同上 + 新增 `test_provider_selection.py`（17 条） | **60 passed** |
| 新增用例在修复前代码（`8e23e36` 基线 worktree）上 | **17/17 失败**（其中 `test_auto_with_real_config_never_degrades_to_mock`、`test_model_connect_error_surfaces_as_run_error` 是纯行为差异） |
| `bash scripts/e2e.sh --backend-only` | 27/27 通过，exit 0 |
| `bash -n scripts/dev.sh backend/scripts/dev.sh scripts/e2e.sh` | 通过（macOS 自带 bash 3.2，脚本里未用 `${var,,}` 等 4.x 语法） |

## 五、没做 / 留给下游

- 本文只做「修复 + 单测」；真机端到端复核与更完整的回归用例由下游卡 `t_6586a2b4` 承接。
- `mock_model_server.py` 仍接受任意 model 名（所以「provider=babelark 却答出 mock 话术」以前不会报错）；
  现在靠 `health.model.mockEndpoint` + `--with-mock-model` 显式化来消除歧义，没有改假模型服务本身。
- 仓库此前**不是 git 仓库**（有 `.gitignore` 但没有 `.git`）。本次先 `git init` 并提交基线
  `8e23e36`（修复前状态，便于 `git diff` 复核与回滚），再提交修复。
