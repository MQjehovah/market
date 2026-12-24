"""工具调用治理：策略匹配（allow / deny / require_approval）与审批辅助。"""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ToolApproval, ToolPolicy

TOOL_EFFECTS = ("allow", "deny", "require_approval")
DEFAULT_TOOL_EFFECT = "allow"


def match_tool_pattern(pattern: str, tool_name: str) -> bool:
    """工具名匹配：支持精确名与 `*` 通配（如 `mcp_im_*`）。"""
    pat = (pattern or "").strip()
    if not pat:
        return False
    if pat == "*":
        return True
    if any(ch in pat for ch in "*?[]"):
        return fnmatchcase(tool_name, pat)
    return pat == tool_name


async def resolve_tool_effect(
    db: AsyncSession, agent_name: str, tool_name: str
) -> str:
    """解析某 Agent 对某工具生效的策略；未命中返回 allow（保持向后兼容）。

    优先级：指定 Agent + 精确工具名 > 指定 Agent + 通配 > 全局 + 精确 > 全局 + 通配；
    同优先级取最近更新的一条。
    """
    rows = list(
        (
            await db.scalars(
                select(ToolPolicy)
                .where(ToolPolicy.enabled.is_(True))
                .order_by(ToolPolicy.updated_at.desc(), ToolPolicy.created_at.desc())
            )
        ).all()
    )
    best_score: tuple[int, int] | None = None
    best_effect = DEFAULT_TOOL_EFFECT
    for row in rows:
        agent = (row.agent_name or "").strip()
        if agent and agent != (agent_name or "").strip():
            continue
        pattern = (row.tool_name or "").strip()
        if not match_tool_pattern(pattern, tool_name):
            continue
        score = (1 if agent else 0, 1 if pattern == tool_name else 0)
        if best_score is None or score > best_score:
            best_score = score
            best_effect = row.effect if row.effect in TOOL_EFFECTS else DEFAULT_TOOL_EFFECT
    return best_effect


async def list_tool_policies(db: AsyncSession) -> list[ToolPolicy]:
    return list(
        (
            await db.scalars(
                select(ToolPolicy).order_by(ToolPolicy.agent_name.asc(), ToolPolicy.tool_name.asc())
            )
        ).all()
    )


async def get_tool_policy(db: AsyncSession, policy_id: str) -> ToolPolicy | None:
    return await db.get(ToolPolicy, policy_id)


async def delete_tool_policy(db: AsyncSession, row: ToolPolicy) -> None:
    await db.delete(row)
    await db.flush()


async def upsert_tool_policy(
    db: AsyncSession,
    *,
    agent_name: str,
    tool_name: str,
    effect: str,
    enabled: bool = True,
    risk: str = "",
    description: str = "",
    updated_by: str = "",
) -> ToolPolicy:
    agent = (agent_name or "").strip()
    tool = (tool_name or "").strip()
    if not tool:
        raise ValueError("tool_name 不能为空")
    if effect not in TOOL_EFFECTS:
        raise ValueError(f"不支持的策略效果：{effect}")
    row = await db.scalar(
        select(ToolPolicy).where(
            ToolPolicy.agent_name == agent, ToolPolicy.tool_name == tool
        )
    )
    if row is None:
        row = ToolPolicy(
            agent_name=agent,
            tool_name=tool,
            effect=effect,
            enabled=enabled,
            risk=risk,
            description=description,
            created_by=updated_by,
        )
        db.add(row)
    else:
        row.effect = effect
        row.enabled = enabled
        row.risk = risk
        row.description = description
    await db.flush()
    return row


def approval_summary(row: ToolApproval) -> dict[str, Any]:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "conversation_id": row.conversation_id,
        "agent_name": row.agent_name,
        "tool_call_id": row.tool_call_id,
        "tool_name": row.tool_name,
        "arguments": row.arguments or {},
        "status": row.status,
        "comment": row.comment,
        "approver_id": row.approver_id,
        "created_at": row.created_at,
        "decided_at": row.decided_at,
        "expires_at": row.expires_at,
    }
