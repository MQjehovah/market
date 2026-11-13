"""用户业务密钥保险箱：Fernet 加密存库，调用时按用户注入 env/占位符。

支持 SECRET_VAULT_KEY_PREVIOUS 轮换解密；密钥可设 expires_at；解密可审计。
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
from datetime import datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Capability, UserSecret

logger = logging.getLogger("market.secret_vault")
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


def _fernet_from_raw(raw: str) -> Fernet:
    raw = (raw or "").strip()
    try:
        return Fernet(raw.encode("utf-8"))
    except (ValueError, TypeError, Exception):
        digest = hashlib.sha256(raw.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))


def _primary_fernet() -> Fernet:
    from app.core.env_guard import is_production

    settings = get_settings()
    raw = (settings.secret_vault_key or "").strip()
    if raw:
        return _fernet_from_raw(raw)
    if is_production():
        raise RuntimeError(
            "生产环境必须配置 SECRET_VAULT_KEY，禁止回退 JWT_SECRET 派生保险箱密钥"
        )
    return _fernet_from_raw(settings.jwt_secret)


def _multi_fernet() -> MultiFernet:
    """主密钥 + 上一轮密钥（解密兼容）；加密始终用第一个（主密钥）。"""
    settings = get_settings()
    fernets = [_primary_fernet()]
    prev = (settings.secret_vault_key_previous or "").strip()
    if prev:
        try:
            fernets.append(_fernet_from_raw(prev))
        except Exception:  # noqa: BLE001
            logger.warning("SECRET_VAULT_KEY_PREVIOUS 无效，已忽略")
    return MultiFernet(fernets)


def encrypt_value(plaintext: str) -> str:
    return _multi_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_value(ciphertext: str) -> str:
    try:
        return _multi_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "密钥解密失败：请检查 SECRET_VAULT_KEY / SECRET_VAULT_KEY_PREVIOUS 是否变更",
        ) from exc


def secret_is_expired(row: UserSecret, *, now: datetime | None = None) -> bool:
    if row.expires_at is None:
        return False
    return row.expires_at <= (now or datetime.utcnow())


async def audit_decrypt(
    *,
    actor_user_id: str = "",
    actor_username: str = "",
    secret_id: str = "",
    key_name: str = "",
    scope: str = "",
    reason: str = "resolve",
) -> None:
    """解密审计（best-effort，不落密文）。"""
    try:
        from app.services import admin_audit
        from app.models import User

        actor = None
        if actor_user_id:
            actor = User(id=actor_user_id, username=actor_username or "")
        await admin_audit.record_admin_action(
            actor=actor,
            action="secret.decrypt",
            target_type="user_secret",
            target_id=secret_id or key_name,
            detail={"key_name": key_name, "scope": scope, "reason": reason},
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("解密审计失败: %s", exc)


def validate_key_name(key_name: str) -> str:
    name = (key_name or "").strip()
    if not _KEY_RE.match(name):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"非法密钥名: {key_name!r}（需符合环境变量命名）",
        )
    return name


def to_secret_out(row: UserSecret) -> dict[str, Any]:
    return {
        "id": row.id,
        "key_name": row.key_name,
        "scope": row.scope or "",
        "label": row.label or "",
        "has_value": bool(row.ciphertext),
        "expires_at": row.expires_at,
        "rotated_at": row.rotated_at,
        "expired": secret_is_expired(row),
        "updated_at": row.updated_at,
        "created_at": row.created_at,
    }


async def normalize_scope(db: AsyncSession, scope: str | None) -> str:
    """把能力 scope 归一为稳定键 capability.name。

    UI/旧接口可能仍传版本记录 id；这里自动映射，避免个人凭据随版本变化失效。
    """
    raw = (scope or "").strip()
    if not raw:
        return ""
    cap = await db.get(Capability, raw)
    return cap.name if cap is not None else raw


async def list_secrets(
    db: AsyncSession,
    user_id: str,
    *,
    scope: str | None = None,
) -> list[UserSecret]:
    stmt = select(UserSecret).where(UserSecret.user_id == user_id)
    if scope is not None:
        stmt = stmt.where(UserSecret.scope == await normalize_scope(db, scope))
    stmt = stmt.order_by(UserSecret.key_name, UserSecret.scope)
    return list((await db.scalars(stmt)).all())


async def upsert_secret(
    db: AsyncSession,
    user_id: str,
    *,
    key_name: str,
    value: str,
    scope: str = "",
    label: str = "",
    expires_at: datetime | None = None,
    clear_expires: bool = False,
) -> UserSecret:
    key = validate_key_name(key_name)
    scope_id = await normalize_scope(db, scope)
    if not isinstance(value, str) or value == "":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "密钥值不能为空")
    existing = await db.scalar(
        select(UserSecret).where(
            UserSecret.user_id == user_id,
            UserSecret.key_name == key,
            UserSecret.scope == scope_id,
        )
    )
    cipher = encrypt_value(value)
    now = datetime.utcnow()
    if existing is None:
        row = UserSecret(
            user_id=user_id,
            key_name=key,
            scope=scope_id,
            ciphertext=cipher,
            label=(label or "").strip()[:128],
            expires_at=expires_at,
            rotated_at=now,
        )
        db.add(row)
        await db.flush()
        return row
    existing.ciphertext = cipher
    existing.rotated_at = now
    if (label or "").strip():
        existing.label = (label or "").strip()[:128]
    if clear_expires:
        existing.expires_at = None
    elif expires_at is not None:
        existing.expires_at = expires_at
    await db.flush()
    return existing


async def upsert_secrets_bulk(
    db: AsyncSession,
    user_id: str,
    *,
    secrets: dict[str, str],
    scope: str = "",
) -> list[UserSecret]:
    rows: list[UserSecret] = []
    for key, value in (secrets or {}).items():
        if value is None or str(value).strip() == "":
            continue
        rows.append(
            await upsert_secret(
                db,
                user_id,
                key_name=key,
                value=str(value),
                scope=scope,
            )
        )
    return rows


async def delete_secret(db: AsyncSession, user_id: str, secret_id: str) -> None:
    row = await db.get(UserSecret, secret_id)
    if row is None or row.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "密钥不存在")
    await db.delete(row)
    await db.flush()


async def delete_secret_by_key(
    db: AsyncSession,
    user_id: str,
    *,
    key_name: str,
    scope: str = "",
) -> None:
    key = validate_key_name(key_name)
    row = await db.scalar(
        select(UserSecret).where(
            UserSecret.user_id == user_id,
            UserSecret.key_name == key,
            UserSecret.scope == await normalize_scope(db, scope),
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "密钥不存在")
    await db.delete(row)
    await db.flush()


async def resolve_user_env(
    db: AsyncSession,
    user_id: str,
    *,
    capability_id: str | None = None,
    capability_name: str | None = None,
    keys: list[str] | None = None,
) -> dict[str, str]:
    """解析用户可用的明文 env：能力级（按 name）覆盖全局。绝不写日志。

    ``capability_name`` 是稳定键；``capability_id`` 仅用于兼容旧调用，会先尝试
    映射到 name。旧数据里仍可能残留按版本 id 存储的 scope，作为次级回退。
    """
    rows = await list_secrets(db, user_id)
    out: dict[str, str] = {}
    audited = 0

    def _take(row: UserSecret) -> None:
        nonlocal audited
        if secret_is_expired(row):
            return
        out[row.key_name] = decrypt_value(row.ciphertext)
        audited += 1

    # 先全局
    for row in rows:
        if row.scope:
            continue
        if keys is not None and row.key_name not in keys:
            continue
        _take(row)

    cap_id = (capability_id or "").strip()
    name = (capability_name or "").strip()
    if not name and cap_id:
        cap = await db.get(Capability, cap_id)
        name = cap.name if cap is not None else ""
    # 先应用旧 id，再应用 name：name 优先，且 name 缺失时兼容旧数据。
    scopes = [s for s in (cap_id, name) if s]
    for scope in dict.fromkeys(scopes):
        for row in rows:
            if row.scope != scope:
                continue
            if keys is not None and row.key_name not in keys:
                continue
            _take(row)
    # 汇总一条解密审计（避免每个 key 一条刷爆）
    if audited:
        await audit_decrypt(
            actor_user_id=user_id,
            key_name=",".join(sorted(out.keys())[:8]),
            scope=name or "",
            reason="resolve_user_env",
        )
    return out


async def secret_status(
    db: AsyncSession,
    user_id: str,
    *,
    required_keys: list[str],
    capability_id: str | None = None,
    capability_name: str | None = None,
) -> dict[str, Any]:
    env = await resolve_user_env(
        db,
        user_id,
        capability_id=capability_id,
        capability_name=capability_name,
        keys=required_keys,
    )
    filled = [k for k in required_keys if env.get(k)]
    missing = [k for k in required_keys if k not in env]
    return {
        "required": list(required_keys),
        "filled": filled,
        "missing": missing,
        "complete": len(missing) == 0,
    }


def attach_user_env(config: dict[str, Any], user_env: dict[str, str]) -> dict[str, Any]:
    """把用户密钥挂到 connect 配置上，供 resolve_placeholders / stdio env 合并。"""
    if not user_env:
        return config
    cfg = dict(config)
    cfg["_user_env"] = dict(user_env)
    # 空字符串 / 纯占位的 env 项用托管值填入，便于明文直传场景
    env = dict(cfg.get("env") or {})
    for k, v in user_env.items():
        cur = env.get(k)
        if cur is None or str(cur).strip() == "" or (
            isinstance(cur, str) and cur.strip().startswith("${") and cur.strip().endswith("}")
        ):
            env[k] = v
    cfg["env"] = env
    return cfg


def merge_user_env_overlay(
    config_env: dict[str, Any] | None,
    platform_env: dict[str, str] | None,
    user_env: dict[str, str] | None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """构造连接 env 与覆盖层：用户键先从包内 env 剔除，再由用户值注入（禁止兜底）。

    返回 ``(config_env, overlay)``：overlay 供 ``${VAR}`` 占位符解析与 stdio env
    合并使用，用户值优先于平台值；同名用户键不会以包内字面量/平台值残留。
    """
    cfg_env = dict(config_env or {})
    overlay: dict[str, str] = {str(k): str(v) for k, v in (platform_env or {}).items()}
    if user_env:
        user_values = {str(k): str(v) for k, v in user_env.items() if str(v).strip()}
        if user_values:
            cfg_env = {k: v for k, v in cfg_env.items() if k not in user_values}
            overlay.update(user_values)
    return cfg_env, overlay


def attach_platform_env(config: dict[str, Any], platform_env: dict[str, str]) -> dict[str, Any]:
    """把能力级平台密钥挂到 connect 配置上（合并逻辑与 attach_user_env 一致）。"""
    return attach_user_env(config, platform_env)
