"""通用 ReAct 循环：上下文压缩、工具调用、审批暂停恢复。"""

from __future__ import annotations

import time
import uuid
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentConversation, AgentMessage, AgentRun, Capability, ToolApproval
from app.services import agent_runner
from app.services.agent_runtime.llm import LLMModuleExecutor
from app.services.agent_runtime.team import TeamOrchestrator, parse_team_definition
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


def _merge_gateway_meta(aggregate: dict[str, Any], meta: dict[str, Any]) -> None:
    if not isinstance(meta, dict) or not meta:
        return
    module_name = meta.get("llm_module") or meta.get("model_capability")
    if module_name:
        aggregate["llm_module"] = module_name
    if meta.get("request_id"):
        aggregate["gateway_request_id"] = meta["request_id"]
    usage = meta.get("usage")
    if isinstance(usage, dict):
        current = aggregate.get("gateway_usage")
        if not isinstance(current, dict):
            current = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            try:
                value = int(usage.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            current[key] = int(current.get(key) or 0) + value
        aggregate["gateway_usage"] = current
    else:
        aggregate.setdefault("gateway_usage", "not_provided")
    requests = aggregate.setdefault("gateway_requests", [])
    requests.append(
        {
            "request_id": str(meta.get("request_id") or ""),
            "model": str(meta.get("exit_model") or ""),
            "usage": usage if isinstance(usage, dict) else "not_provided",
        }
    )
    aggregate["gateway_requests"] = requests[-20:]


def _gateway_result_fields(gateway_meta: dict[str, Any] | None) -> dict[str, Any]:
    meta = gateway_meta or {}
    if not meta:
        return {}
    fields = {
        "llm_module": str(meta.get("llm_module") or ""),
        "gateway_request_id": str(meta.get("gateway_request_id") or ""),
        "gateway_usage": meta.get("gateway_usage", "not_provided"),
    }
    return fields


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
    gateway_meta: dict[str, Any] | None = None,
    extra_state: dict[str, Any] | None = None,
    truncated: bool = False,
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
        if gateway_meta:
            state.update(_gateway_result_fields(gateway_meta))
            state["gateway_requests"] = list(gateway_meta.get("gateway_requests") or [])
        if extra_state:
            state.update(extra_state)
        if truncated:
            state["truncated"] = True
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
            allow_draft=True,
        )
        await db.commit()
        result = {
            "status": "completed",
            "run_id": run.id,
            "conversation_id": conversation.id,
            "output": output,
            "tool_calls": tool_calls_count,
            "steps": steps,
            "message_id": assistant.id,
            "truncated": bool(truncated),
        }
        result.update(_gateway_result_fields(gateway_meta))
        return result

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
        allow_draft=True,
    )
    await db.commit()
    result = {
        "status": "completed",
        "run_id": run_id,
        "conversation_id": conversation_id,
        "output": output,
        "tool_calls": tool_calls_count,
        "steps": steps,
        "truncated": bool(truncated),
    }
    result.update(_gateway_result_fields(gateway_meta))
    return result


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
    gateway_meta: dict[str, Any] | None = None,
    loop_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = started_mono if started_mono is not None else time.monotonic()
    llm_client = httpx.AsyncClient(timeout=300)
    stream_mode = on_event is not None
    last_context_stats: dict[str, Any] | None = None
    context_manager = prepared.context_manager
    gateway_meta = dict(gateway_meta or {})
    executor = getattr(prepared, "llm_executor", None)
    if executor is None:
        executor = LLMModuleExecutor(
            db,
            user,
            module=getattr(prepared, "llm_module", None),
            temperature=getattr(prepared.definition.runtime.model, "temperature", None),
        )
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
                message = await executor.chat(
                    messages,
                    prepared.tools,
                    stream=True,
                    on_event=on_event,
                    emit_tokens=True,
                    client=llm_client,
                )
            else:
                message = await executor.chat(
                    messages,
                    prepared.tools,
                    stream=False,
                    client=llm_client,
                )
            if hasattr(executor, "consume_meta"):
                _merge_gateway_meta(gateway_meta, executor.consume_meta())
            tool_calls_msg = message.get("tool_calls")
            if tool_calls_msg:
                for tc in tool_calls_msg:
                    if not tc.get("id"):
                        tc["id"] = f"call_{uuid.uuid4().hex[:16]}"
                messages.append(_assistant_payload(message, tool_calls=tool_calls_msg))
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
                        extra_state={"gateway_meta": gateway_meta},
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
                    reasoning=str(message.get("reasoning_content") or ""),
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
                gateway_meta=gateway_meta,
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
            gateway_meta=gateway_meta,
            truncated=True,
        )
    finally:
        await llm_client.aclose()

