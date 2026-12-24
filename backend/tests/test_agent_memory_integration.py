"""Runtime 集成：记忆注入、工具失败经验、纠正识别、摘要与反思异步任务。"""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models import (
    AgentBackgroundJob,
    AgentConversationSummary,
    AgentMemoryItem,
    AgentReflection,
    User,
)
from app.services import agent_runner
from app.services.agent_runtime import background
from app.services.agent_runtime.memory import MemoryService
from test_workflow import _publish_capability


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for fn, data in files.items():
            zf.writestr(fn, data)
    return buf.getvalue()


def _agent_runtime_zip(name: str, runtime: dict) -> bytes:
    return _zip(
        {
            "plugin.json": json.dumps(
                {
                    "name": name,
                    "description": "记忆集成测试",
                    "version": "1.0.0",
                    "runtime": runtime,
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            f"agents/{name}.md": (
                f"---\nname: {name}\ndescription: 记忆集成测试\n---\n你是{name}。"
            ).encode("utf-8"),
        }
    )


async def _user_id(username: str) -> str:
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == username))
        assert user is not None
        return user.id


@pytest.mark.asyncio
async def test_runtime_memory_injection_correction_and_background_jobs(
    client, publisher_headers, admin_headers, user_headers, monkeypatch
):
    name = "mem-runtime-agent"
    runtime = {
        "context": {"max_tokens": 8000, "compress_ratio": 0.6, "sliding_window_size": 2, "max_history_messages": 20},
        "memory": {"enabled": True, "auto_extract": True, "injection_limit": 10, "per_category_limit": 5},
        "reflection": {"enabled": True, "trigger": "on_finish", "save_to_memory": True},
    }
    cap_id = await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        name,
        "agent",
        _agent_runtime_zip(name, runtime),
    )
    r = await client.post(
        "/api/my/capabilities", headers=user_headers, json={"capability_id": cap_id}
    )
    assert r.status_code == 201, r.text
    user_id = await _user_id("user")
    other_id = await _user_id("publisher")
    async with SessionLocal() as db:
        await MemoryService.add(
            db,
            agent_name=name,
            owner_user_id=user_id,
            category="preference",
            content="用户偏好：回答先给结论。",
        )
        await MemoryService.add(
            db,
            agent_name=name,
            owner_user_id=other_id,
            category="preference",
            content="别人的秘密偏好",
        )
        await db.commit()

    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda user: ("http://gw/v1", "sk-test", "model"),
    )
    seen: list[list[dict]] = []

    async def fake_chat(messages, tools, *, client=None):
        seen.append([dict(m) for m in messages])
        system = str(messages[0].get("content") or "")
        if "任务反思助手" in system:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "summary": "记住了先给结论",
                                    "score": 0.8,
                                    "items": [
                                        {
                                            "knowledge": "回答先给结论",
                                            "category": "reflection",
                                            "importance": 4,
                                        }
                                    ],
                                    "skip": False,
                                },
                                ensure_ascii=False,
                            ),
                        }
                    }
                ]
            }
        if "对话摘要助手" in system:
            return {
                "choices": [
                    {"message": {"role": "assistant", "content": "用户问了好，助手已回复。"}}
                ]
            }
        return {"choices": [{"message": {"role": "assistant", "content": "第一轮回答"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)

    r = await client.post(
        f"/api/runtime/agents/{name}/conversations",
        headers=user_headers,
        json={"title": "", "channel": "web"},
    )
    assert r.status_code == 201, r.text
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=user_headers,
        json={"message": "不对，以后请先给结论"},
    )
    assert r.status_code == 200, r.text
    system_prompt = str(seen[0][0].get("content") or "")
    assert "用户偏好：回答先给结论。" in system_prompt
    assert "别人的秘密偏好" not in system_prompt

    # 用户纠正即时写入 correction 记忆
    async with SessionLocal() as db:
        mems = await MemoryService.list(db, name, user_id)
        assert any(item.category == "correction" for item in mems)
        jobs = (
            await db.scalars(
                select(AgentBackgroundJob).where(
                    AgentBackgroundJob.status == "pending"
                )
            )
        ).all()
        types = {job.job_type for job in jobs}
        assert "task_reflection" in types
        assert "session_summary" in types

        # 驱动后台任务
        processed = await background.process_due_jobs(db, limit=10)
        assert processed >= 2
        reflection_row = await db.scalar(
            select(AgentReflection).where(AgentReflection.agent_name == name)
        )
        assert reflection_row is not None
        assert reflection_row.summary == "记住了先给结论"
        summary_row = await db.scalar(
            select(AgentConversationSummary).where(
                AgentConversationSummary.conversation_id == conv_id
            )
        )
        assert summary_row is not None
        assert "用户问了好" in summary_row.summary
        assert any(
            item.category == "reflection"
            for item in await MemoryService.list(db, name, user_id)
        )

    # 第二轮请求注入滚动摘要
    seen.clear()
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=user_headers,
        json={"message": "继续"},
    )
    assert r.status_code == 200, r.text
    contents = [str(m.get("content") or "") for m in seen[0]]
    assert any("[历史对话摘要]" in content for content in contents)
    assert "用户问了好" in "\n".join(contents)


@pytest.mark.asyncio
async def test_runtime_tool_failure_records_failure_lesson(
    client, publisher_headers, admin_headers, user_headers, monkeypatch
):
    name = "mem-failure-agent"
    runtime = {
        "memory": {"enabled": True, "auto_extract": False},
    }
    cap_id = await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        name,
        "agent",
        _agent_runtime_zip(name, runtime),
    )
    r = await client.post(
        "/api/my/capabilities", headers=user_headers, json={"capability_id": cap_id}
    )
    assert r.status_code == 201, r.text
    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda user: ("http://gw/v1", "sk-test", "model"),
    )
    calls = {"n": 0}

    async def fake_chat(messages, tools, *, client=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_missing",
                                    "type": "function",
                                    "function": {
                                        "name": "no-such-tool",
                                        "arguments": "{}",
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        return {"choices": [{"message": {"role": "assistant", "content": "已尝试修复"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        f"/api/runtime/agents/{name}/conversations",
        headers=user_headers,
        json={"title": "", "channel": "web"},
    )
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=user_headers,
        json={"message": "调用一个不存在的工具"},
    )
    assert r.status_code == 200, r.text
    async with SessionLocal() as db:
        rows = (
            await db.scalars(
                select(AgentMemoryItem).where(
                    AgentMemoryItem.agent_name == name,
                    AgentMemoryItem.category == "failure_lesson",
                )
            )
        ).all()
        assert rows
        assert "no-such-tool" in rows[0].content
