"""会话化 Agent 服务：会话 CRUD、审批查询/决定（运行逻辑委托通用 AgentRuntime）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AgentConversation,
    AgentMessage,
    AgentRun,
    Capability,
    ToolApproval,
    ToolInvocation,
    User,
)
from app.services.agent_runtime.service import _load_capability, resume_run, run_chat_turn
from app.services.tool_governance import approval_summary

__all__ = [
    "_load_capability",
    "create_conversation",
    "decide_approval",
    "delete_conversation",
    "get_approval",
    "get_conversation",
    "list_conversations",
    "list_messages",
    "list_pending_approvals",
    "resume_run",
    "run_chat_turn",
    "update_conversation",
]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def create_conversation(
    db: AsyncSession,
    user: User,
    cap: Capability,
    *,
    title: str = "",
    channel: str = "web",
    context: dict[str, Any] | None = None,
) -> AgentConversation:
    conversation = AgentConversation(
        agent_id=cap.id,
        agent_name=cap.name,
        agent_version=cap.version,
        owner_id=user.id,
        title=(title or "").strip()[:255],
        channel=(channel or "web").strip()[:32],
        context=dict(context or {}),
        created_at=_utcnow(),
        updated_at=_utcnow(),
    )
    db.add(conversation)
    await db.flush()
    return conversation


async def list_conversations(
    db: AsyncSession, user: User, cap: Capability
) -> list[AgentConversation]:
    rows = await db.scalars(
        select(AgentConversation)
        .where(
            AgentConversation.owner_id == user.id,
            AgentConversation.agent_name == cap.name,
        )
        .order_by(AgentConversation.updated_at.desc())
    )
    return list(rows.all())


async def get_conversation(
    db: AsyncSession, user: User, conversation_id: str
) -> AgentConversation:
    conversation = await db.get(AgentConversation, conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")
    if conversation.owner_id != user.id and user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "无权访问该会话")
    return conversation


async def update_conversation(
    db: AsyncSession,
    user: User,
    conversation_id: str,
    *,
    title: str | None = None,
) -> AgentConversation:
    conversation = await get_conversation(db, user, conversation_id)
    if conversation.owner_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "只能修改自己的会话")
    if title is not None:
        conversation.title = (title or "").strip()[:255]
    conversation.updated_at = _utcnow()
    await db.flush()
    return conversation


async def delete_conversation(
    db: AsyncSession, user: User, conversation_id: str
) -> None:
    conversation = await get_conversation(db, user, conversation_id)
    if conversation.owner_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "只能删除自己的会话")
    await db.execute(
        delete(ToolApproval).where(ToolApproval.conversation_id == conversation.id)
    )
    await db.execute(delete(AgentRun).where(AgentRun.conversation_id == conversation.id))
    await db.execute(
        delete(AgentMessage).where(AgentMessage.conversation_id == conversation.id)
    )
    await db.execute(
        delete(ToolInvocation).where(ToolInvocation.conversation_id == conversation.id)
    )
    agent_name = conversation.agent_name
    conversation_id_value = conversation.id
    await db.delete(conversation)
    await db.flush()
    if agent_name == "coding":
        from app.services.coding_tools import delete_workspace_for_conversation

        await delete_workspace_for_conversation(user.id, conversation_id_value)


async def list_messages(
    db: AsyncSession, conversation_id: str
) -> list[AgentMessage]:
    rows = await db.scalars(
        select(AgentMessage)
        .where(AgentMessage.conversation_id == conversation_id)
        .order_by(AgentMessage.created_at.asc())
    )
    return list(rows.all())


async def list_pending_approvals(db: AsyncSession, user: User) -> list[ToolApproval]:
    stmt = select(ToolApproval).where(ToolApproval.status == "pending")
    if user.role != "admin":
        stmt = stmt.where(ToolApproval.user_id == user.id)
    rows = await db.scalars(stmt.order_by(ToolApproval.created_at.desc()))
    return list(rows.all())


async def get_approval(db: AsyncSession, user: User, approval_id: str) -> ToolApproval:
    approval = await db.get(ToolApproval, approval_id)
    if approval is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "审批单不存在")
    if approval.user_id != user.id and user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "无权查看该审批单")
    return approval


async def decide_approval(
    db: AsyncSession,
    user: User,
    approval_id: str,
    approved: bool,
    comment: str = "",
    *,
    credentials_for_user=None,
) -> dict[str, Any]:
    """审批工具调用；同一 run 的审批全部决定后自动恢复运行并返回结果。"""
    approval = await get_approval(db, user, approval_id)
    if approval.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "该审批已处理")
    now = _utcnow()
    if approval.expires_at is not None and approval.expires_at <= now:
        approval.status = "expired"
        approval.decided_at = now
        await db.commit()
        raise HTTPException(status.HTTP_409_CONFLICT, "审批已过期，请重新发起任务")
    approval.status = "approved" if approved else "rejected"
    approval.comment = (comment or "").strip()[:2000]
    approval.approver_id = user.id
    approval.decided_at = now
    await db.flush()

    siblings = list(
        (
            await db.scalars(
                select(ToolApproval).where(ToolApproval.run_id == approval.run_id)
            )
        ).all()
    )
    pending = [row for row in siblings if row.status == "pending"]
    if pending:
        await db.commit()
        return {
            "approval": approval_summary(approval),
            "run": None,
            "pending_count": len(pending),
        }
    run = await db.get(AgentRun, approval.run_id)
    await db.commit()
    if run is None or run.status != "waiting_approval":
        return {"approval": approval_summary(approval), "run": None, "pending_count": 0}
    owner = await db.get(User, run.owner_id)
    credentials = credentials_for_user(owner) if (credentials_for_user and owner) else None
    try:
        result = await resume_run(db, run, credentials=credentials)
    except HTTPException:
        raise
    return {"approval": approval_summary(approval), "run": result, "pending_count": 0}
