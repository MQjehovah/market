"""AgentRuntime 对外服务：会话回合、审批恢复与无状态入口统一入口。"""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import AgentConversation, AgentMessage, AgentRun, Capability, ToolApproval
from app.services import agent_runner
from app.services.agent_runtime.definition import load_agent_definition
from app.services.agent_runtime.loop import run_react_loop
from app.services.agent_runtime.tools import _utcnow, prepare_runtime

EventCallback = Any


async def _history_messages(
    db: AsyncSession, conversation_id: str, limit: int = 20
) -> list[dict[str, str]]:
    rows = (
        await db.scalars(
            select(AgentMessage)
            .where(AgentMessage.conversation_id == conversation_id)
            .order_by(AgentMessage.created_at.asc())
        )
    ).all()
    history: list[dict[str, str]] = []
    for row in rows:
        if row.role not in ("user", "assistant"):
            continue
        content = (row.content or "").strip()
        if not content:
            continue
        history.append({"role": row.role, "content": content})
    if limit > 0:
        return history[-limit:]
    return history


async def _load_capability(db: AsyncSession, cap_id: str) -> Capability:
    cap = await db.scalar(
        select(Capability)
        .options(selectinload(Capability.artifacts))
        .where(Capability.id == cap_id)
    )
    if cap is None or cap.type != "agent":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Agent 能力缺失")
    return cap


def _system_content(prepared: Any) -> str:
    static = prepared.system_static or ""
    dynamic = (prepared.system_dynamic or "").strip()
    return f"{static}\n\n{dynamic}" if dynamic else static


async def run_chat_turn(
    db: AsyncSession,
    user: Any,
    cap: Capability,
    conversation: AgentConversation,
    message: str,
    *,
    credentials: tuple[str, str, str] | None = None,
    on_event: EventCallback | None = None,
) -> dict[str, Any]:
    """在会话中发送一条用户消息并运行 Agent；可能返回 completed 或 waiting_approval。"""
    text = (message or "").strip()
    if not text:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "消息内容不能为空")
    if credentials is None and not agent_runner.is_llm_configured():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Agent 运行时未配置模型网关，请完成企业登录或个人模型密钥配置",
        )
    definition = load_agent_definition(cap)
    history = await _history_messages(
        db, conversation.id, definition.runtime.context.max_history_messages
    )
    run = AgentRun(
        conversation_id=conversation.id,
        agent_id=cap.id,
        agent_name=cap.name,
        owner_id=user.id,
        status="running",
        input_text=text,
        state={},
        created_at=_utcnow(),
        updated_at=_utcnow(),
    )
    db.add(run)
    await db.flush()
    db.add(
        AgentMessage(
            conversation_id=conversation.id,
            role="user",
            content=text,
            run_id=run.id,
            created_at=_utcnow(),
        )
    )
    conversation.updated_at = _utcnow()
    await db.commit()

    ctx_token = agent_runner._llm_ctx.set(credentials) if credentials else None
    prepared = None
    try:
        prepared = await prepare_runtime(db, user, cap)
        messages = [
            {"role": "system", "content": _system_content(prepared)},
            *history,
            {"role": "user", "content": text},
        ]
        return await run_react_loop(
            db,
            user,
            cap,
            prepared,
            run_id=run.id,
            conversation_id=conversation.id,
            run=run,
            conversation=conversation,
            messages=messages,
            steps=[],
            round_idx=0,
            tool_calls_count=0,
            on_event=on_event,
            approval_mode="pause",
            started_mono=time.monotonic(),
        )
    except Exception as exc:
        await _mark_run_failed(db, run, exc)
        raise
    finally:
        if prepared is not None:
            await prepared.bridge.close()
        if ctx_token is not None:
            agent_runner._llm_ctx.reset(ctx_token)


