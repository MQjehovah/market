"""任务反思、后台任务队列与会话摘要。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models import (
    AgentBackgroundJob,
    AgentConversation,
    AgentConversationSummary,
    AgentMemoryItem,
    AgentMessage,
    AgentReflection,
    User,
)
from app.services.agent_runtime import background, reflection
from app.services.agent_runtime.memory import MemoryService


class _FakeExecutor:
    def __init__(self, content: str):
        self.content = content
        self.calls: list[list[dict]] = []

    async def chat(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        return {"role": "assistant", "content": self.content}

    async def chat_text(self, messages, **kwargs):
        self.calls.append(messages)
        return self.content


def test_parse_reflection_payload_handles_fence_and_invalid_fields():
    text = (
        "前言\n```json\n"
        '{"summary":"修复了报销问题","score":1.5,"items":['
        '{"knowledge":"先查制度","category":"knowledge","importance":99},'
        '{"knowledge":"别重复调用","category":"bad","importance":0},'
        '{"knowledge":""}'
        '],"skip":false}\n```\n后记'
    )
    parsed = reflection.parse_reflection_payload(text)
    assert parsed["summary"] == "修复了报销问题"
    assert parsed["score"] == 1.0
    assert parsed["skip"] is False
    assert len(parsed["items"]) == 2
    assert parsed["items"][0]["importance"] == 5
    assert parsed["items"][1]["category"] == "reflection"
    assert parsed["items"][1]["importance"] == 1

    malformed = reflection.parse_reflection_payload("不是 JSON")
    assert malformed["skip"] is True
    assert malformed["items"] == []


@pytest.mark.asyncio
async def test_reflect_on_task_writes_reflection_and_memory(client):
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == "user"))
        assert user is not None
        executor = _FakeExecutor(
            '{"summary":"任务反思摘要","score":0.7,"items":['
            '{"knowledge":"下次先确认参数","category":"failure_lesson","importance":4}'
            '],"skip":false}'
        )
        refl = await reflection.ReflectionService.reflect_on_task(
            db,
            agent_name="reflect-agent",
            user_id=user.id,
            run_id="run-reflect",
            conversation_id="conv-reflect",
            task="测试任务",
            messages=[
                {"role": "user", "content": "帮我修 bug"},
                {"role": "tool", "content": "Traceback x" * 100},
            ],
            save_to_memory=True,
            llm_executor=executor,
        )
        await db.commit()
        assert refl is not None and refl.summary == "任务反思摘要"
        assert refl.lessons[0]["knowledge"] == "下次先确认参数"
        rows = (
            await db.scalars(
                select(AgentReflection).where(AgentReflection.run_id == "run-reflect")
            )
        ).all()
        assert len(rows) == 1
        mems = (
            await db.scalars(
                select(AgentMemoryItem).where(
                    AgentMemoryItem.agent_name == "reflect-agent",
                    AgentMemoryItem.owner_user_id == user.id,
                )
            )
        ).all()
        assert any(item.category == "failure_lesson" for item in mems)


@pytest.mark.asyncio
async def test_background_job_idempotency_retry_and_summary(client):
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == "user"))
        assert user is not None
        job1 = await background.enqueue_job(
            db,
            "memory_extract",
            {
                "agent_name": "bg-agent",
                "owner_user_id": user.id,
                "items": [
                    {"category": "correction", "content": "以后先确认日期"},
                    {"category": "knowledge", "content": "常用流程"},
                ],
            },
            idempotency_key="job-key-1",
        )
        job2 = await background.enqueue_job(
            db,
            "memory_extract",
            {"ignored": True},
            idempotency_key="job-key-1",
        )
        await db.commit()
        assert job1.id == job2.id
        processed = await background.process_due_jobs(db, limit=5)
        assert processed == 1
        job = await db.get(AgentBackgroundJob, job1.id)
        assert job is not None and job.status == "succeeded"
        mems = await MemoryService.list(db, "bg-agent", user.id)
        assert {item.content for item in mems} >= {"以后先确认日期", "常用流程"}

        # 失败任务重试到上限后标记 failed
        async def _fail(_db, _payload):
            raise RuntimeError("boom")

        failing = await background.enqueue_job(
            db, "task_reflection", {"x": 1}, max_attempts=1
        )
        await db.commit()
        await background.process_due_jobs(db, handlers={"task_reflection": _fail})
        failed = await db.get(AgentBackgroundJob, failing.id)
        assert failed is not None and failed.status == "failed"
        assert "boom" in failed.error

        # 会话摘要任务写入 rolling summary
        conv = AgentConversation(
            id="conv-bg",
            agent_id="agent-x",
            agent_name="bg-agent",
            owner_id=user.id,
            title="摘要测试",
            context={},
        )
        db.add(conv)
        db.add_all(
            [
                AgentMessage(
                    conversation_id="conv-bg",
                    role="user",
                    content="请总结这段对话",
                ),
                AgentMessage(
                    conversation_id="conv-bg",
                    role="assistant",
                    content="这是已经完成的回答",
                ),
            ]
        )
        summary_job = await background.enqueue_job(
            db,
            "session_summary",
            {
                "conversation_id": "conv-bg",
                "agent_name": "bg-agent",
                "user_id": user.id,
            },
            idempotency_key="summary-conv-bg",
        )
        await db.commit()
        await background.process_due_jobs(db, limit=5)
        job = await db.get(AgentBackgroundJob, summary_job.id)
        assert job is not None and job.status == "succeeded"
        summary = await db.scalar(
            select(AgentConversationSummary).where(
                AgentConversationSummary.conversation_id == "conv-bg"
            )
        )
        assert summary is not None and "请总结这段对话" in summary.summary


@pytest.mark.asyncio
async def test_background_personal_user_missing_gateway_key_does_not_fallback(
    client, monkeypatch
):
    from app.config import get_settings
    from app.services import router_key
    from app.services.agent_runtime import reflection as refl

    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "http://platform/v1")
    monkeypatch.setattr(settings, "llm_api_key", "platform-key")
    monkeypatch.setattr(settings, "llm_model", "platform-model")
    monkeypatch.setattr(router_key, "personal_gateway_credentials", lambda user: None)
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == "user"))
        assert user is not None
        with pytest.raises(Exception) as excinfo:
            await refl._background_executor(
                db,
                {"user_id": user.id, "service_identity": False},
            )
        assert "个人 Gateway 密钥" in str(excinfo.value)

        # 系统身份任务使用平台密钥
        executor = await refl._background_executor(
            db, {"user_id": user.id, "service_identity": True}
        )
        assert executor.credentials[0] == "http://platform/v1"
