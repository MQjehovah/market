import io
import json
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database import SessionLocal
from app.models import Capability, ToolInvocation, User
from app.services import agent_runner
from test_workflow import _publish_capability


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _agent_with_runtime_zip(name: str, runtime: dict) -> bytes:
    return _zip(
        {
            "plugin.json": json.dumps(
                {
                    "name": name,
                    "description": "测试人设",
                    "version": "1.0.0",
                    "dependencies": [],
                    "runtime": runtime,
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            f"agents/{name}.md": (
                f"---\nname: {name}\ndescription: 测试人设\n---\n你是{name}，负责测试。"
            ).encode("utf-8"),
        }
    )


@pytest.mark.asyncio
async def test_tasks_uses_generic_runtime_custom_loop_limit(
    client, publisher_headers, admin_headers, monkeypatch
):
    persona = "stateless-limit-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        persona,
        "agent",
        _agent_with_runtime_zip(persona, {"loop": {"max_iterations": 1}}),
    )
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

    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda user: ("http://gw/v1", "sk-test", "model"),
    )

    r = await client.post(
        f"/api/runtime/agents/{persona}/tasks",
        headers=admin_headers,
        json={"task": "试一下"},
    )
    assert r.status_code == 200, r.text
    body = r.json()["result"]
    assert body["mode"] == "llm"
    assert calls["n"] == 1
    assert "达到最大迭代次数" in body["output"]


@pytest.mark.asyncio
async def test_stateless_approval_fail_closed_and_run_id_fits_db(
    client, publisher_headers, admin_headers, monkeypatch
):
    skill_name = "stateless-approval-skill"
    marker = "无状态审批不应执行的技能正文"
    sk_buf = io.BytesIO()
    with zipfile.ZipFile(sk_buf, "w") as zf:
        zf.writestr(
            "skill.json",
            json.dumps(
                {"name": skill_name, "description": "测试技能", "version": "1.0.0"}
            ).encode("utf-8"),
        )
        zf.writestr("SKILL.md", f"# {skill_name}\n\n{marker}\n".encode("utf-8"))
    await _publish_capability(
        client, publisher_headers, admin_headers, skill_name, "skill", sk_buf.getvalue()
    )
    persona = "stateless-approval-agent"
    pkg = _agent_with_runtime_zip(persona, {})
    # add skill dependency into plugin.json
    src = io.BytesIO(pkg)
    dst = io.BytesIO()
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "plugin.json":
                meta = json.loads(data.decode("utf-8"))
                meta["dependencies"] = [
                    {"name": skill_name, "type": "skill", "version": "1.0.0"}
                ]
                data = json.dumps(meta, ensure_ascii=False).encode("utf-8")
            zout.writestr(info.filename, data)
    await _publish_capability(
        client, publisher_headers, admin_headers, persona, "agent", dst.getvalue()
    )
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": persona, "tool_name": "skill", "effect": "require_approval"},
    )
    assert r.status_code == 200, r.text

    calls = {"n": 0}
    tool_contents: list[str] = []

    async def fake_chat(messages, tools, *, client=None):
        calls["n"] += 1
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if tool_msgs:
            tool_contents.extend(m["content"] for m in tool_msgs)
            return {"choices": [{"message": {"role": "assistant", "content": "已处理"}}]}
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_stateless_approval",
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

    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda user: ("http://gw/v1", "sk-test", "model"),
    )
    r = await client.post(
        f"/api/runtime/agents/{persona}/tasks?include_trace=true",
        headers=admin_headers,
        json={"task": "触发审批工具"},
    )
    assert r.status_code == 200, r.text
    body = r.json()["result"]
    assert body["output"] == "已处理"
    assert calls["n"] == 2
    assert tool_contents and "人工审批" in tool_contents[-1]
    assert marker not in tool_contents[-1]

    async with SessionLocal() as db:
        rows = list(
            (
                await db.scalars(
                    select(ToolInvocation).where(ToolInvocation.agent_name == persona)
                )
            ).all()
        )
    assert rows and all(len(row.run_id) <= 36 for row in rows)


@pytest.mark.asyncio
async def test_run_agent_simulated_fallback_when_llm_not_configured(
    client, publisher_headers, admin_headers, monkeypatch
):
    persona = "simulated-fallback-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        persona,
        "agent",
        _agent_with_runtime_zip(persona, {}),
    )
    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: False)
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == "admin"))
        cap = await db.scalar(
            select(Capability)
            .options(selectinload(Capability.artifacts))
            .where(Capability.name == persona, Capability.status == "published")
        )
        result = await agent_runner.run_agent(db, user, cap, "你好")
    assert result["mode"] == "simulated"
    assert "模拟执行" in result["output"]