"""Market Agent Runtime 会话/聊天/审批 API 与工具策略管理 API。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.auth import CurrentUser, DbSession
from app.models import (
    AgentReflection,
    AgentRun,
    Capability,
    ToolApproval,
    ToolInvocation,
    User,
)
from app.permissions import require_permission, require_runtime_access
from app.schemas import (
    AgentChatOut,
    AgentChatRequest,
    AgentConversationCreate,
    AgentConversationDetailOut,
    AgentConversationOut,
    AgentConversationUpdate,
    AgentMessageOut,
    MessageOut,
    ToolApprovalDecisionOut,
    ToolApprovalDecisionRequest,
    ToolApprovalOut,
    ToolInvocationOut,
    ToolPolicyIn,
    ToolPolicyOut,
)
from app.services import agent_chat as chat_service
from app.services import agent_runner, router_key
from app.services.admin_audit import record_admin_action
from app.services.agent_runtime.memory import MemoryService, serialize_memory
from app.services.marketplace import resolve_capability
from app.services.sse_helpers import (
    HEARTBEAT_FRAME,
    heartbeat_interval_seconds,
    queue_get_or_heartbeat,
)
from app.services.tool_governance import (
    approval_summary,
    delete_tool_policy,
    get_tool_policy,
    list_tool_policies,
    upsert_tool_policy,
)

router = APIRouter(tags=["agent-chat"])
admin_policy_router = APIRouter(prefix="/api/admin/tool-policies", tags=["tool-policy"])
admin_audit_router = APIRouter(prefix="/api/admin", tags=["tool-audit"])


async def _resolve_agent(db, user: User, name: str) -> Capability:
    cap = await resolve_capability(db, user, name)
    await require_runtime_access(user, cap, db)
    if cap.type == "plugin":
        comps = (cap.input_schema or {}).get("components") or []
        primary = next((c for c in comps if c.get("role") == "primary"), None)
        if primary is None:
            primary = next((c for c in comps if c.get("type") == "agent"), None)
        if primary is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, f"能力包 {name} 没有可运行的 Agent"
            )
        cap = await resolve_capability(db, user, primary["name"], primary.get("version"))
        await require_runtime_access(user, cap, db)
    if cap.type != "agent":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{name} 不是 Agent 能力")
    return cap


def _sse_frame(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.post(
    "/api/runtime/agents/{name}/conversations",
    response_model=AgentConversationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_conversation(
    name: str,
    data: AgentConversationCreate,
    db: DbSession,
    user: CurrentUser,
):
    cap = await _resolve_agent(db, user, name)
    conversation = await chat_service.create_conversation(
        db,
        user,
        cap,
        title=data.title,
        channel=data.channel,
        context=data.context,
    )
    await db.commit()
    await db.refresh(conversation)
    return conversation


@router.get(
    "/api/runtime/agents/{name}/conversations",
    response_model=list[AgentConversationOut],
)
async def list_conversations(name: str, db: DbSession, user: CurrentUser):
    cap = await _resolve_agent(db, user, name)
    rows = await chat_service.list_conversations(db, user, cap)
    return rows


@router.patch(
    "/api/runtime/conversations/{conversation_id}",
    response_model=AgentConversationOut,
)
async def update_conversation(
    conversation_id: str,
    data: AgentConversationUpdate,
    db: DbSession,
    user: CurrentUser,
):
    conversation = await chat_service.update_conversation(
        db, user, conversation_id, title=data.title
    )
    await db.commit()
    await db.refresh(conversation)
    return conversation


@router.delete(
    "/api/runtime/conversations/{conversation_id}",
    response_model=MessageOut,
)
async def delete_conversation(conversation_id: str, db: DbSession, user: CurrentUser):
    await chat_service.delete_conversation(db, user, conversation_id)
    await db.commit()
    return MessageOut(message="会话已删除")


@router.get(
    "/api/runtime/conversations/{conversation_id}/messages",
    response_model=AgentConversationDetailOut,
)
async def conversation_messages(conversation_id: str, db: DbSession, user: CurrentUser):
    conversation = await chat_service.get_conversation(db, user, conversation_id)
    rows = await chat_service.list_messages(db, conversation.id)
    return AgentConversationDetailOut(
        conversation=AgentConversationOut.model_validate(conversation),
        messages=[AgentMessageOut.model_validate(row) for row in rows],
    )


@router.post("/api/runtime/conversations/{conversation_id}/messages", response_model=None)
async def send_conversation_message(
    conversation_id: str,
    data: AgentChatRequest,
    db: DbSession,
    user: CurrentUser,
    stream: bool = Query(False, description="为 true 时返回 SSE 事件流"),
):
    conversation = await chat_service.get_conversation(db, user, conversation_id)
    if conversation.owner_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "只能在自己的会话中发送消息")
    cap = await chat_service._load_capability(db, conversation.agent_id)
    await require_runtime_access(user, cap, db)
    credentials = router_key.personal_gateway_credentials(user)
    if credentials is None and not agent_runner.is_llm_configured():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Agent 运行时未配置模型网关，请完成企业登录或个人模型密钥配置",
        )

    if not stream:
        result = await chat_service.run_chat_turn(
            db,
            user,
            cap,
            conversation,
            data.message,
            credentials=credentials,
        )
        return AgentChatOut.model_validate(result)

    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def on_event(event: dict[str, Any]) -> None:
        await queue.put(event)

    async def runner() -> None:
        try:
            result = await chat_service.run_chat_turn(
                db,
                user,
                cap,
                conversation,
                data.message,
                credentials=credentials,
                on_event=on_event,
            )
            await queue.put({"type": "done", "result": result})
        except asyncio.CancelledError:
            try:
                await queue.put({"type": "canceled"})
            except Exception:  # noqa: BLE001
                pass
            raise
        except HTTPException as exc:
            detail = exc.detail
            err = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
            await queue.put({"type": "error", "error": err})
        except Exception as exc:  # noqa: BLE001
            await queue.put({"type": "error", "error": str(exc)[:500]})
        finally:
            await queue.put(None)

    async def event_gen():
        task = asyncio.create_task(runner())
        heartbeat = heartbeat_interval_seconds()
        try:
            yield _sse_frame(
                {
                    "type": "start",
                    "conversation_id": conversation.id,
                    "agent": cap.name,
                    "version": cap.version,
                }
            )
            while True:
                got_event, event = await queue_get_or_heartbeat(queue, heartbeat)
                if not got_event:
                    yield HEARTBEAT_FRAME
                    continue
                if event is None:
                    break
                yield _sse_frame(event)
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/runtime/approvals", response_model=list[ToolApprovalOut])
async def list_approvals(db: DbSession, user: CurrentUser):
    rows = await chat_service.list_pending_approvals(db, user)
    return [ToolApprovalOut.model_validate(approval_summary(row)) for row in rows]


@router.post(
    "/api/runtime/approvals/{approval_id}/decide",
    response_model=ToolApprovalDecisionOut,
)
async def decide_approval(
    approval_id: str,
    data: ToolApprovalDecisionRequest,
    db: DbSession,
    user: CurrentUser,
):
    result = await chat_service.decide_approval(
        db,
        user,
        approval_id,
        data.approved,
        data.comment,
        credentials_for_user=router_key.personal_gateway_credentials,
    )
    return ToolApprovalDecisionOut.model_validate(result)


@router.get("/api/runtime/conversations/{conversation_id}/context")
async def get_conversation_context(
    conversation_id: str,
    db: DbSession,
    user: CurrentUser,
):
    conversation = await chat_service.get_conversation(db, user, conversation_id)
    run = await db.scalar(
        select(AgentRun)
        .where(AgentRun.conversation_id == conversation.id)
        .order_by(AgentRun.created_at.desc())
        .limit(1)
    )
    state = dict(run.state or {}) if run is not None else {}
    return {
        "conversation_id": conversation.id,
        "agent_name": conversation.agent_name,
        "run_id": run.id if run is not None else "",
        "run_status": run.status if run is not None else "",
        "context_stats": state.get("context_stats") or {},
        "loop_phase": state.get("loop_phase") or "",
        "plan_text": state.get("plan_text") or "",
        "llm_module": state.get("llm_module") or state.get("model_capability") or "",
        "gateway_request_id": state.get("gateway_request_id") or "",
        "gateway_usage": state.get("gateway_usage"),
        "team_state": state.get("team_state") or {},
    }


@router.get("/api/runtime/agents/{name}/memories")
async def list_agent_memories(
    name: str,
    db: DbSession,
    user: CurrentUser,
    category: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    include_global: bool = True,
    all: bool = False,
):
    await _resolve_agent(db, user, name)
    rows = await MemoryService.list(
        db,
        name,
        user.id,
        include_global=include_global,
        category=category,
        limit=limit,
        all_users=bool(all and user.role == "admin"),
    )
    return [serialize_memory(row) for row in rows]


@router.delete("/api/runtime/agents/{name}/memories/{memory_id}")
async def delete_agent_memory(
    name: str,
    memory_id: str,
    db: DbSession,
    user: CurrentUser,
):
    await _resolve_agent(db, user, name)
    await MemoryService.delete(
        db,
        memory_id,
        owner_user_id=user.id,
        is_admin=user.role == "admin",
        agent_name=name,
    )
    await db.commit()
    return {"ok": True}


@router.get("/api/runtime/agents/{name}/reflections")
async def list_agent_reflections(
    name: str,
    db: DbSession,
    user: CurrentUser,
    limit: int = Query(50, ge=1, le=200),
):
    await _resolve_agent(db, user, name)
    stmt = select(AgentReflection).where(AgentReflection.agent_name == name)
    if user.role != "admin":
        stmt = stmt.where(AgentReflection.user_id == user.id)
    rows = (
        await db.scalars(
            stmt.order_by(AgentReflection.created_at.desc()).limit(limit)
        )
    ).all()
    return [
        {
            "id": row.id,
            "run_id": row.run_id,
            "conversation_id": row.conversation_id,
            "agent_name": row.agent_name,
            "user_id": row.user_id,
            "summary": row.summary,
            "lessons": list(row.lessons or []),
            "score": row.score,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


# ------------------------------------------------------------------ #
#  工具策略管理（管理员）
# ------------------------------------------------------------------ #


def _require_policy_admin(user: User) -> None:
    require_permission(user, "admin.runtime")


@admin_policy_router.get("", response_model=list[ToolPolicyOut])
async def list_policies(db: DbSession, user: CurrentUser):
    _require_policy_admin(user)
    rows = await list_tool_policies(db)
    return rows


@admin_policy_router.put("", response_model=ToolPolicyOut)
async def upsert_policy(data: ToolPolicyIn, db: DbSession, user: CurrentUser):
    _require_policy_admin(user)
    try:
        row = await upsert_tool_policy(
            db,
            agent_name=data.agent_name,
            tool_name=data.tool_name,
            effect=data.effect,
            enabled=data.enabled,
            risk=data.risk,
            description=data.description,
            updated_by=user.id,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await db.commit()
    await db.refresh(row)
    await record_admin_action(
        actor=user,
        action="tool_policy.upsert",
        target_type="tool_policy",
        target_id=row.id,
        detail={
            "agent_name": row.agent_name,
            "tool_name": row.tool_name,
            "effect": row.effect,
            "enabled": row.enabled,
        },
    )
    return row


@admin_policy_router.delete("/{policy_id}", response_model=MessageOut)
async def delete_policy(policy_id: str, db: DbSession, user: CurrentUser):
    _require_policy_admin(user)
    row = await get_tool_policy(db, policy_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "工具策略不存在")
    detail = {
        "agent_name": row.agent_name,
        "tool_name": row.tool_name,
        "effect": row.effect,
    }
    await delete_tool_policy(db, row)
    await db.commit()
    await record_admin_action(
        actor=user,
        action="tool_policy.delete",
        target_type="tool_policy",
        target_id=policy_id,
        detail=detail,
    )
    return MessageOut(message="工具策略已删除")


# ------------------------------------------------------------------ #
#  工具调用审计 / 审批记录（管理端）
# ------------------------------------------------------------------ #


def _require_audit_admin(user: User) -> None:
    require_permission(user, "admin.audit.read")


@admin_audit_router.get("/tool-invocations", response_model=list[ToolInvocationOut])
async def admin_list_tool_invocations(
    db: DbSession,
    user: CurrentUser,
    run_id: str = Query("", max_length=36),
    conversation_id: str = Query("", max_length=36),
    tool_name: str = Query("", max_length=255),
    status: str = Query("", max_length=24),
    limit: int = Query(100, ge=1, le=500),
):
    _require_audit_admin(user)
    stmt = select(ToolInvocation)
    if run_id:
        stmt = stmt.where(ToolInvocation.run_id == run_id)
    if conversation_id:
        stmt = stmt.where(ToolInvocation.conversation_id == conversation_id)
    if tool_name:
        stmt = stmt.where(ToolInvocation.tool_name == tool_name)
    if status:
        stmt = stmt.where(ToolInvocation.status == status)
    stmt = stmt.order_by(ToolInvocation.created_at.desc()).limit(limit)
    return list((await db.scalars(stmt)).all())


@admin_audit_router.get("/tool-approvals", response_model=list[ToolApprovalOut])
async def admin_list_tool_approvals(
    db: DbSession,
    user: CurrentUser,
    status: str = Query("", max_length=16),
    limit: int = Query(100, ge=1, le=500),
):
    _require_audit_admin(user)
    stmt = select(ToolApproval)
    if status:
        stmt = stmt.where(ToolApproval.status == status)
    stmt = stmt.order_by(ToolApproval.created_at.desc()).limit(limit)
    rows = (await db.scalars(stmt)).all()
    return [ToolApprovalOut.model_validate(approval_summary(row)) for row in rows]
