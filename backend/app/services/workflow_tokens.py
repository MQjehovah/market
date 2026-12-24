"""工作流 Webhook 触发令牌：后端生成、加密存库、按逻辑能力名共享。

令牌不再随 workflow.json 下发；触发时只校验后端保存的令牌。
旧能力包里自带的 ``trigger.token`` 会在首次登记时被迁移进来，保证存量集成不失效。
"""

from __future__ import annotations

import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import WorkflowTriggerToken
from app.services.secret_vault import decrypt_value, encrypt_value

TRIGGER_TOKEN_HEADER = "X-Workflow-Token"


def generate_trigger_token() -> str:
    """生成高强度随机令牌（48 位十六进制）。"""
    return secrets.token_hex(24)


def _cap_name(name: str) -> str:
    return (name or "").strip()


async def _find_row(db: AsyncSession, capability_name: str) -> WorkflowTriggerToken | None:
    cap_name = _cap_name(capability_name)
    if not cap_name:
        return None
    return await db.scalar(
        select(WorkflowTriggerToken).where(
            WorkflowTriggerToken.capability_name == cap_name
        )
    )


async def get_trigger_token(db: AsyncSession, capability_name: str) -> str | None:
    """读取后端保存的令牌明文；未登记返回 None。"""
    row = await _find_row(db, capability_name)
    if row is None or not str(row.token_ciphertext or "").strip():
        return None
    return decrypt_value(row.token_ciphertext)


async def ensure_trigger_token(
    db: AsyncSession,
    capability_name: str,
    *,
    legacy_token: str = "",
    updated_by: str = "",
) -> str:
    """确保该能力名有后端令牌并返回明文。

    - 已有令牌：原样返回（不会被 workflow.json 里的旧值覆盖）；
    - 无令牌：优先沿用旧包里的 ``trigger.token``（平滑迁移），否则生成新的随机令牌。
    """
    cap_name = _cap_name(capability_name)
    row = await _find_row(db, cap_name)
    if row is not None and str(row.token_ciphertext or "").strip():
        return decrypt_value(row.token_ciphertext)
    token = str(legacy_token or "").strip() or generate_trigger_token()
    cipher = encrypt_value(token)
    if row is None:
        row = WorkflowTriggerToken(
            capability_name=cap_name,
            token_ciphertext=cipher,
            updated_by=updated_by or "",
        )
        db.add(row)
    else:
        row.token_ciphertext = cipher
        if updated_by:
            row.updated_by = updated_by
    await db.flush()
    return token


async def rotate_trigger_token(
    db: AsyncSession, capability_name: str, *, updated_by: str = ""
) -> str:
    """重置令牌：生成新随机值覆盖旧值，旧令牌立即失效。"""
    cap_name = _cap_name(capability_name)
    token = generate_trigger_token()
    cipher = encrypt_value(token)
    row = await _find_row(db, cap_name)
    if row is None:
        row = WorkflowTriggerToken(
            capability_name=cap_name,
            token_ciphertext=cipher,
            updated_by=updated_by or "",
        )
        db.add(row)
    else:
        row.token_ciphertext = cipher
        if updated_by:
            row.updated_by = updated_by
    await db.flush()
    return token
