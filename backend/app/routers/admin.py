"""管理后台：审核队列 / 上架与下架 / 用户管理 / 统计。"""

from fastapi import APIRouter, Body, HTTPException, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import joinedload, selectinload

from app.auth import CurrentUser, DbSession
from app.auth import hash_password
from app.config import get_settings
from app.models import (
    A2ATask,
    AgentBinding,
    Capability,
    Notification,
    Rating,
    Review,
    ServiceToken,
    Subscription,
    UsageEvent,
    User,
    UserCapability,
    UserSecret,
    WorkflowConversation,
    WorkflowExecution,
)
from app.permissions import require_admin, require_permission, role_has_permission
from app.schemas import (
    CapabilityOut,
    MessageOut,
    ReviewOut,
    ReviewRequest,
    RoleCreate,
    RoleOut,
    RoleUpdate,
    ServiceTokenCreate,
    ServiceTokenCreated,
    RuntimeSettingsOut,
    RuntimeSettingsUpdate,
    ServiceTokenOut,
    StatsOut,
    UserAdminCreate,
    UserAdminUpdate,
    UserOut,
)
from app.services import runtime_settings
from app.services.capabilities import change_status, parse_semver, review_capability
from app.services.capabilities import to_capability_out
from app.services.service_tokens import (
    create_service_token,
    list_service_tokens,
    revoke_service_token,
)
from app.services.stats import build_stats

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/capabilities", response_model=list[CapabilityOut])
async def list_capabilities(
    db: DbSession,
    user: CurrentUser,
    status_filter: str = "",
    type_filter: str = "",
    include_deleted: bool = False,
):
    require_permission(user, "capability.review")
    stmt = select(Capability).options(
        selectinload(Capability.artifacts), joinedload(Capability.author)
    )
    if not include_deleted:
        stmt = stmt.where(Capability.deleted_at.is_(None))
    if status_filter:
        stmt = stmt.where(Capability.status == status_filter)
    if type_filter:
        stmt = stmt.where(Capability.type == type_filter)
    caps = (await db.scalars(stmt.order_by(Capability.created_at.desc()))).all()
    if not status_filter:
        # 能力管理列表：每个逻辑能力只显示当前版本（优先最新已发布）
        grouped: dict[tuple[str, str], list[Capability]] = {}
        for cap in caps:
            grouped.setdefault((cap.name, cap.type), []).append(cap)
        caps = []
        for versions in grouped.values():
            published = [c for c in versions if c.status == "published"]
            pick = max(published, key=lambda c: parse_semver(c.version)) if published else max(
                versions, key=lambda c: parse_semver(c.version)
            )
            caps.append(pick)
        caps.sort(key=lambda c: c.created_at, reverse=True)
    submitted: dict[str, object] = {}
    live: dict[tuple[str, str], str] = {}
    if caps:
        ids = [cap.id for cap in caps]
        rows = (
            await db.execute(
                select(Review.capability_id, func.max(Review.created_at))
                .where(Review.capability_id.in_(ids), Review.action == "submitted")
                .group_by(Review.capability_id)
            )
        ).all()
        submitted = {cid: ts for cid, ts in rows}
        if status_filter == "reviewing":
            names = {cap.name for cap in caps}
            published = (
                await db.scalars(
                    select(Capability).where(
                        Capability.status == "published",
                        Capability.name.in_(names),
                    )
                )
            ).all()
            for row in published:
                key = (row.name, row.type)
                prev = live.get(key)
                if prev is None or parse_semver(row.version) > parse_semver(prev):
                    live[key] = row.version
    out = []
    for cap in caps:
        item = to_capability_out(cap)
        item.submitted_at = submitted.get(cap.id)
        current = live.get((cap.name, cap.type))
        if current and current != cap.version:
            item.live_version = current
        out.append(item)
    return out


