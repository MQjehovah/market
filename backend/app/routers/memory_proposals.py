"""管理员审批 MemoryCurator 提炼的全局记忆提案。"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.auth import CurrentUser, DbSession
from app.models import AgentMemoryProposal, User
from app.permissions import require_permission
from app.services.agent_runtime.memory import MemoryService

router = APIRouter(prefix="/api/admin/memory-proposals", tags=["memory-proposals"])


def _require_admin(user: User) -> None:
    require_permission(user, "admin.runtime")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _serialize(row: AgentMemoryProposal) -> dict:
    return {
        "id": row.id,
        "agent_name": row.agent_name,
        "owner_user_id": row.owner_user_id,
        "source_memory_id": row.source_memory_id,
        "category": row.category,
        "content": row.content,
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
        "decided_by": row.decided_by,
    }


@router.get("")
async def list_memory_proposals(
    db: DbSession,
    user: CurrentUser,
    status: str = Query("pending"),
    limit: int = Query(100, ge=1, le=500),
):
    _require_admin(user)
    stmt = select(AgentMemoryProposal).order_by(AgentMemoryProposal.created_at.desc()).limit(limit)
    if status and status != "all":
        stmt = stmt.where(AgentMemoryProposal.status == status)
    rows = (await db.scalars(stmt)).all()
    return [_serialize(row) for row in rows]


@router.post("/{proposal_id}/approve")
async def approve_memory_proposal(proposal_id: str, db: DbSession, user: CurrentUser):
    _require_admin(user)
    row = await db.get(AgentMemoryProposal, proposal_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "记忆提案不存在")
    if row.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"记忆提案已处理：{row.status}")
    await MemoryService.add(
        db,
        agent_name=row.agent_name,
        owner_user_id="",
        scope="global",
        category=row.category or "knowledge",
        content=row.content,
        source="curator",
        importance=4.0,
    )
    row.status = "approved"
    row.decided_at = _utcnow()
    row.decided_by = user.id
    await db.commit()
    return _serialize(row)


@router.post("/{proposal_id}/reject")
async def reject_memory_proposal(proposal_id: str, db: DbSession, user: CurrentUser):
    _require_admin(user)
    row = await db.get(AgentMemoryProposal, proposal_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "记忆提案不存在")
    if row.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"记忆提案已处理：{row.status}")
    row.status = "rejected"
    row.decided_at = _utcnow()
    row.decided_by = user.id
    await db.commit()
    return _serialize(row)
