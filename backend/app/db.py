"""PostgreSQL 访问层：psycopg2 线程池 + 表结构初始化。

- 全部表在独立 schema（默认 agent_demo）下，不碰 public。
- 同步驱动，统一丢到 anyio 线程池执行，避免阻塞事件循环。
- 短事务：每次调用取一条连接、提交、归还。
"""
from __future__ import annotations

from typing import Any, Literal

import anyio
import psycopg2
import psycopg2.extras
import psycopg2.pool

DDL = """
create table if not exists users (
    id            text primary key,
    username      text unique not null,
    display_name  text not null default '',
    pw_salt       text not null,
    pw_hash       text not null,
    created_at    timestamptz not null default now()
);

create table if not exists tokens (
    token_hash  text primary key,
    user_id     text not null references users(id) on delete cascade,
    created_at  timestamptz not null default now(),
    expires_at  timestamptz not null
);
create index if not exists idx_tokens_user on tokens(user_id);

create table if not exists sessions (
    id             text primary key,
    user_id        text not null references users(id) on delete cascade,
    title          text not null default '新会话',
    created_at     timestamptz not null default now(),
    updated_at     timestamptz not null default now(),
    message_count  int not null default 0
);
create index if not exists idx_sessions_user on sessions(user_id, updated_at desc);

create table if not exists messages (
    id          bigserial primary key,
    session_id  text not null references sessions(id) on delete cascade,
    seq         int not null,
    role        text not null,
    content     text not null,
    created_at  timestamptz not null default now(),
    unique (session_id, seq)
);

create table if not exists runs (
    id              text primary key,
    session_id      text not null references sessions(id) on delete cascade,
    request_id      text,
    started_at      timestamptz not null default now(),
    ended_at        timestamptz,
    stop_reason     text,
    model_provider  text,
    model_id        text,
    input_tokens    int not null default 0,
    output_tokens   int not null default 0,
    duration_ms     int,
    error_code      text,
    error_message   text
);
create index if not exists idx_runs_session on runs(session_id, started_at);

create table if not exists events (
    id           bigserial primary key,
    run_id       text not null references runs(id) on delete cascade,
    seq          int not null,
    type         text not null,
    name         text,
    status       text,
    duration_ms  int,
    payload      jsonb,
    created_at   timestamptz not null default now(),
    unique (run_id, seq)
);
create index if not exists idx_events_run on events(run_id, seq);
"""

Fetch = Literal["all", "one", "none"]


class Database:
    def __init__(self, dsn: str, schema: str = "agent_demo") -> None:
        self.dsn = dsn
        self.schema = schema
        self._pool: psycopg2.pool.ThreadedConnectionPool | None = None

    # ------------------------------------------------------------------ 生命周期
    def _init_sync(self) -> None:
        conn = psycopg2.connect(self.dsn, connect_timeout=8)
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(f"create schema if not exists {self.schema}")
                cur.execute(f"set search_path to {self.schema}")
                cur.execute(DDL)
        finally:
            conn.close()
        self._pool = psycopg2.pool.ThreadedConnectionPool(
            1,
            8,
            self.dsn,
            connect_timeout=8,
            options=f"-c search_path={self.schema},public",
        )

    async def init(self) -> None:
        await anyio.to_thread.run_sync(self._init_sync)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.closeall()
            self._pool = None

    # ---------------------------------------------------------------- 同步底层
    def _run_sync(self, sql: str, params: tuple[Any, ...], fetch: Fetch) -> Any:
        if self._pool is None:
            raise RuntimeError("数据库未初始化")
        conn = self._pool.getconn()
        try:
            conn.autocommit = True
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                if fetch == "all":
                    result: Any = [dict(r) for r in cur.fetchall()]
                elif fetch == "one":
                    row = cur.fetchone()
                    result = dict(row) if row else None
                else:
                    result = cur.rowcount
        except Exception:
            # 连接可能已损坏（PG 重启 / 网络抖动）：不能原样放回池里，否则后续查询一直失败
            self._pool.putconn(conn, close=True)
            raise
        # 注意：不能在 try 里 return——那样 else 不执行，连接永远不还池（会耗尽 8 个连接）
        self._pool.putconn(conn)
        return result

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        return await anyio.to_thread.run_sync(lambda: self._run_sync(sql, params, "none"))

    async def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return await anyio.to_thread.run_sync(lambda: self._run_sync(sql, params, "all"))

    async def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        return await anyio.to_thread.run_sync(lambda: self._run_sync(sql, params, "one"))
