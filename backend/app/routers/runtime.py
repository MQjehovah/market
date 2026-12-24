"""执行引擎：Agent 实例化 / 任务执行 / 工具调用 / 技能激活 / MCP 安装与发现。"""

import asyncio
import json
import logging
import time
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from app.auth import CurrentUser, DbSession
from app.models import User
from app.permissions import require_runtime_access
from app.schemas import (
    McpCallRequest,
    RuntimeInstantiateRequest,
    RuntimeTaskOut,
    RuntimeTaskRequest,
    RuntimeActivateRequest,
    RuntimeInstallRequest,
    RuntimeInvokeRequest,
    RuntimeResult,
)
from app.services.marketplace import (
    activate_skill,
    discover_mcp,
    fetch_agent_persona,
    install_mcp,
    instantiate_agent,
    invoke_tool,
    record_usage,
    resolve_capability,
)
from app.services.self_env import self_env_overlay
from app.services.capabilities import to_capability_out
from app.services.service_tokens import is_service_token, require_service_scope
from app.services.sse_helpers import (
    HEARTBEAT_FRAME,
    heartbeat_interval_seconds,
    queue_get_or_heartbeat,
)

logger = logging.getLogger("market.runtime")

router = APIRouter(prefix="/api/runtime", tags=["runtime"])

async def current_runtime_user(user: CurrentUser) -> User:
    """运行时接口身份准入：用户令牌本人，或带 ``admin`` scope 的服务令牌。

    服务令牌代表**平台身份**（无市场用户令牌的系统任务）。普通用户令牌一律按
    提问者身份执行（个人凭据优先，market 管理员平台兜底，其余 fail-closed）。
    """
    if is_service_token(user):
        require_service_scope(user, "admin")
    return user


RuntimeUser = Annotated[User, Depends(current_runtime_user)]


def _result(cap, action: str, message: str, result: dict[str, Any]) -> RuntimeResult:
    return RuntimeResult(
        capability=to_capability_out(cap),
        action=action,
        message=message,
        result=result,
    )


@router.post("/agents/{name}/instances", response_model=RuntimeResult)
async def instantiate(
    name: str,
    db: DbSession,
    user: RuntimeUser,
    task: str = "执行任务",
    data: RuntimeInstantiateRequest | None = None,
):
    cap = await resolve_capability(db, user, name)
    await require_runtime_access(user, cap, db)
    if data is None:
        result = await instantiate_agent(db, user, cap, task)
    else:
        from app.services.bindings import resolve_binding

        binding = await resolve_binding(db, cap, data.binding) if data.binding else None
        result = await instantiate_agent(
            db,
            user,
            cap,
            data.task or task,
            binding=binding,
            adhoc=[d.model_dump() for d in data.bindings] or None,
        )
    await db.commit()
    await db.refresh(cap)
    return _result(cap, "instantiate", f"Agent「{cap.name}」实例化成功", result)


@router.post("/tools/{name}/invoke", response_model=RuntimeResult)
async def invoke(name: str, data: RuntimeInvokeRequest, db: DbSession, user: RuntimeUser):
    from app.services.quota import acquire_concurrency, check_user_qps

    check_user_qps(user.id)
    cap = await resolve_capability(db, user, name)
    await require_runtime_access(user, cap, db)
    with acquire_concurrency(user_id=user.id, department=user.department or ""):
        result = await invoke_tool(db, user, cap, data.params)
    await db.commit()
    await db.refresh(cap)
    message = (
        f"工具「{cap.name}」调用成功（{result.get('execution')} 执行）"
        if result.get("status") == "ok"
        else f"工具「{cap.name}」执行失败：{result.get('error')}"
    )
    return _result(cap, "invoke", message, result)


@router.post("/skills/{name}/activate", response_model=RuntimeResult)
async def activate(name: str, data: RuntimeActivateRequest, db: DbSession, user: RuntimeUser):
    cap = await resolve_capability(db, user, name)
    await require_runtime_access(user, cap, db)
    if cap.type != "skill":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{name} 不是 skill 能力")
    result = await activate_skill(db, user, cap, data.context)
    await db.commit()
    await db.refresh(cap)
    return _result(cap, "activate", f"技能「{cap.name}」激活成功", result)


@router.get("/agents/{name}/persona", response_model=RuntimeResult)
async def agent_persona(name: str, db: DbSession, user: RuntimeUser):
    """线上拉取助手人设 PROMPT.md（与 skill activate 对称；不走 /edit 编辑 API）。"""
    cap = await resolve_capability(db, user, name)
    await require_runtime_access(user, cap, db)
    if cap.type != "agent":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{name} 不是 agent 能力")
    try:
        result = await fetch_agent_persona(db, user, cap)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await db.commit()
    await db.refresh(cap)
    return _result(cap, "persona", f"专家「{cap.name}」人设已返回", result)


@router.post("/mcp/{name}/install", response_model=RuntimeResult)
async def install(name: str, data: RuntimeInstallRequest, db: DbSession, user: RuntimeUser):
    cap = await resolve_capability(db, user, name)
    await require_runtime_access(user, cap, db)
    result = await install_mcp(db, user, cap, data.config)
    await db.commit()
    await db.refresh(cap)
    return _result(cap, "install", f"连接器「{cap.name}」安装成功", result)


