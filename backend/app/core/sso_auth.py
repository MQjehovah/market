"""SSO/OIDC token 校验:从 issuer 的 JWKS 拉取公钥验 RS256 签名(带缓存)。

与 app.auth(自家 HS256 token)相互独立。本模块专验 SSO 签发的 RS256 token,
通过则返回 claims,其中 sub 视为工号,供后续 D-ready 的 get_current_user
接入使用。未配置 sso_issuer 时按 SSO 禁用处理。

另提供授权码登录:build_authorize_url / exchange_code / state 一次性校验。
"""

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request
from urllib.parse import urlparse
from urllib.request import url2pathname

from jose import exceptions as jose_exceptions
from jose import jwk as jose_jwk
from jose import jwt as jose_jwt
from jose.exceptions import JOSEError

from app.config import get_settings

ALGORITHM = "RS256"

JWKS_CACHE_TTL_SECONDS = 300
STATE_TTL_SECONDS = 300


class SsoAuthError(Exception):
    """SSO token 校验失败(未配置、JWKS 拉取失败或签名/声明无效)。"""


# 模块级 JWKS 缓存:同一 sso_jwks_uri 在 TTL 内只拉一次,简单锁防并发重复拉取
_jwks_cache = {"uri": "", "data": None, "fetched_at": 0.0}
_jwks_lock = threading.Lock()


def is_configured() -> bool:
    """仅配置了 issuer 即可验 SSO token;登录跳转还需 client/redirect。"""
    return bool(get_settings().sso_issuer)


def is_login_configured() -> bool:
    settings = get_settings()
    return bool(settings.sso_issuer and settings.sso_client_id and settings.sso_redirect_uri)


def _resolve_jwks_uri() -> str:
    """JWKS 地址:显式配置优先,无则由 issuer 推断。"""
    settings = get_settings()
    uri = (settings.sso_jwks_uri or "").strip()
    if uri:
        return uri
    issuer = (settings.sso_issuer or "").strip()
    if issuer:
        return issuer.rstrip("/") + "/.well-known/jwks.json"
    return ""


