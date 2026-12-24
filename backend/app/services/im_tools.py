"""IM 工作台工具 OBO 代理：Market 以调用者身份换取 aud=im 令牌调用 IM 只读接口。"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from app.config import get_settings
from app.core import sso_auth
from app.models import User
from app.services import obo_audit, rag_auth
from app.services.capability_secrets import is_service_identity
from app.services.request_auth import get_request_auth_kind, get_request_bearer

logger = logging.getLogger("market.im_tools")

USER_TOKEN_HINT = "请先用企业统一登录完成身份授权后再使用 IM 工作台工具。"


@dataclass(frozen=True)
class ImTokenResult:
    token: str | None
    error: str | None
    token_source: str = "none"


def im_base_url() -> str:
    return (get_settings().im_base_url or "").strip().rstrip("/")


def im_audience() -> str:
    return (get_settings().market_im_audience or "im").strip() or "im"


def _exchange(subject: str, *, as_id_token: bool) -> str:
    return sso_auth.exchange_token(
        subject,
        im_audience(),
        subject_token_type=(
            sso_auth.TOKEN_TYPE_ID if as_id_token else sso_auth.TOKEN_TYPE_ACCESS
        ),
    )


def resolve_im_user_token(user: User | None, *, force: bool = False) -> ImTokenResult:
    if user is None:
        return ImTokenResult(None, USER_TOKEN_HINT, "none")
    if is_service_identity(user):
        return ImTokenResult(
            None, "服务身份不能访问个人 IM 工作台数据，请改用用户登录。", "service_rejected"
        )
    bearer = get_request_bearer()
    kind = get_request_auth_kind()
    if bearer and kind == "sso":
        try:
            return ImTokenResult(_exchange(bearer, as_id_token=False), None, "request_exchange")
        except sso_auth.SsoAuthError:
            try:
                return ImTokenResult(_exchange(bearer, as_id_token=True), None, "request_exchange")
            except sso_auth.SsoAuthError as exc:
                logger.info("请求 Bearer 换 IM 令牌失败: %s", exc)
    subject = rag_auth._hosted_id_token(user, force=force)
    if subject:
        try:
            return ImTokenResult(_exchange(subject, as_id_token=True), None, "hosted_id")
        except sso_auth.SsoAuthError as exc:
            logger.info("托管 SSO 换 IM 令牌失败: %s", exc)
            return ImTokenResult(None, USER_TOKEN_HINT, "none")
    return ImTokenResult(None, USER_TOKEN_HINT, "none")


async def _audit(
    user: User | None,
    *,
    method: str,
    path: str,
    ok: bool,
    status_code: int,
    duration_ms: int,
    token_source: str,
    error: str = "",
    query: str = "",
) -> None:
    try:
        await obo_audit.record_obo_call(
            user=user,
            source="market",
            auth_kind=get_request_auth_kind() or "",
            token_source=token_source,
            audience=im_audience(),
            target=f"im:{path}",
            method=method,
            query=query,
            ok=ok,
            status_code=status_code,
            duration_ms=duration_ms,
            error=error,
        )
    except Exception:  # noqa: BLE001
        logger.debug("IM 工具 OBO 审计写入失败", exc_info=True)


async def call_im_tool(
    user: User | None,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """以当前用户身份调用 IM 工作台只读接口；返回 (status_code, body)。"""
    started = time.monotonic()
    base = im_base_url()
    query_preview = path
    if not base:
        await _audit(
            user, method=method, path=path, ok=False, status_code=0,
            duration_ms=0, token_source="none", error="IM_BASE_URL 未配置",
        )
        return 503, {"error": "未配置 IM 服务地址（IM_BASE_URL）"}
    resolved = resolve_im_user_token(user)
    if resolved.error or not resolved.token:
        await _audit(
            user, method=method, path=path, ok=False, status_code=403,
            duration_ms=int((time.monotonic() - started) * 1000),
            token_source=resolved.token_source, error=resolved.error or USER_TOKEN_HINT,
        )
        return 403, {"error": resolved.error or USER_TOKEN_HINT}
    clean = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    status_code = 0
    body: dict[str, Any]
    error = ""
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.request(
                method,
                f"{base}{path}",
                params=clean or None,
                headers={
                    "Authorization": f"Bearer {resolved.token}",
                    "Accept": "application/json",
                },
            )
        status_code = resp.status_code
        try:
            parsed = resp.json()
            body = parsed if isinstance(parsed, dict) else {"data": parsed}
        except ValueError:
            body = {"error": resp.text[:300] or f"IM 返回 HTTP {status_code}"}
        if status_code >= 400 and "error" not in body:
            body["error"] = f"IM 返回 HTTP {status_code}"
        ok = 200 <= status_code < 300
        if not ok:
            error = str(body.get("error") or "")[:300]
    except httpx.HTTPError as exc:
        status_code = 502
        error = str(exc)[:300]
        body = {"error": "IM 服务暂时不可用，请稍后重试"}
    await _audit(
        user,
        method=method,
        path=path,
        ok=200 <= status_code < 300,
        status_code=status_code,
        duration_ms=int((time.monotonic() - started) * 1000),
        token_source=resolved.token_source,
        error=error,
        query=query_preview + ("?" + "&".join(f"{k}={v}" for k, v in clean.items()) if clean else ""),
    )
    return status_code, body
