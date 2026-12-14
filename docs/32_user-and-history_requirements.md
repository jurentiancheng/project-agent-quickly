# 需求：用户体系 + 会话历史与详情（工具/智能体调用记录）

状态：**已实现**（2026-12-12，见文末「实现记录」）
日期：2026-12-12
关联代码：`backend/app/services/sessions.py`、`backend/app/pi/session.py`、`backend/app/api/sessions.py`、`frontend/src/pages/ChatPage.tsx`

---

## 1. 现状与差距

| 能力 | 现状 | 证据 |
|---|---|---|
| 用户 | 无。任何人都能创建/查看/删除任意会话 | `api/sessions.py` 无鉴权依赖 |
| 会话持久化 | 仅内存 `dict`；空闲 900s 被 `reap_idle` 关闭，进程重启即全丢 | `services/sessions.py:20,93-106` |
| pi 侧会话 | 启动参数带 `--no-session`，不落盘，恢复不了上下文 | `pi/session.py:206` |
| 消息 | `AgentSession.messages` 内存 list | `pi/session.py:89,451,516` |
| 工具调用记录 | SSE 里有事件，但没有落库；`runtime/logs/<sid>.jsonl` 是 pi 的原始日志，非结构化查询 | `pi/translator.py`、`pi/proc.py` |
| 模型调用记录 | 事件里有 `provider/model/usage/durationMs`，同样只流不存 | demo 日志实测 |
| 前端 | 进 `/chat` 自动建会话，刷新即换新；没有会话列表、没有历史页 | `ChatPage.tsx` `openSession()` |

## 2. 目标与非目标

**目标**
1. 账号密码注册/登录，会话按用户隔离（越权访问返回 404，不泄露存在性）。
2. 会话与消息落库，重启后可查历史；历史会话可继续对话。
3. 每个会话详情能按「轮次（run）」看到：用户输入、最终回答、**工具调用**（技能 / MCP：入参、返回、耗时、成败）、**智能体调用**（provider/model、tokens、耗时、stopReason、错误）。
4. 前端：登录页 + 会话列表 + 历史详情时间轴，复用现有暗色控制台风格。

**非目标（本期不做）**
- 组织/团队/角色权限（管理员看全部会话）
- 会话分享链接、导出 PDF/Markdown
- 多实例部署、外部数据库、SSO

## 3. 数据模型（SQLite 单文件，`runtime/app.db`，WAL）

```sql
users(id TEXT PK, username TEXT UNIQUE, display_name TEXT, pw_salt TEXT, pw_hash TEXT, created_at TEXT)
tokens(token_hash TEXT PK, user_id TEXT, created_at TEXT, expires_at TEXT)      -- 只存 sha256(token)
sessions(id TEXT PK, user_id TEXT, title TEXT, created_at TEXT, updated_at TEXT,
         archived INT DEFAULT 0)                                                 -- 标题取首条消息前 30 字
messages(id INTEGER PK AUTOINCREMENT, session_id TEXT, seq INT, role TEXT, content TEXT, created_at TEXT)
runs(id TEXT PK,                                                                -- = SSE 的 runId
     session_id TEXT, request_id TEXT, started_at TEXT, ended_at TEXT,
     stop_reason TEXT, model_provider TEXT, model_id TEXT,
     input_tokens INT, output_tokens INT, duration_ms INT,
     error_code TEXT, error_message TEXT)
events(id INTEGER PK AUTOINCREMENT, run_id TEXT, seq INT, type TEXT, name TEXT,
       status TEXT, duration_ms INT, payload_json TEXT, created_at TEXT)
```

- `messages`：只存 `user` 与 `assistant` 的完整文本（`text_delta` 不落库，回答结束写一条）。
- `events`：`skill_invoked` / `mcp_call_started` / `mcp_call_finished` / `assistant`（模型调用）/ `run_error` 各一行；`payload_json` 存原始事件体（含 args、结果、structuredContent）。
- 索引：`messages(session_id, seq)`、`events(run_id, seq)`、`sessions(user_id, updated_at DESC)`。

