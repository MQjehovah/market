"""会话化 Agent 运行时：多轮历史、流式事件、工具策略与审批暂停/恢复。

复用 ``agent_runner`` 的模型调用、MCP 桥接、技能激活与工具执行能力，
在 Market 内提供面向零号员工/IM/桌面客户端的会话 API。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import httpx
from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import (
    AgentConversation,
    AgentMessage,
    AgentRun,
    Capability,
    ToolApproval,
    ToolInvocation,
    User,
)
from app.services import agent_runner
from app.services.agent_editor import read_prompt_deps
from app.services.capability_secrets import (
    is_service_identity,
    is_user_bound,
    is_user_only,
    resolve_capability_env,
    resolve_user_bound_env_for,
)
from app.services.marketplace import (
    _resolve_manifest,
    invoke_tool,
    record_usage,
    resolve_capability,
)
from app.services.mcp_bridge import MCPBridge
from app.services.mcp_gateway import load_gateway_config_by_name
from app.services.runtime_settings import agent_max_iterations
from app.services.self_env import self_env_overlay
from app.services.tool_governance import approval_summary, resolve_tool_effect

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]
_APPROVAL_TTL_HOURS = 24
_MAX_HISTORY_MESSAGES = 20
_MESSAGE_TOOL_CLIP = 6000
_REJECTED_DEFAULT = "用户拒绝了该工具调用"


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
    await db.delete(conversation)
    await db.flush()


async def list_messages(
    db: AsyncSession, conversation_id: str
) -> list[AgentMessage]:
    rows = await db.scalars(
        select(AgentMessage)
        .where(AgentMessage.conversation_id == conversation_id)
        .order_by(AgentMessage.created_at.asc())
    )
    return list(rows.all())


async def _history_messages(
    db: AsyncSession, conversation_id: str
) -> list[dict[str, str]]:
    rows = await list_messages(db, conversation_id)
    history: list[dict[str, str]] = []
    for row in rows:
        if row.role not in ("user", "assistant"):
            continue
        content = (row.content or "").strip()
        if not content:
            continue
        history.append({"role": row.role, "content": content})
    return history[-_MAX_HISTORY_MESSAGES:]


async def _load_capability(db: AsyncSession, cap_id: str) -> Capability:
    cap = await db.scalar(
        select(Capability)
        .options(selectinload(Capability.artifacts))
        .where(Capability.id == cap_id)
    )
    if cap is None or cap.type != "agent":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Agent 能力缺失")
    return cap


async def _prepare_runtime(
    db: AsyncSession, user: User, cap: Capability
) -> dict[str, Any]:
    """解析人设/依赖、连接 MCP、生成 system prompt 与工具定义。"""
    prompt, deps = read_prompt_deps(cap)
    runtime = await _resolve_manifest(db, user, deps or [])
    embedded = agent_runner._embedded_skill_bodies(cap)
    seen_skills = {item.get("name") for item in runtime.get("skills") or []}
    for skill_name in embedded:
        if skill_name not in seen_skills:
            runtime.setdefault("skills", []).append(
                {"name": skill_name, "version": cap.version, "embedded": True}
            )

    async def _gateway_loader(name: str):
        try:
            return await load_gateway_config_by_name(db, name)
        except Exception:  # noqa: BLE001
            return None

    owner = f"user:{getattr(user, 'id', '') or ''}"
    bridge = MCPBridge(gateway_loader=_gateway_loader, owner_key=owner)
    mcp_info: list[dict[str, Any]] = []
    try:
        prepared: list[tuple[str, Any, dict[str, str], dict[str, str]]] = []
        for m in runtime.get("mcps") or []:
            try:
                mcp_cap = await resolve_capability(db, user, m["name"])
                cap_env = await resolve_capability_env(db, mcp_cap.name)
                user_env: dict[str, str] = {}
                if is_user_bound(mcp_cap):
                    if is_user_only(mcp_cap) and is_service_identity(user):
                        mcp_info.append(
                            {
                                "name": m["name"],
                                "connected": False,
                                "error": "该能力仅支持按用户身份执行（不提供平台兜底）",
                            }
                        )
                        continue
                    user_env, missing = await resolve_user_bound_env_for(
                        db, mcp_cap, user, platform_env=cap_env
                    )
                    if missing:
                        mcp_info.append(
                            {
                                "name": m["name"],
                                "connected": False,
                                "error": "按用户身份执行，缺少必需凭据："
                                + "、".join(missing),
                            }
                        )
                        continue
                    user_env = {**user_env, **self_env_overlay(user)}
                prepared.append((m["name"], mcp_cap, cap_env, user_env))
            except Exception as exc:  # noqa: BLE001
                mcp_info.append(
                    {"name": m["name"], "connected": False, "error": str(exc)[:200]}
                )

        sem = asyncio.Semaphore(4)

        async def _connect_one(
            name: str, mcp_cap: Any, cap_env: dict[str, str], user_env: dict[str, str]
        ):
            try:
                return await bridge.connect_capability(
                    name, mcp_cap, env=cap_env, user_env=user_env
                )
            except Exception as exc:  # noqa: BLE001
                return {"name": name, "connected": False, "error": str(exc)[:200]}

        if prepared:
            async def _bounded(item):
                async with sem:
                    return await _connect_one(*item)

            mcp_info.extend(await asyncio.gather(*[_bounded(item) for item in prepared]))

        runtime["mcp_connected"] = mcp_info
        runtime["mcp_tools"] = bridge.tool_names
        tools = agent_runner._tool_defs(runtime) + bridge.tool_defs
        skill_def = agent_runner._skill_tool_def(runtime.get("skills") or [])
        if skill_def:
            tools.append(skill_def)
        return {
            "bridge": bridge,
            "embedded": embedded,
            "runtime": runtime,
            "system_prompt": agent_runner._system_prompt(cap, prompt, runtime),
            "tools": tools,
        }
    except Exception:
        await bridge.close()
        raise


def _tool_call_name(tc: dict[str, Any]) -> str:
    return str(((tc.get("function") or {}).get("name")) or "")


def _parse_tool_args(tc: dict[str, Any]) -> dict[str, Any]:
    raw = (tc.get("function") or {}).get("arguments") or "{}"
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _invocation_status(content: str) -> str:
    if content.startswith('{"ok": false') or content.startswith('{"error"'):
        return "error"
    return "ok"


async def _record_invocation(
    db: AsyncSession,
    *,
    run: AgentRun,
    conversation: AgentConversation,
    user: User,
    agent_name: str,
    tool_name: str,
    arguments: dict[str, Any],
    status_value: str,
    result: str = "",
    error: str = "",
    duration_ms: int = 0,
) -> None:
    db.add(
        ToolInvocation(
            run_id=run.id,
            conversation_id=conversation.id,
            user_id=user.id,
            agent_name=agent_name,
            tool_name=tool_name,
            arguments=arguments or {},
            status=status_value,
            result_preview=(result or "")[:2000],
            error=(error or "")[:1000],
            duration_ms=max(0, int(duration_ms or 0)),
            created_at=_utcnow(),
        )
    )


async def _execute_single_tool(
    db: AsyncSession,
    user: User,
    prepared: dict[str, Any],
    tool_name: str,
    args: dict[str, Any],
) -> str:
    if tool_name == "skill":
        return await agent_runner._activate_skill(db, user, args, prepared["embedded"])
    bridge: MCPBridge = prepared["bridge"]
    if bridge.has_tool(tool_name):
        return await bridge.call(tool_name, args)
    try:
        tool_cap = await resolve_capability(db, user, tool_name)
    except HTTPException as exc:
        if exc.status_code == 404:
            names = ", ".join(sorted(bridge.tool_names)[:30]) or "（无）"
            raise HTTPException(
                exc.status_code,
                f"工具 {tool_name} 不存在；可用工具：{names}",
            ) from exc
        raise
    result = await invoke_tool(db, user, tool_cap, args)
    return json.dumps(result, ensure_ascii=False)


async def _process_tool_batch(
    db: AsyncSession,
    user: User,
    cap: Capability,
    conversation: AgentConversation,
    run: AgentRun,
    prepared: dict[str, Any],
    tool_calls: list[dict[str, Any]],
    *,
    decisions: dict[str, ToolApproval] | None,
    steps: list[dict[str, Any]],
    on_event: EventCallback | None,
) -> tuple[list[str], int]:
    """执行一批工具调用（策略/审批已在调用前决定）；返回每个调用的结果文本与执行数。"""
    contents: list[str] = []
    executed = 0
    for tc in tool_calls:
        tool_name = _tool_call_name(tc)
        args = _parse_tool_args(tc)
        args_clip = agent_runner._clip(json.dumps(args, ensure_ascii=False))
        steps.append(
            {"kind": "call", "name": tool_name, "arguments": args_clip, "reasoning": ""}
        )
        await agent_runner._emit(
            on_event,
            {"type": "tool_start", "name": tool_name, "arguments": args_clip},
        )
        effect = await resolve_tool_effect(db, cap.name, tool_name)
        approval = (decisions or {}).get(str(tc.get("id") or ""))
        if effect == "deny":
            content = json.dumps(
                {"ok": False, "error": f"工具调用被策略禁止：{tool_name}"},
                ensure_ascii=False,
            )
            await _record_invocation(
                db,
                run=run,
                conversation=conversation,
                user=user,
                agent_name=cap.name,
                tool_name=tool_name,
                arguments=args,
                status_value="denied",
                error="denied by tool policy",
            )
        elif effect == "require_approval" and (approval is None or approval.status != "approved"):
            message = (
                (approval.comment or "").strip()
                if approval is not None and approval.status == "rejected"
                else ""
            ) or _REJECTED_DEFAULT
            content = json.dumps(
                {"ok": False, "error": f"工具调用未获审批：{message}"},
                ensure_ascii=False,
            )
            await _record_invocation(
                db,
                run=run,
                conversation=conversation,
                user=user,
                agent_name=cap.name,
                tool_name=tool_name,
                arguments=args,
                status_value="rejected" if approval is not None else "error",
                error=message[:500],
            )
        else:
            started = time.monotonic()
            try:
                content = await _execute_single_tool(db, user, prepared, tool_name, args)
                executed += 1
                await _record_invocation(
                    db,
                    run=run,
                    conversation=conversation,
                    user=user,
                    agent_name=cap.name,
                    tool_name=tool_name,
                    arguments=args,
                    status_value=_invocation_status(content),
                    result=content,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            except HTTPException as exc:
                content = json.dumps({"error": str(exc.detail)}, ensure_ascii=False)
                await _record_invocation(
                    db,
                    run=run,
                    conversation=conversation,
                    user=user,
                    agent_name=cap.name,
                    tool_name=tool_name,
                    arguments=args,
                    status_value="error",
                    error=str(exc.detail)[:500],
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            except Exception as exc:  # noqa: BLE001
                content = json.dumps({"error": str(exc)}, ensure_ascii=False)
                await _record_invocation(
                    db,
                    run=run,
                    conversation=conversation,
                    user=user,
                    agent_name=cap.name,
                    tool_name=tool_name,
                    arguments=args,
                    status_value="error",
                    error=str(exc)[:500],
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
        contents.append(content)
        result_clip = agent_runner._clip(content)
        steps.append({"kind": "result", "name": tool_name, "result": result_clip})
        await agent_runner._emit(
            on_event,
            {"type": "tool_result", "name": tool_name, "result": result_clip},
        )
    return contents, executed


async def _emit_pause(
    db: AsyncSession,
    *,
    run: AgentRun,
    conversation: AgentConversation,
    user: User,
    cap: Capability,
    messages: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    round_idx: int,
    tool_calls_count: int,
    tool_calls: list[dict[str, Any]],
    on_event: EventCallback | None,
) -> dict[str, Any]:
    run.status = "waiting_approval"
    run.state = {
        "messages": messages,
        "steps": steps,
        "round_idx": round_idx,
        "tool_calls_count": tool_calls_count,
        "pending_tool_calls": tool_calls,
    }
    run.updated_at = _utcnow()
    created: list[ToolApproval] = []
    expires = _utcnow() + timedelta(hours=_APPROVAL_TTL_HOURS)
    for tc in tool_calls:
        tool_name = _tool_call_name(tc)
        if await resolve_tool_effect(db, cap.name, tool_name) != "require_approval":
            continue
        row = ToolApproval(
            run_id=run.id,
            conversation_id=conversation.id,
            user_id=user.id,
            agent_id=cap.id,
            agent_name=cap.name,
            tool_call_id=str(tc.get("id") or ""),
            tool_name=tool_name,
            arguments=_parse_tool_args(tc),
            status="pending",
            created_at=_utcnow(),
            expires_at=expires,
        )
        db.add(row)
        created.append(row)
    await db.flush()
    for row in created:
        await agent_runner._emit(
            on_event, {"type": "approval_required", "approval": approval_summary(row)}
        )
    await db.commit()
    return {
        "status": "waiting_approval",
        "run_id": run.id,
        "conversation_id": conversation.id,
        "approvals": [approval_summary(row) for row in created],
        "output": "",
        "tool_calls": tool_calls_count,
        "steps": steps,
    }


async def _finish_with_output(
    db: AsyncSession,
    user: User,
    cap: Capability,
    conversation: AgentConversation,
    run: AgentRun,
    output: str,
    steps: list[dict[str, Any]],
    tool_calls_count: int,
    started_mono: float,
) -> dict[str, Any]:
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
    run.state = {"steps": steps[-100:]}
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
        duration_ms=int((time.monotonic() - started_mono) * 1000),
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


async def _execute_loop(
    db: AsyncSession,
    user: User,
    cap: Capability,
    conversation: AgentConversation,
    run: AgentRun,
    prepared: dict[str, Any],
    *,
    messages: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    round_idx: int,
    tool_calls_count: int,
    on_event: EventCallback | None,
    pending_tool_calls: list[dict[str, Any]] | None = None,
    decisions: dict[str, ToolApproval] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    llm_client = httpx.AsyncClient(timeout=300)
    stream_mode = on_event is not None
    try:
        if pending_tool_calls:
            contents, executed = await _process_tool_batch(
                db,
                user,
                cap,
                conversation,
                run,
                prepared,
                pending_tool_calls,
                decisions=decisions,
                steps=steps,
                on_event=on_event,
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

        iterations = agent_max_iterations() or agent_runner.DEFAULT_MAX_ITERATIONS
        while round_idx < iterations:
            round_idx += 1
            await agent_runner._emit(on_event, {"type": "round_start", "round": round_idx})
            if stream_mode:
                message = await agent_runner._chat_completion_stream(
                    messages,
                    prepared["tools"],
                    on_event=on_event,
                    emit_tokens=True,
                    client=llm_client,
                )
            else:
                data = await agent_runner._chat_completion(
                    messages, prepared["tools"], client=llm_client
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
                for tc in tool_calls_msg:
                    if (
                        await resolve_tool_effect(db, cap.name, _tool_call_name(tc))
                        == "require_approval"
                    ):
                        needs_approval = True
                        break
                if needs_approval:
                    return await _emit_pause(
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
                    )
                contents, executed = await _process_tool_batch(
                    db,
                    user,
                    cap,
                    conversation,
                    run,
                    prepared,
                    tool_calls_msg,
                    decisions=None,
                    steps=steps,
                    on_event=on_event,
                )
                tool_calls_count += executed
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
            )

        return await _finish_with_output(
            db,
            user,
            cap,
            conversation,
            run,
            "（已达到最大工具调用轮数限制，任务已截断）",
            steps,
            tool_calls_count,
            started,
        )
    finally:
        await llm_client.aclose()


async def _mark_run_failed(db: AsyncSession, run: AgentRun, error: Exception) -> None:
    try:
        run.status = "failed"
        run.error = str(getattr(error, "detail", None) or error)[:1000]
        run.updated_at = _utcnow()
        run.finished_at = _utcnow()
        await db.commit()
    except Exception:  # noqa: BLE001
        await db.rollback()


async def run_chat_turn(
    db: AsyncSession,
    user: User,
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
    history = await _history_messages(db, conversation.id)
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
    prepared: dict[str, Any] | None = None
    try:
        prepared = await _prepare_runtime(db, user, cap)
        messages = (
            [{"role": "system", "content": prepared["system_prompt"]}]
            + history
            + [{"role": "user", "content": text}]
        )
        return await _execute_loop(
            db,
            user,
            cap,
            conversation,
            run,
            prepared,
            messages=messages,
            steps=[],
            round_idx=0,
            tool_calls_count=0,
            on_event=on_event,
        )
    except Exception as exc:
        await _mark_run_failed(db, run, exc)
        raise
    finally:
        if prepared is not None:
            await prepared["bridge"].close()
        if ctx_token is not None:
            agent_runner._llm_ctx.reset(ctx_token)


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
    prepared: dict[str, Any] | None = None
    try:
        prepared = await _prepare_runtime(db, owner, cap)
        return await _execute_loop(
            db,
            owner,
            cap,
            conversation,
            run,
            prepared,
            messages=messages,
            steps=steps,
            round_idx=round_idx,
            tool_calls_count=tool_calls_count,
            on_event=on_event,
            pending_tool_calls=pending,
            decisions=decisions,
        )
    except Exception as exc:
        await _mark_run_failed(db, run, exc)
        raise
    finally:
        if prepared is not None:
            await prepared["bridge"].close()
        if ctx_token is not None:
            agent_runner._llm_ctx.reset(ctx_token)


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
