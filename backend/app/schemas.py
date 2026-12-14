"""请求体 schema（响应体手工拼 dict，字段更贴近规范 §4 的示例）。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    displayName: str | None = None


class LoginRequest(BaseModel):
    username: str
    password: str


class SessionCreateRequest(BaseModel):
    title: str | None = None
    clientId: str | None = None


class ChatRequest(BaseModel):
    sessionId: str
    message: str = Field(min_length=1)
    requestId: str | None = None


class SkillFileInput(BaseModel):
    path: str
    content: str = ""


class SkillCreateRequest(BaseModel):
    name: str
    description: str
    body: str = ""
    files: list[SkillFileInput] = Field(default_factory=list)


class SkillPatchRequest(BaseModel):
    enabled: bool


class McpServerCreateRequest(BaseModel):
    name: str
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    description: str | None = None
    # 前端传了也不采信，后端强制 direct（规范 M1 / 风险 R2）；PATCH 才允许改
    exposure: str | None = None
    enabled: bool = True


class McpServerPatchRequest(BaseModel):
    enabled: bool | None = None
    exposure: str | None = None
    description: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    headers: dict[str, str] | None = None


class ReconnectRequest(BaseModel):
    sessionId: str | None = None


class AnyPayload(BaseModel):
    """占位：允许空 body 的 PATCH/DELETE 端点使用。"""

    model_config = {"extra": "allow"}

    payload: dict[str, Any] | None = None
