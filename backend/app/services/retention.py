"""数据保留：按 TTL 清理 Usage / OBO / 网关调用 / 管理审计；软删后的能力可 purge。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import (
    AdminAuditLog,
    Capability,
    MCPGatewayCall,
    OboCall,
    UsageEvent,
    WorkflowExecution,
)


def _cutoff(days: int) -> datetime | None:
    if days <= 0:
        return None
    return datetime.utcnow() - timedelta(days=days)


async def prune_audit_tables(db: AsyncSession) -> dict[str, int]:
    """按配置 TTL 硬删审计/用量类表；days<=0 表示不清理该表。"""
    settings = get_settings()
    result: dict[str, int] = {}
    specs: list[tuple[str, Any, int]] = [
        ("usage_events", UsageEvent, settings.retention_usage_days),
        ("obo_calls", OboCall, settings.retention_obo_days),
        ("mcp_gateway_calls", MCPGatewayCall, settings.retention_gateway_calls_days),
        ("admin_audit_logs", AdminAuditLog, settings.retention_admin_audit_days),
        ("workflow_executions", WorkflowExecution, settings.retention_workflow_exec_days),
    ]
    for name, model, days in specs:
        cut = _cutoff(int(days or 0))
        if cut is None:
            result[name] = 0
            continue
        # 工作流执行：只删已结束且超过保留期的（含软删）
        if model is WorkflowExecution:
            stmt = delete(WorkflowExecution).where(
                WorkflowExecution.created_at < cut,
                WorkflowExecution.state.in_(
                    ("succeeded", "failed", "canceled", "cancelled")
                ),
            )
        else:
            stmt = delete(model).where(model.created_at < cut)
        res = await db.execute(stmt)
        result[name] = int(res.rowcount or 0)
    await db.commit()
    return result


async def soft_delete_capability(db: AsyncSession, cap: Capability) -> Capability:
    cap.deleted_at = datetime.utcnow()
    if cap.status not in ("archived", "deprecated"):
        cap.status = "archived"
    await db.commit()
    await db.refresh(cap)
    return cap


async def restore_capability(db: AsyncSession, cap: Capability) -> Capability:
    cap.deleted_at = None
    await db.commit()
    await db.refresh(cap)
    return cap


async def purge_soft_deleted_capabilities(db: AsyncSession, *, older_than_days: int = 30) -> int:
    """硬删已软删超过 N 天的能力（调用方需自行处理关联）。"""
    cut = _cutoff(max(1, older_than_days))
    assert cut is not None
    rows = list(
        (
            await db.scalars(
                select(Capability).where(
                    Capability.deleted_at.is_not(None),
                    Capability.deleted_at < cut,
                )
            )
        ).all()
    )
    from app.services.capabilities import delete_capability_row

    for cap in rows:
        await delete_capability_row(db, cap, commit=False)
    await db.commit()
    return len(rows)
