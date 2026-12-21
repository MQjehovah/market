"""自定义角色：DB 存权限键，内置 admin/user 不可删；缓存供同步判定。"""

from __future__ import annotations

import time
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Role, User

# 权限键目录（前端角色管理消费；* 仅内置 admin）
PERMISSION_CATALOG: list[dict[str, str]] = [
    {"key": "*", "label": "全部权限", "description": "通配；仅内置 admin"},
    {"key": "capability.publish", "label": "发布能力", "description": "创建/编辑/提交审核"},
    {"key": "capability.invoke", "label": "执行能力", "description": "runtime / 试用 / 网关调用"},
    {"key": "capability.review", "label": "审核上架", "description": "通过/拒绝/打回/下架归档"},
    {"key": "admin.users", "label": "用户管理", "description": "增删改用户与启停"},
    {"key": "admin.roles", "label": "角色管理", "description": "自定义角色与权限键"},
    {"key": "admin.gateway", "label": "MCP 网关", "description": "网关服务 CRUD / 探测"},
    {"key": "admin.tokens", "label": "服务令牌", "description": "签发与吊销 M2M 令牌"},
    {"key": "admin.audit.read", "label": "审计只读", "description": "管理审计 / OBO / 运行记录"},
    {"key": "admin.stats", "label": "统计看板", "description": "全站用量与概览"},
    {"key": "admin.runtime", "label": "运行时配置", "description": "agent_max_iterations 等"},
    {"key": "admin.retention", "label": "数据保留", "description": "触发 TTL 清理"},
]

_VALID_PERMS = {p["key"] for p in PERMISSION_CATALOG}
_BUILTIN: dict[str, set[str]] = {
    "admin": {"*"},
    "user": {"capability.publish"},
}

_cache: dict[str, set[str]] = dict(_BUILTIN)
_cache_ts: float = 0.0
_CACHE_TTL = 30.0


def permission_catalog() -> list[dict[str, str]]:
    return list(PERMISSION_CATALOG)


def validate_permissions(perms: list[str], *, allow_star: bool = False) -> list[str]:
    out: list[str] = []
    for raw in perms or []:
        key = str(raw or "").strip()
        if not key:
            continue
        if key == "*" and not allow_star:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "自定义角色不能授予通配权限 *",
            )
        if key not in _VALID_PERMS:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"未知权限键: {key}",
            )
        if key not in out:
            out.append(key)
    return out


def get_cached_permissions(role_name: str) -> set[str]:
    name = (role_name or "").strip() or "user"
    if name in _cache:
        return set(_cache[name])
    return set(_BUILTIN.get(name, set()))


def role_has_permission(role: str, perm: str, *, granted_roles: set[str] | None = None) -> bool:
    perms = get_cached_permissions(role)
    if "*" in perms or perm in perms:
        return True
    return bool(granted_roles) and (role or "") in granted_roles


def invalidate_role_cache() -> None:
    global _cache_ts
    _cache_ts = 0.0


async def refresh_role_cache(db: AsyncSession) -> None:
    global _cache, _cache_ts
    rows = list((await db.scalars(select(Role))).all())
    next_map: dict[str, set[str]] = {k: set(v) for k, v in _BUILTIN.items()}
    for row in rows:
        name = (row.name or "").strip()
        if not name:
            continue
        if row.builtin and name in _BUILTIN:
            # 内置行可被 DB 覆盖权限（除 admin 恒 *）
            if name == "admin":
                next_map[name] = {"*"}
            else:
                next_map[name] = set(row.permissions or _BUILTIN[name])
        else:
            next_map[name] = set(row.permissions or [])
    _cache = next_map
    _cache_ts = time.monotonic()


async def ensure_role_cache(db: AsyncSession | None = None) -> None:
    if time.monotonic() - _cache_ts < _CACHE_TTL and _cache:
        return
    if db is not None:
        await refresh_role_cache(db)
        return
    from app.database import SessionLocal

    async with SessionLocal() as session:
        await refresh_role_cache(session)


async def seed_builtin_roles(db: AsyncSession) -> None:
    for name, perms in _BUILTIN.items():
        existing = await db.scalar(select(Role).where(Role.name == name))
        if existing is None:
            db.add(
                Role(
                    name=name,
                    label="管理员" if name == "admin" else "普通用户",
                    description=(
                        "内置超管，拥有全部权限"
                        if name == "admin"
                        else "默认可发布能力；执行权由 runtime_access_roles / 订阅决定"
                    ),
                    permissions=sorted(perms),
                    builtin=True,
                )
            )
        else:
            existing.builtin = True
            if name == "admin":
                existing.permissions = ["*"]
    await db.commit()
    await refresh_role_cache(db)


async def list_roles(db: AsyncSession) -> list[Role]:
    await ensure_role_cache(db)
    return list((await db.scalars(select(Role).order_by(Role.builtin.desc(), Role.name))).all())


async def get_role(db: AsyncSession, name: str) -> Role | None:
    return await db.scalar(select(Role).where(Role.name == name.strip()))


async def create_role(
    db: AsyncSession,
    *,
    name: str,
    label: str = "",
    description: str = "",
    permissions: list[str] | None = None,
) -> Role:
    key = (name or "").strip()
    if not key or len(key) > 64:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "角色名非法")
    if key in _BUILTIN or await get_role(db, key):
        raise HTTPException(status.HTTP_409_CONFLICT, f"角色 {key} 已存在")
    perms = validate_permissions(permissions or [], allow_star=False)
    row = Role(
        name=key,
        label=(label or key)[:64],
        description=(description or "")[:255],
        permissions=perms,
        builtin=False,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await refresh_role_cache(db)
    return row


async def update_role(
    db: AsyncSession,
    name: str,
    *,
    label: str | None = None,
    description: str | None = None,
    permissions: list[str] | None = None,
) -> Role:
    row = await get_role(db, name)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "角色不存在")
    if label is not None:
        row.label = (label or row.name)[:64]
    if description is not None:
        row.description = (description or "")[:255]
    if permissions is not None:
        allow_star = bool(row.builtin and row.name == "admin")
        if row.builtin and row.name == "admin":
            row.permissions = ["*"]
        else:
            row.permissions = validate_permissions(permissions, allow_star=allow_star)
            if row.builtin and row.name == "user" and "*" in row.permissions:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "user 角色不能授予 *")
    await db.commit()
    await db.refresh(row)
    await refresh_role_cache(db)
    return row


async def delete_role(db: AsyncSession, name: str) -> None:
    row = await get_role(db, name)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "角色不存在")
    if row.builtin:
        raise HTTPException(status.HTTP_409_CONFLICT, "内置角色不可删除")
    in_use = await db.scalar(select(User.id).where(User.role == row.name).limit(1))
    if in_use:
        raise HTTPException(status.HTTP_409_CONFLICT, "仍有用户使用该角色，请先改派")
    await db.delete(row)
    await db.commit()
    await refresh_role_cache(db)


def role_to_out(row: Role) -> dict[str, Any]:
    return {
        "name": row.name,
        "label": row.label or row.name,
        "description": row.description or "",
        "permissions": list(row.permissions or []),
        "builtin": bool(row.builtin),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def assert_known_role(db: AsyncSession, role_name: str) -> str:
    name = (role_name or "").strip()
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "角色不能为空")
    await ensure_role_cache(db)
    if name not in _cache:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"未知角色: {name}")
    return name
