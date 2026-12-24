"""MemoryCurator 全局记忆提案：提炼、去重、管理员审批/拒绝与定时任务入队。"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.database import SessionLocal
from app.models import (
    AgentBackgroundJob,
    AgentMemoryItem,
    AgentMemoryProposal,
    User,
)
from app.services.agent_runtime import background
from app.services.agent_runtime.memory import MemoryService
from app.services.agent_runtime.memory_curator import (
    MemoryCurator,
    normalize_curator_items,
)


class _FakeExecutor:
    def __init__(self, content: str):
        self.content = content
        self.calls = 0

    async def chat_text(self, messages, **kwargs):
        self.calls += 1
        return self.content


def test_normalize_curator_items_parses_fence_and_filters():
    text = (
        "```json\n"
        '{"items":[{"content":"报销前先确认发票类型","reason":"通用","category":"knowledge","importance":9},'
        '{"content":"","category":"bad"},'
        '{"content":"报销前先确认发票类型","category":"reflection"}]}\n'
        "```"
    )
    items = normalize_curator_items(text)
    assert len(items) == 1
    assert items[0]["content"] == "报销前先确认发票类型"
    assert items[0]["importance"] == 5
    assert normalize_curator_items("非 JSON") == []


@pytest.mark.asyncio
async def test_memory_curator_creates_deduped_proposals_and_admin_decides(
    client, user_headers, admin_headers
):
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == "user"))
        assert user is not None
        await MemoryService.add(
            db,
            agent_name="curator-agent",
            owner_user_id=user.id,
            category="knowledge",
            content="报销流程需要先提交发票",
        )
        await MemoryService.add(
            db,
            agent_name="curator-agent",
            owner_user_id=user.id,
            category="correction",
            content="回答要先给结论",
        )
        await db.commit()

    executor = _FakeExecutor(
        json.dumps(
            {
                "items": [
                    {
                        "content": "报销流程需先提交发票再审批",
                        "reason": "多用户通用",
                        "category": "knowledge",
                        "importance": 4,
                    },
                    {
                        "content": "回答先给结论",
                        "reason": "沟通偏好",
                        "category": "reflection",
                        "importance": 3,
                    },
                ]
            },
            ensure_ascii=False,
        )
    )
    async with SessionLocal() as db:
        created = await MemoryCurator.curate_once(db, llm_executor=executor)
        await db.commit()
        assert created == 2 and executor.calls == 1
        again = await MemoryCurator.curate_once(db, llm_executor=executor)
        await db.commit()
        assert again == 0
        rows = (
            await db.scalars(
                select(AgentMemoryProposal)
                .where(AgentMemoryProposal.agent_name == "curator-agent")
                .order_by(AgentMemoryProposal.created_at.asc())
            )
        ).all()
        assert len(rows) == 2
        assert {row.status for row in rows} == {"pending"}
        approve_id = rows[0].id
        reject_id = rows[1].id

    # 普通用户不可访问审批接口
    r = await client.get("/api/admin/memory-proposals", headers=user_headers)
    assert r.status_code == 403
    r = await client.get("/api/admin/memory-proposals", headers=admin_headers)
    assert r.status_code == 200 and len(r.json()) == 2

    r = await client.post(
        f"/api/admin/memory-proposals/{approve_id}/approve", headers=admin_headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    r = await client.post(
        f"/api/admin/memory-proposals/{approve_id}/approve", headers=admin_headers
    )
    assert r.status_code == 409
    r = await client.post(
        f"/api/admin/memory-proposals/{reject_id}/reject", headers=admin_headers
    )
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    async with SessionLocal() as db:
        globals_ = (
            await db.scalars(
                select(AgentMemoryItem).where(
                    AgentMemoryItem.agent_name == "curator-agent",
                    AgentMemoryItem.scope == "global",
                )
            )
        ).all()
        assert [item.content for item in globals_] == ["报销流程需先提交发票再审批"]
        assert globals_[0].source == "curator"


@pytest.mark.asyncio
async def test_memory_curator_periodic_job_schedule_and_handler(
    client, admin_headers, monkeypatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_background_jobs_in_app", False)
    monkeypatch.setattr(settings, "agent_memory_curator_enabled", True)
    monkeypatch.setattr(settings, "agent_memory_curator_interval_hours", 24)
    monkeypatch.setattr(settings, "llm_base_url", "http://platform/v1")
    monkeypatch.setattr(settings, "llm_api_key", "sk-platform")
    monkeypatch.setattr(settings, "llm_model", "platform-model")
    await background.schedule_periodic_jobs()
    await background.schedule_periodic_jobs()
    async with SessionLocal() as db:
        jobs = (
            await db.scalars(
                select(AgentBackgroundJob).where(
                    AgentBackgroundJob.job_type == "memory_curator"
                )
            )
        ).all()
        assert len(jobs) == 1
        # 放入一条私有记忆，执行 curator handler（走平台服务身份，无需个人密钥）
        user = await db.scalar(select(User).where(User.username == "user"))
        assert user is not None
        await MemoryService.add(
            db,
            agent_name="curator-bg-agent",
            owner_user_id=user.id,
            category="knowledge",
            content="每周五下午提交周报",
        )
        await db.commit()

    async def fake_chat(messages, tools, *, client=None):
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "items": [
                                    {
                                        "content": "周报在周五下午提交",
                                        "category": "knowledge",
                                        "importance": 4,
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        ),
                    }
                }
            ]
        }

    monkeypatch.setattr("app.services.agent_runner._chat_completion", fake_chat)
    async with SessionLocal() as db:
        processed = await background.process_due_jobs(db, limit=5)
        assert processed >= 1
        jobs = (
            await db.scalars(
                select(AgentBackgroundJob).where(
                    AgentBackgroundJob.job_type == "memory_curator"
                )
            )
        ).all()
        assert jobs[0].status == "succeeded"
        proposals = (
            await db.scalars(
                select(AgentMemoryProposal).where(
                    AgentMemoryProposal.agent_name == "curator-bg-agent"
                )
            )
        ).all()
        assert any(p.content == "周报在周五下午提交" for p in proposals)