@router.get("/capabilities/{cap_id}/reviews", response_model=list[ReviewOut])
async def list_capability_reviews(cap_id: str, db: DbSession, user: CurrentUser):
    """审核记录（新到旧）。管理员可看全部，作者可看自己的打回 / 拒绝意见。"""
    cap = await db.get(Capability, cap_id)
    if cap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    if not role_has_permission(user.role, "*") and cap.author_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "只能查看自己的审核记录")
    rows = (
        await db.scalars(
            select(Review)
            .where(Review.capability_id == cap_id)
            .order_by(Review.created_at.desc())
        )
    ).all()
    return [
        ReviewOut(
            id=row.id,
            action=row.action,
            comment=row.comment or "",
            reviewer_id=row.reviewer_id,
            created_at=row.created_at,
        )
        for row in rows
    ]


@router.post("/capabilities/{cap_id}/review", response_model=CapabilityOut)
async def review(cap_id: str, data: ReviewRequest, db: DbSession, user: CurrentUser):
    require_permission(user, "capability.review")
    cap = await db.get(Capability, cap_id)
    if cap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    cap = await review_capability(db, cap, user, data.action, data.comment)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="capability.review",
        target_type="capability",
        target_id=cap.id,
        detail={"action": data.action, "name": cap.name, "version": cap.version},
    )
    return to_capability_out(cap)


@router.post("/capabilities/{cap_id}/deprecate", response_model=CapabilityOut)
async def deprecate(cap_id: str, db: DbSession, user: CurrentUser):
    require_permission(user, "capability.review")
    cap = await db.get(Capability, cap_id)
    if cap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    cap = await change_status(db, cap, "deprecated")
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="capability.deprecate",
        target_type="capability",
        target_id=cap.id,
        detail={"name": cap.name, "version": cap.version},
    )
    return to_capability_out(cap)


@router.post("/capabilities/{cap_id}/archive", response_model=CapabilityOut)
async def archive(cap_id: str, db: DbSession, user: CurrentUser):
    require_permission(user, "capability.review")
    cap = await db.get(Capability, cap_id)
    if cap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    cap = await change_status(db, cap, "archived")
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="capability.archive",
        target_type="capability",
        target_id=cap.id,
        detail={"name": cap.name, "version": cap.version},
    )
    return to_capability_out(cap)


@router.delete("/capabilities/{cap_id}", response_model=MessageOut)
async def soft_delete_capability(cap_id: str, db: DbSession, user: CurrentUser):
    """软删除能力（deleted_at）；保留期内可恢复，到期可由保留任务硬删。"""
    require_permission(user, "capability.review")
    cap = await db.get(Capability, cap_id)
    if cap is None or cap.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    from app.services.retention import soft_delete_capability as do_soft

    name, version = cap.name, cap.version
    await do_soft(db, cap)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="capability.soft_delete",
        target_type="capability",
        target_id=cap_id,
        detail={"name": name, "version": version},
    )
    return MessageOut(message=f"已移入回收站 {name} v{version}")


@router.post("/capabilities/{cap_id}/restore", response_model=CapabilityOut)
async def restore_capability(cap_id: str, db: DbSession, user: CurrentUser):
    require_permission(user, "capability.review")
    cap = await db.get(Capability, cap_id)
    if cap is None or cap.deleted_at is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "回收站中无此能力")
    from app.services.retention import restore_capability as do_restore

    cap = await do_restore(db, cap)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="capability.restore",
        target_type="capability",
        target_id=cap.id,
        detail={"name": cap.name, "version": cap.version},
    )
    return to_capability_out(cap)


@router.delete("/capabilities/{cap_id}/purge", response_model=MessageOut)
async def purge_capability(cap_id: str, db: DbSession, user: CurrentUser):
    """硬删除（仅已软删，或管理员强制清洗）。"""
    require_admin(user)
    cap = await db.get(Capability, cap_id)
    if cap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    from app.services.capabilities import delete_capability

    name, version = cap.name, cap.version
    await delete_capability(db, cap)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="capability.purge",
        target_type="capability",
        target_id=cap_id,
        detail={"name": name, "version": version},
    )
    return MessageOut(message=f"已永久删除 {name} v{version}")


@router.post("/capabilities/{cap_id}/verify", response_model=CapabilityOut)
async def verify(cap_id: str, db: DbSession, user: CurrentUser, payload: dict = Body(...)):
    """可信认证：标记/取消管理员认证（前端展示「认证」徽标）。"""
    require_admin(user)
    cap = await db.get(Capability, cap_id)
    if cap is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "能力不存在")
    cap.verified = bool(payload.get("verified", True))
    await db.commit()
    await db.refresh(cap)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="capability.verify",
        target_type="capability",
        target_id=cap.id,
        detail={"verified": cap.verified, "name": cap.name},
    )
    return to_capability_out(cap)


