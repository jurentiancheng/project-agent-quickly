"""统一错误体：{"error": {"code","message","retryable"}}（规范 §4）。"""
from __future__ import annotations

from typing import Any

# code -> (HTTP 状态码, 是否可重试)
ERROR_CODES: dict[str, tuple[int, bool]] = {
    "SESSION_NOT_FOUND": (404, False),
    "SESSION_BUSY": (409, True),
    "SKILL_INVALID": (400, False),
    "SKILL_EXISTS": (409, False),
    "SKILL_NOT_FOUND": (404, False),
    "MCP_INVALID": (400, False),
    "MCP_NOT_FOUND": (404, False),
    "PI_UNAVAILABLE": (503, True),
    "MODEL_UNAVAILABLE": (502, True),
    "PI_PROTOCOL_ERROR": (502, True),
    "UNAUTHORIZED": (401, False),
    "INVALID_CREDENTIALS": (401, False),
    "USERNAME_TAKEN": (409, False),
    "WEAK_PASSWORD": (400, False),
    "RATE_LIMITED": (429, True),
    "AUTH_DISABLED": (503, False),
    "FORBIDDEN": (403, False),
    "BAD_REQUEST": (400, False),
    "INTERNAL_ERROR": (500, True),
}


class ApiError(Exception):
    """业务异常，由全局 handler 渲染成规范 §4 的错误体。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        retryable: bool | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        default_status, default_retryable = ERROR_CODES.get(code, (500, True))
        self.code = code
        self.message = message
        self.status = status if status is not None else default_status
        self.retryable = retryable if retryable is not None else default_retryable
        self.details = details or {}
        super().__init__(message)

    def body(self) -> dict[str, Any]:
        err: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.details:
            err["details"] = self.details
        return {"error": err}


def error_body(code: str, message: str, retryable: bool = False) -> dict[str, Any]:
    """SSE run_error 事件复用同一形状（不带 HTTP 语义）。"""
    return {"code": code, "message": message, "retryable": retryable}