@router.post("/mcp/{name}/connect")
async def mcp_connect(name: str, db: DbSession, user: RuntimeUser):
    """真实连接 MCP 能力包并发现其工具（调试/试用用）。"""
    from app.services.capability_secrets import (
        is_user_bound,
        require_user_bound_env,
        resolve_capability_env,
    )
    from app.services.mcp_bridge import MCPBridge
    from app.services.mcp_gateway import load_gateway_config_by_name

    async def _gateway_loader(gw_name: str):
        try:
            return await load_gateway_config_by_name(db, gw_name)
        except Exception:  # noqa: BLE001
            return None

    cap = await resolve_capability(db, user, name)
    await require_runtime_access(user, cap, db)
    if cap.type != "mcp":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{name} 不是连接器能力")
    # 平台轨统一注入平台密钥（按能力名，与调用者身份无关）；user 级能力按身份解析：
    # 用户令牌 → 个人凭据优先；缺则 market 管理员用平台凭据，普通用户 403；
    # 服务令牌（平台身份）→ 直接用平台凭据
    platform_env = await resolve_capability_env(db, cap.name)
    user_env: dict[str, str] = {}
    if is_user_bound(cap):
        user_env = await require_user_bound_env(db, cap, user, platform_env=platform_env)
        # 用户级能力由市场按调用者身份拉起：补上自家地址 + 调用者令牌，
        # 连接器才能回调 /api/runtime/*（平台托管项，非个人凭据；见 services/self_env.py）
        user_env = {**user_env, **self_env_overlay(user)}
    owner = f"user:{getattr(user, 'id', '') or ''}"
    bridge = MCPBridge(gateway_loader=_gateway_loader, env=platform_env, owner_key=owner)
    try:
        info = await bridge.connect_capability(name, cap, user_env=user_env)
        await record_usage(db, user, cap, "mcp_connect", {"tools": len(bridge.tool_defs)})
        await db.commit()
        await db.refresh(cap)
        return _result(cap, "mcp_connect", f"连接器「{cap.name}」连接{'成功' if info.get('connected') else '失败'}", {
            "mcp": cap.name,
            "version": cap.version,
            "connected": info.get("connected"),
            "error": info.get("error", ""),
            "tools": [
                {
                    "name": t["function"]["name"],
                    "description": t["function"]["description"],
                    "inputSchema": t["function"]["parameters"],
                }
                  for t in bridge.tool_defs
              ],
            "secrets_injected": sorted({**platform_env, **user_env}.keys()),
        })
    finally:
        await bridge.close()


@router.post("/mcp/{name}/call")
async def mcp_call(
    name: str,
    data: McpCallRequest,
    db: DbSession,
    user: RuntimeUser,
    x_conversation_id: str | None = Header(default=None, alias="X-Conversation-Id"),
):
    """调用 MCP 能力包暴露的某个工具（调试/试用用，每次调用独立连接）。"""
    from app.services.capability_secrets import (
        is_user_bound,
        require_user_bound_env,
        resolve_capability_env,
    )
    from app.services.mcp_bridge import MCPBridge
    from app.services.mcp_gateway import load_gateway_config_by_name

    async def _gateway_loader(gw_name: str):
        try:
            return await load_gateway_config_by_name(db, gw_name)
        except Exception:  # noqa: BLE001
            return None

    conversation_id = (x_conversation_id or "")[:128]
    cap = await resolve_capability(db, user, name)
    await require_runtime_access(user, cap, db)
    if cap.type != "mcp":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{name} 不是连接器能力")
    # 平台轨统一注入平台密钥（按能力名，与调用者身份无关）；user 级能力按身份解析：
    # 用户令牌 → 个人凭据优先；缺则 market 管理员用平台凭据，普通用户 403；
    # 服务令牌（平台身份）→ 直接用平台凭据
    platform_env = await resolve_capability_env(db, cap.name)
    user_env: dict[str, str] = {}
    if is_user_bound(cap):
        user_env = await require_user_bound_env(db, cap, user, platform_env=platform_env)
        # 同 mcp_connect：用户级连接器要能回调市场（见 services/self_env.py）
        user_env = {**user_env, **self_env_overlay(user)}
    bridge = MCPBridge(gateway_loader=_gateway_loader, env=platform_env)
    t0 = time.monotonic()
    result_status = "ok"
    try:
        await bridge.connect_capability(cap.name, cap, user_env=user_env)
        if not bridge.has_tool(data.tool):
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                f"连接器「{name}」不存在工具 {data.tool}；可用工具：{', '.join(bridge.tool_names)}",
            )
        result = await bridge.call(data.tool, data.params)
        duration_ms = int((time.monotonic() - t0) * 1000)
        await record_usage(
            db,
            user,
            cap,
            "mcp_call",
            {"tool": data.tool, "params": data.params},
            result_status=result_status,
            duration_ms=duration_ms,
            conversation_id=conversation_id,
        )
        await db.commit()
        await db.refresh(cap)
        return _result(cap, "mcp_call", f"连接器「{cap.name}」工具 {data.tool} 调用成功", {
            "mcp": cap.name,
            "version": cap.version,
            "tool": data.tool,
            "result": result,
            "duration_ms": duration_ms,
        })
    except HTTPException:
        raise
    except Exception:
        duration_ms = int((time.monotonic() - t0) * 1000)
        try:
            await record_usage(
                db,
                user,
                cap,
                "mcp_call",
                {"tool": data.tool, "params": data.params},
                result_status="error",
                duration_ms=duration_ms,
                conversation_id=conversation_id,
            )
            await db.commit()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        await bridge.close()