# ---- 官方 MCP Registry 导入(仅元数据; 导入为草稿, 待审核) ----

@router.get("/registry/servers")
async def registry_servers(db: DbSession, user: CurrentUser, search: str = "",
                           limit: int = 20, cursor: str = ""):
    """代理官方 MCP Registry 列表(管理员预览)。"""
    require_admin(user)
    from app.services.registry_import import fetch_registry_servers

    return await fetch_registry_servers(search=search, limit=limit, cursor=cursor)


@router.post("/registry/import", response_model=CapabilityOut)
async def registry_import(db: DbSession, user: CurrentUser, payload: dict = Body(...)):
    """导入标准 server.json 为内部能力草稿(仅元数据, 默认不可执行, 待审核)。"""
    require_admin(user)
    from app.services.registry_import import import_server

    server = payload.get("server") if isinstance(payload, dict) else None
    if not isinstance(server, dict) or not server.get("name"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "缺少 server(标准 server.json)"
        )
    cap = await import_server(db, server, user)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="registry.import",
        target_type="capability",
        target_id=cap.id,
        detail={"name": cap.name, "version": cap.version},
    )
    return to_capability_out(cap)


@router.get("/users", response_model=list[UserOut])
async def list_users(db: DbSession, user: CurrentUser):
    require_permission(user, "admin.users")
    users = (
        await db.scalars(
            select(User)
            .where(User.deleted_at.is_(None))
            .order_by(User.created_at.desc())
        )
    ).all()
    return [UserOut.model_validate(u) for u in users]


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user(user_id: str, data: UserAdminUpdate, db: DbSession, user: CurrentUser):
    require_permission(user, "admin.users")
    target = await db.get(User, user_id)
    if target is None or target.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "用户不存在")
    from app.services.roles import assert_known_role

    # 自我保护：不能禁用/降级自己
    if target.id == user.id:
        if data.is_active is False:
            raise HTTPException(status.HTTP_409_CONFLICT, "不能禁用当前登录的管理员账号")
        if data.role is not None and data.role != "admin":
            raise HTTPException(status.HTTP_409_CONFLICT, "不能把自己的管理员角色降级")
    # 至少保留一个可用管理员
    if target.role == "admin" and target.is_active:
        will_demote = data.role is not None and data.role != "admin"
        will_disable = data.is_active is False
        if will_demote or will_disable:
            active_admins = (
                await db.scalar(
                    select(func.count(User.id)).where(
                        User.role == "admin",
                        User.is_active.is_(True),
                        User.deleted_at.is_(None),
                        User.id != user_id,
                    )
                )
            ) or 0
            if active_admins == 0:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "系统至少需要保留一个可用管理员，请先提升其他用户为管理员",
                )
    if data.role is not None:
        await assert_known_role(db, data.role)
    if data.username is not None and data.username != target.username:
        exists = await db.scalar(
            select(User.id).where(User.username == data.username, User.id != user_id)
        )
        if exists:
            raise HTTPException(status.HTTP_409_CONFLICT, "用户名已被使用")
        target.username = data.username
    if data.email is not None and data.email != target.email:
        exists = await db.scalar(
            select(User.id).where(User.email == data.email, User.id != user_id)
        )
        if exists:
            raise HTTPException(status.HTTP_409_CONFLICT, "邮箱已被使用")
        target.email = data.email
    if data.role is not None:
        target.role = data.role
    if data.is_active is not None:
        target.is_active = data.is_active
    if data.name is not None:
        target.name = data.name
    if data.work_id is not None:
        target.work_id = data.work_id
    if data.phone is not None:
        target.phone = data.phone
    if data.team is not None:
        target.team = data.team
    if data.department is not None:
        target.department = data.department
    if data.password:
        target.password_hash = hash_password(data.password)
    await db.commit()
    await db.refresh(target)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="user.update",
        target_type="user",
        target_id=target.id,
        detail={
            "username": target.username,
            "role": target.role,
            "is_active": target.is_active,
            "password_changed": bool(data.password),
        },
    )
    return UserOut.model_validate(target)


