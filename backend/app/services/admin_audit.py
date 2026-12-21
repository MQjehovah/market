"""管理操作审计：审核/用户/令牌/网关等写操作落盘，供合规与排障。

best-effort：写库失败只记日志，不阻断主路径；detail 不含密文/token。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import select

from app.database import SessionLocal
from app.models import AdminAuditLog, User

logger = logging.getLogger("market.admin_audit")

_DETAIL_MAX = 4000
_LIST_LIMIT_MAX = 1000


def _safe_detail(detail: dict[str, Any] | None) -> dict[str, Any]:
    if not detail:
        return {}
    # 剔除常见敏感键
    banned = {"token", "password", "secret", "api_key", "api_token", "ciphertext", "value"}
    out: dict[str, Any] = {}
    for k, v in detail.items():
        key = str(k).lower()
        if key in banned or any(b in key for b in ("password", "secret", "token", "key")):
            out[str(k)] = "***"
            continue
        out[str(k)] = v
    try:
        blob = json.dumps(out, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return {"_error": "detail_not_serializable"}
    if len(blob) > _DETAIL_MAX:
        return {"_truncated": True, "preview": blob[:_DETAIL_MAX]}
    return out


async def record_admin_action(
    *,
    actor: User | None,
    action: str,
    target_type: str = "",
    target_id: str = "",
    detail: dict[str, Any] | None = None,
) -> str | None:
    """写入一条管理审计；成功返回 id，失败返回 None（不抛）。"""
    try:
        row = AdminAuditLog(
            actor_user_id=str(getattr(actor, "id", "") or ""),
            actor_username=str(getattr(actor, "username", "") or ""),
            action=(action or "")[:64],
            target_type=(target_type or "")[:64],
            target_id=(target_id or "")[:128],
            detail=_safe_detail(detail),
        )
        async with SessionLocal() as db:
            db.add(row)
            await db.commit()
            return row.id
    except Exception as exc:  # noqa: BLE001
        logger.warning("管理审计写入失败 action=%s: %s", action, exc)
        return None


async def list_admin_audits(
    *,
    limit: int = 100,
    action: str | None = None,
    actor_user_id: str | None = None,
    target_type: str | None = None,
) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit or 100), _LIST_LIMIT_MAX))
    stmt = select(AdminAuditLog).order_by(AdminAuditLog.created_at.desc()).limit(lim)
    if action:
        stmt = stmt.where(AdminAuditLog.action == action.strip())
    if actor_user_id:
        stmt = stmt.where(AdminAuditLog.actor_user_id == actor_user_id.strip())
    if target_type:
        stmt = stmt.where(AdminAuditLog.target_type == target_type.strip())
    async with SessionLocal() as db:
        rows = list((await db.scalars(stmt)).all())
    return [
        {
            "id": r.id,
            "actor_user_id": r.actor_user_id,
            "actor_username": r.actor_username,
            "action": r.action,
            "target_type": r.target_type,
            "target_id": r.target_id,
            "detail": r.detail or {},
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
