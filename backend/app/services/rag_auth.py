"""按调用者身份取 RAG Bearer（与 agent knowledge_search 同口径：用户 token，fail-closed）。

优先用当前请求的 SSO Bearer 做 RFC 8693 交换到 ``MARKET_RAG_AUDIENCE``（默认 gateway）；
否则用登录时托管的 id_token/refresh_token 交换。不再使用共享 ``MARKET_RAG_TOKEN``。
每次 ``call_rag_search`` 落 OBO 审计（不含 token）。
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

from app.core import sso_auth
from app.models import User
from app.services.request_auth import get_request_auth_kind, get_request_bearer
from app.services.secret_vault import decrypt_value, encrypt_value

logger = logging.getLogger("market.rag_auth")

USER_TOKEN_HINT = "请先用企业统一登录完成身份授权后再检索知识库。"
RAG_NOT_CONFIGURED = "未配置知识库（设置 MARKET_RAG_URL 后可检索）"
_REFRESH_MARGIN_SECONDS = 120.0


@dataclass(frozen=True)
class RagTokenResult:
    """resolve_rag_user_token 结果；token_source 供 OBO 审计。"""

    token: str | None
    error: str | None
    token_source: str = "none"
    # request_exchange | hosted_id | none | service_rejected


def rag_base_url() -> str:
    return (os.environ.get("MARKET_RAG_URL") or "").strip().rstrip("/")


def rag_audience() -> str:
    return (os.environ.get("MARKET_RAG_AUDIENCE") or "gateway").strip() or "gateway"


def store_sso_tokens(user: User, *, id_token: str = "", refresh_token: str = "") -> None:
    """登录回调托管 SSO token（Fernet），供后续换 RAG 受众令牌。"""
    if id_token:
        user.sso_id_token_ciphertext = encrypt_value(id_token.strip())
    if refresh_token:
        user.sso_refresh_ciphertext = encrypt_value(refresh_token.strip())


def clear_sso_tokens(user: User) -> None:
    user.sso_id_token_ciphertext = ""
    user.sso_refresh_ciphertext = ""


def _decrypt_field(cipher: str) -> str:
    raw = (cipher or "").strip()
    if not raw:
        return ""
    try:
        return decrypt_value(raw).strip()
    except Exception:  # noqa: BLE001
        return ""


def _exchange(subject: str, *, as_id_token: bool) -> str:
    return sso_auth.exchange_token(
        subject,
        rag_audience(),
        subject_token_type=(
            sso_auth.TOKEN_TYPE_ID if as_id_token else sso_auth.TOKEN_TYPE_ACCESS
        ),
    )


def _refresh_hosted(user: User, refresh: str) -> str:
    """用 refresh 换新 id_token 并回写 user；失败清空托管。返回新 id 或空串。"""
    try:
        payload = sso_auth.refresh_token_grant(refresh)
    except sso_auth.SsoAuthError as exc:
        logger.info("托管 SSO refresh 失败: %s", exc)
        clear_sso_tokens(user)
        return ""
    new_id = str(payload.get("id_token") or "").strip()
    new_rt = str(payload.get("refresh_token") or "").strip() or refresh
    if not new_id:
        clear_sso_tokens(user)
        return ""
    store_sso_tokens(user, id_token=new_id, refresh_token=new_rt)
    return new_id


def _hosted_id_token(user: User, *, force: bool = False) -> str:
    """返回可用的托管 id_token；必要时 refresh。"""
    id_tok = _decrypt_field(getattr(user, "sso_id_token_ciphertext", "") or "")
    refresh = _decrypt_field(getattr(user, "sso_refresh_ciphertext", "") or "")
    if force:
        if not refresh:
            return ""
        return _refresh_hosted(user, refresh)
    if id_tok:
        exp = sso_auth.token_exp(id_tok)
        if exp and exp - time.time() > _REFRESH_MARGIN_SECONDS:
            return id_tok
        if refresh:
            return _refresh_hosted(user, refresh) or id_tok
        return id_tok
    if refresh:
        return _refresh_hosted(user, refresh)
    return ""


def resolve_rag_user_token(user: User | None, *, force: bool = False) -> RagTokenResult:
    """解析调用 RAG 的用户 Bearer。

    返回 ``RagTokenResult``：成功 token 非空且 error 为 None；失败 error 为提示文案。
    """
    if user is None:
        return RagTokenResult(None, USER_TOKEN_HINT, "none")
    from app.services.capability_secrets import is_service_identity

    if is_service_identity(user):
        return RagTokenResult(
            None,
            "服务身份不能使用个人知识库可见性检索，请改用用户登录。",
            "service_rejected",
        )

    bearer = get_request_bearer()
    kind = get_request_auth_kind()
    # 当前请求已是 SSO（agent OBO / 直接 SSO）：直接拿来换 gateway
    if bearer and kind == "sso" and not force:
        try:
            return RagTokenResult(
                _exchange(bearer, as_id_token=False), None, "request_exchange"
            )
        except sso_auth.SsoAuthError:
            try:
                return RagTokenResult(
                    _exchange(bearer, as_id_token=True), None, "request_exchange"
                )
            except sso_auth.SsoAuthError as exc:
                logger.info("请求 Bearer 换 RAG 令牌失败: %s", exc)
        # 交换失败再试托管路径（浏览器会话偶发混用）

    if bearer and kind == "sso" and force:
        try:
            return RagTokenResult(
                _exchange(bearer, as_id_token=False), None, "request_exchange"
            )
        except sso_auth.SsoAuthError:
            try:
                return RagTokenResult(
                    _exchange(bearer, as_id_token=True), None, "request_exchange"
                )
            except sso_auth.SsoAuthError as exc:
                logger.info("强换请求 Bearer→RAG 失败: %s", exc)

    subject = _hosted_id_token(user, force=force)
    if subject:
        try:
            return RagTokenResult(
                _exchange(subject, as_id_token=True), None, "hosted_id"
            )
        except sso_auth.SsoAuthError as exc:
            logger.info("托管 SSO 换 RAG 令牌失败: %s", exc)
            return RagTokenResult(None, USER_TOKEN_HINT, "none")

    return RagTokenResult(None, USER_TOKEN_HINT, "none")


async def _audit_rag_search(
    user: User | None,
    *,
    query: str,
    ok: bool,
    status_code: int,
    duration_ms: int,
    hit_count: int = 0,
    force_retry: bool = False,
    token_source: str = "",
    error: str = "",
    conversation_id: str = "",
    execution_id: str = "",
) -> None:
    from app.services import obo_audit

    await obo_audit.record_obo_call(
        user=user,
        source="market",
        auth_kind=get_request_auth_kind() or "",
        token_source=token_source,
        audience=rag_audience(),
        target="rag:/api/search",
        method="POST",
        query=query,
        ok=ok,
        status_code=status_code,
        duration_ms=duration_ms,
        hit_count=hit_count,
        force_retry=force_retry,
        error=error,
        conversation_id=conversation_id,
        execution_id=execution_id,
    )


async def call_rag_search(
    user: User | None,
    *,
    query: str,
    top_k: int = 5,
    conversation_id: str = "",
    execution_id: str = "",
) -> dict[str, Any]:
    """以用户身份 POST RAG /api/search。未配置 URL 或无用户 token 时返回结构化提示（不抛）。"""
    import httpx
    from fastapi import HTTPException, status

    started = time.monotonic()
    audit_ids = {
        "conversation_id": conversation_id or "",
        "execution_id": execution_id or "",
    }
    base = rag_base_url()
    if not base:
        await _audit_rag_search(
            user,
            query=query,
            ok=False,
            status_code=0,
            duration_ms=int((time.monotonic() - started) * 1000),
            token_source="none",
            error=RAG_NOT_CONFIGURED,
            **audit_ids,
        )
        return {"hits": [], "query": query, "note": RAG_NOT_CONFIGURED}

    resolved = resolve_rag_user_token(user)
    if resolved.error or not resolved.token:
        await _audit_rag_search(
            user,
            query=query,
            ok=False,
            status_code=0,
            duration_ms=int((time.monotonic() - started) * 1000),
            token_source=resolved.token_source,
            error=resolved.error or USER_TOKEN_HINT,
            **audit_ids,
        )
        return {
            "hits": [],
            "query": query,
            "note": resolved.error or USER_TOKEN_HINT,
            "ok": False,
        }

    headers = {
        "Authorization": f"Bearer {resolved.token}",
        "Content-Type": "application/json",
    }
    # mode=fast：跳 rewrite/实体/图扩展，与 agent knowledge_search 对齐降延迟
    payload = {"query": query, "top_k": top_k, "mode": "fast"}
    force_retry = False
    token_source = resolved.token_source

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"{base}/api/search", json=payload, headers=headers)
        if resp.status_code == 401:
            force_retry = True
            resolved2 = resolve_rag_user_token(user, force=True)
            token_source = resolved2.token_source or token_source
            if resolved2.error or not resolved2.token:
                await _audit_rag_search(
                    user,
                    query=query,
                    ok=False,
                    status_code=401,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    force_retry=True,
                    token_source=token_source,
                    error=resolved2.error or USER_TOKEN_HINT,
                    **audit_ids,
                )
                return {
                    "hits": [],
                    "query": query,
                    "note": resolved2.error or USER_TOKEN_HINT,
                    "ok": False,
                }
            resp = await client.post(
                f"{base}/api/search",
                json=payload,
                headers={**headers, "Authorization": f"Bearer {resolved2.token}"},
            )

    duration_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code == 401:
        await _audit_rag_search(
            user,
            query=query,
            ok=False,
            status_code=401,
            duration_ms=duration_ms,
            force_retry=force_retry,
            token_source=token_source,
            error=USER_TOKEN_HINT,
            **audit_ids,
        )
        return {"hits": [], "query": query, "note": USER_TOKEN_HINT, "ok": False}
    if resp.status_code >= 400:
        await _audit_rag_search(
            user,
            query=query,
            ok=False,
            status_code=resp.status_code,
            duration_ms=duration_ms,
            force_retry=force_retry,
            token_source=token_source,
            error=f"知识库检索失败 {resp.status_code}",
            **audit_ids,
        )
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"知识库检索失败 {resp.status_code}: {resp.text[:300]}",
        )
    data = resp.json()
    hits = data.get("results") if isinstance(data, dict) else data
    hit_list = hits or []
    await _audit_rag_search(
        user,
        query=query,
        ok=True,
        status_code=resp.status_code,
        duration_ms=duration_ms,
        hit_count=len(hit_list) if isinstance(hit_list, list) else 0,
        force_retry=force_retry,
        token_source=token_source,
        **audit_ids,
    )
    return {"hits": hit_list, "query": query, "ok": True}