@router.delete("/users/{user_id}", response_model=MessageOut)
async def delete_user(user_id: str, db: DbSession, user: CurrentUser):
    """软删除用户：停用并打 deleted_at；能力归属转给当前管理员。"""
    require_permission(user, "admin.users")
    from datetime import datetime

    if user_id == user.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "不能删除当前登录的管理员账号")
    target = await db.get(User, user_id)
    if target is None or target.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "用户不存在")
    authored = (
        await db.scalars(select(Capability).where(Capability.author_id == user_id))
    ).all()
    for cap in authored:
        cap.author_id = user.id
    uname = target.username
    target.is_active = False
    target.deleted_at = datetime.utcnow()
    await db.commit()
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="user.soft_delete",
        target_type="user",
        target_id=user_id,
        detail={"username": uname, "transferred_capabilities": len(authored)},
    )
    return MessageOut(
        message=f"用户 {uname} 已停用并移入回收站，其 {len(authored)} 个能力已转移给当前管理员"
    )


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(data: UserAdminCreate, db: DbSession, user: CurrentUser):
    """管理员新增用户（可指定角色）。"""
    require_permission(user, "admin.users")
    from app.services.roles import assert_known_role

    await assert_known_role(db, data.role)
    exists = await db.scalar(
        select(User.id).where(
            or_(User.username == data.username, User.email == data.email),
            User.deleted_at.is_(None),
        )
    )
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "用户名或邮箱已被使用")
    new_user = User(
        username=data.username,
        email=data.email,
        password_hash=hash_password(data.password),
        name=data.name or data.username,
        work_id=data.work_id,
        phone=data.phone,
        team=data.team,
        department=data.department,
        role=data.role,
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)
    # 新开户：按配置开通一次默认能力（可自行移除）
    try:
        from app.services.install_policy import ensure_default_on_joins

        await ensure_default_on_joins(db, new_user)
    except Exception:  # noqa: BLE001
        pass
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="user.create",
        target_type="user",
        target_id=new_user.id,
        detail={"username": new_user.username, "role": new_user.role},
    )
    return UserOut.model_validate(new_user)


@router.get("/stats", response_model=StatsOut)
async def global_stats(db: DbSession, user: CurrentUser):
    require_permission(user, "admin.stats")
    return await build_stats(db, user, scope="all")


@router.get("/stats/own", response_model=StatsOut)
async def own_stats(db: DbSession, user: CurrentUser):
    """登录用户查看自己发布的能力统计。全站数字仍只在 /stats。"""
    return await build_stats(db, user, scope="own")


@router.get("/permissions")
async def list_permission_catalog(user: CurrentUser):
    require_permission(user, "admin.roles")
    from app.services.roles import permission_catalog

    return {"items": permission_catalog()}


@router.get("/roles", response_model=list[RoleOut])
async def admin_list_roles(db: DbSession, user: CurrentUser):
    require_permission(user, "admin.roles")
    from app.services import roles as roles_svc

    rows = await roles_svc.list_roles(db)
    return [RoleOut(**roles_svc.role_to_out(r)) for r in rows]


@router.post("/roles", response_model=RoleOut, status_code=status.HTTP_201_CREATED)
async def admin_create_role(data: RoleCreate, db: DbSession, user: CurrentUser):
    require_permission(user, "admin.roles")
    from app.services import roles as roles_svc

    row = await roles_svc.create_role(
        db,
        name=data.name,
        label=data.label,
        description=data.description,
        permissions=data.permissions,
    )
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="role.create",
        target_type="role",
        target_id=row.name,
        detail={"permissions": list(row.permissions or [])},
    )
    return RoleOut(**roles_svc.role_to_out(row))


@router.put("/roles/{name}", response_model=RoleOut)
async def admin_update_role(name: str, data: RoleUpdate, db: DbSession, user: CurrentUser):
    require_permission(user, "admin.roles")
    from app.services import roles as roles_svc

    row = await roles_svc.update_role(
        db,
        name,
        label=data.label,
        description=data.description,
        permissions=data.permissions,
    )
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="role.update",
        target_type="role",
        target_id=row.name,
        detail={"permissions": list(row.permissions or [])},
    )
    return RoleOut(**roles_svc.role_to_out(row))


