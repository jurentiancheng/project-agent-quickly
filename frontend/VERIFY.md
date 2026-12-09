# 前端自测记录（真实执行，2026-12-09）

环境：macOS 26.3.1 / Node v22.22.3 / npm 10.9.8 / Vite 5.4.21 / React 18。
后端：本目录 `mock/server.mjs`（零依赖 Mock，事件序列照抄 `docs/pi-integration-spec.md` §5.3）。
真实后端尚未就绪（`t_2778a101` 并行开发中），端到端联调见 `t_255280fa`。

## 1. 安装 / 类型检查 / 构建

```
$ npm install --no-audit --no-fund        # ok，41 个包目录
$ npm run typecheck                       # tsc --noEmit（strict + noUnusedLocals）→ 无输出 = 通过
$ npm run build                           # tsc --noEmit && vite build
vite v5.4.21 building for production...
✓ 40 modules transformed.
dist/index.html                   0.40 kB │ gzip:  0.30 kB
dist/assets/index-Cg75DE8u.css   11.70 kB │ gzip:  3.13 kB
dist/assets/index-_iC2R6Dn.js   200.65 kB │ gzip: 65.50 kB
✓ built in 451ms
```

## 2. 启动方式（npm scripts 验证）

```
$ PORT=8020 npm run mock      → [mock] Pi 基座 Mock 后端已启动：http://127.0.0.1:8020/api/health
$ npm run dev -- --port 5201  → VITE v5.4.21 ready in 120 ms / Local: http://127.0.0.1:5201/
  GET /                     → 200
  GET /chat                 → 200（SPA 回退）
  GET /api/health(经代理)     → {"status":"degraded","driver":"mock",...}
```

## 3. SSE 链路（`curl -N` 经 vite 代理，验证不被缓冲）

`POST /api/chat` 返回 16 帧，顺序与 §5.3 一致：

```
session_ready(seq1) → run_started(2) → skill_invoked(3, weather-query, via=read)
→ mcp_call_started(4, call_mock_1, mock-weather.get_weather, args={city:北京})
→ mcp_call_finished(5, isError=false, durationMs=37, outputText=...)
→ text_delta(6..14) → final_answer(15) → done(16, stopReason=stop)
```

## 4. 页面走查（Chromium，1440×900 与 900×700 两种视口）

| 检查项 | 结果 |
|---|---|
| `/chat` 会话自动创建（严格模式不双建） | ✅ 每次刷新只建 1 个会话，header 显示 `s_mock0001 / ready / 技能 1 / MCP 在线 1` |
| 流式文本 | ✅ 中途读取 `.messages` 得到半句「北京当前 21℃，晴。数据来自 mock-weather M」，随后补全 |
| 技能 / MCP 轨迹 | ✅ 轨迹区 2 条：`技能 weather-query` + `MCP mock-weather.get_weather（37ms，含入参/返回结果/structuredContent 折叠面板）` |
| 原始事件流 | ✅ `原始事件流（16 帧）`，seq 连续无重复 |
| 纯对话（无技能/MCP 事件） | ✅ 轨迹 0 条、事件 12 帧、回答正常渲染 |
| 「停止」中断 | ✅ 流中按钮变「停止」且输入禁用；点击后 400ms 内恢复「发送」、输入解禁、已收到文本保留 |
| `409 SESSION_BUSY` 提示 | ✅ 注入真实 409 响应后显示「运行错误 SESSION_BUSY / 会话正在执行，请稍候或先中断 / 该会话正在执行上一轮…」，输入自动解禁 |
| 后端不可用 | ✅ 显示「HTTP 500 Internal Server Error —— 后端未返回 JSON，通常是后端未启动或 dev 代理连不上 /api」+ 可操作引导；侧边栏「后端未连通」；点重试可恢复 |
| `/skills` 启停 | ✅ 点 calculator 开关 → 行变「已启用」，提示「已应用到会话 s_mock0001, …」 |
| `/skills` 注册 | ✅ 弹层填 `calculator-plus` 提交 → 列表 3 行、新行出现、提示「已注册技能 calculator-plus（默认启用）」；name 正则/description 长度校验实时生效（不合规时提交按钮禁用） |
| `/skills` 文件展开 | ✅ `2 个` → 展开显示 `SKILL.md`、`scripts/get.sh` |
| `/mcp` 列表与状态 | ✅ `mock-weather 已连接 / direct / 1 个工具`、`docs-http 已停用 / direct` |
| `/mcp` 工具 fullName | ✅ 展开显示 `get_weather · mcp__mock_weather__get_weather` |
| `/mcp` 启停 | ✅ docs-http 打开 → 状态变「已连接」+ 会话应用提示 |
| `/mcp` 重连 | ✅ 提示「已触发重连（后端重启会话），状态即将刷新」，1.2s 后仍为「已连接」（轮询生效） |
| `/mcp` 注册 | ✅ 注册 `demo-calc`（stdio）→ 先生成 connecting，600ms/2000ms 两次 GET 后行状态为「已连接」 |
| 运行时错误 | ✅ 注入 `error` / `unhandledrejection` 采集器后跑完整流程，`window.__errs = []` |

## 5. 自测中发现并修复的真实缺陷

1. **窄屏消息区高度塌成 0**：`@media (max-width:1100px)` 下 `.chat-grid` 为
   `grid-template-rows: minmax(0,1fr) auto`，`auto` 行的轨迹卡先吃掉全部高度，消息卡被压到
   `offsetHeight=2`，消息完全不可见（DOM 里 `gridTemplateRows` 实测为 `0px 273.109px`）。
   修复：窄屏改为单列流式布局（`grid-template-rows:none` + 消息卡 `62vh`）+ 页面可滚动。
   复测：900×700 下 `messages-card 434px / messages 317px / trace-card 327px`。
2. **后端不可达时提示不可用**：dev 代理连不上后端会返回 500 纯文本，原实现直接透出
   `Internal Server Error`。修复：`api.ts:toApiError` 识别「非 JSON 错误响应」并给出可操作文案；
   `format.ts:errorHint` 补 `HTTP_5xx / HTTP_4xx` 分支。

## 6. 复现命令

```bash
cd frontend
npm install
npm run mock &                 # 终端 A（8000）
npm run dev                    # 终端 B（5173）
# 打开 http://127.0.0.1:5173/chat ，输入「北京天气怎么样？请用技能和 MCP 工具查询」
```
