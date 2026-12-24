"""通用 ReAct 循环：上下文压缩、工具调用、审批暂停恢复。"""

from __future__ import annotations

import time
import uuid
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentConversation, AgentMessage, AgentRun, Capability, ToolApproval
from app.services import agent_runner
from app.services.agent_runtime.tools import (
    PreparedRuntime,
    emit_pause,
    process_tool_batch,
    tool_call_name,
)
from app.services.marketplace import record_usage
from app.services.runtime_settings import agent_max_iterations
from app.services.tool_governance import resolve_tool_effect

EventCallback = Any
_MESSAGE_TOOL_CLIP = 6000


def _utcnow():
    from app.services.agent_runtime.tools import _utcnow as utcnow

    return utcnow()


async def _finish_with_output(
    db: AsyncSession,
    user: Any,
    cap: Capability,
    conversation: AgentConversation | None,
    run: AgentRun | None,
    output: str,
    steps: list[dict[str, Any]],
    tool_calls_count: int,
    started_mono: float,
    *,
    run_id: str = "",
    conversation_id: str = "",
    context_stats: dict[str, Any] | None = None,
    usage_action: str = "agent_chat",
    usage_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    duration_ms = int((time.monotonic() - started_mono) * 1000)
    if conversation is not None and run is not None:
        assistant = AgentMessage(
            conversation_id=conversation.id,
            role="assistant",
            content=output,
            run_id=run.id,
            created_at=_utcnow(),
        )
        db.add(assistant)
        run.status = "completed"
        run.output_text = output
        run.error = ""
        state: dict[str, Any] = {"steps": steps[-100:]}
        if context_stats is not None:
            state["context_stats"] = context_stats
        run.state = state
        run.finished_at = _utcnow()
        run.updated_at = _utcnow()
        conversation.updated_at = _utcnow()
        if not (conversation.title or "").strip() and (run.input_text or "").strip():
            conversation.title = run.input_text.strip().splitlines()[0][:40]
        await db.flush()
        await record_usage(
            db,
            user,
            cap,
            "agent_chat",
            {
                "conversation_id": conversation.id,
                "run_id": run.id,
                "input": (run.input_text or "")[:500],
                "tool_calls": tool_calls_count,
            },
            duration_ms=duration_ms,
            conversation_id=conversation.id,
        )
        await db.commit()
        return {
            "status": "completed",
            "run_id": run.id,
            "conversation_id": conversation.id,
            "output": output,
            "tool_calls": tool_calls_count,
            "steps": steps,
            "message_id": assistant.id,
        }

    payload = dict(usage_payload or {})
    payload["tool_calls"] = tool_calls_count
    await record_usage(
        db,
        user,
        cap,
        usage_action,
        payload,
        duration_ms=duration_ms,
        conversation_id=conversation_id,
    )
    await db.commit()
    return {
        "status": "completed",
        "run_id": run_id,
        "conversation_id": conversation_id,
        "output": output,
        "tool_calls": tool_calls_count,
        "steps": steps,
    }


async def run_react_loop(
    db: AsyncSession,
    user: Any,
    cap: Capability,
    prepared: PreparedRuntime,
    *,
    run_id: str,
    conversation_id: str,
    run: AgentRun | None = None,
    conversation: AgentConversation | None = None,
    messages: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    round_idx: int,
    tool_calls_count: int,
    on_event: EventCallback | None,
    pending_tool_calls: list[dict[str, Any]] | None = None,
    decisions: dict[str, ToolApproval] | None = None,
    approval_mode: str = "pause",
    started_mono: float | None = None,
    max_iterations: int | None = None,
    count_all_tool_calls: bool = False,
    usage_action: str = "agent_chat",
    usage_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = started_mono if started_mono is not None else time.monotonic()
    llm_client = httpx.AsyncClient(timeout=300)
    stream_mode = on_event is not None
    last_context_stats: dict[str, Any] | None = None
    context_manager = prepared.context_manager
    try:
        if pending_tool_calls:
            contents, executed = await process_tool_batch(
                db,
                user,
                cap,
                run_id=run_id,
                conversation_id=conversation_id,
                prepared=prepared,
                tool_calls=pending_tool_calls,
                decisions=decisions,
                steps=steps,
                on_event=on_event,
                approval_mode=approval_mode,
            )
            tool_calls_count += executed
            for tc, content in zip(pending_tool_calls, contents):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc.get("id") or ""),
                        "content": agent_runner._clip(content, _MESSAGE_TOOL_CLIP),
                    }
                )
            decisions = None

        iterations = (
            max_iterations
            if max_iterations is not None
            else (
                prepared.definition.runtime.loop.max_iterations
                or agent_max_iterations()
                or agent_runner.DEFAULT_MAX_ITERATIONS
            )
        )
        while round_idx < iterations:
            round_idx += 1
            await agent_runner._emit(on_event, {"type": "round_start", "round": round_idx})
            compressed, stats = await context_manager.compress_if_needed(
                messages, prepared.tools
            )
            messages = compressed
            last_context_stats = stats.as_dict()
            if on_event is not None:
                await agent_runner._emit(
                    on_event, {"type": "context_stats", "stats": last_context_stats}
                )
            if stream_mode:
                message = await agent_runner._chat_completion_stream(
                    messages,
                    prepared.tools,
                    on_event=on_event,
                    emit_tokens=True,
                    client=llm_client,
                )
            else:
                data = await agent_runner._chat_completion(
                    messages, prepared.tools, client=llm_client
                )
                choice = (data.get("choices") or [{}])[0]
                message = choice.get("message") or {}
            tool_calls_msg = message.get("tool_calls")
            if tool_calls_msg:
                for tc in tool_calls_msg:
                    if not tc.get("id"):
                        tc["id"] = f"call_{uuid.uuid4().hex[:16]}"
                messages.append(
                    {
                        "role": "assistant",
                        "content": message.get("content") or "",
                        "tool_calls": tool_calls_msg,
                    }
                )
                needs_approval = False
                if approval_mode == "pause":
                    for tc in tool_calls_msg:
                        if (
                            await resolve_tool_effect(db, cap.name, tool_call_name(tc))
                            == "require_approval"
                        ):
                            needs_approval = True
                            break
                if (
                    needs_approval
                    and approval_mode == "pause"
                    and run is not None
                    and conversation is not None
                ):
                    return await emit_pause(
                        db,
                        run=run,
                        conversation=conversation,
                        user=user,
                        cap=cap,
                        messages=messages,
                        steps=steps,
                        round_idx=round_idx,
                        tool_calls_count=tool_calls_count,
                        tool_calls=tool_calls_msg,
                        on_event=on_event,
                        context_stats=last_context_stats,
                    )
                contents, executed = await process_tool_batch(
                    db,
                    user,
                    cap,
                    run_id=run_id,
                    conversation_id=conversation_id,
                    prepared=prepared,
                    tool_calls=tool_calls_msg,
                    decisions=decisions,
                    steps=steps,
                    on_event=on_event,
                    approval_mode=approval_mode,
                )
                tool_calls_count += (
                    len(tool_calls_msg) if count_all_tool_calls else executed
                )
                for tc, content in zip(tool_calls_msg, contents):
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(tc.get("id") or ""),
                            "content": agent_runner._clip(content, _MESSAGE_TOOL_CLIP),
                        }
                    )
                continue

            output = str(message.get("content") or "")
            if conversation is None:
                steps.append({"kind": "output", "output": agent_runner._clip(output)})
            return await _finish_with_output(
                db,
                user,
                cap,
                conversation,
                run,
                output,
                steps,
                tool_calls_count,
                started,
                run_id=run_id,
                conversation_id=conversation_id,
                context_stats=last_context_stats,
                usage_action=usage_action,
                usage_payload=usage_payload,
            )

        if conversation is not None:
            output = "（已达到最大工具调用轮数限制，任务已截断）"
        else:
            output = f"（达到最大迭代次数 {iterations}，任务未完成）"
        return await _finish_with_output(
            db,
            user,
            cap,
            conversation,
            run,
            output,
            steps,
            tool_calls_count,
            started,
            run_id=run_id,
            conversation_id=conversation_id,
            context_stats=last_context_stats,
            usage_action=usage_action,
            usage_payload=usage_payload,
        )
    finally:
        await llm_client.aclose()