@router.delete("/roles/{name}", response_model=MessageOut)
async def admin_delete_role(name: str, db: DbSession, user: CurrentUser):
    require_permission(user, "admin.roles")
    from app.services import roles as roles_svc

    await roles_svc.delete_role(db, name)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="role.delete",
        target_type="role",
        target_id=name,
    )
    return MessageOut(message=f"已删除角色 {name}")


@router.post("/retention/prune")
async def admin_prune_retention(db: DbSession, user: CurrentUser):
    """按配置 TTL 清理用量/OBO/网关调用/管理审计/过期执行。"""
    require_permission(user, "admin.retention")
    from app.config import get_settings
    from app.services.retention import prune_audit_tables, purge_soft_deleted_capabilities

    pruned = await prune_audit_tables(db)
    purged = await purge_soft_deleted_capabilities(
        db, older_than_days=get_settings().retention_soft_delete_purge_days
    )
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="retention.prune",
        target_type="retention",
        target_id="all",
        detail={"pruned": pruned, "purged_capabilities": purged},
    )
    return {"pruned": pruned, "purged_capabilities": purged}


@router.get("/service-tokens", response_model=list[ServiceTokenOut])
async def admin_list_service_tokens(db: DbSession, user: CurrentUser):
    require_permission(user, "admin.tokens")
    rows = await list_service_tokens(db)
    user_ids = {r.user_id for r in rows}
    names: dict[str, str] = {}
    if user_ids:
        for u in (await db.scalars(select(User).where(User.id.in_(user_ids)))).all():
            names[u.id] = u.username
    return [
        ServiceTokenOut(
            id=r.id,
            name=r.name,
            token_prefix=r.token_prefix,
            user_id=r.user_id,
            username=names.get(r.user_id, ""),
            scopes=list(r.scopes or []),
            expires_at=r.expires_at,
            last_used_at=r.last_used_at,
            revoked=r.revoked,
            revoked_at=r.revoked_at,
            created_by=r.created_by,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post(
    "/service-tokens",
    response_model=ServiceTokenCreated,
    status_code=status.HTTP_201_CREATED,
)
async def admin_create_service_token(
    data: ServiceTokenCreate, db: DbSession, user: CurrentUser
):
    require_permission(user, "admin.tokens")
    row, raw = await create_service_token(
        db,
        admin=user,
        name=data.name,
        scopes=data.scopes,
        expires_days=data.expires_days,
        user_id=data.user_id,
    )
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="service_token.create",
        target_type="service_token",
        target_id=row.id,
        detail={"name": row.name, "scopes": list(row.scopes or []), "user_id": row.user_id},
    )
    svc = await db.get(User, row.user_id)
    return ServiceTokenCreated(
        id=row.id,
        name=row.name,
        token_prefix=row.token_prefix,
        user_id=row.user_id,
        username=svc.username if svc else "",
        scopes=list(row.scopes or []),
        expires_at=row.expires_at,
        last_used_at=row.last_used_at,
        revoked=row.revoked,
        created_by=row.created_by,
        created_at=row.created_at,
        token=raw,
    )


@router.post("/service-tokens/{token_id}/revoke", response_model=ServiceTokenOut)
async def admin_revoke_service_token(token_id: str, db: DbSession, user: CurrentUser):
    require_permission(user, "admin.tokens")
    row = await revoke_service_token(db, token_id)
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="service_token.revoke",
        target_type="service_token",
        target_id=row.id,
        detail={"name": row.name},
    )
    svc = await db.get(User, row.user_id)
    return ServiceTokenOut(
        id=row.id,
        name=row.name,
        token_prefix=row.token_prefix,
        user_id=row.user_id,
        username=svc.username if svc else "",
        scopes=list(row.scopes or []),
        expires_at=row.expires_at,
        last_used_at=row.last_used_at,
        revoked=row.revoked,
        revoked_at=row.revoked_at,
        created_by=row.created_by,
        created_at=row.created_at,
    )


