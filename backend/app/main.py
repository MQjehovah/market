"""FastAPI 应用入口。"""

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.config import get_settings
from app.database import SessionLocal, init_db
from app.a2a.router import router as a2a_router
from app.a2a.router import well_known_router
from app.routers import (
    admin,
    agent_chat,
    agent_edit,
    agent_wizard,
    assemble,
    auth,
    authoring,
    bindings,
    capability_auth,
    code_graph,
    customize_edit,
    im_channel,
    im_tools,
    mcp_edit,
    my,
    portal,
    publish,
    runtime,
    skill_edit,
    tool_edit,
    workflows,
    triggers,
    mcp_gateway,
    llm_modules,
    memory_proposals,
)
from app.models import MCPGatewayServer
from app.seed import seed_if_empty
from app.services.mcp_gateway import GatewayASGIApp, GatewayRegistry, row_to_config
from app.services.metrics import collect_health, observe_request, render_metrics


async def _load_gateway_config(name: str) -> dict | None:
    async with SessionLocal() as db:
        row = await db.scalar(
            select(MCPGatewayServer).where(MCPGatewayServer.name == name)
        )
        return row_to_config(row) if row is not None else None


gateway_registry = GatewayRegistry(_load_gateway_config)
gateway_app = GatewayASGIApp(gateway_registry, _load_gateway_config)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    async with SessionLocal() as session:
        await seed_if_empty(session)
        from app.dws.builtin import ensure_dingtalk_capabilities
        from app.coding.builtin import ensure_coding_agent_capability

        await ensure_dingtalk_capabilities(session)
        await ensure_coding_agent_capability(session)
        await session.commit()
    from app.services.workflow_triggers import start_scheduler, stop_scheduler
    from app.services.triggers import start_trigger_scheduler, stop_trigger_scheduler
    from app.services.agent_runtime.background import (
        start_job_worker,
        stop_job_worker,
    )

    if get_settings().workflow_scheduler_in_app:
        start_scheduler()
    if get_settings().trigger_scheduler_in_app:
        start_trigger_scheduler()
    if get_settings().agent_background_jobs_in_app:
        start_job_worker()
    try:
        yield
    finally:
        await stop_job_worker()
        await stop_trigger_scheduler()
        await stop_scheduler()
        try:
            from app.services.mcp_pool import get_mcp_pool

            await get_mcp_pool().close_all()
        except Exception:  # noqa: BLE001 — 关闭池失败不阻塞应用退出
            pass
        await gateway_registry.shutdown()


settings = get_settings()
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="企业AI能力平台 API：四大市场（Agent / 工具 / 技能 / MCP）、发布审核流程、版本管理、执行引擎。",
    lifespan=lifespan,
)
if (
    not settings.debug
    and settings.jwt_secret.startswith("dev-secret")
):
    import logging

    logging.getLogger("market").warning(
        "JWT_SECRET 仍为开发默认值，生产环境请通过环境变量覆盖"
    )

_cors = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors or ["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # 浏览器端可读取「个人凭据缺失」机器标记，用于展示配置引导。
    expose_headers=["X-Market-Error-Code"],
)

@app.middleware("http")
async def _metrics_middleware(request: Request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    try:
        observe_request(
            request.method,
            request.url.path,
            response.status_code,
            time.perf_counter() - started,
        )
    except Exception:  # noqa: BLE001
        pass
    return response


app.include_router(auth.router)
app.include_router(portal.router)
app.include_router(publish.router)
app.include_router(admin.router)
app.include_router(runtime.router)
app.include_router(code_graph.router)
app.include_router(assemble.router)
app.include_router(workflows.router)
app.include_router(triggers.router)
app.include_router(bindings.router)
app.include_router(capability_auth.router)
app.include_router(my.router)
app.include_router(agent_chat.router)
app.include_router(agent_chat.admin_policy_router)
app.include_router(agent_chat.admin_audit_router)
app.include_router(agent_edit.router)
app.include_router(agent_wizard.router)
app.include_router(llm_modules.admin_router)
app.include_router(llm_modules.runtime_router)
app.include_router(memory_proposals.router)
app.include_router(skill_edit.router)
app.include_router(tool_edit.router)
app.include_router(mcp_edit.router)
app.include_router(authoring.router)
app.include_router(customize_edit.rule_router)
app.include_router(customize_edit.command_router)
app.include_router(customize_edit.hook_router)
app.include_router(mcp_gateway.router)
app.include_router(im_channel.router)
app.include_router(im_tools.router)
app.include_router(a2a_router)
app.include_router(well_known_router)

# MCP HTTP 中转网关（SSE + Streamable HTTP），挂在 /api/mcp-gateway 下
app.mount("/api/mcp-gateway", gateway_app)


@app.get("/api")
async def root():
    return {
        "service": settings.app_name,
        "version": settings.app_version,
        "docs": "/docs",
    }


@app.get("/healthz")
async def healthz():
    """存活/就绪：含 DB / Redis（可选）检查。"""
    body = await collect_health()
    code = 200 if body.get("status") == "ok" else 503
    return JSONResponse(content=body, status_code=code)


@app.get("/metrics")
async def metrics():
    """Prometheus 文本指标（需安装 prometheus-client）。"""
    body, content_type = render_metrics()
    return Response(content=body, media_type=content_type)


# 生产部署时若存在前端构建产物，则由后端直接托管。
# html=True 只处理目录 index，深链刷新（如 /capabilities/:id）仍会 404，需回退到 index.html。
frontend_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if frontend_dist.is_dir():
    from starlette.exceptions import HTTPException as StarletteHTTPException
    from starlette.responses import Response
    from fastapi.staticfiles import StaticFiles

    class SPAStaticFiles(StaticFiles):
        async def get_response(self, path: str, scope) -> Response:
            try:
                return await super().get_response(path, scope)
            except StarletteHTTPException as exc:
                if exc.status_code != 404:
                    raise
                return await super().get_response("index.html", scope)

    app.mount("/", SPAStaticFiles(directory=frontend_dist, html=True), name="frontend")
