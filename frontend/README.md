# 前端（React + Vite）— Pi 智能体基座 Demo

对话页 + 技能管理页 + MCP 管理页，严格按 [`docs/pi-integration-spec.md`](../docs/pi-integration-spec.md)
的接口契约（§4 REST / §5 SSE / §6 页面字段）实现。

## 快速启动

```bash
cd frontend
npm install

cp .env.example .env        # 默认 VITE_PROXY_TARGET=http://127.0.0.1:8000
npm run dev                 # → http://127.0.0.1:5173
```

三个页面：

| 路由 | 说明 |
|---|---|
| `/chat` | 对话：发送 → 展示 `text_delta` 流式文本 + 右侧技能/MCP 调用轨迹 + 原始事件流 |
| `/skills` | 技能列表、启停 Switch、注册弹层、删除 |
| `/mcp` | MCP Server 列表、连接状态、工具 fullName、启停/重连/删除、注册弹层 |

## 后端地址配置（环境变量）

| 变量 | 默认 | 作用 |
|---|---|---|
| `VITE_PROXY_TARGET` | `http://127.0.0.1:8000` | dev server 把 `/api` 反代到此地址（浏览器侧无跨域问题，SSE 也不被缓冲） |
| `VITE_API_BASE` | 空 | 非空时直接请求该绝对地址，不走代理（用于前后端分离部署） |
| `VITE_PORT` | `5173` | dev server 端口（被占用时 vite 会自动换端口，或用 `--port`） |

> 注意：`VITE_*` 变量在**构建时**注入，改了要重启 dev server。

## 没有后端时怎么验（Mock 后端）

仓库自带一个零依赖 Mock 后端，事件序列照抄规范 §5.3，用于前端独立联调：

```bash
# 终端 A
npm run mock                          # 监听 127.0.0.1:8000，/api/* 全套端点 + SSE

# 终端 B
npm run dev
```

Mock 的确定性行为：消息含「技能/天气」→ 发 `skill_invoked`；含「mcp/天气/工具」→ 发
`mcp_call_started` + `mcp_call_finished`（37ms、`get_weather`）；然后 4 段以上 `text_delta` → `final_answer` → `done`。

端口被占用时：`PORT=8010 npm run mock`，并 `VITE_PROXY_TARGET=http://127.0.0.1:8010 npm run dev`。

## 目录

```
frontend/
├── .env.example
├── index.html
├── vite.config.ts          # /api 反代 + 环境变量
├── mock/server.mjs         # 零依赖 Mock 后端（仅前端联调用，非生产）
└── src/
    ├── api.ts              # REST + SSE 客户端（POST fetch 手工切帧，§5.5）
    ├── format.ts           # 时间/截断/错误码引导文案
    ├── types.ts            # 与 §4/§5 一一对应的契约类型
    ├── App.tsx             # 侧边导航 + 健康检查轮询
    ├── components/ui.tsx   # Badge/Toggle/Modal/Field/Notice/Spinner（原生实现，无 UI 库）
    └── pages/
        ├── ChatPage.tsx    # 会话条 + 消息流 + 调用轨迹 + 原始事件流 + 输入区
        ├── SkillsPage.tsx  # 技能表格 + 启停 + 注册弹层
        └── McpPage.tsx     # MCP 表格 + 状态徽标 + 启停/重连 + 注册弹层
```

## 与契约对应的实现要点

| 规范条目 | 实现位置 | 说明 |
|---|---|---|
| §5.5 不能用 `EventSource` | `api.ts:streamChat` | `POST /api/chat` + `ReadableStream` 手工按 `\n\n` 切帧，跳 `: ping` 心跳，`TextDecoder` 流式解码 |
| §5.1 `seq` 去重 | `ChatPage:handleEvent` | 每个请求内 `Set<seq>` 去重，重复帧直接丢弃 |
| §5.2 事件清单 | `ChatPage:switch(event)` | `session_ready / run_started / text_delta / thinking_delta / skill_invoked / mcp_call_started / mcp_call_finished / final_answer / run_error / done` |
| §6.1 轨迹按 `callId` 合并 | `ChatPage` trace 更新 | 同一个 `callId` 只渲染一张卡，`finished` 后原地改状态（running→ok/error），带上 `durationMs` |
| §6.1 `isError` 高亮不中断 | 轨迹卡样式 | `mcp_call_finished.isError=true` 红色左边框 + 错误输出默认展开，对话继续 |
| §6.1 abort 后 500ms 内解禁 | `ChatPage:stop` / `finally` | `AbortController.abort()` 后立刻置 `streaming=false`，不等后端 |
| §6.1 中文 IME | `ChatPage` 输入框 | `onKeyDown` 里 `e.nativeEvent.isComposing` 守卫，拼音上屏不会误发 |
| §5.5 严格模式守卫 | `ChatPage` `bootRef` | `useRef` 守卫，dev 下不会建出两个会话 |
| §4 错误码 | `format.ts:errorHint` + 各页 Notice | `SESSION_BUSY / SESSION_NOT_FOUND / MODEL_UNAVAILABLE / PI_UNAVAILABLE / SKILL_INVALID / SKILL_EXISTS / MCP_INVALID / MCP_NOT_FOUND` 各有独立文案 |
| §6.2 技能 name 正则 | `SkillsPage` | 前端与后端一致：`^[a-z0-9]+(?:-[a-z0-9]+)*$`、≤64；description ≤1024 |
| §6.3 注册后必须再拉 GET | `McpPage:submit` | 注册后 600ms / 2000ms 各刷新一次，拿真实 `state`（连接是异步的） |
| §3.5 `exposure` | `McpPage` 徽标 + 注册说明 | 前端只展示、不改（后端强制写 `direct`） |

## 校验与构建

```bash
npm run typecheck    # tsc --noEmit（strict + noUnusedLocals）
npm run build        # tsc --noEmit && vite build → dist/
npm run preview      # 预览生产构建
```

## 联调时已发现并修复的问题

| # | 现象 | 结论 |
|---|---|---|
| 1 | 窄屏（<1100px）消息区被压成 `0px`，消息完全不可见 | `.chat-grid` 的 `grid-template-rows: minmax(0,1fr) auto` 在窄屏把 `auto` 行的轨迹卡先分完高度，`1fr` 行塌成 0。改为窄屏单列流式布局（`grid-template-rows:none` + 消息卡固定 `62vh`），并让页面可滚动 |
| 2 | 后端未启动时提示 "Internal Server Error" | dev 代理连不上后端会返回 500 纯文本，前端原来直接透出。改为识别「非 JSON 错误响应」并给出「后端未启动 / 代理连不上」的可操作文案（`api.ts:toApiError`） |
| 3 | 示例问题「MCP + 技能全链路」只出 MCP 卡、没有技能卡 | 文案里没有 `/skill:<name>` 前缀，Pi 不会展开技能，`skill_invoked` 无从推导。示例改为 `/skill:weather-query …`、`/skill:calculator …`（`ChatPage.tsx:SUGGESTIONS`） |

## 已知限制

- 未实现 `Last-Event-ID` 断线续传（规范 §5.5 明确 Demo 不做），中断后提示重试。
- 已与真实 Python 后端完成端到端联调（2026-12-09）：一键 `bash scripts/dev.sh` 起栈，
  `bash scripts/e2e.sh` 跑 27 项断言（经本前端 dev server 代理，即浏览器真实链路）；
  验收截图与抓包见仓库根 `docs/e2e/`，联调问题清单见根 `README.md` §3。
- 未引入 UI 组件库（AntD 等），表格/开关/弹层为原生实现，样式见 `src/styles.css`。
