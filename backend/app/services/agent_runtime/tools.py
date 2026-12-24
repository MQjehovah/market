"""Runtime 装配与工具执行（从原会话运行时提取，供所有入口复用）。"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentConversation, AgentRun, Capability, ToolApproval, ToolInvocation
from app.services import agent_runner
from app.services.agent_runtime.context import ContextManager
from app.services.agent_runtime.definition import AgentDefinition, load_agent_definition
from app.services.agent_runtime.llm import LLMModuleExecutor, resolve_llm_module
from app.services.agent_runtime.memory import MemoryService, record_failure_lesson
from app.services.capability_secrets import (
    is_service_identity,
    is_user_bound,
    is_user_only,
    resolve_capability_env,
    resolve_user_bound_env_for,
)
from app.services.marketplace import _resolve_manifest, invoke_tool, resolve_capability
from app.services.mcp_bridge import MCPBridge
from app.services.mcp_gateway import load_gateway_config_by_name
from app.services.self_env import self_env_overlay
from app.services.tool_governance import approval_summary, resolve_tool_effect

EventCallback = Any
_APPROVAL_TTL_HOURS = 24
_REJECTED_DEFAULT = "用户拒绝了该工具调用"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class PreparedRuntime:
    definition: AgentDefinition
    runtime: dict[str, Any]
    embedded: dict[str, str]
    bridge: MCPBridge
    tools: list[dict[str, Any]]
    system_static: str
    system_dynamic: str
    context_manager: ContextManager
    memory_items: list[Any] = field(default_factory=list)
    shared_context: bool = False
    llm_module: Any = None
    llm_metadata: dict[str, Any] = field(default_factory=dict)
    llm_executor: Any = None


def _merge_runtime_buckets(target: dict[str, Any], extra: dict[str, Any]) -> None:
    for bucket in ("tools", "skills", "mcps"):
        seen = {item.get("name") for item in target.get(bucket) or []}
        for item in extra.get(bucket) or []:
            if item.get("name") not in seen:
                target.setdefault(bucket, []).append(item)


def _user_context_text(user: Any) -> str:
    """当前用户展示文本：显示名优先，工号取 User.work_id，不回退 username。"""
    if user is None:
        return ""
    name = str(getattr(user, "name", "") or "").strip()
    work_id = str(getattr(user, "work_id", "") or "").strip()
    username = str(getattr(user, "username", "") or "").strip()
    label = name or work_id or username
    if not label:
        return ""
    if work_id and work_id != label:
        return f"当前用户：{label}（工号：{work_id}）"
    return f"当前用户：{label}"


async def _llm_summary_fn(executor: Any, messages: list[dict[str, Any]]) -> str:
    """上下文 LLM 摘要（失败由 ContextManager 降级为规则折叠）。"""
    from app.services.agent_runtime.reflection import (
        SUMMARY_SYSTEM_PROMPT,
        summarize_messages,
    )

    content = summarize_messages(messages, 6000)
    return await executor.chat_text(
        [
            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ]
    )


async def prepare_runtime(
    db: AsyncSession,
    user: Any,
    cap: Capability,
    *,
    extra_deps: list[dict[str, str]] | None = None,
    task_text: str = "",
    shared_context: bool = False,
    on_event: EventCallback | None = None,
) -> PreparedRuntime:
    """解析人设/依赖、连接 MCP、生成 system prompt 与工具定义。"""
    definition = load_agent_definition(cap)
    llm_module = await resolve_llm_module(db, definition.runtime.model)
    llm_metadata = (
        LLMModuleExecutor(db, user, module=llm_module).metadata
        if llm_module is not None
        else {}
    )
    llm_executor = LLMModuleExecutor(
        db,
        user,
        module=llm_module,
        temperature=definition.runtime.model.temperature,
    )
    from app.services.coding_tools import coding_tool_def, is_coding_tool

    builtin_tool_names = [
        str(dep.get("name") or "")
        for dep in definition.dependencies
        if dep.get("type") == "builtin" and is_coding_tool(str(dep.get("name") or ""))
    ]
    manifest_deps = [
        dep for dep in definition.dependencies if dep.get("type") != "builtin"
    ]
    runtime = await _resolve_manifest(db, user, manifest_deps)
    if extra_deps:
        extra = await _resolve_manifest(db, user, extra_deps)
        _merge_runtime_buckets(runtime, extra)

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
        for mcp in runtime.get("mcps") or []:
            try:
                mcp_cap = await resolve_capability(db, user, mcp["name"])
                cap_env = await resolve_capability_env(db, mcp_cap.name)
                user_env: dict[str, str] = {}
                if is_user_bound(mcp_cap):
                    if is_user_only(mcp_cap) and is_service_identity(user):
                        mcp_info.append(
                            {
                                "name": mcp["name"],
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
                                "name": mcp["name"],
                                "connected": False,
                                "error": "按用户身份执行，缺少必需凭据："
                                + "、".join(missing),
                            }
                        )
                        continue
                    user_env = {**user_env, **self_env_overlay(user)}
                prepared.append((mcp["name"], mcp_cap, cap_env, user_env))
            except Exception as exc:  # noqa: BLE001
                mcp_info.append(
                    {"name": mcp["name"], "connected": False, "error": str(exc)[:200]}
                )

        sem = asyncio.Semaphore(4)

        async def _connect_one(
            name: str, mcp_cap: Any, cap_env: dict[str, str], user_env: dict[str, str]
        ) -> dict[str, Any]:
            async with sem:
                try:
                    return await bridge.connect_capability(
                        name, mcp_cap, env=cap_env, user_env=user_env
                    )
                except Exception as exc:  # noqa: BLE001
                    return {"name": name, "connected": False, "error": str(exc)[:200]}

        if prepared:
            if on_event is not None:
                await agent_runner._emit(
                    on_event,
                    {
                        "type": "status",
                        "phase": "connecting_mcp",
                        "count": len(prepared),
                    },
                )
            mcp_info.extend(
                await asyncio.gather(
                    *[_connect_one(n, c, e, u) for n, c, e, u in prepared]
                )
            )

        runtime["mcp_connected"] = mcp_info
        runtime["mcp_tools"] = bridge.tool_names
        tools = agent_runner._tool_defs(runtime) + bridge.tool_defs
        for builtin_name in builtin_tool_names:
            schema = coding_tool_def(builtin_name)
            if schema:
                tools.append(schema)
        if builtin_tool_names:
            runtime["builtin_tools"] = builtin_tool_names
        skill_def = agent_runner._skill_tool_def(runtime.get("skills") or [])
        if skill_def:
            tools.append(skill_def)

        system_static = agent_runner._system_prompt(cap, definition.prompt, runtime)
        system_dynamic = _user_context_text(user)
        memory_items: list[Any] = []
        memory_cfg = definition.runtime.memory
        if (
            memory_cfg.enabled
            and not shared_context
            and not is_service_identity(user)
            and getattr(user, "id", None)
        ):
            memory_items = await MemoryService.search(
                db,
                cap.name,
                user.id,
                task_text,
                limit=memory_cfg.injection_limit,
                per_category_limit=memory_cfg.per_category_limit,
            )
            memory_text = MemoryService.render_prompt(memory_items)
            if memory_text:
                system_dynamic = (
                    f"{system_dynamic}\n\n## 记忆上下文\n\n{memory_text}".strip()
                    if system_dynamic
                    else f"## 记忆上下文\n\n{memory_text}"
                )
        from dataclasses import replace as dataclass_replace

        from app.config import get_settings

        effective_max_tokens = (
            definition.runtime.context.max_tokens
            or int(llm_metadata.get("context_window") or 0)
            or int(get_settings().agent_default_context_tokens or 0)
        )
        context_config = dataclass_replace(
            definition.runtime.context, max_tokens=effective_max_tokens
        )

        async def _summary(messages: list[dict[str, Any]]) -> str:
            return await _llm_summary_fn(llm_executor, messages)

        summary_fn = _summary if effective_max_tokens > 0 else None
        return PreparedRuntime(
            definition=definition,
            runtime=runtime,
            embedded=embedded,
            bridge=bridge,
            tools=tools,
            system_static=system_static,
            system_dynamic=system_dynamic,
            context_manager=ContextManager(context_config, summary_fn=summary_fn),
            memory_items=memory_items,
            shared_context=shared_context,
            llm_module=llm_module,
            llm_metadata=llm_metadata,
            llm_executor=llm_executor,
        )
    except Exception:
        await bridge.close()
        raise


def tool_call_name(tc: dict[str, Any]) -> str:
    return str(((tc.get("function") or {}).get("name")) or "")


def parse_tool_args(tc: dict[str, Any]) -> dict[str, Any]:
    raw = (tc.get("function") or {}).get("arguments") or "{}"
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def invocation_status(content: str) -> str:
    if content.startswith('{"ok": false') or content.startswith('{"error"'):
        return "error"
    return "ok"


async def record_invocation(
    db: Any,
    *,
    run_id: str,
    conversation_id: str,
    user_id: str,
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
            run_id=run_id,
            conversation_id=conversation_id,
            user_id=user_id,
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


async def _record_tool_failure(
    db: AsyncSession,
    user: Any,
    cap: Capability,
    prepared: PreparedRuntime,
    tool_name: str,
    error: str,
) -> None:
    memory_cfg = prepared.definition.runtime.memory
    if (
        not memory_cfg.enabled
        or prepared.shared_context
        or is_service_identity(user)
        or not getattr(user, "id", None)
        or not error
    ):
        return
    try:
        await record_failure_lesson(
            db,
            agent_name=cap.name,
            owner_user_id=user.id,
            tool_name=tool_name,
            error=error,
        )
    except Exception:  # noqa: BLE001 — 失败经验写入不影响主流程
        pass


async def execute_single_tool(
    db: AsyncSession,
    user: Any,
    prepared: PreparedRuntime,
    tool_name: str,
    args: dict[str, Any],
    *,
    conversation_id: str = "",
    run_id: str = "",
) -> str:
    from app.services.coding_tools import execute_coding_tool, is_coding_tool

    if is_coding_tool(tool_name):
        return await execute_coding_tool(
            db,
            user,
            prepared,
            tool_name,
            args,
            conversation_id=conversation_id,
            run_id=run_id,
        )
    if tool_name == "skill":
        return await agent_runner._activate_skill(db, user, args, prepared.embedded)
    bridge = prepared.bridge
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


async def process_tool_batch(
    db: AsyncSession,
    user: Any,
    cap: Capability,
    *,
    run_id: str,
    conversation_id: str,
    prepared: PreparedRuntime,
    tool_calls: list[dict[str, Any]],
    decisions: dict[str, ToolApproval] | None,
    steps: list[dict[str, Any]],
    on_event: EventCallback | None,
    approval_mode: str = "pause",
    reasoning: str = "",
) -> tuple[list[str], int]:
    """执行一批工具调用（策略/审批已在调用前决定）；返回结果与执行数。"""
    contents: list[str] = []
    executed = 0
    reasoning_clip = agent_runner._clip(reasoning or "", 1000)
    for tc in tool_calls:
        tool_name = tool_call_name(tc)
        args = parse_tool_args(tc)
        args_clip = agent_runner._clip(json.dumps(args, ensure_ascii=False))
        steps.append(
            {
                "kind": "call",
                "name": tool_name,
                "arguments": args_clip,
                "reasoning": reasoning_clip,
            }
        )
        await agent_runner._emit(
            on_event,
            {"type": "tool_start", "name": tool_name, "arguments": args_clip},
        )
        effect = await resolve_tool_effect(db, cap.name, tool_name)
        approval = (decisions or {}).get(str(tc.get("id") or ""))
        base_audit = {
            "run_id": run_id,
            "conversation_id": conversation_id,
            "user_id": str(getattr(user, "id", "") or ""),
            "agent_name": cap.name,
            "tool_name": tool_name,
            "arguments": args,
        }
        if effect == "deny":
            content = json.dumps(
                {"ok": False, "error": f"工具调用被策略禁止：{tool_name}"},
                ensure_ascii=False,
            )
            await record_invocation(
                db,
                **base_audit,
                status_value="denied",
                error="denied by tool policy",
            )
            await _record_tool_failure(
                db, user, cap, prepared, tool_name, "工具调用被策略禁止"
            )
        elif effect == "require_approval" and approval_mode == "reject":
            message = (
                "工具调用需要人工审批，请使用 Market 会话运行时"
                f"或审批中心后重试：{tool_name}"
            )
            content = json.dumps({"ok": False, "error": message}, ensure_ascii=False)
            await record_invocation(
                db,
                **base_audit,
                status_value="error",
                error=message[:500],
            )
            await _record_tool_failure(
                db, user, cap, prepared, tool_name, message
            )
        elif effect == "require_approval" and (
            approval is None or approval.status != "approved"
        ):
            message = (
                (approval.comment or "").strip()
                if approval is not None and approval.status == "rejected"
                else ""
            ) or _REJECTED_DEFAULT
            content = json.dumps(
                {"ok": False, "error": f"工具调用未获审批：{message}"},
                ensure_ascii=False,
            )
            await record_invocation(
                db,
                **base_audit,
                status_value="rejected" if approval is not None else "error",
                error=message[:500],
            )
            await _record_tool_failure(
                db, user, cap, prepared, tool_name, message
            )
        else:
            started = time.monotonic()
            try:
                content = await execute_single_tool(
                    db,
                    user,
                    prepared,
                    tool_name,
                    args,
                    conversation_id=conversation_id,
                    run_id=run_id,
                )
                executed += 1
                await record_invocation(
                    db,
                    **base_audit,
                    status_value=invocation_status(content),
                    result=content,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            except HTTPException as exc:
                content = json.dumps({"error": str(exc.detail)}, ensure_ascii=False)
                await record_invocation(
                    db,
                    **base_audit,
                    status_value="error",
                    error=str(exc.detail)[:500],
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                await _record_tool_failure(
                    db, user, cap, prepared, tool_name, str(exc.detail)
                )
            except Exception as exc:  # noqa: BLE001
                content = json.dumps({"error": str(exc)}, ensure_ascii=False)
                await record_invocation(
                    db,
                    **base_audit,
                    status_value="error",
                    error=str(exc)[:500],
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                await _record_tool_failure(
                    db, user, cap, prepared, tool_name, str(exc)
                )
        contents.append(content)
        result_clip = agent_runner._clip(content)
        steps.append({"kind": "result", "name": tool_name, "result": result_clip})
        await agent_runner._emit(
            on_event,
            {"type": "tool_result", "name": tool_name, "result": result_clip},
        )
    return contents, executed


async def emit_pause(
    db: AsyncSession,
    *,
    run: AgentRun,
    conversation: AgentConversation,
    user: Any,
    cap: Capability,
    messages: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    round_idx: int,
    tool_calls_count: int,
    tool_calls: list[dict[str, Any]],
    on_event: EventCallback | None,
    context_stats: dict[str, Any] | None = None,
    extra_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    run.status = "waiting_approval"
    state: dict[str, Any] = {
        "messages": messages,
        "steps": steps,
        "round_idx": round_idx,
        "tool_calls_count": tool_calls_count,
        "pending_tool_calls": tool_calls,
    }
    if context_stats is not None:
        state["context_stats"] = context_stats
    if extra_state:
        for key, value in extra_state.items():
            if value is not None:
                state[key] = value
    run.state = state
    run.updated_at = _utcnow()
    created: list[ToolApproval] = []
    expires = _utcnow() + timedelta(hours=_APPROVAL_TTL_HOURS)
    for tc in tool_calls:
        tool_name = tool_call_name(tc)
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
            arguments=parse_tool_args(tc),
            status="pending",
            created_at=_utcnow(),
            expires_at=expires,
        )
        db.add(row)
        created.append(row)
    await db.flush()
    summaries = [jsonable_encoder(approval_summary(row)) for row in created]
    for row, summary in zip(created, summaries):
        await agent_runner._emit(
            on_event, {"type": "approval_required", "approval": summary}
        )
    await db.commit()
    return {
        "status": "waiting_approval",
        "run_id": run.id,
        "conversation_id": conversation.id,
        "approvals": summaries,
        "output": "",
        "tool_calls": tool_calls_count,
        "steps": steps,
    }