_PLAN_PROMPT = "【制定计划】请先分析任务并给出简要执行计划，不要调用工具。"
_EVAL_PROMPT = (
    "【评估进展】请判断当前任务目标是否已经达成。只输出 JSON 对象："
    '{"goal_met": true 或 false, "assessment": "简短评估", "next_step": "下一步建议"}。'
)


def _make_executor(db: AsyncSession, user: Any, prepared: PreparedRuntime) -> Any:
    executor = getattr(prepared, "llm_executor", None)
    if executor is not None:
        return executor
    return LLMModuleExecutor(
        db,
        user,
        module=getattr(prepared, "llm_module", None),
        temperature=getattr(prepared.definition.runtime.model, "temperature", None),
    )


async def _call_llm(
    executor: Any,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    *,
    stream: bool,
    on_event: EventCallback | None,
    client: Any,
    gateway_meta: dict[str, Any],
    emit_tokens: bool = True,
) -> dict[str, Any]:
    message = await executor.chat(
        messages,
        tools or [],
        stream=stream,
        on_event=on_event,
        emit_tokens=emit_tokens,
        client=client,
    )
    if hasattr(executor, "consume_meta"):
        _merge_gateway_meta(gateway_meta, executor.consume_meta())
    return message if isinstance(message, dict) else {"role": "assistant", "content": str(message)}


def _ensure_tool_ids(tool_calls: list[dict[str, Any]]) -> None:
    for tc in tool_calls:
        if not tc.get("id"):
            tc["id"] = f"call_{uuid.uuid4().hex[:16]}"


def _assistant_payload(
    message: dict[str, Any],
    *,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "role": "assistant",
        "content": content if content is not None else (message.get("content") or ""),
    }
    calls = tool_calls if tool_calls is not None else message.get("tool_calls")
    if calls:
        payload["tool_calls"] = calls
    reasoning = message.get("reasoning_content")
    if reasoning:
        payload["reasoning_content"] = reasoning
    return payload


async def _needs_approval(
    db: AsyncSession, cap: Capability, tool_calls: list[dict[str, Any]], approval_mode: str
) -> bool:
    if approval_mode != "pause":
        return False
    for tc in tool_calls:
        if await resolve_tool_effect(db, cap.name, tool_call_name(tc)) == "require_approval":
            return True
    return False


def _parse_eval_payload(content: str) -> dict[str, Any]:
    parsed = TeamOrchestrator.parse_eval_json(content)
    if "goal_met" in parsed:
        goal_met = bool(parsed.get("goal_met"))
    elif "passed" in parsed:
        goal_met = bool(parsed.get("passed"))
    else:
        text = (content or "").lower()
        goal_met = not any(
            token in text for token in ("未达成", "未完成", "不通过", "false", "not met")
        )
    return {
        "goal_met": goal_met,
        "assessment": str(parsed.get("assessment") or parsed.get("summary") or content or "")[:1000],
        "next_step": str(parsed.get("next_step") or parsed.get("suggestion") or "")[:1000],
    }