def _runtime_settings_out() -> RuntimeSettingsOut:
    base = get_settings().agent_max_iterations
    override = runtime_settings.load().get("agent_max_iterations")
    return RuntimeSettingsOut(
        agent_max_iterations=runtime_settings.agent_max_iterations(),
        default=base,
        overridden=override is not None,
    )


@router.get("/runtime-settings", response_model=RuntimeSettingsOut)
async def get_runtime_settings(user: CurrentUser):
    """运行时可变配置（读取即最新；改后无需重启，run_agent 每次生效）。"""
    require_permission(user, "admin.runtime")
    return _runtime_settings_out()


@router.put("/runtime-settings", response_model=RuntimeSettingsOut)
async def put_runtime_settings(data: RuntimeSettingsUpdate, user: CurrentUser):
    """更新运行时配置；agent_max_iterations 传 null 则恢复默认。"""
    require_permission(user, "admin.runtime")
    runtime_settings.save({"agent_max_iterations": data.agent_max_iterations})
    from app.services import admin_audit

    await admin_audit.record_admin_action(
        actor=user,
        action="runtime_settings.update",
        target_type="runtime_settings",
        target_id="agent_max_iterations",
        detail={"agent_max_iterations": data.agent_max_iterations},
    )
    return _runtime_settings_out()


@router.get("/audit-logs")
async def list_admin_audit_logs(
    user: CurrentUser,
    limit: int = 100,
    action: str = "",
    actor_user_id: str = "",
    target_type: str = "",
):
    """管理操作审计列表（倒序，limit ≤1000）。"""
    require_permission(user, "admin.audit.read")
    from app.services import admin_audit

    items = await admin_audit.list_admin_audits(
        limit=limit,
        action=action or None,
        actor_user_id=actor_user_id or None,
        target_type=target_type or None,
    )
    return {"items": items, "count": len(items)}


@router.get("/obo-calls")
async def list_obo_calls(
    user: CurrentUser,
    limit: int = 100,
    subject_user_id: str = "",
    target: str = "",
    ok: bool | None = None,
    execution_id: str = "",
):
    """OBO 全链路审计（Market→RAG 等）：倒序，limit 夹紧 ≤1000。"""
    require_permission(user, "admin.audit.read")
    from app.services import obo_audit

    calls = await obo_audit.list_obo_calls(
        limit=limit,
        subject_user_id=subject_user_id or None,
        target=target or None,
        ok=ok,
        execution_id=execution_id or None,
    )
    return {"calls": calls, "count": len(calls)}


async def _workflow_display_with_fallback(db: DbSession, cap: Capability | None) -> dict:
    """取能力包的 display 声明；旧版本没声明时回退到同名最新已发布版本的声明。"""
    if cap is None:
        return {}
    from app.services.workflows import load_workflow_display

    display = load_workflow_display(cap)
    if display:
        return display
    latest = await db.scalar(
        select(Capability)
        .options(selectinload(Capability.artifacts))
        .where(Capability.name == cap.name, Capability.status == "published")
        .order_by(Capability.created_at.desc())
        .limit(1)
    )
    return load_workflow_display(latest) if latest is not None else {}


