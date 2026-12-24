"""工作流可观测 / 取消 / metrics。"""

from __future__ import annotations

import pytest

from app.services import workflow_cancel, workflow_obs
from app.models import WorkflowExecution


def test_preview_redacts_secrets():
    text = workflow_obs.preview_value({"api_key": "secret", "q": "hello"})
    assert "***" in text
    assert "secret" not in text
    assert "hello" in text


def test_timeline_and_metrics_on_execution():
    ex = WorkflowExecution(workflow_id="w", created_by="u", runtime={})
    workflow_obs.mark_node_start(ex, node_id="n1", node_type="llm", attempt=1)
    ms = workflow_obs.mark_node_end(
        ex, node_id="n1", status="succeeded", started_mono=0, output_preview="ok"
    )
    assert ms >= 0
    rt = ex.runtime
    assert rt["node_metrics"]["n1"]["status"] == "succeeded"
    types = [e["type"] for e in rt["timeline"]]
    assert "node_start" in types and "node_end" in types


def test_cancel_registry():
    eid = "exec-1"
    ev = workflow_cancel.register(eid)
    assert not workflow_cancel.is_canceled(eid)
    assert workflow_cancel.request_cancel(eid) is True
    assert ev.is_set()
    assert workflow_cancel.is_canceled(eid)
    workflow_cancel.unregister(eid)
    assert workflow_cancel.request_cancel(eid) is False


@pytest.mark.asyncio
async def test_execute_template_records_metrics(tmp_path, monkeypatch):
    """最小 template 节点跑通并落 metrics/duration。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app import database as dbmod
    from app.models import Capability, User
    from app.services import workflows as wfmod

    url = f"sqlite+aiosqlite:///{tmp_path / 'wf.db'}"
    engine = create_async_engine(url, connect_args={"check_same_thread": False})
    # 临时替换全局引擎，测试结束后由 monkeypatch 恢复
    monkeypatch.setattr(dbmod, "engine", engine)
    monkeypatch.setattr(
        dbmod, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )
    async with engine.begin() as conn:
        await conn.run_sync(dbmod.Base.metadata.create_all)

    wf_def = {
        "nodes": [
            {"id": "start", "type": "start", "params": {"fields": []}},
            {
                "id": "t1",
                "type": "template",
                "params": {"template": "hello ${input.query}"},
            },
            {
                "id": "end",
                "type": "end",
                "params": {"outputs": {"out": "${t1}"}},
            },
        ],
        "edges": [
            {"from": "start", "to": "t1"},
            {"from": "t1", "to": "end"},
        ],
    }
    monkeypatch.setattr(wfmod, "load_workflow_definition", lambda *a, **k: wf_def)
    monkeypatch.setattr(wfmod, "validate_definition", lambda *a, **k: ["start", "t1", "end"])

    async def _ok(*_a, **_k):
        return None

    monkeypatch.setattr(wfmod, "require_workflow_run", _ok)

    async with dbmod.SessionLocal() as db:
        user = User(
            username="wf_u",
            email="wf@test.local",
            password_hash="x",
            role="admin",
        )
        db.add(user)
        await db.flush()
        cap = Capability(
            name="wf_obs_demo",
            type="workflow",
            version="0.1.0",
            status="draft",
            author_id=user.id,
        )
        db.add(cap)
        await db.commit()
        await db.refresh(cap)
        await db.refresh(user)

        events = []

        async def on_progress(ev):
            events.append(ev)

        ex = await wfmod.execute_workflow(
            db,
            user,
            cap,
            {"query": "world"},
            on_progress=on_progress,
            run_mode="stream",
        )
        assert ex.state == "succeeded"
        assert ex.duration_ms >= 0
        assert ex.runtime["node_metrics"].get("t1", {}).get("status") == "succeeded"
        assert any(e.get("type") == "execution_start" for e in events)
        assert any(e.get("type") in ("done", "error") for e in events)

    await engine.dispose()