@router.get("/mcp/discover", response_model=RuntimeResult)
async def discover(db: DbSession, user: RuntimeUser):
    tools = await discover_mcp(db, user)
    return RuntimeResult(
        ok=True, capability=None, action="mcp_discover",
        message=f"发现 {len(tools)} 个连接器工具", result={"discovered": tools},
    )


@router.get("/health")
async def health():
    from app.services.metrics import collect_health

    return await collect_health()


def _task_envelope(
    *,
    task_id: str,
    agent: str,
    version: str,
    result: dict[str, Any],
    include_trace: bool,
) -> dict[str, Any]:
    payload = RuntimeTaskOut(
        task_id=task_id,
        agent=agent,
        version=version,
        mode=result.get("mode", "simulated"),
        output=result.get("output", ""),
        tool_calls=int(result.get("tool_calls", 0)),
        runtime=result.get("runtime", {}) if include_trace else {},
        steps=result.get("steps", []) if include_trace else [],
        llm_module=str(result.get("llm_module") or ""),
        gateway_request_id=str(result.get("gateway_request_id") or ""),
        gateway_usage=result.get("gateway_usage"),
        truncated=bool(result.get("truncated")),
    )
    dumped = payload.model_dump()
    if not include_trace:
        dumped.pop("runtime", None)
        dumped.pop("steps", None)
    return dumped


def _sse_frame(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


async def _resolve_runnable_agent(db, user: User, name: str):
    """解析可运行的 agent 能力（含 plugin → primary agent）。校验准入。"""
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


@router.post("/agents/{name}/tasks", response_model=None)
async def run_agent_task(
    name: str,
    data: RuntimeTaskRequest,
    db: DbSession,
    user: RuntimeUser,
    include_trace: bool = Query(
        False,
        description="为 true 时回传 runtime/steps 全量轨迹；默认精简信封供 Agent 委派消费",
    ),
    stream: bool = Query(
        False,
        description="为 true 时返回 SSE（start/round_start/reasoning/token/tool_*/done/error）",
    ),
):
    """网页试用 / 市场委派：用该员工自己的网关密钥真实执行。没有密钥时说明要重新企业登录，不返回模拟回答。

    默认只返回 task_id/agent/version/mode/output/tool_calls，避免巨型 steps/runtime
    把下游 market_execute 压缩成字面量「...」；试用/调试请带 include_trace=true。
    stream=true 时校验通过后才开 SSE，边跑边推思考/工具/正文。
    """
    from app.services.agent_runner import run_agent
    from app.services.quota import acquire_concurrency, check_trial_daily, check_user_qps
    from app.services.router_key import personal_gateway_credentials, trial_unavailable_detail

    # 鉴权 / 能力解析 / 密钥门禁先全部做完，再决定 JSON 或 SSE（避免半开连接）
    check_user_qps(user.id)
    check_trial_daily(user.id)
    cap = await _resolve_runnable_agent(db, user, name)
    credentials = personal_gateway_credentials(user)
    if credentials is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, trial_unavailable_detail(user))

    task_id = str(uuid.uuid4())
    cap_name, cap_version = cap.name, cap.version

    if not stream:
        with acquire_concurrency(user_id=user.id, department=user.department or ""):
            result = await run_agent(db, user, cap, data.task, credentials=credentials)
        await db.refresh(cap)
        dumped = _task_envelope(
            task_id=task_id,
            agent=cap_name,
            version=cap_version,
            result=result,
            include_trace=include_trace,
        )
        return _result(cap, "agent_task", f"Agent「{cap_name}」任务完成（{dumped['mode']}）", dumped)

    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def on_event(event: dict[str, Any]) -> None:
        await queue.put(event)

    async def runner() -> None:
        try:
            result = await run_agent(
                db,
                user,
                cap,
                data.task,
                credentials=credentials,
                on_event=on_event,
            )
            try:
                await db.refresh(cap)
            except Exception:  # noqa: BLE001 — 流式响应期间会话可能已由依赖释放
                pass
            dumped = _task_envelope(
                task_id=task_id,
                agent=cap_name,
                version=cap_version,
                result=result,
                include_trace=include_trace,
            )
            await queue.put({"type": "done", "result": dumped})
        except asyncio.CancelledError:
            # 客户端 Abort / 断开 → StreamingResponse finally 取消本任务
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
            logger.exception("agent task stream failed: %s", name)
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
                    "task_id": task_id,
                    "agent": cap_name,
                    "version": cap_version,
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
