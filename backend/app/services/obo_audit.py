"""OBO 全链路审计落盘（Market→RAG 等下游代调）。

best-effort：写库失败只记日志，不阻断主路径；永不落 token / 密文。
"""

from __future__ import annotations

import logging
from typing import Any

from app.database import SessionLocal
from app.models import OboCall, User

logger = logging.getLogger("market.obo_audit")

_ERROR_MAX = 300
_QUERY_PREVIEW_MAX = 200
_QUERY_LIMIT_MAX = 1000


def _preview(text: str) -> str:
    raw = (text or "").replace("\n", " ").strip()
    return raw[:_QUERY_PREVIEW_MAX]


def _subject_fields(user: User | None) -> dict[str, str]:
    if user is None:
        return {"subject_user_id": "", "subject_username": "", "subject_work_id": ""}
    return {
        "subject_user_id": str(getattr(user, "id", "") or ""),
        "subject_username": str(getattr(user, "username", "") or ""),
        "subject_work_id": str(getattr(user, "work_id", "") or ""),
    }


async def record_obo_call(
    *,
    user: User | None = None,
    source: str = "market",
    auth_kind: str = "",
    token_source: str = "",
    audience: str = "",
    target: str = "",
    method: str = "POST",
    query: str = "",
    ok: bool = False,
    status_code: int = 0,
    duration_ms: int = 0,
    hit_count: int = 0,
    force_retry: bool = False,
    error: str = "",
    conversation_id: str = "",
    execution_id: str = "",
) -> str | None:
    """写入一条 OBO 审计；成功返回 id，失败返回 None（不抛）。"""
    try:
        fields = _subject_fields(user)
        row = OboCall(
            source=(source or "market")[:32],
            auth_kind=(auth_kind or "")[:16],
            token_source=(token_source or "")[:32],
            audience=(audience or "")[:64],
            target=(target or "")[:128],
            method=(method or "POST")[:16],
            query_preview=_preview(query),
            ok=bool(ok),
            status_code=int(status_code or 0),
            duration_ms=max(0, int(duration_ms or 0)),
            hit_count=max(0, int(hit_count or 0)),
            force_retry=bool(force_retry),
            error=(error or "")[:_ERROR_MAX],
            conversation_id=(conversation_id or "")[:128],
            execution_id=(execution_id or "")[:36],
            **fields,
        )
        async with SessionLocal() as db:
            db.add(row)
            await db.commit()
            return row.id
    except Exception as exc:  # noqa: BLE001
        logger.warning("OBO 审计落盘失败(忽略): %s", exc)
        return None


async def list_obo_calls(
    *,
    limit: int = 100,
    subject_user_id: str | None = None,
    target: str | None = None,
    ok: bool | None = None,
    execution_id: str | None = None,
) -> list[dict[str, Any]]:
    """管理端查询：按 created_at 倒序，limit 夹紧 ≤1000。"""
    from sqlalchemy import select

    lim = max(1, min(int(limit or 100), _QUERY_LIMIT_MAX))
    stmt = select(OboCall).order_by(OboCall.created_at.desc()).limit(lim)
    if subject_user_id:
        stmt = stmt.where(OboCall.subject_user_id == subject_user_id)
    if target:
        stmt = stmt.where(OboCall.target == target)
    if ok is not None:
        stmt = stmt.where(OboCall.ok.is_(bool(ok)))
    if execution_id:
        stmt = stmt.where(OboCall.execution_id == execution_id)
    async with SessionLocal() as db:
        rows = (await db.scalars(stmt)).all()
    return [
        {
            "id": r.id,
            "source": r.source,
            "subject_user_id": r.subject_user_id,
            "subject_username": r.subject_username,
            "subject_work_id": r.subject_work_id,
            "auth_kind": r.auth_kind,
            "token_source": r.token_source,
            "audience": r.audience,
            "target": r.target,
            "method": r.method,
            "query_preview": r.query_preview,
            "ok": r.ok,
            "status_code": r.status_code,
            "duration_ms": r.duration_ms,
            "hit_count": r.hit_count,
            "force_retry": r.force_retry,
            "error": r.error,
            "conversation_id": r.conversation_id,
            "execution_id": r.execution_id,
            "created_at": r.created_at.isoformat() if r.created_at else "",
        }
        for r in rows
    ]