async def run_stateless_agent(
    db: AsyncSession,
    user: Any,
    cap: Capability,
    task_text: str,
    *,
    max_iterations: int | None = None,
    extra_deps: list[dict[str, str]] | None = None,
    credentials: tuple[str, str, str] | None = None,
    on_event: EventCallback | None = None,
) -> dict[str, Any]:
    """无状态 Agent 运行：复用同一 Runtime，不写会话记忆，审批 fail-closed。"""
    if on_event is not None:
        await agent_runner._emit(on_event, {"type": "status", "phase": "resolving_deps"})
    prepared = await prepare_runtime(db, user, cap, extra_deps=extra_deps)
    if on_event is not None:
        await agent_runner._emit(on_event, {"type": "status", "phase": "ready"})
    ctx_token = agent_runner._llm_ctx.set(credentials) if credentials else None
    try:
        messages = [
            {"role": "system", "content": _system_content(prepared)},
            {"role": "user", "content": task_text},
        ]
        result = await run_react_loop(
            db,
            user,
            cap,
            prepared,
            run_id=f"task:{uuid.uuid4()}",
            conversation_id="",
            run=None,
            conversation=None,
            messages=messages,
            steps=[],
            round_idx=0,
            tool_calls_count=0,
            on_event=on_event,
            approval_mode="reject",
            started_mono=time.monotonic(),
            max_iterations=max_iterations,
            count_all_tool_calls=True,
            usage_action="agent_run",
            usage_payload={"task": task_text[:500]},
        )
        return {
            "mode": "llm",
            "output": result.get("output") or "",
            "runtime": prepared.runtime,
            "tool_calls": result.get("tool_calls", 0),
            "steps": result.get("steps") or [],
        }
    finally:
        await prepared.bridge.close()
        if ctx_token is not None:
            agent_runner._llm_ctx.reset(ctx_token)


async def _mark_run_failed(db: AsyncSession, run: AgentRun, error: Exception) -> None:
    try:
        run.status = "failed"
        run.error = str(getattr(error, "detail", None) or error)[:1000]
        run.updated_at = _utcnow()
        run.finished_at = _utcnow()
        await db.commit()
    except Exception:  # noqa: BLE001
        await db.rollback()


async def resume_run(
    db: AsyncSession,
    run: AgentRun,
    *,
    credentials: tuple[str, str, str] | None = None,
    on_event: EventCallback | None = None,
) -> dict[str, Any]:
    """审批全部决定后，从检查点恢复一次 waiting_approval 的 Agent 运行。"""
    if run.status != "waiting_approval":
        raise HTTPException(status.HTTP_409_CONFLICT, "该运行当前不在等待审批")
    conversation = await db.get(AgentConversation, run.conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")
    from app.models import User

    owner = await db.get(User, run.owner_id)
    if owner is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话用户不存在")
    cap = await _load_capability(db, conversation.agent_id)
    approvals = list(
        (
            await db.scalars(
                select(ToolApproval).where(ToolApproval.run_id == run.id)
            )
        ).all()
    )
    decisions = {row.tool_call_id: row for row in approvals}
    state = dict(run.state or {})
    messages = list(state.get("messages") or [])
    pending = list(state.get("pending_tool_calls") or [])
    steps = list(state.get("steps") or [])
    round_idx = int(state.get("round_idx") or 0)
    tool_calls_count = int(state.get("tool_calls_count") or 0)
    if credentials is None and not agent_runner.is_llm_configured():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Agent 运行时未配置模型网关，无法恢复执行",
        )
    run.status = "running"
    run.updated_at = _utcnow()
    await db.commit()
    ctx_token = agent_runner._llm_ctx.set(credentials) if credentials else None
    prepared = None
    try:
        prepared = await prepare_runtime(db, owner, cap)
        return await run_react_loop(
            db,
            owner,
            cap,
            prepared,
            run_id=run.id,
            conversation_id=conversation.id,
            run=run,
            conversation=conversation,
            messages=messages,
            steps=steps,
            round_idx=round_idx,
            tool_calls_count=tool_calls_count,
            on_event=on_event,
            pending_tool_calls=pending,
            decisions=decisions,
            approval_mode="pause",
            started_mono=time.monotonic(),
        )
    except Exception as exc:
        await _mark_run_failed(db, run, exc)
        raise
    finally:
        if prepared is not None:
            await prepared.bridge.close()
        if ctx_token is not None:
            agent_runner._llm_ctx.reset(ctx_token)
