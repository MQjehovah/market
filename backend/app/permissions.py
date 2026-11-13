"""README 4.4 权限矩阵 + 可扩展角色权限键。

操作                  Admin   User
浏览能力               ✓        ✓
搜索能力               ✓        ✓
使用能力（调用/执行）  ✓        ✗    （可由 capability.invoke / runtime_access_roles）
发布能力               ✓        ✓
审核能力               ✓        ✗
下架能力               ✓        ✗
管理用户               ✓        ✗
查看统计               ✓        ✗
"""

from functools import wraps
from typing import Callable

from fastapi import HTTPException, status
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Capability, User, UserCapability
from app.services.access import access_deny_reason, capability_access_ok
from app.services.roles import role_has_permission
from app.services.visibility import is_capability_visible

# 兼容旧导入：静态回退表（真实判定走 roles.get_cached_permissions）
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "admin": {"*"},
    "user": {"capability.publish"},
}


def require_role(*roles: str) -> Callable:
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def wrapper(*args, **kwargs):
            user: User | None = None
            for value in (kwargs.get("user"), kwargs.get("current_user"), kwargs.get("me")):
                if isinstance(value, User):
                    user = value
                    break
            if user is None:
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "未登录")
            if user.role not in roles:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "没有执行该操作的权限")
            return await func(*args, **kwargs)

        return wrapper

    return decorator


def can_view(capability: Capability, user: User | None) -> bool:
    """可见性控制：private 仅作者；team 仅同团队；internal/public 全员可见；admin 全量。"""
    return is_capability_visible(capability, user)


def can_use(capability: Capability, user: User | None) -> bool:
    """已发布或弃用期内才可使用（与 runtime 门禁一致；审核中不可当正式消费）。"""
    if getattr(capability, "deleted_at", None) is not None:
        return False
    if capability.status not in ("published", "deprecated"):
        return False
    return can_view(capability, user)


def has_permission(user: User, perm: str) -> bool:
    return role_has_permission(user.role, perm)


def require_permission(user: User, perm: str) -> None:
    """路由内联权限校验；``*`` 通配拥有者（admin）恒过。"""
    if not role_has_permission(user.role, perm):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"需要权限: {perm}")


def require_admin(user: User) -> None:
    """需要通配管理员（角色含 ``*``）。细粒度请用 require_permission。"""
    if not role_has_permission(user.role, "*"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "需要管理员权限")


def require_any_permission(user: User, *perms: str) -> None:
    if role_has_permission(user.role, "*"):
        return
    for p in perms:
        if role_has_permission(user.role, p):
            return
    raise HTTPException(
        status.HTTP_403_FORBIDDEN,
        f"需要权限之一: {', '.join(perms)}",
    )


def _enforce_scope(user: User, cap: Capability, runtime_roles: set[str]) -> None:
    """SCOPE_ENFORCE 开启时按 scope 收窄（默认关闭，灰度迁移用）。"""
    from app.services.scopes import elevated_missing_scopes, scope_enforced

    if not scope_enforced():
        return
    missing = elevated_missing_scopes(user.role, cap, runtime_roles=runtime_roles)
    if missing:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"需要额外授权(step-up): {', '.join(sorted(missing))}",
        )


async def require_runtime_access(user: User, cap: Capability, db: AsyncSession) -> None:
    """执行类接口的授权门禁。"""
    if getattr(cap, "deleted_at", None) is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    roles = {
        r.strip()
        for r in get_settings().runtime_access_roles.split(",")
        if r.strip()
    }
    if role_has_permission(user.role, "capability.invoke", granted_roles=roles) or cap.author_id == user.id:
        _enforce_scope(user, cap, roles)
        return
    policy = cap.access_policy or "open"
    if policy == "admin_only":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "该能力仅限管理员调用（access_policy=admin_only）",
        )
    joined = await db.scalar(
        select(UserCapability.id).where(
            and_(
                UserCapability.user_id == user.id,
                UserCapability.capability_name == cap.name,
            )
        )
    )
    if joined is not None:
        if not capability_access_ok(cap, user):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"没有调用该能力的权限（{access_deny_reason(cap, user)}）",
            )
        _enforce_scope(user, cap, roles)
        return
    raise HTTPException(
        status.HTTP_403_FORBIDDEN,
        "没有调用该能力的权限：仅管理员、能力作者或已加入「我的能力」的调用方可用",
    )


async def require_workflow_run(user: User, cap: Capability, db: AsyncSession) -> None:
    """工作流"作为应用"运行的准入。"""
    if getattr(cap, "deleted_at", None) is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    if role_has_permission(user.role, "*") or cap.author_id == user.id:
        return
    if not is_capability_visible(cap, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    if cap.status not in ("published", "deprecated"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "该应用尚未发布")
    roles = {
        r.strip()
        for r in get_settings().runtime_access_roles.split(",")
        if r.strip()
    }
    if role_has_permission(user.role, "capability.invoke", granted_roles=roles):
        return
    if capability_access_ok(cap, user):
        return
    raise HTTPException(
        status.HTTP_403_FORBIDDEN, f"没有使用该应用的权限（{access_deny_reason(cap, user)}）"
    )
