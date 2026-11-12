"""按调用者身份取 RAG Bearer（与 agent knowledge_search 同口径：用户 token，fail-closed）。

优先用当前请求的 SSO Bearer 做 RFC 8693 交换到 ``MARKET_RAG_AUDIENCE``（默认 gateway）；
否则用登录时托管的 id_token/refresh_token 交换。不再使用共享 ``MARKET_RAG_TOKEN``。
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from app.core import sso_auth
from app.models import User
from app.services.request_auth import get_request_auth_kind, get_request_bearer
from app.services.secret_vault import decrypt_value, encrypt_value

logger = logging.getLogger("market.rag_auth")

USER_TOKEN_HINT = "请先用企业统一登录完成身份授权后再检索知识库。"
RAG_NOT_CONFIGURED = "未配置知识库（设置 MARKET_RAG_URL 后可检索）"
_REFRESH_MARGIN_SECONDS = 120.0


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


def resolve_rag_user_token(user: User | None, *, force: bool = False) -> tuple[str | None, str | None]:
    """解析调用 RAG 的用户 Bearer。

    返回 ``(token, error)``：成功 token 非空且 error 为 None；失败 error 为提示文案。
    """
    if user is None:
        return None, USER_TOKEN_HINT
    from app.services.capability_secrets import is_service_identity

    if is_service_identity(user):
        return None, "服务身份不能使用个人知识库可见性检索，请改用用户登录。"

    bearer = get_request_bearer()
    kind = get_request_auth_kind()
    # 当前请求已是 SSO（agent OBO / 直接 SSO）：直接拿来换 gateway
    if bearer and kind == "sso" and not force:
        try:
            return _exchange(bearer, as_id_token=False), None
        except sso_auth.SsoAuthError:
            try:
                return _exchange(bearer, as_id_token=True), None
            except sso_auth.SsoAuthError as exc:
                logger.info("请求 Bearer 换 RAG 令牌失败: %s", exc)
        # 交换失败再试托管路径（浏览器会话偶发混用）

    if bearer and kind == "sso" and force:
        try:
            return _exchange(bearer, as_id_token=False), None
        except sso_auth.SsoAuthError:
            try:
                return _exchange(bearer, as_id_token=True), None
            except sso_auth.SsoAuthError as exc:
                logger.info("强换请求 Bearer→RAG 失败: %s", exc)

    subject = _hosted_id_token(user, force=force)
    if subject:
        try:
            return _exchange(subject, as_id_token=True), None
        except sso_auth.SsoAuthError as exc:
            logger.info("托管 SSO 换 RAG 令牌失败: %s", exc)
            return None, USER_TOKEN_HINT

    return None, USER_TOKEN_HINT


async def call_rag_search(
    user: User | None,
    *,
    query: str,
    top_k: int = 5,
) -> dict[str, Any]:
    """以用户身份 POST RAG /api/search。未配置 URL 或无用户 token 时返回结构化提示（不抛）。"""
    import httpx
    from fastapi import HTTPException, status

    base = rag_base_url()
    if not base:
        return {"hits": [], "query": query, "note": RAG_NOT_CONFIGURED}

    token, err = resolve_rag_user_token(user)
    if err or not token:
        return {"hits": [], "query": query, "note": err or USER_TOKEN_HINT, "ok": False}

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    # mode=fast：跳 rewrite/实体/图扩展，与 agent knowledge_search 对齐降延迟
    payload = {"query": query, "top_k": top_k, "mode": "fast"}

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"{base}/api/search", json=payload, headers=headers)
        if resp.status_code == 401:
            token2, err2 = resolve_rag_user_token(user, force=True)
            if err2 or not token2:
                return {"hits": [], "query": query, "note": err2 or USER_TOKEN_HINT, "ok": False}
            resp = await client.post(
                f"{base}/api/search",
                json=payload,
                headers={**headers, "Authorization": f"Bearer {token2}"},
            )

    if resp.status_code == 401:
        return {"hits": [], "query": query, "note": USER_TOKEN_HINT, "ok": False}
    if resp.status_code >= 400:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"知识库检索失败 {resp.status_code}: {resp.text[:300]}",
        )
    data = resp.json()
    hits = data.get("results") if isinstance(data, dict) else data
    return {"hits": hits or [], "query": query, "ok": True}
