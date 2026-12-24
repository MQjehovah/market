"""Market Agent Runtime v1：会话历史、流式事件、工具策略与审批暂停/恢复。"""

import io
import json
import zipfile

import pytest

from app.services import agent_runner
from test_workflow import _agent_zip, _publish_capability


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for fn, data in files.items():
            zf.writestr(fn, data)
    return buf.getvalue()


def _skill_zip(name: str, marker: str) -> bytes:
    return _zip(
        {
            "skill.json": json.dumps(
                {"name": name, "description": "测试技能", "version": "1.0.0"}
            ).encode("utf-8"),
            "SKILL.md": f"# {name}\n\n{marker}\n".encode("utf-8"),
        }
    )


def _agent_with_deps_zip(name: str, deps: list[dict]) -> bytes:
    return _zip(
        {
            "plugin.json": json.dumps(
                {"name": name, "description": "测试人设", "dependencies": deps},
                ensure_ascii=False,
            ).encode("utf-8"),
            f"agents/{name}.md": (
                f"---\nname: {name}\ndescription: 测试人设\n---\n你是{name}，负责测试。"
            ).encode("utf-8"),
        }
    )


def _agent_with_runtime_zip(
    name: str, deps: list[dict], runtime: dict
) -> bytes:
    return _zip(
        {
            "plugin.json": json.dumps(
                {
                    "name": name,
                    "description": "测试人设",
                    "dependencies": deps,
                    "runtime": runtime,
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            f"agents/{name}.md": (
                f"---\nname: {name}\ndescription: 测试人设\n---\n你是{name}，负责测试。"
            ).encode("utf-8"),
        }
    )


def _parse_sse(text: str) -> list[dict]:
    events = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            events.append(json.loads(payload))
    return events


def _fake_credentials(monkeypatch):
    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda user: ("http://gw/v1", "sk-test", "model"),
    )


@pytest.mark.asyncio
async def test_conversation_history_and_streaming(
    client, publisher_headers, admin_headers, user_headers, monkeypatch
):
    persona = "chat-persona"
    await _publish_capability(
        client, publisher_headers, admin_headers, persona, "agent", _agent_zip(persona)
    )
    _fake_credentials(monkeypatch)

    seen_calls: list[list[dict]] = []

    async def fake_chat(messages, tools, *, client=None):
        seen_calls.append([dict(m) for m in messages])
        if len(seen_calls) == 1:
            return {"choices": [{"message": {"role": "assistant", "content": "第一轮回答"}}]}
        return {"choices": [{"message": {"role": "assistant", "content": "第二轮回答"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)

    r = await client.post(
        f"/api/runtime/agents/{persona}/conversations",
        headers=admin_headers,
        json={"title": "", "channel": "web"},
    )
    assert r.status_code == 201, r.text
    conv_id = r.json()["id"]

    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "你好"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed"
    assert body["output"] == "第一轮回答"

    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "继续"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["output"] == "第二轮回答"

    # 第二轮请求应带上第一轮的历史
    second_messages = seen_calls[1]
    contents = [m.get("content") for m in second_messages]
    assert "第一轮回答" in contents
    assert "你好" in contents
    assert second_messages[-1] == {"role": "user", "content": "继续"}

    r = await client.get(
        f"/api/runtime/conversations/{conv_id}/messages", headers=admin_headers
    )
    assert r.status_code == 200, r.text
    detail = r.json()
    assert [m["role"] for m in detail["messages"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert [m["content"] for m in detail["messages"]] == [
        "你好",
        "第一轮回答",
        "继续",
        "第二轮回答",
    ]
    assert detail["conversation"]["title"] == "你好"

    # 会话列表
    r = await client.get(f"/api/runtime/agents/{persona}/conversations", headers=admin_headers)
    assert r.status_code == 200
    assert any(c["id"] == conv_id for c in r.json())

    # 非属主非管理员不可读取会话
    r = await client.get(
        f"/api/runtime/conversations/{conv_id}/messages", headers=user_headers
    )
    assert r.status_code == 403

    # 流式输出
    async def fake_stream(messages, tools, *, on_event=None, emit_tokens=True, client=None):
        if on_event:
            await on_event({"type": "reasoning", "content": "先想清楚"})
            await on_event({"type": "token", "content": "流式回答"})
        return {"role": "assistant", "content": "流式回答"}

    monkeypatch.setattr(agent_runner, "_chat_completion_stream", fake_stream)
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages?stream=true",
        headers=admin_headers,
        json={"message": "流式一下"},
    )
    assert r.status_code == 200, r.text
    assert "text/event-stream" in (r.headers.get("content-type") or "")
    events = _parse_sse(r.text)
    types = [e.get("type") for e in events]
    assert types[0] == "start"
    assert "round_start" in types
    assert "reasoning" in types
    assert "token" in types
    assert types[-1] == "done"
    done = next(e for e in events if e["type"] == "done")
    assert done["result"]["output"] == "流式回答"


@pytest.mark.asyncio
async def test_tool_policy_deny_blocks_skill_execution(
    client, publisher_headers, admin_headers, user_headers, monkeypatch
):
    skill_name = "deny-skill"
    marker = "绝密技能正文-不应出现"
    await _publish_capability(
        client, publisher_headers, admin_headers, skill_name, "skill", _skill_zip(skill_name, marker)
    )
    persona = "deny-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        persona,
        "agent",
        _agent_with_deps_zip(persona, [{"name": skill_name, "type": "skill", "version": "1.0.0"}]),
    )
    _fake_credentials(monkeypatch)

    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": persona, "tool_name": "skill", "effect": "deny"},
    )
    assert r.status_code == 200, r.text

    tool_messages: list[str] = []

    async def fake_chat(messages, tools, *, client=None):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_denied",
                                    "type": "function",
                                    "function": {
                                        "name": "skill",
                                        "arguments": json.dumps({"skill": skill_name}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        tool_messages.extend(m["content"] for m in tool_msgs)
        return {"choices": [{"message": {"role": "assistant", "content": "已忽略被拒工具"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)

    r = await client.post(
        f"/api/runtime/agents/{persona}/conversations",
        headers=admin_headers,
        json={"title": "策略测试"},
    )
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "用技能干活"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed"
    assert body["output"] == "已忽略被拒工具"
    assert body["tool_calls"] == 0
    assert tool_messages and "工具调用被策略禁止" in tool_messages[-1]
    assert marker not in tool_messages[-1]

    # 管理端审计可见，普通用户不可见
    r = await client.get("/api/admin/tool-invocations", headers=admin_headers)
    assert r.status_code == 200, r.text
    rows = [row for row in r.json() if row["tool_name"] == "skill"]
    assert rows and rows[0]["status"] == "denied"
    assert rows[0]["agent_name"] == persona
    r = await client.get("/api/admin/tool-invocations", headers=user_headers)
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_require_approval_pauses_and_resumes(
    client, publisher_headers, admin_headers, monkeypatch
):
    skill_name = "approval-skill"
    marker = "审批后才执行的技能正文"
    await _publish_capability(
        client, publisher_headers, admin_headers, skill_name, "skill", _skill_zip(skill_name, marker)
    )
    persona = "approval-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        persona,
        "agent",
        _agent_with_deps_zip(
            persona, [{"name": skill_name, "type": "skill", "version": "1.0.0"}]
        ),
    )
    _fake_credentials(monkeypatch)

    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": persona, "tool_name": "skill", "effect": "require_approval"},
    )
    assert r.status_code == 200, r.text

    calls = {"n": 0}
    resumed_tool_contents: list[str] = []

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
                                    "id": "call_need_approval",
                                    "type": "function",
                                    "function": {
                                        "name": "skill",
                                        "arguments": json.dumps({"skill": skill_name}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        resumed_tool_contents.extend(m["content"] for m in tool_msgs)
        return {"choices": [{"message": {"role": "assistant", "content": "审批后完成"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)

    r = await client.post(
        f"/api/runtime/agents/{persona}/conversations",
        headers=admin_headers,
        json={"title": "审批测试"},
    )
    conv_id = r.json()["id"]

    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "执行需要审批的操作"},
    )
    assert r.status_code == 200, r.text
    paused = r.json()
    assert paused["status"] == "waiting_approval"
    assert len(paused["approvals"]) == 1
    approval = paused["approvals"][0]
    assert approval["tool_name"] == "skill"
    assert approval["status"] == "pending"
    assert calls["n"] == 1  # 暂停时未进入下一轮/未执行工具

    r = await client.get("/api/runtime/approvals", headers=admin_headers)
    assert r.status_code == 200
    assert any(item["id"] == approval["id"] for item in r.json())

    r = await client.post(
        f"/api/runtime/approvals/{approval['id']}/decide",
        headers=admin_headers,
        json={"approved": True, "comment": "同意执行"},
    )
    assert r.status_code == 200, r.text
    decided = r.json()
    assert decided["approval"]["status"] == "approved"
    assert decided["run"]["status"] == "completed"
    assert decided["run"]["output"] == "审批后完成"
    assert resumed_tool_contents and marker in resumed_tool_contents[-1]

    r = await client.post(
        f"/api/runtime/approvals/{approval['id']}/decide",
        headers=admin_headers,
        json={"approved": True},
    )
    assert r.status_code == 409

    r = await client.get(
        f"/api/runtime/conversations/{conv_id}/messages", headers=admin_headers
    )
    contents = [m["content"] for m in r.json()["messages"]]
    assert "审批后完成" in contents

    r = await client.get("/api/admin/tool-approvals?status=approved", headers=admin_headers)
    assert r.status_code == 200, r.text
    assert any(row["id"] == approval["id"] for row in r.json())


@pytest.mark.asyncio
async def test_rejected_approval_resumes_without_executing_tool(
    client, publisher_headers, admin_headers, monkeypatch
):
    skill_name = "reject-skill"
    marker = "被拒绝的技能不应执行"
    await _publish_capability(
        client, publisher_headers, admin_headers, skill_name, "skill", _skill_zip(skill_name, marker)
    )
    persona = "reject-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        persona,
        "agent",
        _agent_with_deps_zip(
            persona, [{"name": skill_name, "type": "skill", "version": "1.0.0"}]
        ),
    )
    _fake_credentials(monkeypatch)
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": persona, "tool_name": "skill", "effect": "require_approval"},
    )
    assert r.status_code == 200

    calls = {"n": 0}
    tool_contents: list[str] = []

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
                                    "id": "call_reject_me",
                                    "type": "function",
                                    "function": {
                                        "name": "skill",
                                        "arguments": json.dumps({"skill": skill_name}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        tool_contents.extend(m["content"] for m in messages if m.get("role") == "tool")
        return {"choices": [{"message": {"role": "assistant", "content": "已取消该操作"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        f"/api/runtime/agents/{persona}/conversations",
        headers=admin_headers,
        json={"title": "拒绝测试"},
    )
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "试一下"},
    )
    approval = r.json()["approvals"][0]
    r = await client.post(
        f"/api/runtime/approvals/{approval['id']}/decide",
        headers=admin_headers,
        json={"approved": False, "comment": "先不做"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["run"]["status"] == "completed"
    assert r.json()["run"]["output"] == "已取消该操作"
    assert tool_contents and "未获审批" in tool_contents[-1]
    assert marker not in tool_contents[-1]


@pytest.mark.asyncio
async def test_tool_policy_admin_crud_and_precedence(
    client, admin_headers, user_headers
):
    r = await client.get("/api/admin/tool-policies", headers=user_headers)
    assert r.status_code == 403

    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": "", "tool_name": "*", "effect": "deny"},
    )
    assert r.status_code == 200, r.text
    global_id = r.json()["id"]
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": "agent-a", "tool_name": "*", "effect": "allow"},
    )
    assert r.status_code == 200
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": "agent-a", "tool_name": "skill", "effect": "require_approval"},
    )
    assert r.status_code == 200, r.text
    exact_id = r.json()["id"]

    from app.database import SessionLocal
    from app.services.tool_governance import resolve_tool_effect

    async with SessionLocal() as db:
        assert await resolve_tool_effect(db, "agent-a", "skill") == "require_approval"
        assert await resolve_tool_effect(db, "agent-a", "other_tool") == "allow"
        assert await resolve_tool_effect(db, "agent-b", "skill") == "deny"

    r = await client.get("/api/admin/tool-policies", headers=admin_headers)
    assert r.status_code == 200
    assert len(r.json()) == 3

    r = await client.delete(f"/api/admin/tool-policies/{global_id}", headers=admin_headers)
    assert r.status_code == 200, r.text
    r = await client.delete(f"/api/admin/tool-policies/{exact_id}", headers=admin_headers)
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_legacy_agent_tasks_respect_deny_policy(
    client, publisher_headers, admin_headers, monkeypatch
):
    """旧 /tasks 链路（A2A/IM 通道/工作流复用）也执行工具策略：deny 不执行工具。"""
    skill_name = "legacy-deny-skill"
    marker = "旧链路不应执行技能"
    await _publish_capability(
        client, publisher_headers, admin_headers, skill_name, "skill", _skill_zip(skill_name, marker)
    )
    persona = "legacy-deny-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        persona,
        "agent",
        _agent_with_deps_zip(
            persona, [{"name": skill_name, "type": "skill", "version": "1.0.0"}]
        ),
    )
    _fake_credentials(monkeypatch)
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": persona, "tool_name": "skill", "effect": "deny"},
    )
    assert r.status_code == 200, r.text

    tool_contents: list[str] = []

    async def fake_chat(messages, tools, *, client=None):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_legacy",
                                    "type": "function",
                                    "function": {
                                        "name": "skill",
                                        "arguments": json.dumps({"skill": skill_name}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        tool_contents.extend(m["content"] for m in tool_msgs)
        return {"choices": [{"message": {"role": "assistant", "content": "旧链路已处理"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        f"/api/runtime/agents/{persona}/tasks",
        headers=admin_headers,
        json={"task": "试一下"},
    )
    assert r.status_code == 200, r.text
    body = r.json()["result"]
    assert body["output"] == "旧链路已处理"
    assert tool_contents and "工具调用被策略禁止" in tool_contents[-1]
    assert marker not in tool_contents[-1]


@pytest.mark.asyncio
async def test_conversation_rename_and_delete(
    client, publisher_headers, admin_headers, monkeypatch
):
    persona = "chat-crud-persona"
    await _publish_capability(
        client, publisher_headers, admin_headers, persona, "agent", _agent_zip(persona)
    )
    _fake_credentials(monkeypatch)

    async def fake_chat(messages, tools, *, client=None):
        return {"choices": [{"message": {"role": "assistant", "content": "收到"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)

    r = await client.post(
        f"/api/runtime/agents/{persona}/conversations",
        headers=admin_headers,
        json={"title": "", "channel": "desktop"},
    )
    assert r.status_code == 201, r.text
    conv_id = r.json()["id"]

    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "测试消息"},
    )
    assert r.status_code == 200, r.text

    r = await client.patch(
        f"/api/runtime/conversations/{conv_id}",
        headers=admin_headers,
        json={"title": "重命名后的会话"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "重命名后的会话"

    r = await client.delete(
        f"/api/runtime/conversations/{conv_id}", headers=admin_headers
    )
    assert r.status_code == 200, r.text
    r = await client.get(
        f"/api/runtime/conversations/{conv_id}/messages", headers=admin_headers
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_custom_runtime_max_iterations_and_context_stats(
    client, publisher_headers, admin_headers, monkeypatch
):
    persona = "runtime-limit-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        persona,
        "agent",
        _agent_with_runtime_zip(persona, [], {"loop": {"max_iterations": 2}}),
    )
    _fake_credentials(monkeypatch)
    calls = {"n": 0}

    async def fake_chat(messages, tools, *, client=None):
        calls["n"] += 1
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": f"call_{calls['n']}",
                                "type": "function",
                                "function": {
                                    "name": "不存在的工具",
                                    "arguments": "{}",
                                },
                            }
                        ],
                    }
                }
            ]
        }

    async def fake_stream(messages, tools, *, on_event=None, emit_tokens=True, client=None):
        data = await fake_chat(messages, tools, client=client)
        return data["choices"][0]["message"]

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    monkeypatch.setattr(agent_runner, "_chat_completion_stream", fake_stream)
    r = await client.post(
        f"/api/runtime/agents/{persona}/conversations",
        headers=admin_headers,
        json={"title": "轮数测试"},
    )
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages?stream=true",
        headers=admin_headers,
        json={"message": "一直调工具"},
    )
    assert r.status_code == 200, r.text
    events = _parse_sse(r.text)
    context_events = [e for e in events if e.get("type") == "context_stats"]
    assert len(context_events) == 2
    stats = context_events[0]["stats"]
    assert "estimated_tokens" in stats and "max_tokens" in stats
    done = next(e for e in events if e["type"] == "done")
    assert calls["n"] == 2
    assert "最大工具调用轮数" in done["result"]["output"]


@pytest.mark.asyncio
async def test_require_approval_resume_survives_context_compression(
    client, publisher_headers, admin_headers, monkeypatch
):
    skill_name = "compressed-approval-skill"
    marker = "压缩后审批才执行的技能正文"
    await _publish_capability(
        client, publisher_headers, admin_headers, skill_name, "skill", _skill_zip(skill_name, marker)
    )
    persona = "compressed-approval-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        persona,
        "agent",
        _agent_with_runtime_zip(
            persona,
            [{"name": skill_name, "type": "skill", "version": "1.0.0"}],
            {"context": {"max_tokens": 200, "compress_ratio": 0.0, "sliding_window_size": 2}},
        ),
    )
    _fake_credentials(monkeypatch)
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={
            "agent_name": persona,
            "tool_name": "skill",
            "effect": "require_approval",
        },
    )
    assert r.status_code == 200, r.text

    state = {"approval_phase": False, "tool_contents": [], "resume_messages": []}

    async def fake_chat(messages, tools, *, client=None):
        if not state["approval_phase"]:
            return {"choices": [{"message": {"role": "assistant", "content": "普通回答"}}]}
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if tool_msgs:
            state["resume_messages"] = [dict(m) for m in messages]
        if not tool_msgs:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_compressed",
                                    "type": "function",
                                    "function": {
                                        "name": "skill",
                                        "arguments": json.dumps({"skill": skill_name}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        state["tool_contents"].extend(m["content"] for m in tool_msgs)
        return {"choices": [{"message": {"role": "assistant", "content": "审批后完成"}}]}

    async def fake_stream(messages, tools, *, on_event=None, emit_tokens=True, client=None):
        data = await fake_chat(messages, tools, client=client)
        return data["choices"][0]["message"]

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    monkeypatch.setattr(agent_runner, "_chat_completion_stream", fake_stream)
    r = await client.post(
        f"/api/runtime/agents/{persona}/conversations",
        headers=admin_headers,
        json={"title": "压缩审批测试"},
    )
    conv_id = r.json()["id"]
    for i in range(3):
        r = await client.post(
            f"/api/runtime/conversations/{conv_id}/messages",
            headers=admin_headers,
            json={"message": f"历史问题{i}"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["output"] == "普通回答"

    state["approval_phase"] = True
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages?stream=true",
        headers=admin_headers,
        json={"message": "需要审批的问题"},
    )
    assert r.status_code == 200, r.text
    events = _parse_sse(r.text)
    context_events = [e for e in events if e.get("type") == "context_stats"]
    assert any(e["stats"].get("compressed") for e in context_events)
    done = next(e for e in events if e["type"] == "done")
    assert done["result"]["status"] == "waiting_approval"
    approvals = done["result"]["approvals"]
    assert approvals and approvals[0]["tool_name"] == "skill"

    r = await client.post(
        f"/api/runtime/approvals/{approvals[0]['id']}/decide",
        headers=admin_headers,
        json={"approved": True, "comment": "允许"},
    )
    assert r.status_code == 200, r.text
    decided = r.json()
    assert decided["run"]["status"] == "completed"
    assert decided["run"]["output"] == "审批后完成"
    assert any(marker in content for content in state["tool_contents"])
    resumed = state["resume_messages"]
    declared_ids = {
        call["id"]
        for message in resumed
        if message.get("role") == "assistant"
        for call in (message.get("tool_calls") or [])
    }
    tool_ids = [
        message["tool_call_id"]
        for message in resumed
        if message.get("role") == "tool"
    ]
    assert tool_ids and all(tool_id in declared_ids for tool_id in tool_ids)

    r = await client.get(
        f"/api/runtime/conversations/{conv_id}/messages", headers=admin_headers
    )
    assert r.status_code == 200, r.text
    roles = [m["role"] for m in r.json()["messages"]]
    assert roles[-2:] == ["user", "assistant"]
