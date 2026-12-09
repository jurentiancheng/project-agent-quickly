# 复核报告：真实 LLM 端到端验收 + 回归测试（t_6586a2b4）

- 任务：`t_6586a2b4`｜上游修复 `t_2cd4d71f`（commit `53acada`）｜根因诊断 `t_bf208f8f`
- 工作区：`/Users/liuxuan/Documents/projects/agent-simple`
- 结论：**修复后走 `scripts/dev.sh`（真实配置）时，问答确实由真实模型处理，mock 模型未启动、0 参与；
  新增的 4 条回归测试在修复后全绿，在修复前基线（`8e23e36`）上 3 条失败（其中 1 条是"真实配置 + pi 不可用却返回 mock 会话"的纯行为差异）。**

## 一、本轮新增交付

| # | 文件 | 作用 |
|---|---|---|
| 1 | `scripts/verify_real_llm.py` | 脚本化端到端验收：起 `scripts/dev.sh --no-frontend`（真配置），22 项检查覆盖启动横幅 / `health` / `backend.log` / `models.json` / SSE 回包 / mock 痕迹；报告落 `.dev-logs/verify_real_llm.report.json` |
| 2 | `backend/tests/test_real_llm_routing.py` | 4 条回归：①配置端点→`models.json`→模型子进程→SSE 的完整路由（假 pi 真子进程、真 RPC 协议、回显它读到的 baseUrl）②真实配置 + pi 不可用必须 503 而非 mock 会话 ③直起 uvicorn 也读 `backend/.env` ④显式 `PI_DRIVER=mock` 确定性保留 |
| 3 | `README.md` | 快速开始补 `python3 scripts/verify_real_llm.py` 一节 + 目录树 |
| 4 | `docs/verify-6586a2b4/` | 本次两组实测报告与 dev.sh 日志（修复后 / 修复前基线） |

## 二、真实模型实测（修复后，本机真实 key）

命令：`python3 scripts/verify_real_llm.py`（**22/22 通过，exit 0**；报告 [`report-fixed.json`](verify-6586a2b4/report-fixed.json)）

```
期望端点    https://api.babelark.ai/v1
PASS ✅ 启动横幅声明跳过 mock 模型   [→ 配置里已有真实模型端点，跳过 mock 模型：https://api.babelark.ai/v1]
PASS ✅ 本次没有启动 mock 模型进程
PASS ✅ health.driver = live / effectiveDriver = live
PASS ✅ health.model.baseUrl = 真实端点   [https://api.babelark.ai/v1 (source=dotenv)]
PASS ✅ 端点是本机/mock = False / realModelConfigured = True
PASS ✅ backend.log 里生效端点 = 真实端点   [模型端点 PI_MODEL_BASE_URL=https://api.babelark.ai/v1]
PASS ✅ 会话 driver = live、未被标成 degraded
PASS ✅ models.json baseUrl = 真实端点   [babelark.baseUrl=https://api.babelark.ai/v1]
PASS ✅ models.json 只存 ${VAR} 不落明文 key   [${PI_API_KEY}]
PASS ✅ SSE 有 final_answer   [session_ready,run_started,text_delta,final_answer,done]
PASS ✅ 回答非空 / 不是 mock 假话术   [收到]
PASS ✅ usage 表明真实模型计费（output>0）   [{"input": 1429, "output": 2, "totalTokens": 1431}]
PASS ✅ 没有 run_error；done.stopReason = stop
PASS ✅ mock 模型日志未被写入（mtime 不变）；本次没有新增 mock 端口监听
```

判据说明（为什么这组检查能证明"真的走真实模型"）：

- **端点链路可追溯**：`.env` → `Settings.model_base_url`（`source=dotenv`）→ `<agent-dir>/models.json`（pi 唯一端点来源）→ `backend.log` 打印的生效端点，四处一致且均为真实端点；
- **真实模型计费**：`usage.input=1429 / output=2`，mock 驱动与 mock 模型的 usage 是固定假值（`412/9` 或 `0/0`）；
- **mock 0 参与的三重否证**：启动横幅声明跳过 mock、mock 模型日志 mtime 未变、8899–8909 无新增监听。

## 三、同一脚本在修复前基线（`8e23e36`）上的对照

命令：`python3 scripts/verify_real_llm.py --repo /tmp/agentsimple-prefix --expected-endpoint https://api.babelark.ai/v1`
（worktree 里没有 `.env`，故用 `--expected-endpoint` 显式给出期望端点；修复前 `dev.sh` 无条件注入 mock 端点，bug 照样复现）

