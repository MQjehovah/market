"""AgentRuntime 对外服务：会话回合、审批恢复与无状态入口统一入口。"""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import (
    AgentConversation,
    AgentConversationSummary,
    AgentMessage,
    AgentRun,
    Capability,
    ToolApproval,
)
from app.services import agent_runner
from app.services.agent_runtime.background import enqueue_job
from app.services.agent_runtime.definition import load_agent_definition
from app.services.agent_runtime.loop import dispatch_agent_loop
from app.services.agent_runtime.memory import detect_correction, record_correction
from app.services.agent_runtime.tools import _utcnow, prepare_runtime
from app.services.capability_secrets import is_service_identity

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


def _is_shared_context(conversation: AgentConversation | None) -> bool:
    if conversation is None:
        return False
    if (conversation.channel or "").lower() in ("group", "im-group"):
        return True
    context = conversation.context or {}
    return bool(context.get("group_context") or context.get("shared_context"))


async def _conversation_summary(db: AsyncSession, conversation_id: str) -> str:
    row = await db.scalar(
        select(AgentConversationSummary).where(
            AgentConversationSummary.conversation_id == conversation_id
        )
    )
    return (row.summary or "").strip() if row is not None else ""


async def _enqueue_post_run_jobs(
    db: AsyncSession,
    user: Any,
    cap: Capability,
    prepared: Any,
    *,
    run: AgentRun | None,
    conversation: AgentConversation | None,
    result: dict[str, Any],
    task_text: str,
    messages: list[dict[str, Any]],
) -> None:
    if result.get("status") != "completed":
        return
    runtime = prepared.definition.runtime
    run_id = str((run.id if run is not None else result.get("run_id")) or "")
    conversation_id = str(
        (conversation.id if conversation is not None else result.get("conversation_id")) or ""
    )
    service_identity = is_service_identity(user)
    model_capability = getattr(prepared.llm_capability, "name", "") or ""
    model_version = getattr(prepared.llm_capability, "version", "") or ""
    queued = False
    if conversation is not None and run is not None:
        non_system = [m for m in messages if m.get("role") != "system"]
        turn_messages = len(non_system) + (1 if result.get("output") else 0)
        threshold = max(2, int(runtime.context.sliding_window_size or 10))
        if turn_messages >= threshold:
            await enqueue_job(
                db,
                "session_summary",
                {
                    "conversation_id": conversation.id,
                    "agent_name": cap.name,
                    "user_id": getattr(user, "id", ""),
                    "service_identity": service_identity,
                    "model_capability": model_capability,
                    "model_version": model_version,
                },
                idempotency_key=f"summary:{conversation.id}:{run.id}",
            )
            queued = True
    if runtime.reflection.enabled and runtime.reflection.trigger == "on_finish":
        snapshot = []
        for message in messages[-30:]:
            role = message.get("role")
            if role not in ("user", "assistant", "tool"):
                continue
            snapshot.append(
                {
                    "role": role,
                    "content": agent_runner._clip(str(message.get("content") or ""), 2000),
                    "tool_calls": message.get("tool_calls") or [],
                }
            )
        await enqueue_job(
            db,
            "task_reflection",
            {
                "agent_name": cap.name,
                "user_id": getattr(user, "id", ""),
                "run_id": run_id,
                "conversation_id": conversation_id,
                "task": task_text[:2000],
                "messages": snapshot,
                "save_to_memory": bool(runtime.reflection.save_to_memory),
                "service_identity": service_identity,
                "model_capability": model_capability,
                "model_version": model_version,
            },
            idempotency_key=f"reflection:{run_id}" if run_id else None,
        )
        queued = True
    if queued:
        await db.commit()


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
    shared_context = _is_shared_context(conversation)
    history = await _history_messages(
        db, conversation.id, definition.runtime.context.max_history_messages
    )
    rolling_summary = await _conversation_summary(db, conversation.id)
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
    correction_added = False
    if (
        definition.runtime.memory.enabled
        and not shared_context
        and not is_service_identity(user)
        and detect_correction(text)
    ):
        item = await record_correction(
            db,
            agent_name=cap.name,
            owner_user_id=user.id,
            content=text,
        )
        correction_added = item is not None
    conversation.updated_at = _utcnow()
    await db.commit()
    if correction_added and on_event is not None:
        await agent_runner._emit(on_event, {"type": "memory_updated", "category": "correction"})

    ctx_token = agent_runner._llm_ctx.set(credentials) if credentials else None
    prepared = None
    try:
        prepared = await prepare_runtime(
            db,
            user,
            cap,
            task_text=text,
            shared_context=shared_context,
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _system_content(prepared)},
        ]
        if rolling_summary:
            messages.extend(
                [
                    {"role": "user", "content": f"[历史对话摘要]\n{rolling_summary}"},
                    {"role": "assistant", "content": "已了解历史摘要，继续对话。"},
                ]
            )
        messages.extend(history)
        messages.append({"role": "user", "content": text})
        result = await dispatch_agent_loop(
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
        await _enqueue_post_run_jobs(
            db,
            user,
            cap,
            prepared,
            run=run,
            conversation=conversation,
            result=result,
            task_text=text,
            messages=messages,
        )
        return result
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
    ctx_token = agent_runner._llm_ctx.set(credentials) if credentials else None
    prepared = None
    try:
        prepared = await prepare_runtime(
            db, user, cap, extra_deps=extra_deps, task_text=task_text
        )
        if on_event is not None:
            await agent_runner._emit(on_event, {"type": "status", "phase": "ready"})
        messages = [
            {"role": "system", "content": _system_content(prepared)},
            {"role": "user", "content": task_text},
        ]
        result = await dispatch_agent_loop(
            db,
            user,
            cap,
            prepared,
            run_id=str(uuid.uuid4()),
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
        await _enqueue_post_run_jobs(
            db,
            user,
            cap,
            prepared,
            run=None,
            conversation=None,
            result=result,
            task_text=task_text,
            messages=messages,
        )
        payload = {
            "mode": "llm",
            "output": result.get("output") or "",
            "runtime": prepared.runtime,
            "tool_calls": result.get("tool_calls", 0),
            "steps": result.get("steps") or [],
        }
        for key in ("model_capability", "gateway_request_id", "gateway_usage"):
            if key in result:
                payload[key] = result[key]
        return payload
    finally:
        if prepared is not None:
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
        shared_context = _is_shared_context(conversation)
        prepared = await prepare_runtime(
            db,
            owner,
            cap,
            task_text=run.input_text or "",
            shared_context=shared_context,
        )
        result = await dispatch_agent_loop(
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
            gateway_meta=dict(state.get("gateway_meta") or {}),
            loop_state=state,
        )
        await _enqueue_post_run_jobs(
            db,
            owner,
            cap,
            prepared,
            run=run,
            conversation=conversation,
            result=result,
            task_text=run.input_text or "",
            messages=messages,
        )
        return result
    except Exception as exc:
        await _mark_run_failed(db, run, exc)
        raise
    finally:
        if prepared is not None:
            await prepared.bridge.close()
        if ctx_token is not None:
            agent_runner._llm_ctx.reset(ctx_token)