def _read_jwks(uri: str) -> dict:
    """从 uri 读取 JWKS 文档,支持 http(s) 与 file:// 两种 scheme。"""
    scheme = urlparse(uri).scheme
    try:
        if scheme in ("http", "https"):
            with urllib.request.urlopen(uri, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        if scheme == "file":
            path = url2pathname(urlparse(uri).path)
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except (OSError, ValueError) as e:
        raise SsoAuthError(f"拉取 JWKS 失败({uri}): {e}") from e
    raise SsoAuthError(f"不支持的 JWKS URI scheme: {scheme!r}")


def _get_jwks() -> dict:
    """带缓存的 JWKS 获取:TTL 内命中缓存,过期或换 URI 时加锁重拉。"""
    uri = _resolve_jwks_uri()
    if not uri:
        raise SsoAuthError("SSO not configured")
    cache = _jwks_cache
    now = time.time()
    if (
        cache["uri"] == uri
        and cache["data"] is not None
        and now - cache["fetched_at"] < JWKS_CACHE_TTL_SECONDS
    ):
        return cache["data"]
    with _jwks_lock:
        if (
            cache["uri"] == uri
            and cache["data"] is not None
            and time.time() - cache["fetched_at"] < JWKS_CACHE_TTL_SECONDS
        ):
            return cache["data"]
        data = _read_jwks(uri)
        cache["uri"] = uri
        cache["data"] = data
        cache["fetched_at"] = time.time()
        return data


def _find_key(kid: str | None):
    """在 JWKS keys 中定位公钥:按 kid 匹配,找不到返回 None;无 kid 取第一把兜底。"""
    keys = _get_jwks().get("keys") or []
    if not keys:
        raise SsoAuthError("JWKS 文档缺少 keys")
    if not kid:
        return keys[0]
    for item in keys:
        if item.get("kid") == kid:
            return item
    return None


def _invalidate_jwks_cache() -> None:
    """清空 JWKS 缓存,下次 _get_jwks 强制重拉。"""
    _jwks_cache["uri"] = ""
    _jwks_cache["data"] = None
    _jwks_cache["fetched_at"] = 0.0


def _public_key(kid: str | None):
    """把 JWK dict 构造成可验签的公钥对象(cryptography RSAKey)。

    kid 未命中时清缓存重拉一次兜底(防 IdP 轮换密钥在 TTL 内导致全线 401),
    重拉后仍无匹配则抛 SsoAuthError。
    """
    jwk_dict = _find_key(kid)
    if jwk_dict is None:
        _invalidate_jwks_cache()
        jwk_dict = _find_key(kid)
    if jwk_dict is None:
        raise SsoAuthError("找不到匹配的签名密钥")
    return jose_jwk.construct(jwk_dict, algorithm=ALGORITHM)


def _expected_audiences(settings, explicit: str | None = None) -> list[str]:
    """期望受众列表:显式 audience 优先(单值),否则 sso_audience 逗号拆分去空白。

    两者均缺失(或只剩空白)时 fail-closed 拒绝。多值用于 gateway/dashboard-gateway
    过渡期——token 的 aud 命中任一期望值即通过。
    """
    if explicit:
        candidates = [explicit]
    else:
        candidates = (settings.sso_audience or "").split(",")
    audiences = [item.strip() for item in candidates if item.strip()]
    if not audiences:
        raise SsoAuthError("SSO audience 未配置, 拒绝校验(需设置 sso_audience 或显式 audience)")
    return audiences


def _audience_matches(claims: dict, expected: list[str]) -> bool:
    """token aud 是否命中期望受众之一(fail-closed)。

    无 aud claim 直接拒绝(不接受未面向任何受众的 token);python-jose 的
    audience 参数只接受字符串(传 list 报错),而 token 里的 aud claim 本身
    可以是字符串或列表,故在此自行校验(命中任一期望值即通过)。
    """
    if "aud" not in claims:
        return False
    aud = claims["aud"]
    token_auds = [aud] if isinstance(aud, str) else aud
    if not isinstance(token_auds, list) or any(not isinstance(item, str) for item in token_auds):
        return False
    return any(item in token_auds for item in expected)


def verify_sso_token(token: str, audience: str | None = None) -> dict:
    """校验 SSO 签发的 RS256 token,通过则返回 claims(含 sub 工号)。

    未配置 sso_issuer 视为 SSO 禁用;**audience 强制**:显式 audience 或 sso_audience
    二者必有一,否则一律拒绝(fail-closed,避免接受未面向本资源的 token)。
    sso_audience 支持逗号多值(如 gateway,dashboard-gateway),aud 命中任一即通过;
    显式 audience 参数仍为单值(登录回调按 client_id 校验)。
    iss/aud 不匹配、签名无效、过期、缺少 sub(工号)等一律抛 SsoAuthError。
    """
    settings = get_settings()
    if not settings.sso_issuer:
        raise SsoAuthError("SSO not configured")
    expected_audiences = _expected_audiences(settings, audience)
    try:
        header = jose_jwt.get_unverified_header(token)
    except jose_exceptions.JWTError as e:
        raise SsoAuthError(f"SSO token header 无效: {e}") from e
    kid = header.get("kid")
    try:
        key = _public_key(kid)
        claims = jose_jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            issuer=settings.sso_issuer,
            options={"verify_aud": False},
        )
    except SsoAuthError:
        raise
    except JOSEError as e:
        # JOSEError 覆盖 JWTError 及其兄弟类 JWKError(公钥构造失败),
        # 单捕 JWTError 会让 JWKError 裸抛 500
        raise SsoAuthError(f"SSO token 无效: {e}") from e
    if not _audience_matches(claims, expected_audiences):
        raise SsoAuthError("SSO token audience 不匹配")
    if not claims.get("sub"):
        raise SsoAuthError("SSO token 缺少 sub(工号)")
    return claims


def build_authorize_url(state: str) -> str:
    """构造 SSO OIDC 授权跳转 URL(code;PKCE 由 SSO 端按需处理)。"""
    settings = get_settings()
    issuer = (settings.sso_issuer or "").strip()
    if not issuer:
        raise SsoAuthError("SSO not configured")
    params = {
        "response_type": "code",
        "client_id": settings.sso_client_id,
        "redirect_uri": settings.sso_redirect_uri,
        "state": state,
        "scope": "openid profile",
    }
    return issuer.rstrip("/") + "/authorize?" + urllib.parse.urlencode(params)


def _post_token_form(form: dict, *, client_id: str | None = None, client_secret: str | None = None) -> dict:
    """向 issuer/token POST form，返回 JSON。失败抛 SsoAuthError。"""
    settings = get_settings()
    issuer = (settings.sso_issuer or "").strip()
    if not issuer:
        raise SsoAuthError("SSO not configured")
    cid = (client_id if client_id is not None else settings.sso_client_id) or ""
    secret = settings.sso_client_secret if client_secret is None else client_secret
    body = dict(form)
    body.setdefault("client_id", cid)
    if secret:
        body["client_secret"] = secret
    data = urllib.parse.urlencode(body).encode("utf-8")
    req = urllib.request.Request(issuer.rstrip("/") + "/token", data=data, method="POST")
    if secret:
        basic = base64.b64encode(f"{cid}:{secret}".encode()).decode("ascii")
        req.add_header("Authorization", "Basic " + basic)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise SsoAuthError(f"SSO token 交换失败: {e}") from e