## 4. 后端改动

| 模块 | 改动 |
|---|---|
| `app/db.py`（新） | sqlite3 连接、建表/迁移、轻量 DAO（都是同步短事务，跑在 `anyio.to_thread` 里，避免阻塞事件循环） |
| `app/services/auth.py`（新） | `register / login / logout / resolve_token`；密码 `hashlib.scrypt`（n=2^14,r=8,p=1）+ 随机 salt，`hmac.compare_digest` 校验；token = `secrets.token_urlsafe(32)`，库内存 sha256；TTL 7 天 |
| `app/api/auth.py`（新） | `POST /api/auth/register`、`POST /api/auth/login`、`POST /api/auth/logout`、`GET /api/auth/me` |
| `app/api/deps.py`（新） | `current_user` 依赖（`Authorization: Bearer`，401 `UNAUTHORIZED`） |
| `app/services/history.py`（新） | `RunRecorder`：包在 `stream_prompt` 的异步生成器外面，逐帧写 `events`，结束时补 `runs` 与 `messages`；写库失败只记 warning，不中断对话 |
| `api/sessions.py` | 全部加 `current_user` 依赖 + owner 校验；新增 `GET /sessions/{id}/detail`（会话 + runs + 每 run 的事件摘要）、`GET /sessions/{id}/events?runId=` |
| `services/sessions.py` | 启动时**按需**从 DB 恢复会话（懒加载：列表页只读 DB，点进详情且要续聊时才拉起 pi 进程），用户无活跃进程时用 `--session-id` 恢复上下文（见待确认 Q4） |
| `pi/session.py` | 去掉 `--no-session`，改为 `--session-id <sid>` + `--session-dir runtime/pi-sessions`（可回退为应用层重放） |

## 5. 前端改动

| 页面/组件 | 内容 |
|---|---|
| `/login` | 登录/注册切换卡；成功后 token 存 `localStorage`（或 httpOnly cookie，见 Q8），跳 `/chat` |
| `App.tsx` | 未登录 → 重定向 `/login`；侧栏加用户区（名字 + 退出）；侧栏加「会话历史」入口 |
| `pages/HistoryPage.tsx`（新） | 左侧会话列表（标题、时间、轮次数、token 合计），右侧详情：轮次时间轴 → 用户问题 / 回答（Markdown）/ 工具调用卡（技能、MCP：入参、返回、耗时、状态）/ 模型调用卡（provider·model、tokens、耗时）/ 错误卡 |
| `ChatPage.tsx` | 顶部显示会话标题可编辑；「清空对话」改为「新建会话」，历史会话可一键「继续对话」 |
| `api.ts` | 统一带 token；401 → 跳登录 |

## 6. 迁移与兼容

- 现有内存会话：不迁移（进程内临时数据），重启后自然消失。
- `runtime/logs/*.jsonl`：可选一次性导入脚本（`scripts/import_logs.py`），把历史 pi 日志解析成 `runs/events`，仅用于演示有历史数据。是否要做见 Q6。
- 旧的 `/api/sessions`（无 token）将返回 401 —— 属于破坏性变更，需同步 `scripts/e2e.sh` 与前端。

## 7. 安全

- 密码永不明文；token 只存 hash；`/api/auth/login` 加最小节流（同用户 5 次/分钟）。
- 越权：查询他人会话统一 `404 SESSION_NOT_FOUND`。
- 工具调用入参/返回**原样落库**有风险（可能含 key、路径），要按 Q3 的结论决定是否脱敏（默认：对 `payload_json` 做一次正则脱敏，命中 `sk-*`、`PI_API_KEY` 等替换为 `***`）。
- 延续上次整改：`PI_TOOLS=mcp__*`，模型无 bash，不会主动读 env。

## 8. 测试计划

