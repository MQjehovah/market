"""长期记忆：按 Agent+用户隔离、关键词重排、删除权限与 API。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models import AgentReflection, User
from app.services.agent_runtime.memory import MemoryService, keyword_score
from test_workflow import _agent_zip, _publish_capability


async def _user_id(username: str) -> str:
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == username))
        assert user is not None
        return user.id


@pytest.mark.asyncio
async def test_memory_isolation_search_and_delete(client, publisher_headers, admin_headers, user_headers):
    name = "mem-agent"
    cap_id = await _publish_capability(
        client, publisher_headers, admin_headers, name, "agent", _agent_zip(name)
    )
    r = await client.post(
        "/api/my/capabilities",
        headers=user_headers,
        json={"capability_id": cap_id},
    )
    assert r.status_code == 201, r.text
    user_id = await _user_id("user")
    other_id = await _user_id("publisher")
    async with SessionLocal() as db:
        own = await MemoryService.add(
            db,
            agent_name=name,
            owner_user_id=user_id,
            category="knowledge",
            content="报销流程：先提交发票，再由财务审批。",
            importance=1.0,
        )
        other = await MemoryService.add(
            db,
            agent_name=name,
            owner_user_id=other_id,
            category="knowledge",
            content="其他人的私密记忆",
        )
        glob = await MemoryService.add(
            db,
            agent_name=name,
            scope="global",
            category="knowledge",
            content="公司通用报销规范",
        )
        await MemoryService.add(
            db,
            agent_name="another-agent",
            owner_user_id=user_id,
            category="knowledge",
            content="其他 Agent 的记忆",
        )
        for idx in range(7):
            await MemoryService.add(
                db,
                agent_name=name,
                owner_user_id=user_id,
                category="preference",
                content=f"偏好条目 {idx}",
            )
        await db.commit()
        own_id, other_id_value, glob_id = own.id, other.id, glob.id

    async with SessionLocal() as db:
        visible = await MemoryService.list(db, name, user_id)
        contents = {item.content for item in visible}
        assert "报销流程：先提交发票，再由财务审批。" in contents
        assert "公司通用报销规范" in contents
        assert "其他人的私密记忆" not in contents
        assert "其他 Agent 的记忆" not in contents

        hits = await MemoryService.search(
            db, name, user_id, "报销流程", limit=24, per_category_limit=5
        )
        assert hits[0].content.startswith("报销流程")
        pref = [item for item in hits if item.category == "preference"]
        assert len(pref) <= 5
        assert keyword_score("报销 流程", "报销流程说明") > 0

    # API 列表只返回自己的 + global
    r = await client.get(f"/api/runtime/agents/{name}/memories", headers=user_headers)
    assert r.status_code == 200, r.text
    contents = {row["content"] for row in r.json()}
    assert "报销流程：先提交发票，再由财务审批。" in contents
    assert "公司通用报销规范" in contents
    assert "其他人的私密记忆" not in contents

    # 非属主不能删除别人的记忆
    r = await client.delete(
        f"/api/runtime/agents/{name}/memories/{other_id_value}", headers=user_headers
    )
    assert r.status_code == 403, r.text
    # 普通用户不能删除 global 记忆
    r = await client.delete(
        f"/api/runtime/agents/{name}/memories/{glob_id}", headers=user_headers
    )
    assert r.status_code == 403, r.text
    # 属主可删除自己的记忆
    r = await client.delete(
        f"/api/runtime/agents/{name}/memories/{own_id}", headers=user_headers
    )
    assert r.status_code == 200, r.text
    # 管理员可删除 global
    r = await client.delete(
        f"/api/runtime/agents/{name}/memories/{glob_id}", headers=admin_headers
    )
    assert r.status_code == 200, r.text
    r = await client.delete(
        f"/api/runtime/agents/{name}/memories/not-exist", headers=admin_headers
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_memory_reflections_api(client, publisher_headers, admin_headers, user_headers):
    name = "mem-reflect"
    cap_id = await _publish_capability(
        client, publisher_headers, admin_headers, name, "agent", _agent_zip(name)
    )
    r = await client.post(
        "/api/my/capabilities",
        headers=user_headers,
        json={"capability_id": cap_id},
    )
    assert r.status_code == 201, r.text
    user_id = await _user_id("user")
    async with SessionLocal() as db:
        db.add(
            AgentReflection(
                run_id="run-1",
                conversation_id="conv-1",
                agent_name=name,
                user_id=user_id,
                summary="完成了报销问答",
                lessons=["先确认发票类型", "引用制度条款"],
                score=0.8,
                created_at=datetime.utcnow() + timedelta(seconds=1),
            )
        )
        await db.commit()
    r = await client.get(f"/api/runtime/agents/{name}/reflections", headers=user_headers)
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["summary"] == "完成了报销问答"
    assert rows[0]["lessons"] == ["先确认发票类型", "引用制度条款"]
    # 其他普通用户看不到
    other = await client.get(
        f"/api/runtime/agents/{name}/reflections", headers=publisher_headers
    )
    assert other.status_code == 200
    assert other.json() == []
