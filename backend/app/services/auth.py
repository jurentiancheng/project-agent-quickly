"""账号体系：注册 / 登录 / token 校验。

- 口令：hashlib.scrypt(n=2^14, r=8, p=1) + 每用户 16 字节随机盐；校验用 compare_digest。
- token：secrets.token_urlsafe(32) 只回给客户端一次，库里只存 sha256。
- 登录节流：同用户名 5 次/分钟（进程内计数，够 demo 用）。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
from typing import Any

import anyio
import psycopg2.errors

from ..db import Database
from ..errors import ApiError

TOKEN_TTL_SEC = 7 * 24 * 3600
MIN_PASSWORD_LEN = 6
_LOGIN_WINDOW_SEC = 60
_LOGIN_MAX_ATTEMPTS = 5


def _hash_password(password: str, salt_hex: str) -> str:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=bytes.fromhex(salt_hex),
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    ).hex()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthService:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._attempts: dict[str, list[float]] = {}

    # -------------------------------------------------------------------- 节流
    def _check_rate(self, username: str) -> None:
        now = time.monotonic()
        hits = [t for t in self._attempts.get(username, []) if now - t < _LOGIN_WINDOW_SEC]
        if len(hits) >= _LOGIN_MAX_ATTEMPTS:
            raise ApiError("RATE_LIMITED", "登录尝试过于频繁，请一分钟后再试")
        hits.append(now)
        self._attempts[username] = hits

    # -------------------------------------------------------------------- 注册
    async def register(self, username: str, password: str, display_name: str = "") -> dict[str, Any]:
        username = username.strip().lower()
        if not username or len(username) > 32:
            raise ApiError("BAD_REQUEST", "用户名需为 1-32 个字符")
        if len(password) < MIN_PASSWORD_LEN:
            raise ApiError("WEAK_PASSWORD", f"密码至少 {MIN_PASSWORD_LEN} 位")
        exists = await self.db.fetchone("select id from users where username = %s", (username,))
        if exists:
            raise ApiError("USERNAME_TAKEN", "用户名已被占用")
        salt = secrets.token_hex(16)
        user_id = f"u_{uuid.uuid4().hex[:12]}"
        # scrypt 是 CPU/内存密集的，丢线程池，别卡事件循环
        digest = await anyio.to_thread.run_sync(_hash_password, password, salt)
        try:
            await self.db.execute(
                "insert into users (id, username, display_name, pw_salt, pw_hash) values (%s, %s, %s, %s, %s)",
                (user_id, username, display_name.strip() or username, salt, digest),
            )
        except psycopg2.errors.UniqueViolation:
            # 并发注册同一用户名：上面的 exists 预检查不是原子的，靠唯一约束兜底
            raise ApiError("USERNAME_TAKEN", "用户名已被占用") from None
        return await self.issue_token(user_id)

    # -------------------------------------------------------------------- 登录
    async def login(self, username: str, password: str) -> dict[str, Any]:
        username = username.strip().lower()
        self._check_rate(username)
        row = await self.db.fetchone(
            "select id, username, display_name, pw_salt, pw_hash from users where username = %s",
            (username,),
        )
        # 用户不存在也走一次 hash，避免时序差暴露账号是否存在
        salt = row["pw_salt"] if row else secrets.token_hex(16)
        digest = await anyio.to_thread.run_sync(_hash_password, password, salt)
        if not row or not hmac.compare_digest(digest, row["pw_hash"]):
            raise ApiError("INVALID_CREDENTIALS", "用户名或密码错误")
        self._attempts.pop(username, None)
        return await self.issue_token(row["id"])

    # -------------------------------------------------------------------- token
    async def issue_token(self, user_id: str) -> dict[str, Any]:
        user = await self.db.fetchone(
            "select id, username, display_name, created_at from users where id = %s", (user_id,)
        )
        if not user:
            raise ApiError("UNAUTHORIZED", "用户不存在")
        token = secrets.token_urlsafe(32)
        await self.db.execute(
            "insert into tokens (token_hash, user_id, expires_at) values (%s, %s, now() + interval '%s seconds')",
            (_hash_token(token), user_id, TOKEN_TTL_SEC),
        )
        return {"token": token, "user": _public_user(user), "expiresInSec": TOKEN_TTL_SEC}

    async def resolve(self, token: str) -> dict[str, Any]:
        if not token:
            raise ApiError("UNAUTHORIZED", "缺少访问令牌")
        row = await self.db.fetchone(
            """select u.id, u.username, u.display_name, u.created_at
                 from tokens t join users u on u.id = t.user_id
                where t.token_hash = %s and t.expires_at > now()""",
            (_hash_token(token),),
        )
        if not row:
            raise ApiError("UNAUTHORIZED", "令牌无效或已过期")
        return _public_user(row)

    async def logout(self, token: str) -> None:
        if token:
            await self.db.execute("delete from tokens where token_hash = %s", (_hash_token(token),))


def _public_user(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "username": row["username"],
        "displayName": row.get("display_name") or row["username"],
        "createdAt": row.get("created_at").isoformat() if row.get("created_at") else None,
    }