| 层 | 用例 |
|---|---|
| pytest（新 `tests/test_auth.py`、`tests/test_history.py`） | 注册/重复注册/弱口令、登录/错密码、token 过期、越权读他人会话 404、run 事件落库顺序、录制失败不影响 SSE |
| 回归 | `backend/test`（现有 100+ 断言）、`scripts/e2e.sh`（改成带登录）、`scripts/verify_real_llm.py` |
| 前端 | `typecheck` + `build`；未登录跳转、登录后会话隔离、历史详情事件条数与 SSE 帧数一致、刷新后历史仍在 |
| 手工 | 两账号交叉验证隔离；杀掉后端重启后历史可查、可续聊；窄屏 900px 无横向溢出 |

## 9. 风险与取舍

| 风险 | 说明 | 对策 |
|---|---|---|
| pi 恢复语义 | `--session-id` 在 rpc 模式下的行为未验证（当前统一 `--no-session`） | 先做 30 分钟技术验证；失败则退回应用层历史重放 |
| SQLite 并发写 | 多会话并发写可能 `database is locked` | WAL + `busy_timeout=5000` + 单写锁；demo 量级足够 |
| 落库体积 | 工具返回可能很大 | `payload_json` 截断到 64 KB，超长存摘要 + `truncated: true` |
| 破坏性变更 | 老接口无鉴权 | 同步 e2e/前端，README 记录 |

## 10. 工作量（估）

后端 1.5 天（db/auth/recorder/api/恢复）、前端 1.5 天（登录/历史页/接线）、测试与联调 0.5 天。

---

## 11. 待确认（请回答后我再开工）

1. **用户体系范围**：只要 demo 级账号密码（自助注册）？还是要接你们统一登录/SSO，或需要「管理员看全部会话」的角色？
2. **会话可见性**：严格按用户隔离是否足够？要不要「生成只读分享链接」？
3. **记录粒度**：工具调用的入参/返回**原样全存**（便于排查，但可能含敏感数据/大 payload），还是只存摘要 + 默认脱敏？流式 `text_delta` 要不要也存（体积大，通常不存）？
4. **历史续聊方式**：优先 pi 原生会话恢复（改 `--no-session` → `--session-id`，我先花半小时验证可行性），失败再退回「把历史拼进 prompt」的应用层重放 —— 认可这个优先级吗？
5. **存储选型**：SQLite 单文件（零依赖、随仓库跑）够用吗？还是必须 MySQL/Postgres（那我需要连接信息）。
6. **历史数据**：`runtime/logs/*.jsonl` 里的旧会话要不要用脚本导入成「历史会话」做演示？
7. **前端形态**：历史用「侧栏会话列表 + 右侧详情」还是独立 `/history` 页面（我倾向后者：列表+详情同屏，和现有三栏风格一致）？
8. **token 存储**：`localStorage`（实现简单，XSS 可窃取）还是 httpOnly cookie（更安全，要做 CSRF/同源处理）？demo 场景我建议后者。

---

---

## 12. 实现记录（2026-12-12）

决策（用户已确认）：demo 级账号密码 / 严格按用户隔离 / 只存摘要+脱敏 / 优先 pi 原生恢复 / PostgreSQL（`project` 库，schema `agent_demo`）/ 不迁移旧历史 /「对话」改名「智能体」且左侧会话列表 + 右侧轨迹默认折叠 / token 存 localStorage。

### 落地文件

| 层 | 文件 | 说明 |
|---|---|---|
| 存储 | `backend/app/db.py` | psycopg2 线程池 + 自动建表；全部在 `PG_SCHEMA` 下 |
| 账号 | `backend/app/services/auth.py`、`app/api/auth.py`、`app/api/deps.py` | scrypt 口令、sha256 token、登录节流、`Bearer` 依赖 |
| 历史 | `backend/app/services/history.py` | `RunRecorder` 挂在 SSE 上逐帧落库 + 详情查询 + 脱敏 |
| 会话 | `backend/app/services/sessions.py`、`app/api/sessions.py` | 归属校验（越权=404）、按需从库恢复、`/detail` 聚合接口 |
| pi | `backend/app/pi/session.py` | `--no-session` → `--session-id <sid> --session-dir runtime/pi-sessions` |
| 前端 | `pages/LoginPage.tsx`、`pages/ChatPage.tsx`、`App.tsx`、`api.ts`、`types.ts` | 登录页、三栏智能体页、会话列表、轨迹折叠、token 注入与 401 兜底 |
| 测试 | `backend/tests/test_auth_history.py` | 6 个用例（真实 PG 临时 schema，跑完 drop） |