async def run_reflective_loop(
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
    gateway_meta: dict[str, Any] | None = None,
    loop_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reflective 循环：plan -> execute -> evaluate -> adjust/finish，保留审批检查点。"""
    started = started_mono if started_mono is not None else time.monotonic()
    llm_client = httpx.AsyncClient(timeout=300)
    stream_mode = on_event is not None
    gateway_meta = dict(gateway_meta or {})
    state = dict(loop_state or {})
    phase = str(state.get("loop_phase") or "plan")
    plan_text = str(state.get("plan_text") or "")
    eval_count = int(state.get("eval_count") or 0)
    phase_rounds = int(state.get("phase_rounds") or 0)
    eval_feedback = str(state.get("eval_feedback") or "")
    last_goal_met = bool(state.get("last_goal_met"))
    candidate_output: str | None = state.get("candidate_output")
    candidate_reasoning = str(state.get("candidate_reasoning") or "")
    context_manager = prepared.context_manager
    executor = _make_executor(db, user, prepared)
    last_context_stats: dict[str, Any] | None = state.get("context_stats")
    max_before_eval = max(
        1, int(prepared.definition.runtime.loop.max_execute_rounds_before_eval or 3)
    )
    max_evals = 3
    iterations = (
        max_iterations
        if max_iterations is not None
        else (
            prepared.definition.runtime.loop.max_iterations
            or agent_max_iterations()
            or agent_runner.DEFAULT_MAX_ITERATIONS
        )
    )

    def _finish(parts_output: str, *, truncated: bool = False) -> Any:
        return _finish_with_output(
            db,
            user,
            cap,
            conversation,
            run,
            parts_output,
            steps,
            tool_calls_count,
            started,
            run_id=run_id,
            conversation_id=conversation_id,
            context_stats=last_context_stats,
            usage_action=usage_action,
            usage_payload=usage_payload,
            gateway_meta=gateway_meta,
            extra_state={
                "loop_phase": "completed",
                "plan_text": plan_text,
                "eval_count": eval_count,
            },
            truncated=truncated,
        )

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
            pending_tool_calls = None
            decisions = None
            phase = "execute"
            phase_rounds += 1
            if phase_rounds >= max_before_eval and eval_count < max_evals:
                phase = "evaluate"

        if phase == "plan":
            await agent_runner._emit(on_event, {"type": "loop_phase", "phase": "plan"})
            messages.append({"role": "user", "content": _PLAN_PROMPT})
            plan_message = await _call_llm(
                executor,
                messages,
                None,
                stream=False,
                on_event=on_event,
                client=llm_client,
                gateway_meta=gateway_meta,
            )
            plan_text = str(plan_message.get("content") or "").strip() or "已制定执行计划。"
            messages.append(_assistant_payload(plan_message, content=plan_text))
            phase = "execute"
            phase_rounds = 0
            await agent_runner._emit(
                on_event, {"type": "loop_phase", "phase": "execute"}
            )

        while round_idx < iterations:
            if phase == "evaluate":
                eval_count += 1
                await agent_runner._emit(
                    on_event,
                    {"type": "loop_phase", "phase": "evaluate", "eval_count": eval_count},
                )
                eval_messages = [
                    *messages,
                    {"role": "user", "content": _EVAL_PROMPT},
                ]
                eval_message = await _call_llm(
                    executor,
                    eval_messages,
                    None,
                    stream=False,
                    on_event=on_event,
                    client=llm_client,
                    gateway_meta=gateway_meta,
                )
                parsed = _parse_eval_payload(str(eval_message.get("content") or ""))
                assessment = parsed["assessment"]
                next_step = parsed["next_step"]
                goal_met = parsed["goal_met"]
                eval_feedback = assessment
                await agent_runner._emit(
                    on_event,
                    {
                        "type": "loop_phase",
                        "phase": "adjust",
                        "goal_met": goal_met,
                        "assessment": assessment,
                        "next_step": next_step,
                        "eval_count": eval_count,
                    },
                )
                if goal_met and candidate_output is not None:
                    if conversation is None:
                        steps.append({"kind": "output", "output": agent_runner._clip(candidate_output)})
                    return await _finish(candidate_output)
                if goal_met:
                    last_goal_met = True
                    messages.append(
                        {
                            "role": "user",
                            "content": "[阶段评估] 目标已达成。请直接给出最终答复，不再调用工具。",
                        }
                    )
                    phase = "execute"
                    phase_rounds = 0
                    continue
                if candidate_output is not None:
                    candidate_payload: dict[str, Any] = {
                        "role": "assistant",
                        "content": candidate_output,
                    }
                    if candidate_reasoning:
                        candidate_payload["reasoning_content"] = candidate_reasoning
                    messages.append(candidate_payload)
                    candidate_output = None
                    candidate_reasoning = ""
                feedback_text = f"[阶段评估反馈] 目标尚未达成。评估：{assessment}"
                if next_step:
                    feedback_text += f" 下一步：{next_step}"
                messages.append({"role": "user", "content": feedback_text})
                phase = "execute"
                phase_rounds = 0
                continue

            round_idx += 1
            await agent_runner._emit(
                on_event, {"type": "round_start", "round": round_idx, "phase": "execute"}
            )
            compressed, stats = await context_manager.compress_if_needed(
                messages, prepared.tools
            )
            messages = compressed
            last_context_stats = stats.as_dict()
            if on_event is not None:
                await agent_runner._emit(
                    on_event, {"type": "context_stats", "stats": last_context_stats}
                )
            message = await _call_llm(
                executor,
                messages,
                prepared.tools,
                stream=stream_mode,
                on_event=on_event,
                client=llm_client,
                gateway_meta=gateway_meta,
            )
            tool_calls_msg = message.get("tool_calls")
            if tool_calls_msg:
                _ensure_tool_ids(tool_calls_msg)
                messages.append(_assistant_payload(message, tool_calls=tool_calls_msg))
                if (
                    await _needs_approval(db, cap, tool_calls_msg, approval_mode)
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
                        extra_state={
                            "loop_phase": "execute",
                            "plan_text": plan_text,
                            "eval_count": eval_count,
                            "phase_rounds": phase_rounds,
                            "eval_feedback": eval_feedback,
                            "last_goal_met": last_goal_met,
                            "gateway_meta": gateway_meta,
                        },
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
                    reasoning=str(message.get("reasoning_content") or ""),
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
                phase_rounds += 1
                if phase_rounds >= max_before_eval and eval_count < max_evals:
                    phase = "evaluate"
                continue
            output = str(message.get("content") or "")
            if last_goal_met or eval_count >= max_evals:
                if conversation is None:
                    steps.append({"kind": "output", "output": agent_runner._clip(output)})
                return await _finish(output)
            candidate_output = output
            candidate_reasoning = str(message.get("reasoning_content") or "")
            phase = "evaluate"

        output = (
            "（已达到最大工具调用轮数限制，任务已截断）"
            if conversation is not None
            else f"（达到最大迭代次数 {iterations}，任务未完成）"
        )
        return await _finish(output, truncated=True)
    finally:
        await llm_client.aclose()


async def run_team_loop(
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
    gateway_meta: dict[str, Any] | None = None,
    loop_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Team 循环：按 TEAM.md 角色流水线执行，角色上下文隔离，支持审核失败回退。"""
    definition = parse_team_definition(cap)
    if not definition.roles:
        return await run_reflective_loop(
            db,
            user,
            cap,
            prepared,
            run_id=run_id,
            conversation_id=conversation_id,
            run=run,
            conversation=conversation,
            messages=messages,
            steps=steps,
            round_idx=round_idx,
            tool_calls_count=tool_calls_count,
            on_event=on_event,
            pending_tool_calls=pending_tool_calls,
            decisions=decisions,
            approval_mode=approval_mode,
            started_mono=started_mono,
            max_iterations=max_iterations,
            count_all_tool_calls=count_all_tool_calls,
            usage_action=usage_action,
            usage_payload=usage_payload,
            gateway_meta=gateway_meta,
            loop_state=loop_state,
        )
    started = started_mono if started_mono is not None else time.monotonic()
    llm_client = httpx.AsyncClient(timeout=300)
    stream_mode = on_event is not None
    gateway_meta = dict(gateway_meta or {})
    state = dict(loop_state or {})
    team_state = dict(state.get("team_state") or {})
    orchestrator = TeamOrchestrator(
        definition, max_loops=prepared.definition.runtime.loop.max_team_loops
    )
    role_index = int(team_state.get("role_index") or 0)
    role_index = max(0, min(role_index, len(definition.roles) - 1))
    stage_outputs = list(team_state.get("stage_outputs") or [])
    cycle = int(team_state.get("cycle") or 0)
    feedback = str(team_state.get("feedback") or "")
    role_round_idx = int(team_state.get("role_round_idx") or 0)
    current_role = definition.roles[role_index]
    if pending_tool_calls and messages:
        role_messages = list(messages)
    else:
        role_messages = orchestrator.build_messages(
            current_role,
            run.input_text if run is not None else "",
            blackboard=stage_outputs,
            extra_feedback=feedback
            if current_role.name == definition.dev_role and feedback
            else "",
            system_static=prepared.system_static,
            system_dynamic=prepared.system_dynamic,
        )
        await agent_runner._emit(
            on_event,
            {
                "type": "team_stage",
                "stage": current_role.name,
                "status": "start",
                "role_index": role_index,
                "cycle": cycle,
            },
        )
    task_text = (
        run.input_text
        if run is not None
        else next(
            (
                str(m.get("content") or "")
                for m in messages
                if m.get("role") == "user"
            ),
            "",
        )
    )
    context_manager = prepared.context_manager
    executor = _make_executor(db, user, prepared)
    last_context_stats: dict[str, Any] | None = state.get("context_stats")
    iterations = (
        max_iterations
        if max_iterations is not None
        else (
            prepared.definition.runtime.loop.max_iterations
            or agent_max_iterations()
            or agent_runner.DEFAULT_MAX_ITERATIONS
        )
    )

    def _finish(parts_output: str, *, truncated: bool = False) -> Any:
        return _finish_with_output(
            db,
            user,
            cap,
            conversation,
            run,
            parts_output,
            steps,
            tool_calls_count,
            started,
            run_id=run_id,
            conversation_id=conversation_id,
            context_stats=last_context_stats,
            usage_action=usage_action,
            usage_payload=usage_payload,
            gateway_meta=gateway_meta,
            extra_state={
                "loop_phase": "completed",
                "team_state": {
                    "role_index": role_index,
                    "stage_outputs": stage_outputs,
                    "cycle": cycle,
                    "feedback": feedback,
                    "role_round_idx": role_round_idx,
                },
            },
            truncated=truncated,
        )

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
                role_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc.get("id") or ""),
                        "content": agent_runner._clip(content, _MESSAGE_TOOL_CLIP),
                    }
                )
            pending_tool_calls = None
            decisions = None
            role_round_idx += 1

        while round_idx < iterations:
            round_idx += 1
            await agent_runner._emit(
                on_event,
                {
                    "type": "round_start",
                    "round": round_idx,
                    "phase": "team",
                    "stage": current_role.name,
                },
            )
            compressed, stats = await context_manager.compress_if_needed(
                role_messages, prepared.tools
            )
            role_messages = compressed
            last_context_stats = stats.as_dict()
            if on_event is not None:
                await agent_runner._emit(
                    on_event, {"type": "context_stats", "stats": last_context_stats}
                )
            message = await _call_llm(
                executor,
                role_messages,
                prepared.tools,
                stream=stream_mode,
                on_event=on_event,
                client=llm_client,
                gateway_meta=gateway_meta,
            )
            tool_calls_msg = message.get("tool_calls")
            if tool_calls_msg:
                _ensure_tool_ids(tool_calls_msg)
                role_messages.append(_assistant_payload(message, tool_calls=tool_calls_msg))
                if (
                    await _needs_approval(db, cap, tool_calls_msg, approval_mode)
                    and run is not None
                    and conversation is not None
                ):
                    return await emit_pause(
                        db,
                        run=run,
                        conversation=conversation,
                        user=user,
                        cap=cap,
                        messages=role_messages,
                        steps=steps,
                        round_idx=round_idx,
                        tool_calls_count=tool_calls_count,
                        tool_calls=tool_calls_msg,
                        on_event=on_event,
                        context_stats=last_context_stats,
                        extra_state={
                            "loop_phase": "team",
                            "team_state": {
                                "role_index": role_index,
                                "stage_outputs": stage_outputs,
                                "cycle": cycle,
                                "feedback": feedback,
                                "role_round_idx": role_round_idx,
                            },
                            "gateway_meta": gateway_meta,
                        },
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
                    reasoning=str(message.get("reasoning_content") or ""),
                )
                tool_calls_count += (
                    len(tool_calls_msg) if count_all_tool_calls else executed
                )
                for tc, content in zip(tool_calls_msg, contents):
                    role_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(tc.get("id") or ""),
                            "content": agent_runner._clip(content, _MESSAGE_TOOL_CLIP),
                        }
                    )
                role_round_idx += 1
                continue
            output = str(message.get("content") or "")
            await agent_runner._emit(
                on_event,
                {
                    "type": "team_stage",
                    "stage": current_role.name,
                    "status": "done",
                    "role_index": role_index,
                    "cycle": cycle,
                    "output": agent_runner._clip(output, 500),
                },
            )
            steps.append(
                {"kind": "team_stage", "role": current_role.name, "output": agent_runner._clip(output)}
            )
            stage_outputs.append({"role": current_role.name, "output": output})
            if orchestrator.should_rollback(current_role.name, output, cycle):
                feedback = output
                role_index = definition.role_index(definition.dev_role)
                cycle += 1
                role_round_idx = 0
                current_role = definition.roles[role_index]
                await agent_runner._emit(
                    on_event,
                    {
                        "type": "team_stage",
                        "stage": current_role.name,
                        "status": "rollback",
                        "to": current_role.name,
                        "cycle": cycle,
                    },
                )
                role_messages = orchestrator.build_messages(
                    current_role,
                    task_text,
                    blackboard=stage_outputs,
                    extra_feedback=feedback,
                    system_static=prepared.system_static,
                    system_dynamic=prepared.system_dynamic,
                )
                await agent_runner._emit(
                    on_event,
                    {
                        "type": "team_stage",
                        "stage": current_role.name,
                        "status": "start",
                        "role_index": role_index,
                        "cycle": cycle,
                    },
                )
                continue
            feedback = ""
            role_index += 1
            if role_index >= len(definition.roles):
                if conversation is None:
                    steps.append({"kind": "output", "output": agent_runner._clip(output)})
                return await _finish(output)
            current_role = definition.roles[role_index]
            role_round_idx = 0
            role_messages = orchestrator.build_messages(
                current_role,
                task_text,
                blackboard=stage_outputs,
                system_static=prepared.system_static,
                system_dynamic=prepared.system_dynamic,
            )
            await agent_runner._emit(
                on_event,
                {
                    "type": "team_stage",
                    "stage": current_role.name,
                    "status": "start",
                    "role_index": role_index,
                    "cycle": cycle,
                },
            )
        output = (
            "（已达到最大工具调用轮数限制，任务已截断）"
            if conversation is not None
            else f"（达到最大迭代次数 {iterations}，任务未完成）"
        )
        return await _finish(output, truncated=True)
    finally:
        await llm_client.aclose()


async def dispatch_agent_loop(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """按 Agent runtime.loop.strategy 分发 react / reflective / team。"""
    prepared = kwargs.get("prepared")
    if prepared is None and len(args) >= 4:
        prepared = args[3]
    strategy = "react"
    definition = getattr(prepared, "definition", None) if prepared is not None else None
    if definition is not None:
        strategy = str(definition.runtime.loop.strategy or "react")
    if strategy == "reflective":
        return await run_reflective_loop(*args, **kwargs)
    if strategy == "team":
        return await run_team_loop(*args, **kwargs)
    return await run_react_loop(*args, **kwargs)
