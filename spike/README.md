# spike/ — Pi RPC 接入探针（P0 证据包）

这里是 `docs/pi-integration-spec.md` 所有「实测」结论的复现脚本。**后端开工前先跑一遍**，确认本机 Pi 行为与文档一致；Pi 升级后也靠这套脚本做回归（spec R9）。

环境：Node ≥ 22（实测 v22.22.3）、`@earendil-works/pi-coding-agent@1.8.0`（已在仓库根 `npm install` 装好）、Python 3.11+（实测 3.14）。

## 30 秒复现完整链路

```bash
npm install                                   # 已装可跳过
bash spike/bootstrap.sh                       # 生成 spike/.agent（models.json / mcp.json / skills/）
node_modules/.bin/pi --version                # 期望 1.8.0

# 终端 A：假模型（OpenAI 兼容，第一轮返回 MCP 工具调用，第二轮返回文本）
python3 spike/mock_model.py 8899 mcp__mock_weather__get_weather

# 终端 B：跑一次完整问答
python3 spike/probe_agentdir.py . spike/.agent
```

期望输出（节选自实测）：

```
COMMANDS: ['llama', 'mcp', 'skill:weather-query']
RESPONSE prompt success= True
tool_execution_start mcp__mock_weather__get_weather ...
tool_execution_end   mcp__mock_weather__get_weather isError= False
                     {"details":{"server":"mock-weather","tool":"get_weather"}, ...}
text_delta 北京 / 当前 / 21℃ / ，晴。
agent_settled aborted= False
```

对应 spec §8.5。少任何一行就说明环境漂移了，**不要**继续按 spec 写代码，先修环境。

## 各脚本对应 spec 的哪一条

| 脚本 | 验证什么 | spec 章节 |
|---|---|---|
| `bootstrap.sh` | 用户级 agent-dir 布局（models.json / mcp.json / skills/）可复现 | §2.2 §3.4 §3.5 |
| `probe_rpc.py` | RPC 握手：`get_state` / `get_commands` 的真实响应形状 | §3.2 §8.2 |
| `probe_commands.py` | 项目级 `<repo>/.pi/skills` 需要 `-a` 才加载；`--agent-dir` 用户级不需要 | §3.3 §8.2 |
| `probe_skill_flag.py` | `--skill <path>` 显式加载技能（备选注册路径） | §3.3 |
| `probe_agentdir.py` | 技能发现 + MCP 连接 + 工具调用 + 流式文本 + `agent_settled` 全链路 | §5.4 §8.5 |
| `mock_model.py` | 无真实 key 时的事件链来源（可脚本化：tool_call / 纯文本） | §7.1 §8.5 |
| `mock_mcp_server.py` | 最小 MCP stdio server（`initialize` / `tools/list` / `tools/call`），无第三方依赖 | §3.5 §8.5 |

## 单独查 MCP 连接状态

```bash
node_modules/.bin/pi --agent-dir spike/.agent mcp list --json
```

```json
{"servers":[{"name":"mock-weather","scope":"global","enabled":true,"exposure":"direct",
             "state":"connected","tools":["get_weather"]}],"errors":[],"note":"…"}
```

后端 `McpService` 就读这个输出（spec §4.4 §8.3）。

## 已知坑（都在这套脚本里踩过，别重复踩）

1. **`exposure` 必须显式 `"direct"`**：默认 `codemode` → 模型调工具报 `Tool ... not found`（§8.4）。
2. **工具名归一化**：server 名里的 `-` 变成 `_`，`mock-weather` → `mcp__mock_weather__get_weather` 形式。反解用 `tool_execution_end.result.details.{server,tool}`，不要拼字符串。
3. **`-a` 的位置**：`pi -a mcp list --json` 会把 `mcp list` 当成 prompt；正确写法是 `pi mcp list --json` / `pi mcp add ...`。
4. **项目级 `.pi/` 需要 trust**：本仓库故意不留 `.pi/`，全部走 `spike/.agent`（用户级），避免"配了不生效"。
5. **无 key 时** `prompt` 立刻 `success:false`（`No API key found for the selected model.`），且不发 `agent_start` —— 不是协议故障（§8.6）。
6. `spike/.agent` 是生成物，可随时删掉重建（`bash spike/bootstrap.sh`）。