### 接口

- `POST /api/auth/register`、`POST /api/auth/login`、`GET /api/auth/me`、`POST /api/auth/logout`
- `GET /api/sessions`（数据库为准，合并内存态 `live/status/model`）、`GET /api/sessions/{id}/detail`（messages + runs + events）
- 其余会话/技能/MCP/chat 接口全部要求 `Authorization`（未配 PG_DSN 时退回单机模式）

### 13. 评审整改（OCR 39 条后，按用户批准的 6 项）

| # | 问题 | 修法 |
|---|---|---|
| 1 | `/api/mcp/servers`、`/api/skills` 无鉴权：匿名可写全局配置，stdio `command` = 任意进程执行 | 读要登录，写限管理员（`ADMIN_USERNAMES` 白名单）；单机模式不受影响 |
| 2 | MCP 列表回显明文 `env`/`headers` | 列表与写回响应一律打码成 `***`；PATCH 收到 `***` 视为未修改，不会覆盖真实凭据 |
| 3 | `skill_invoked` 落库抛 `can't adapt type 'dict'`，技能轨迹永远缺 | 从 `{name, description}` 解构；messages / 回答 / error_message 统一过 `redact()`；顺手修纯空白消息标题的 IndexError |
| 4 | `/messages` 恢复后返回空；单机模式 `/detail` 直接 400 | `/messages` 改查 `history.session_messages`（不再顺手拉 pi 进程）；`/detail` 在无库时走内存会话兜底，形状与库模式一致 |
| 5 | 连接池不关 / 错误连接回池 / scrypt 卡事件循环 | lifespan `finally` 调 `db.close()`；异常路径 `putconn(close=True)`；scrypt 进 `anyio.to_thread`；并发注册靠唯一约束映射 `USERNAME_TAKEN`（不再 500） |
| 6 | `App.tsx` 把"health 未知"当"必须登录"，`me()` 任何失败都清 token | 三态（未知/需要/不需要）+ 取消守卫；只有 `UNAUTHORIZED` 才清 token |

新增/变动的约定：

- `ADMIN_USERNAMES=user1,user2`（`.env`，逗号分隔）：全局 MCP / 技能配置的写白名单；留空 = 无人可写（单机模式除外）
- 单机模式（无 `PG_DSN`）：`/api/sessions` 的 `tokens/updatedAt/runCount` 缺省，前端按可选字段渲染
- `scripts/e2e.sh` 自拉栈时自动把 `e2e_admin` 设为管理员；复用已在跑的栈需自己加进 `ADMIN_USERNAMES`，否则脚本会明确报错而不是 8 条假失败

回归用例（`tests/test_auth_history.py`，共 14 项）：全局配置读写权限、凭据打码、技能事件落库、消息脱敏、重启后 `/messages`、并发注册 409、连接池不耗尽。

### 已验证

- `pytest`：原有 64 项 + 新增 6 项全绿
- 真实模型全链路：SSE 24 帧 → `runs` 1 条、`events` 3 条（2×mcp_call 含耗时/返回、1×agent_call 含 tokens 238/51、耗时 4.4s）
- 重启后端后续聊：模型仍记得上一轮暗号（8848），历史消息 2→4、runs 1→2
- 越权：他人 `detail`/`chat` 均 404、列表为空；无 token 401
- 前端：登录/注册、会话列表、刷新后历史回填、轨迹默认折叠可展开、窄屏无横向溢出
- `scripts/e2e.sh` 与 `verify_real_llm.py` 已改为先注册验收账号再跑