@router.get("/workflow-executions")
async def admin_list_workflow_executions(
    db: DbSession,
    user: CurrentUser,
    limit: int = 50,
    state: str = "",
    workflow_id: str = "",
    user_id: str = "",
):
    """全局工作流运行列表（admin）。"""
    require_permission(user, "admin.audit.read")
    lim = max(1, min(int(limit or 50), 200))
    stmt = (
        select(WorkflowExecution)
        .where(WorkflowExecution.deleted_at.is_(None))
        .order_by(WorkflowExecution.created_at.desc())
        .limit(lim)
    )
    if state:
        stmt = stmt.where(WorkflowExecution.state == state)
    if workflow_id:
        stmt = stmt.where(WorkflowExecution.workflow_id == workflow_id)
    if user_id:
        stmt = stmt.where(WorkflowExecution.created_by == user_id)
    rows = list((await db.scalars(stmt)).all())
    wf_ids = {r.workflow_id for r in rows}
    names: dict[str, str] = {}
    displays: dict[str, dict] = {}
    if wf_ids:
        from app.services.workflows import load_workflow_display

        caps = list(
            (
                await db.scalars(
                    select(Capability)
                    .options(selectinload(Capability.artifacts))
                    .where(Capability.id.in_(wf_ids))
                )
            ).all()
        )
        names = {c.id: c.name for c in caps}
        displays = {}
        for c in caps:
            d = load_workflow_display(c)
            if not d:
                d = await _workflow_display_with_fallback(db, c)
            displays[c.id] = d
    return {
        "count": len(rows),
        "executions": [
            {
                "id": r.id,
                "workflow_id": r.workflow_id,
                "workflow_name": names.get(r.workflow_id, ""),
                "state": r.state,
                "duration_ms": int(getattr(r, "duration_ms", 0) or 0),
                "failed_node_id": getattr(r, "failed_node_id", "") or "",
                "parent_execution_id": getattr(r, "parent_execution_id", "") or "",
                "error": (r.error or "")[:200],
                "created_by": r.created_by,
                "started_at": r.started_at.isoformat() if getattr(r, "started_at", None) else "",
                "finished_at": r.finished_at.isoformat() if getattr(r, "finished_at", None) else "",
                "created_at": r.created_at.isoformat() if r.created_at else "",
                "display": displays.get(r.workflow_id) or {},
                "end_outputs": _workflow_end_outputs(r.outputs),
            }
            for r in rows
        ],
    }


def _workflow_end_outputs(outputs, max_chars: int = 20000) -> dict:
    """取 end 节点输出（无 end 节点时退回整份 outputs），字符串字段截断。"""
    if not isinstance(outputs, dict):
        return {}
    end = outputs.get("end") if isinstance(outputs.get("end"), dict) else outputs
    if not isinstance(end, dict):
        return {}
    clipped: dict = {}
    for k, v in end.items():
        if isinstance(v, str):
            clipped[k] = v[:max_chars]
        elif v is None or isinstance(v, (int, float, bool)):
            clipped[k] = v
        else:
            clipped[k] = v
    return clipped


@router.get("/workflow-executions/summary")
async def admin_workflow_executions_summary(db: DbSession, user: CurrentUser):
    """近 24h 运行汇总：running / 成功失败数 / duration p50。"""
    require_permission(user, "admin.audit.read")
    from datetime import datetime, timedelta, timezone

    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)
    rows = list(
        (
            await db.scalars(
                select(WorkflowExecution).where(WorkflowExecution.created_at >= since)
            )
        ).all()
    )
    running = sum(1 for r in rows if r.state == "running")
    waiting = sum(1 for r in rows if r.state == "waiting")
    succeeded = sum(1 for r in rows if r.state == "succeeded")
    failed = sum(1 for r in rows if r.state == "failed")
    canceled = sum(1 for r in rows if r.state == "canceled")
    durations = sorted(
        int(getattr(r, "duration_ms", 0) or 0)
        for r in rows
        if r.state in ("succeeded", "failed", "canceled") and int(getattr(r, "duration_ms", 0) or 0) > 0
    )
    p50 = durations[len(durations) // 2] if durations else 0
    return {
        "window_hours": 24,
        "total": len(rows),
        "running": running,
        "waiting": waiting,
        "succeeded": succeeded,
        "failed": failed,
        "canceled": canceled,
        "duration_p50_ms": p50,
    }


@router.get("/workflow-executions/{exec_id}")
async def admin_workflow_execution_detail(exec_id: str, db: DbSession, user: CurrentUser):
    """执行详情：metrics/timeline + 同 execution_id 的 OBO 侧链。"""
    require_permission(user, "admin.audit.read")
    from app.routers.workflows import _to_out
    from app.services import obo_audit

    execution = await db.get(WorkflowExecution, exec_id)
    if execution is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "执行记录不存在")
    cap = await db.scalar(
        select(Capability)
        .options(selectinload(Capability.artifacts))
        .where(Capability.id == execution.workflow_id)
    )
    out = _to_out(execution, cap)
    display = await _workflow_display_with_fallback(db, cap)
    obo = await obo_audit.list_obo_calls(limit=50, execution_id=exec_id)
    return {
        "execution": out.model_dump(mode="json"),
        "display": display,
        "obo_calls": obo,
    }
