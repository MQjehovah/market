"""当前请求 Bearer 的协程内上下文（供工作流知识检索等下游 OBO 使用）。"""

from __future__ import annotations

import contextvars

_bearer: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_bearer", default=None
)
_kind: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_auth_kind", default=None
)


def set_request_auth(token: str | None, kind: str | None = None) -> None:
    """写入当前请求的原始 Bearer 与鉴权种类（jwt / sso / service_token）。"""
    _bearer.set((token or "").strip() or None)
    _kind.set((kind or "").strip() or None)


def get_request_bearer() -> str | None:
    return _bearer.get()


def get_request_auth_kind() -> str | None:
    return _kind.get()