**10/22 通过，12 项失败**（报告 [`report-prefix-baseline.json`](verify-6586a2b4/report-prefix-baseline.json)），关键失败项：

```
FAIL ❌ 启动横幅声明跳过 mock 模型   [无此行]                       # 修复前没有这个判断
FAIL ❌ models.json baseUrl = 真实端点  [mock.baseUrl=http://127.0.0.1:8899/v1]
FAIL ❌ health.model.baseUrl / mockEndpoint / realModelConfigured  [None]   # 修复前 health 不暴露这些字段
FAIL ❌ usage 表明真实模型计费（output>0）  [{"input": 0, "output": 0, "totalTokens": 0}]
FAIL ❌ mock 模型日志未被写入（mtime 不变）  [before=None after=1796823549766274857]
FAIL ❌ 本次没有新增 mock 端口监听  [before=[] after=[8899]]
  模型回答：我已经收到你的问题，但没有可用工具返回数据，请检查技能与 MCP 配置。   # mock 模型的固定话术
```

即：修复前同一份"真实端点"配置，请求被路由到本地 mock 模型（mock 端口起来了、日志被写、回答是假话术）。

## 四、回归测试：修复后全绿 / 修复前 3 条失败

```
修复后 backend/：python3 -m pytest tests/test_real_llm_routing.py  →  4 passed
修复前 worktree（8e23e36）同一文件：                                  →  3 failed, 1 passed
```

| 用例 | 修复前结果 | 修复前失败点（实测输出） |
|---|---|---|
| `test_chat_routes_to_configured_real_endpoint` | FAILED | `KeyError: 'effectiveDriver'`（health 不暴露生效驱动，端点无法对账） |
| `test_no_mock_fallback_when_real_config_present` | **FAILED（纯行为差异）** | `assert 201 == 503`，返回体 `"driver":"mock"`、`"degradedFrom":"live"` —— 真实配置 + pi 不可用却给了 mock 会话 |
| `test_env_file_is_loaded_without_dev_script` | **FAILED（纯行为差异）** | `assert 'http://127.0.0.1:8899/v1' == 'https://api.babelark.ai/v1'`（直起 uvicorn 完全读不到 `.env`） |
| `test_explicit_mock_driver_still_works` | PASSED | 向后兼容守卫（显式 mock 行为两边一致） |

第 1 条的失败形态是"契约字段缺失"，第 2、3 条是**行为**不同；三者都不会在修复后代码上误报。

## 五、测试与联调回归

| 套件 | 结果 |
|---|---|
| `python3 -m pytest`（backend 全量） | **64 passed**（原 60 + 本轮 4） |
| `bash scripts/e2e.sh`（mock 栈，技能 + MCP 全链路） | **27/27 通过**，exit 0 |
| `python3 scripts/verify_real_llm.py`（真实模型） | **22/22 通过**，exit 0 |
| 同一脚本在 `8e23e36` 基线 | 10/22，12 项失败（见 §3） |
| `python3 -m py_compile scripts/verify_real_llm.py` | 通过 |

进程清理：本轮起的 dev.sh / 后端 / pi 子进程 / mock 均已回收（收尾时 `pgrep`、`lsof -iTCP:8899` 均为空），`.dev-logs/` 恢复为最新一次运行状态。

## 六、复现与边界

```bash
# 真实模型验收（约 15s，消耗 1 次短问答 ≈ 1430 input tokens）
python3 scripts/verify_real_llm.py
python3 scripts/verify_real_llm.py --skip-chat     # 只验路由，不烧 token

# 路由回归
cd backend && python3 -m pytest tests/test_real_llm_routing.py -v

# 与修复前基线对照（需要 node_modules；worktree 里没有 .env，用 --expected-endpoint）
git worktree add /tmp/agentsimple-prefix 8e23e36
ln -s "$PWD/node_modules" /tmp/agentsimple-prefix/node_modules
python3 scripts/verify_real_llm.py --repo /tmp/agentsimple-prefix \
  --expected-endpoint https://api.babelark.ai/v1
```

边界与已知限制：

- `verify_real_llm.py` 的第 5 组（真实问答）依赖外网与有效 key；无网/欠费会以失败项形式暴露（`usage.output=0` 或 `run_error`），不会伪装成通过。
- "mock 未参与"的判据是「启动横幅 + mock 日志 mtime + 8899–8909 端口增量」三项否证；若外部已有一个与本任务无关的 mock 常驻，端口集合会取前后差集，不会误判。
- 本轮没有改产品代码（只新增验证脚本、测试、文档），`scripts/dev.sh` / `backend/` 的修复保持 `53acada` 原样。
