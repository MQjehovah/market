"""OBO 审计表落盘与查询。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import OboCall, User
from app.services import obo_audit


@pytest.mark.asyncio
async def test_record_and_list_obo_calls(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'obo.db'}"
    )
    # 重建引擎以吃到新 DATABASE_URL（测试进程可能已 init）
    from app import database as dbmod
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    url = f"sqlite+aiosqlite:///{tmp_path / 'obo.db'}"
    engine = create_async_engine(url, connect_args={"check_same_thread": False})
    # 用 monkeypatch 临时替换，测试结束后恢复全局引擎，避免污染后续用例
    monkeypatch.setattr(dbmod, "engine", engine)
    monkeypatch.setattr(
        dbmod, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )
    # 同步 SessionLocal 引用到 obo_audit
    monkeypatch.setattr(obo_audit, "SessionLocal", dbmod.SessionLocal)

    async with engine.begin() as conn:
        await conn.run_sync(dbmod.Base.metadata.create_all)

    user = User(
        username="obo_u",
        email="obo@test.local",
        password_hash="x",
        name="测",
        work_id="W1",
    )
    async with dbmod.SessionLocal() as db:
        db.add(user)
        await db.commit()
        await db.refresh(user)

    rid = await obo_audit.record_obo_call(
        user=user,
        source="market",
        auth_kind="sso",
        token_source="request_exchange",
        audience="gateway",
        target="rag:/api/search",
        query="报销流程怎么走",
        ok=True,
        status_code=200,
        duration_ms=42,
        hit_count=3,
    )
    assert rid

    await obo_audit.record_obo_call(
        user=user,
        target="rag:/api/search",
        ok=False,
        status_code=401,
        error="请先登录",
        token_source="none",
    )

    calls = await obo_audit.list_obo_calls(limit=10)
    assert len(calls) == 2
    assert calls[0]["ok"] is False
    assert calls[1]["ok"] is True
    assert calls[1]["subject_username"] == "obo_u"
    assert calls[1]["subject_work_id"] == "W1"
    assert calls[1]["hit_count"] == 3
    assert "报销" in calls[1]["query_preview"]
    # 不应出现 token 字段
    assert "token" not in calls[1]

    filtered = await obo_audit.list_obo_calls(ok=True)
    assert len(filtered) == 1 and filtered[0]["ok"] is True

    async with dbmod.SessionLocal() as db:
        n = len((await db.scalars(select(OboCall))).all())
        assert n == 2

    await engine.dispose()
