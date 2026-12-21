"""异步 SQLAlchemy 引擎与会话管理。"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

from app.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
DATABASE_URL = settings.resolved_database_url()

engine_kwargs: dict = {"echo": settings.debug}
if DATABASE_URL.startswith("sqlite"):
    engine_kwargs["connect_args"] = {"check_same_thread": False}
    # :memory: 每个连接默认是独立库；StaticPool 保证同进程内共用一张内存库
    if ":memory:" in DATABASE_URL:
        engine_kwargs["poolclass"] = StaticPool

engine = create_async_engine(DATABASE_URL, **engine_kwargs)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db():
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    """建表（生产环境建议使用迁移工具）。"""
    from app import models  # noqa: F401 确保模型已注册

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await _auto_migrate(conn)
    await run_user_column_migrations()
    await run_user_secret_scope_migrations()
    await run_capability_name_ref_migrations()
    async with SessionLocal() as session:
        from app.services.roles import seed_builtin_roles

        await seed_builtin_roles(session)


async def _auto_migrate(conn) -> None:
    """轻量增量迁移：为已存在的表补齐新增列（完整演进请用 Alembic）。"""
    from sqlalchemy import inspect

    def _do(sync_conn) -> None:
        inspector = inspect(sync_conn)
        # PostgreSQL 没有 DATETIME，对应类型是 TIMESTAMP。SQLite 仍用 DATETIME。
        ts_type = "TIMESTAMP" if sync_conn.dialect.name == "postgresql" else "DATETIME"
        if "capabilities" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("capabilities")}
        if "binding" in cols:
            # 历史别名 user+service -> user&service（用户+平台）；旧 user/user_only 的语义升级见下。
            sync_conn.exec_driver_sql(
                "UPDATE capabilities SET binding = 'user&service' "
                "WHERE binding = 'user+service'"
            )
        if "input_schema" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN input_schema JSON DEFAULT '{}'"
            )
        if "access_policy" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN access_policy VARCHAR(20) DEFAULT 'open'"
            )
        if "allowed_users" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN allowed_users JSON DEFAULT '[]'"
            )
        if "allowed_departments" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN allowed_departments JSON DEFAULT '[]'"
            )
        if "allowed_roles" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN allowed_roles JSON DEFAULT '[]'"
            )
        if "install_policy" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN install_policy VARCHAR(20) DEFAULT 'optional'"
            )
        if "changelog" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN changelog TEXT DEFAULT ''"
            )
        if "validation_report" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN validation_report JSON DEFAULT '{}'"
            )
        if "readme_md" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN readme_md TEXT DEFAULT ''"
            )
        if "distribution" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN distribution VARCHAR(16) DEFAULT 'both'"
            )
        if "binding" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN binding VARCHAR(16) DEFAULT 'service'"
            )
        # 执行身份枚举升级：旧 user_only -> user（仅用户）；旧 user -> user&service（用户+平台）
        # 只在仍有旧值时执行，避免每次启动把新 user 误转成 user&service。
        if sync_conn.exec_driver_sql(
            "SELECT 1 FROM capabilities WHERE binding='user_only' LIMIT 1"
        ).fetchone():
            sync_conn.exec_driver_sql(
                "UPDATE capabilities SET binding='user&service' WHERE binding='user'"
            )
            sync_conn.exec_driver_sql(
                "UPDATE capabilities SET binding='user' WHERE binding='user_only'"
            )
        if "config_ui" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN config_ui JSON DEFAULT '{}'"
            )
        if "executor" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN executor VARCHAR(32) DEFAULT ''"
            )
        if "display_name" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN display_name VARCHAR(255) DEFAULT ''"
            )
        if "slug" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN slug VARCHAR(255) DEFAULT ''"
            )
        if "provenance" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN provenance JSON DEFAULT '{}'"
            )
        if "requires" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN requires JSON DEFAULT '{}'"
            )
        if "verified" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN verified BOOLEAN DEFAULT 0"
            )
        if "risk_default" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN risk_default VARCHAR(20) DEFAULT 'read'"
            )
        if "data_domain" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN data_domain VARCHAR(64) DEFAULT ''"
            )
        if "icon_path" not in cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE capabilities ADD COLUMN icon_path VARCHAR(255) DEFAULT ''"
            )
        tables = inspector.get_table_names()
        if "usage_events" in tables:
            ue_cols = {c["name"] for c in inspector.get_columns("usage_events")}
            if "capability_version" not in ue_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE usage_events ADD COLUMN capability_version VARCHAR(50) DEFAULT ''"
                )
            if "duration_ms" not in ue_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE usage_events ADD COLUMN duration_ms INTEGER DEFAULT 0"
                )
            if "conversation_id" not in ue_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE usage_events ADD COLUMN conversation_id VARCHAR(128) DEFAULT ''"
                )
            if "source" not in ue_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE usage_events ADD COLUMN source VARCHAR(16) DEFAULT 'platform'"
                )
        if "user_capabilities" in tables:
            uc_cols = {c["name"] for c in inspector.get_columns("user_capabilities")}
            if "enabled" not in uc_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE user_capabilities ADD COLUMN enabled BOOLEAN DEFAULT 1"
                )
        if "service_tokens" in tables:
            st_cols = {c["name"] for c in inspector.get_columns("service_tokens")}
            if "revoked_at" not in st_cols:
                sync_conn.exec_driver_sql(
                    f"ALTER TABLE service_tokens ADD COLUMN revoked_at {ts_type}"
                )
        if "notifications" in tables:
            n_cols = {c["name"] for c in inspector.get_columns("notifications")}
            if "link" not in n_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE notifications ADD COLUMN link VARCHAR(255) DEFAULT ''"
                )
        if "mcp_gateway_servers" in tables:
            mg_cols = {c["name"] for c in inspector.get_columns("mcp_gateway_servers")}
            if "capability_id" not in mg_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE mcp_gateway_servers ADD COLUMN capability_id VARCHAR(36) DEFAULT ''"
                )
        if "workflow_executions" in tables:
            wf_cols = {c["name"] for c in inspector.get_columns("workflow_executions")}
            if "conversation_id" not in wf_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE workflow_executions ADD COLUMN conversation_id VARCHAR(36) DEFAULT ''"
                )
            if "runtime" not in wf_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE workflow_executions ADD COLUMN runtime JSON DEFAULT '{}'"
                )
            for col, ddl in (
                ("started_at", f"ALTER TABLE workflow_executions ADD COLUMN started_at {ts_type}"),
                ("finished_at", f"ALTER TABLE workflow_executions ADD COLUMN finished_at {ts_type}"),
                ("duration_ms", "ALTER TABLE workflow_executions ADD COLUMN duration_ms INTEGER DEFAULT 0"),
                ("failed_node_id", "ALTER TABLE workflow_executions ADD COLUMN failed_node_id VARCHAR(128) DEFAULT ''"),
                ("parent_execution_id", "ALTER TABLE workflow_executions ADD COLUMN parent_execution_id VARCHAR(36) DEFAULT ''"),
            ):
                if col not in wf_cols:
                    sync_conn.exec_driver_sql(ddl)
        if "obo_calls" in tables:
            obo_cols = {c["name"] for c in inspector.get_columns("obo_calls")}
            if "execution_id" not in obo_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE obo_calls ADD COLUMN execution_id VARCHAR(36) DEFAULT ''"
                )
        if "users" in tables:
            user_cols = {c["name"] for c in inspector.get_columns("users")}
            if "department" not in user_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN department VARCHAR(100) DEFAULT ''"
                )
            if "router_key_ciphertext" not in user_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN router_key_ciphertext TEXT DEFAULT ''"
                )
            if "sso_id_token_ciphertext" not in user_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN sso_id_token_ciphertext TEXT DEFAULT ''"
                )
            if "sso_refresh_ciphertext" not in user_cols:
                sync_conn.exec_driver_sql(
                    "ALTER TABLE users ADD COLUMN sso_refresh_ciphertext TEXT DEFAULT ''"
                )
            if "deleted_at" not in user_cols:
                sync_conn.exec_driver_sql(
                    f"ALTER TABLE users ADD COLUMN deleted_at {ts_type}"
                )
            # 发布者角色已取消：历史 publisher 统一并入 user
            sync_conn.exec_driver_sql("UPDATE users SET role = 'user' WHERE role = 'publisher'")
            # 组织并入部门：部门为空时用历史 organization 回填
            sync_conn.exec_driver_sql(
                "UPDATE users SET department = organization "
                "WHERE (department IS NULL OR department = '') "
                "AND organization IS NOT NULL AND organization != ''"
            )
        if "capabilities" in tables:
            cap_cols = {c["name"] for c in inspector.get_columns("capabilities")}
            if "deleted_at" not in cap_cols:
                sync_conn.exec_driver_sql(
                    f"ALTER TABLE capabilities ADD COLUMN deleted_at {ts_type}"
                )
        if "workflow_executions" in tables:
            wf_cols2 = {c["name"] for c in inspector.get_columns("workflow_executions")}
            if "deleted_at" not in wf_cols2:
                sync_conn.exec_driver_sql(
                    f"ALTER TABLE workflow_executions ADD COLUMN deleted_at {ts_type}"
                )
        if "user_secrets" in tables:
            sec_cols = {c["name"] for c in inspector.get_columns("user_secrets")}
            if "expires_at" not in sec_cols:
                sync_conn.exec_driver_sql(
                    f"ALTER TABLE user_secrets ADD COLUMN expires_at {ts_type}"
                )
            if "rotated_at" not in sec_cols:
                sync_conn.exec_driver_sql(
                    f"ALTER TABLE user_secrets ADD COLUMN rotated_at {ts_type}"
                )

    await conn.run_sync(_do)


async def run_user_column_migrations() -> None:
    """users 表幂等迁移(PG): display_name→name, 补 work_id(按 username 回填工号)与 phone(无回填)。
    SQLite(测试)直接跳过。"""
    if engine.dialect.name != "postgresql":
        return
    async with engine.begin() as conn:
        # 多 worker 并发启动时串行化迁移, 避免同时 ALTER 互相打断
        await conn.execute(text("SELECT pg_advisory_xact_lock(839201001)"))
        cols = {
            r[0]
            for r in (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name='users' AND table_schema = current_schema()"
                    )
                )
            ).fetchall()
        }
        if "name" not in cols and "display_name" in cols:
            await conn.execute(text("ALTER TABLE users RENAME COLUMN display_name TO name"))
        if "work_id" not in cols:
            await conn.execute(
                text("ALTER TABLE users ADD COLUMN IF NOT EXISTS work_id VARCHAR(64) DEFAULT ''")
            )
            # 旧数据 username 即工号: 仅加列当次回填, 不覆盖后续人工清空
            await conn.execute(
                text("UPDATE users SET work_id = username WHERE work_id = '' OR work_id IS NULL")
            )
        if "phone" not in cols:
            await conn.execute(
                text("ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(32) DEFAULT ''")
            )
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_users_work_id ON users(work_id)"))


async def run_user_secret_scope_migrations() -> None:
    """个人凭据 scope: 版本记录 id → 稳定 capability.name（PG 幂等迁移）。

    逻辑能力键是 ``capabilities.name``；``capabilities.id`` 只是版本记录 id。
    迁移前先清理会与新 name scope 冲突的重复行，再批量映射。
    """
    if engine.dialect.name != "postgresql":
        return
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(839201002)"))
        # name 最长 255；原列是 VARCHAR(36)，先扩宽。
        await conn.execute(
            text("ALTER TABLE user_secrets ALTER COLUMN scope TYPE VARCHAR(255)")
        )
        # 多个旧版本 id 映射到同一 name 时，每个 (user,key,name) 只保留最新一行。
        await conn.execute(
            text(
                """
                WITH mapped AS (
                    SELECT s.id, s.user_id, s.key_name, c.name AS target_scope,
                           s.updated_at,
                           ROW_NUMBER() OVER (
                               PARTITION BY s.user_id, s.key_name, c.name
                               ORDER BY s.updated_at DESC NULLS LAST, s.id
                           ) AS rn
                    FROM user_secrets s
                    JOIN capabilities c ON s.scope = c.id
                )
                DELETE FROM user_secrets
                WHERE id IN (SELECT id FROM mapped WHERE rn > 1)
                """
            )
        )
        # 旧 id 行与已存在的 name 行冲突时，保留 name 行。
        await conn.execute(
            text(
                """
                DELETE FROM user_secrets s
                USING capabilities c
                WHERE s.scope = c.id
                  AND EXISTS (
                      SELECT 1 FROM user_secrets n
                      WHERE n.user_id = s.user_id
                        AND n.key_name = s.key_name
                        AND n.scope = c.name
                  )
                """
            )
        )
        await conn.execute(
            text(
                """
                UPDATE user_secrets s
                SET scope = c.name
                FROM capabilities c
                WHERE s.scope = c.id
                """
            )
        )


async def run_capability_name_ref_migrations() -> None:
    """加入关系/评分迁移到稳定 capability.name（PG 幂等）。

    旧表用版本记录 id 关联；这里回填 name、按 name 去重、切换唯一约束，
    最后删除版本 id 列。评分汇总按 name 回写到所有同名版本。
    """
    if engine.dialect.name != "postgresql":
        return
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(839201003)"))
        tables = {
            r[0]
            for r in (
                await conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = current_schema()"
                    )
                )
            ).fetchall()
        }

        if "user_capabilities" in tables:
            cols = {
                r[0]
                for r in (
                    await conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name='user_capabilities' "
                            "AND table_schema=current_schema()"
                        )
                    )
                ).fetchall()
            }
            if "capability_name" not in cols:
                await conn.execute(
                    text(
                        "ALTER TABLE user_capabilities "
                        "ADD COLUMN capability_name VARCHAR(255)"
                    )
                )
            if "capability_id" in cols:
                await conn.execute(
                    text(
                        "UPDATE user_capabilities uc SET capability_name=c.name "
                        "FROM capabilities c WHERE uc.capability_id=c.id"
                    )
                )
            await conn.execute(
                text(
                    "DELETE FROM user_capabilities "
                    "WHERE capability_name IS NULL OR capability_name=''"
                )
            )
            await conn.execute(
                text(
                    """
                    WITH ranked AS (
                        SELECT id, ROW_NUMBER() OVER (
                            PARTITION BY user_id, capability_name
                            ORDER BY created_at DESC NULLS LAST, id
                        ) AS rn
                        FROM user_capabilities
                        WHERE capability_name <> ''
                    )
                    DELETE FROM user_capabilities
                    WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
                    """
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_capabilities "
                    "DROP CONSTRAINT IF EXISTS uq_user_capability"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_capabilities "
                    "DROP CONSTRAINT IF EXISTS uq_user_capability_name"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_capabilities "
                    "DROP COLUMN IF EXISTS capability_id"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_capabilities "
                    "ALTER COLUMN capability_name SET NOT NULL"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_capabilities "
                    "ADD CONSTRAINT uq_user_capability_name "
                    "UNIQUE (user_id, capability_name)"
                )
            )
            await conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS "
                    "ix_user_capabilities_capability_name "
                    "ON user_capabilities(capability_name)"
                )
            )

        if "ratings" in tables:
            cols = {
                r[0]
                for r in (
                    await conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name='ratings' "
                            "AND table_schema=current_schema()"
                        )
                    )
                ).fetchall()
            }
            if "capability_name" not in cols:
                await conn.execute(
                    text(
                        "ALTER TABLE ratings "
                        "ADD COLUMN capability_name VARCHAR(255)"
                    )
                )
            if "capability_id" in cols:
                await conn.execute(
                    text(
                        "UPDATE ratings r SET capability_name=c.name "
                        "FROM capabilities c WHERE r.capability_id=c.id"
                    )
                )
            await conn.execute(
                text(
                    "DELETE FROM ratings "
                    "WHERE capability_name IS NULL OR capability_name=''"
                )
            )
            await conn.execute(
                text(
                    """
                    WITH ranked AS (
                        SELECT id, ROW_NUMBER() OVER (
                            PARTITION BY capability_name, user_id
                            ORDER BY created_at DESC NULLS LAST, id
                        ) AS rn
                        FROM ratings
                        WHERE capability_name <> ''
                    )
                    DELETE FROM ratings
                    WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
                    """
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE ratings "
                    "DROP CONSTRAINT IF EXISTS uq_rating_user"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE ratings "
                    "DROP CONSTRAINT IF EXISTS uq_rating_name_user"
                )
            )
            await conn.execute(
                text("ALTER TABLE ratings DROP COLUMN IF EXISTS capability_id")
            )
            await conn.execute(
                text(
                    "ALTER TABLE ratings "
                    "ALTER COLUMN capability_name SET NOT NULL"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE ratings "
                    "ADD CONSTRAINT uq_rating_name_user "
                    "UNIQUE (capability_name, user_id)"
                )
            )
            await conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_ratings_capability_name "
                    "ON ratings(capability_name)"
                )
            )

        # 评分汇总按 name 回写到所有同名版本
        await conn.execute(
            text(
                """
                UPDATE capabilities c
                SET rating_sum = COALESCE(r.s, 0),
                    rating_count = COALESCE(r.n, 0)
                FROM (
                    SELECT capability_name,
                           SUM(score)::double precision AS s,
                           COUNT(*)::integer AS n
                    FROM ratings
                    GROUP BY capability_name
                ) r
                WHERE c.name = r.capability_name
                """
            )
        )
        await conn.execute(
            text(
                """
                UPDATE capabilities c
                SET rating_sum = 0, rating_count = 0
                WHERE NOT EXISTS (
                    SELECT 1 FROM ratings r
                    WHERE r.capability_name = c.name
                )
                """
            )
        )