def exchange_code(code: str) -> dict:
    """authorization_code → token 交换,返回完整 token 响应 dict（含 id_token/refresh_token）。"""
    settings = get_settings()
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": settings.sso_redirect_uri,
        "client_id": settings.sso_client_id,
    }
    payload = _post_token_form(form)
    if not payload.get("id_token"):
        raise SsoAuthError("SSO token 响应缺少 id_token")
    return payload


# RFC 8693
TOKEN_EXCHANGE_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
TOKEN_TYPE_ID = "urn:ietf:params:oauth:token-type:id_token"
TOKEN_TYPE_ACCESS = "urn:ietf:params:oauth:token-type:access_token"


def token_exp(token: str) -> float:
    """不验签解析 JWT exp(秒); 失败返回 0。仅用于本地过期判断, 不用于鉴权。"""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        payload = json.loads(base64.urlsafe_b64decode(part.encode("ascii")))
        return float(payload.get("exp") or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def refresh_token_grant(refresh_token: str, *, client_id: str | None = None,
                        client_secret: str | None = None) -> dict:
    """refresh_token grant: 刷新并轮换, 返回新 token 组 dict(缺 id_token 抛错)。"""
    token = (refresh_token or "").strip()
    if not token:
        raise SsoAuthError("refresh_token 为空")
    payload = _post_token_form(
        {"grant_type": "refresh_token", "refresh_token": token},
        client_id=client_id,
        client_secret=client_secret,
    )
    if not payload.get("id_token"):
        raise SsoAuthError("SSO refresh 响应缺少 id_token")
    return payload


def exchange_token(
    subject_token: str,
    audience: str,
    *,
    subject_token_type: str = TOKEN_TYPE_ID,
    client_id: str | None = None,
    client_secret: str | None = None,
) -> str:
    """RFC 8693 token exchange → 目标受众 access_token。

    subject_token.aud 须等于发起交换的 client_id, audience 须在该客户端白名单内。
    """
    sub = (subject_token or "").strip()
    aud = (audience or "").strip()
    if not sub or not aud:
        raise SsoAuthError("token exchange 缺少 subject_token 或 audience")
    form = {
        "grant_type": TOKEN_EXCHANGE_GRANT,
        "subject_token": sub,
        "subject_token_type": subject_token_type or TOKEN_TYPE_ID,
        "requested_token_type": TOKEN_TYPE_ACCESS,
        "audience": aud,
    }
    payload = _post_token_form(form, client_id=client_id, client_secret=client_secret)
    access = payload.get("access_token")
    if not access:
        raise SsoAuthError("SSO token exchange 响应缺少 access_token")
    return access


def safe_next_path(raw: str | None) -> str:
    """只保留站内相对路径。外链、协议相对地址和登录页本身都丢掉。"""
    if not raw:
        return ""
    value = str(raw).strip()
    if not value or len(value) > 512:
        return ""
    if not value.startswith("/") or value.startswith("//") or value.startswith("/\\"):
        return ""
    if "\\" in value or "://" in value or any(ord(ch) < 32 for ch in value):
        return ""
    path = value.split("?", 1)[0].split("#", 1)[0]
    if path == "/login" or path.startswith("/login/"):
        return ""
    return value


def _state_secret() -> bytes:
    """state 签名密钥：复用 JWT_SECRET（多 worker 同值 → 无进程内状态）。"""
    from app.config import get_settings

    secret = getattr(get_settings(), "jwt_secret", "") or ""
    return (secret or "market-sso-state-fallback").encode("utf-8")


def new_state(next_path: str = "") -> str:
    """生成**无状态**签名 state（含回跳路径+时间戳+HMAC）。

    多 worker 部署下不再依赖进程内字典：任意 worker 都能校验，杜绝
    「SSO 登录状态已失效」的随机失败。
    """
    nxt = safe_next_path(next_path)
    b64 = base64.urlsafe_b64encode(nxt.encode("utf-8")).decode("ascii").rstrip("=")
    body = f"{int(time.time())}.{secrets.token_urlsafe(8)}.{b64}"
    sig = hmac.new(_state_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{body}.{sig}"


def consume_state(state: str) -> str | None:
    """校验无状态签名 state。失效返回 None；成功返回站内回跳路径（可为空串）。"""
    if not state or not isinstance(state, str):
        return None
    parts = state.split(".")
    if len(parts) != 4:
        return None
    ts_s, nonce, b64, sig = parts
    body = f"{ts_s}.{nonce}.{b64}"
    expected = hmac.new(_state_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        ts = int(ts_s)
    except ValueError:
        return None
    if (time.time() - ts) > STATE_TTL_SECONDS:
        return None
    try:
        pad = "=" * (-len(b64) % 4)
        return base64.urlsafe_b64decode(b64 + pad).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


def validate_state(state: str) -> bool:
    """校验 state:签名非法/过期返回 False。"""
    return consume_state(state) is not None
