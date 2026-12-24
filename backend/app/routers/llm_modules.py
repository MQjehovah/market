"""底层 LLM 能力模块管理（与 agent loop 同层，不属于 tool/mcp 市场能力货架）。

管理员在治理后台登记 Gateway 模型元数据；认证用户/Agent 创建向导读取启用模块列表，
Agent 在 plugin.json.runtime.model.module 中引用。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser, DbSession
from app.models import LLMModule, User
from app.permissions import require_permission
from app.schemas import LLMModuleCreate, LLMModuleOut, LLMModuleUpdate
from app.services.agent_runtime import llm as llm_service
from app.services.packages import NAME_RE

admin_router = APIRouter(prefix="/api/admin/llm-modules", tags=["llm-modules"])
runtime_router = APIRouter(prefix="/api/runtime/llm-modules", tags=["llm-modules"])


def _serialize(module: LLMModule) -> LLMModuleOut:
    return LLMModuleOut(
        id=module.id,
        name=module.name,
        display_name=module.display_name or module.name,
        description=module.description or "",
        model=module.model,
        provider=module.provider or "gateway",
        context_window=int(module.context_window or 0),
        supports_tools=bool(module.supports_tools),
        supports_streaming=bool(module.supports_streaming),
        enabled=bool(module.enabled),
        tags=list(module.tags or []),
        created_at=module.created_at,
        updated_at=module.updated_at,
    )


def _require_admin(user: User) -> None:
    require_permission(user, "admin.runtime")


@admin_router.get("", response_model=list[LLMModuleOut])
async def list_admin_llm_modules(db: DbSession, user: CurrentUser):
    _require_admin(user)
    rows = (
        await db.scalars(select(LLMModule).order_by(LLMModule.created_at.desc()))
    ).all()
    return [_serialize(row) for row in rows]


@admin_router.post("", response_model=LLMModuleOut, status_code=status.HTTP_201_CREATED)
async def create_llm_module(
    data: LLMModuleCreate, db: DbSession, user: CurrentUser
):
    _require_admin(user)
    name = data.name.strip()
    if not name or not NAME_RE.match(name):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "LLM 模块名称格式无效（仅允许字母/数字/下划线/连字符/点）",
        )
    existing = await db.scalar(select(LLMModule).where(LLMModule.name == name))
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"LLM 模块已存在：{name}")
    await llm_service.validate_gateway_model(data.model.strip())
    module = LLMModule(
        name=name,
        display_name=(data.display_name or name).strip(),
        description=(data.description or "").strip(),
        model=data.model.strip(),
        provider=(data.provider or "gateway").strip() or "gateway",
        context_window=max(0, int(data.context_window or 0)),
        supports_tools=bool(data.supports_tools),
        supports_streaming=bool(data.supports_streaming),
        enabled=True,
        tags=list(data.tags or []),
        created_by=user.id,
    )
    db.add(module)
    await db.commit()
    await db.refresh(module)
    return _serialize(module)


@admin_router.patch("/{module_id}", response_model=LLMModuleOut)
async def update_llm_module(
    module_id: str, data: LLMModuleUpdate, db: DbSession, user: CurrentUser
):
    _require_admin(user)
    module = await db.get(LLMModule, module_id)
    if module is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "LLM 模块不存在")
    if data.model is not None:
        model = data.model.strip()
        if not model:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "model 不能为空")
        await llm_service.validate_gateway_model(model)
        module.model = model
    if data.display_name is not None:
        module.display_name = data.display_name.strip()
    if data.description is not None:
        module.description = data.description.strip()
    if data.provider is not None:
        module.provider = data.provider.strip() or "gateway"
    if data.context_window is not None:
        module.context_window = max(0, int(data.context_window))
    if data.supports_tools is not None:
        module.supports_tools = bool(data.supports_tools)
    if data.supports_streaming is not None:
        module.supports_streaming = bool(data.supports_streaming)
    if data.enabled is not None:
        module.enabled = bool(data.enabled)
    if data.tags is not None:
        module.tags = list(data.tags)
    await db.commit()
    await db.refresh(module)
    return _serialize(module)


@admin_router.delete("/{module_id}")
async def disable_llm_module(module_id: str, db: DbSession, user: CurrentUser):
    _require_admin(user)
    module = await db.get(LLMModule, module_id)
    if module is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "LLM 模块不存在")
    module.enabled = False
    await db.commit()
    return {"ok": True, "id": module.id, "enabled": False}


@runtime_router.get("", response_model=list[LLMModuleOut])
async def list_runtime_llm_modules(db: DbSession, user: CurrentUser):
    rows = (
        await db.scalars(
            select(LLMModule)
            .where(LLMModule.enabled.is_(True))
            .order_by(LLMModule.created_at.desc())
        )
    ).all()
    return [_serialize(row) for row in rows]


async def get_runtime_llm_module(db: AsyncSession, name: str) -> LLMModule | None:
    return await db.scalar(
        select(LLMModule).where(LLMModule.name == name, LLMModule.enabled.is_(True))
    )
