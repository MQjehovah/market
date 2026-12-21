"""codegraph 工具的市场侧转发（按用户身份 OBO）。

链路：Agent/IDE → 市场 MCP 连接器 `codegraph` → 市场 `/api/runtime/code/*`
→ （SSO→RAG 换票）→ RAG `/api/code/tools/*`。

为什么让连接器只认市场而不是直连 RAG：连接器装在本机时，内核已经托管
`${MARKET_URL}` / `${MARKET_TOKEN}`（见 agent `kernel/mcp-env.ts`），用户不必再
为代码图谱单独存一份会过期的 RAG 令牌；身份、可见域与审计都收敛在服务端。

边界（与 `call_rag_search` 同口径）：
- fail-closed：拿不到用户令牌就返回结构化 ``unauthorized``，绝不回落到共享令牌；
- 不改写 RAG 的响应信封：成功与失败都原样透出，Agent 只认一套结构；
- 错误文案里不出现令牌（回显前做一次剔除）；
- 每次调用写一条 OBO 审计，``target=rag:/api/code/tools/<tool>``。
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Mapping

import httpx

from app.models import User
from app.services import rag_auth
from app.services.rag_auth import USER_TOKEN_HINT, rag_audience, rag_base_url

logger = logging.getLogger("market.code_graph")

CALL_TIMEOUT = 30.0
# RAG 的 code.read 权限由 RAG 自己判；这里只负责把 403 原样透出，不再重复实现。
FORWARDED_STATUS = (400, 401, 403, 404, 422)
MAX_MESSAGE = 300


@dataclass(frozen=True)
class CodeTool:
    """一个 RAG 工具的路由信息。字段名与 RAG 契约保持一致，不做二次改名。"""

    method: str
    path: str
    path_keys: tuple[str, ...] = ()
    query_keys: tuple[str, ...] = ()
    body_keys: tuple[str, ...] = ()


CODE_TOOLS: dict[str, CodeTool] = {
    "repos": CodeTool("GET", "/api/code/tools/repos"),
    "repo_status": CodeTool(
        "GET", "/api/code/tools/repos/{repo_id}", path_keys=("repo_id",)
    ),
    "search": CodeTool(
        "POST", "/api/code/tools/search", body_keys=("query", "repo", "limit")
    ),
    "symbol": CodeTool(
        "GET", "/api/code/tools/symbol", query_keys=("name", "repo", "limit")
    ),
    "neighbors": CodeTool(
        "GET",
        "/api/code/tools/neighbors",
        query_keys=("symbol", "repo", "kinds", "direction", "depth", "limit"),
    ),
    "impact": CodeTool(
        "GET", "/api/code/tools/impact", query_keys=("paths", "repo", "depth", "limit")
    ),
    "context": CodeTool(
        "POST", "/api/code/tools/context", body_keys=("symbols", "repo", "budget_tokens")
    ),
}


@dataclass(frozen=True)
class CodeToolResult:
    status_code: int
    body: dict[str, Any]


def rag_not_configured_message() -> str:
    return "未配置代码图谱（设置 MARKET_RAG_URL 后可查询仓库代码图）"


def default_act_as() -> str:
    """默认的 OBO 客户端标识：`agent:tool` 形态，RAG 审计按它区分调用方。"""
    return (os.environ.get("MARKET_CODEGRAPH_ACT_AS") or "market-codegraph").strip()


def _error_body(error_code: str, message: str) -> dict[str, Any]:
    """与 RAG 契约同形状的错误信封（items/truncated 也补齐）。"""
    return {
        "ok": False,
        "error_code": error_code,
        "message": message,
        "items": [],
        "truncated": False,
    }


def _redact(text: str, token: str) -> str:
    if not text:
        return ""
    if token:
        text = text.replace(token, "***")
    return text[:MAX_MESSAGE]


def _clean_params(tool: CodeTool, params: Mapping[str, Any] | None) -> dict[str, Any]:
    """只保留该工具声明的键，并丢掉空值（避免把 ``repo=""`` 当过滤条件发下去）。"""
    raw = dict(params or {})
    allowed = set(tool.path_keys) | set(tool.query_keys) | set(tool.body_keys)
    out: dict[str, Any] = {}
    for key in allowed:
        value = raw.get(key)
        if value is None or value == "" or value == []:
            continue
        out[key] = value
    return out


def _normalize_body(payload: Any) -> dict[str, Any]:
    """RAG 契约永远是信封；防御性地把非信封响应也包成信封。"""
    if isinstance(payload, dict) and "ok" in payload:
        return payload
    if isinstance(payload, list):
        return {"ok": True, "error_code": None, "truncated": False, "items": payload}
    if isinstance(payload, dict):
        return {"ok": True, "error_code": None, "truncated": False, **payload}
    return {"ok": True, "error_code": None, "truncated": False, "items": []}


def _hit_count(body: Mapping[str, Any]) -> int:
    for key in ("items",):
        value = body.get(key)
        if isinstance(value, list):
            return len(value)
    for key in ("symbol", "nodes"):
        value = body.get(key)
        if isinstance(value, list):
            return len(value)
    return 0


def _audit_query(tool: str, params: Mapping[str, Any]) -> str:
    """审计只留能定位问题的少量参数，不落整篇内容。"""
    keep = {k: v for k, v in params.items() if k in ("query", "name", "symbol", "repo", "repo_id", "paths")}
    if isinstance(keep.get("paths"), str):
        keep["paths"] = keep["paths"][:200]
    if not keep:
        return ""
    import json

    try:
        return json.dumps({"tool": tool, **keep}, ensure_ascii=False, default=str)[:500]
    except (TypeError, ValueError):
        return ""


async def _audit(
    user: User | None,
    *,
    tool: str,
    params: Mapping[str, Any],
    ok: bool,
    status_code: int,
    duration_ms: int,
    token_source: str = "",
    force_retry: bool = False,
    hit_count: int = 0,
    error: str = "",
    conversation_id: str = "",
    execution_id: str = "",
) -> None:
    """审计是旁路：写失败只记日志，绝不影响调用结果。"""
    from app.services import obo_audit
    from app.services.request_auth import get_request_auth_kind

    try:
        await obo_audit.record_obo_call(
            user=user,
            source="market",
            auth_kind=get_request_auth_kind() or "",
            token_source=token_source,
            audience=rag_audience(),
            target=f"rag:/api/code/tools/{tool}",
            method="POST",
            query=_audit_query(tool, params),
            ok=ok,
            status_code=status_code,
            duration_ms=duration_ms,
            hit_count=hit_count,
            force_retry=force_retry,
            error=error,
            conversation_id=conversation_id,
            execution_id=execution_id,
        )
    except Exception:  # noqa: BLE001
        logger.warning("写入 codegraph OBO 审计失败 tool=%s", tool, exc_info=True)


async def call_code_tool(
    user: User | None,
    tool: str,
    *,
    params: Mapping[str, Any] | None = None,
    act_as: str = "",
    conversation_id: str = "",
    execution_id: str = "",
) -> CodeToolResult:
    """以调用者身份调 RAG 的一个 codegraph 工具，返回（状态码, 信封）。"""
    spec = CODE_TOOLS.get(tool)
    if spec is None:
        return CodeToolResult(
            404, _error_body("unknown_tool", f"未知的代码图谱工具：{tool}")
        )

    started = time.monotonic()
    clean = _clean_params(spec, params)

    def _duration() -> int:
        return int((time.monotonic() - started) * 1000)

    base = rag_base_url()
    if not base:
        message = rag_not_configured_message()
        await _audit(
            user, tool=tool, params=clean, ok=False, status_code=0,
            duration_ms=_duration(), error=message,
            conversation_id=conversation_id, execution_id=execution_id,
        )
        return CodeToolResult(503, _error_body("not_configured", message))

    resolved = rag_auth.resolve_rag_user_token(user)
    if resolved.error or not resolved.token:
        message = resolved.error or USER_TOKEN_HINT
        await _audit(
            user, tool=tool, params=clean, ok=False, status_code=401,
            duration_ms=_duration(), token_source=resolved.token_source, error=message,
            conversation_id=conversation_id, execution_id=execution_id,
        )
        return CodeToolResult(401, _error_body("unauthorized", message))

    path = spec.path
    for key in spec.path_keys:
        path = path.replace("{" + key + "}", str(clean.get(key, "")))
    query = {k: clean[k] for k in spec.query_keys if k in clean}
    body = {k: clean[k] for k in spec.body_keys if k in clean}

    client_tag = (act_as or default_act_as()).strip()[:160]
    headers = {
        "Authorization": f"Bearer {resolved.token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Act-As": client_tag,
    }

    token_source = resolved.token_source
    force_retry = False

    async def _send(token: str) -> httpx.Response:
        async with httpx.AsyncClient(timeout=CALL_TIMEOUT) as client:
            return await client.request(
                spec.method,
                f"{base}{path}",
                params=query or None,
                json=body if spec.method != "GET" else None,
                headers={**headers, "Authorization": f"Bearer {token}"},
            )

    try:
        resp = await _send(resolved.token)
        if resp.status_code == 401:
            # 令牌可能刚好过期：强换一次再试（与 call_rag_search 一致）。
            force_retry = True
            resolved2 = rag_auth.resolve_rag_user_token(user, force=True)
            token_source = resolved2.token_source or token_source
            if resolved2.error or not resolved2.token:
                message = resolved2.error or USER_TOKEN_HINT
                await _audit(
                    user, tool=tool, params=clean, ok=False, status_code=401,
                    duration_ms=_duration(), token_source=token_source,
                    force_retry=True, error=message,
                    conversation_id=conversation_id, execution_id=execution_id,
                )
                return CodeToolResult(401, _error_body("unauthorized", message))
            resp = await _send(resolved2.token)
    except httpx.HTTPError as exc:
        message = _redact(f"代码图谱服务不可达：{exc}", resolved.token)
        await _audit(
            user, tool=tool, params=clean, ok=False, status_code=0,
            duration_ms=_duration(), token_source=token_source,
            force_retry=force_retry, error=message,
            conversation_id=conversation_id, execution_id=execution_id,
        )
        return CodeToolResult(502, _error_body("upstream_unavailable", message))

    duration = _duration()
    try:
        payload = resp.json()
    except ValueError:
        payload = None

    if resp.status_code >= 400:
        body_ = _normalize_body(payload) if payload is not None else None
        if body_ is not None and body_.get("ok") is False:
            # RAG 已经给了契约信封：原样透出，只做令牌剔除。
            body_ = dict(body_)
            body_["message"] = _redact(str(body_.get("message") or ""), resolved.token)
        else:
            body_ = _error_body(
                "upstream_error",
                _redact(f"代码图谱服务返回 {resp.status_code}: {resp.text}", resolved.token),
            )
        status_code = resp.status_code if resp.status_code in FORWARDED_STATUS else 502
        await _audit(
            user, tool=tool, params=clean, ok=False, status_code=resp.status_code,
            duration_ms=duration, token_source=token_source, force_retry=force_retry,
            error=str(body_.get("error_code") or ""),
            conversation_id=conversation_id, execution_id=execution_id,
        )
        return CodeToolResult(status_code, body_)

    envelope = _normalize_body(payload)
    await _audit(
        user, tool=tool, params=clean, ok=bool(envelope.get("ok", True)),
        status_code=resp.status_code, duration_ms=duration,
        token_source=token_source, force_retry=force_retry,
        hit_count=_hit_count(envelope),
        conversation_id=conversation_id, execution_id=execution_id,
    )
    return CodeToolResult(resp.status_code, envelope)
