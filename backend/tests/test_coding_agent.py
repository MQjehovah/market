"""内置 coding Agent、编程工具接入、工具审批/审计与工作区清理。"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database import SessionLocal
from app.models import Capability, ToolInvocation, User
from app.services import agent_runner
from app.services import coding_tools
from app.services.agent_runtime.definition import load_agent_definition


async def _coding_cap() -> Capability:
    async with SessionLocal() as db:
        cap = await db.scalar(
            select(Capability)
            .options(selectinload(Capability.artifacts))
            .where(
                Capability.name == "coding",
                Capability.type == "agent",
                Capability.status == "published",
            )
        )
        assert cap is not None
        return cap


async def _join(client, headers, cap_id: str) -> None:
    r = await client.post(
        "/api/my/capabilities", headers=headers, json={"capability_id": cap_id}
    )
    assert r.status_code == 201, r.text


def _fake_credentials(monkeypatch):
    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda user: ("http://gw/v1", "sk-test", "model"),
    )


@pytest.mark.asyncio
async def test_coding_agent_seeded_with_package_content(client):
    cap = await _coding_cap()
    assert cap.display_name == "编程 Agent"
    definition = load_agent_definition(cap)
    assert definition.name == "coding"
    assert definition.runtime.loop.strategy == "reflective"
    assert definition.runtime.memory.enabled is True
    assert definition.runtime.reflection.enabled is True
    assert any(d["type"] == "builtin" and d["name"] == "file" for d in definition.dependencies)
    files = {}
    from app.services.capabilities import read_capability_files

    files = read_capability_files(cap)
    assert "TEAM.md" in files
    assert "agents/coding.md" in files
    assert any(path.startswith("skills/") and path.endswith("SKILL.md") for path in files)
    # 默认 reflective 可使用；TEAM.md 存在可切到 team
    from app.services.agent_runtime.team import parse_team_definition

    team = parse_team_definition(files)
    assert [role.name for role in team.roles][:3] == ["软件架构师", "代码工程师", "测试工程师"]


@pytest.mark.asyncio
async def test_coding_agent_tool_call_through_runner_audit_and_cleanup(
    client, user_headers, monkeypatch
):
    cap = await _coding_cap()
    await _join(client, user_headers, cap.id)
    _fake_credentials(monkeypatch)
    calls: list[dict] = []

    async def fake_runner(tool, args, workspace_id, *, credential=None):
        calls.append(
            {
                "tool": tool,
                "args": args,
                "workspace_id": workspace_id,
                "credential": credential,
            }
        )
        return {"ok": True, "path": "hello.txt", "bytes": 5}

    monkeypatch.setattr(coding_tools, "call_coding_runner", fake_runner)
    tool_defs_seen: list[str] = []
    phase = {"n": 0}

    async def fake_chat(messages, tools, *, client=None):
        last = str(messages[-1].get("content") or "")
        if "制定计划" in last:
            return {"choices": [{"message": {"role": "assistant", "content": "计划：写文件"}}]}
        if "评估进展" in last:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {"goal_met": True, "assessment": "完成", "next_step": ""},
                                ensure_ascii=False,
                            ),
                        }
                    }
                ]
            }
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if tool_msgs:
            return {
                "choices": [{"message": {"role": "assistant", "content": "已写入文件"}}]
            }
        tool_defs_seen.extend(item["function"]["name"] for item in tools or [])
        phase["n"] += 1
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_file_1",
                                "type": "function",
                                "function": {
                                    "name": "file",
                                    "arguments": json.dumps(
                                        {
                                            "operation": "write",
                                            "path": "hello.txt",
                                            "content": "hello",
                                        }
                                    ),
                                },
                            }
                        ],
                    }
                }
            ]
        }

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        "/api/runtime/agents/coding/conversations",
        headers=user_headers,
        json={"title": "coding test", "channel": "web"},
    )
    assert r.status_code == 201, r.text
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=user_headers,
        json={"message": "写一个 hello.txt"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["output"] == "已写入文件"
    assert {"file", "edit", "git", "terminal", "code_diagnostics"}.issubset(
        set(tool_defs_seen)
    )
    assert len(calls) == 1
    assert calls[0]["tool"] == "file"
    assert calls[0]["args"]["path"] == "hello.txt"
    expected_ws = coding_tools.workspace_id_for(
        await _user("user"), conv_id, ""
    )
    assert calls[0]["workspace_id"] == expected_ws

    async with SessionLocal() as db:
        inv = await db.scalar(
            select(ToolInvocation).where(
                ToolInvocation.agent_name == "coding",
                ToolInvocation.tool_name == "file",
            )
        )
        assert inv is not None and inv.status == "ok"

    # 删除会话时清理工作区
    deleted: list[str] = []

    class FakeClient:
        base_url = "http://runner"

        async def delete(self, workspace_id: str):
            deleted.append(workspace_id)
            return {"ok": True}

    monkeypatch.setattr(coding_tools, "get_runner_client", lambda: FakeClient())
    r = await client.delete(
        f"/api/runtime/conversations/{conv_id}", headers=user_headers
    )
    assert r.status_code == 200, r.text
    assert deleted == [expected_ws]


async def _user(username: str) -> User:
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == username))
        assert user is not None
        return user


@pytest.mark.asyncio
async def test_coding_tool_approval_gates_runner_and_git_credential_injection(
    client, user_headers, admin_headers, monkeypatch
):
    cap = await _coding_cap()
    await _join(client, user_headers, cap.id)
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": "coding", "tool_name": "terminal", "effect": "require_approval"},
    )
    assert r.status_code == 200, r.text
    _fake_credentials(monkeypatch)
    calls: list[dict] = []

    async def fake_runner(tool, args, workspace_id, *, credential=None):
        calls.append({"tool": tool, "credential": credential})
        return {"ok": True, "stdout": "done"}

    monkeypatch.setattr(coding_tools, "call_coding_runner", fake_runner)
    calls_state = {"n": 0}

    async def fake_chat(messages, tools, *, client=None):
        last = str(messages[-1].get("content") or "")
        if "制定计划" in last:
            return {"choices": [{"message": {"role": "assistant", "content": "计划"}}]}
        if "评估进展" in last:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '{"goal_met": true, "assessment": "ok"}',
                        }
                    }
                ]
            }
        if any(m.get("role") == "tool" for m in messages):
            return {"choices": [{"message": {"role": "assistant", "content": "命令已执行"}}]}
        calls_state["n"] += 1
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_term_1",
                                "type": "function",
                                "function": {
                                    "name": "terminal",
                                    "arguments": json.dumps({"command": "echo hi"}),
                                },
                            }
                        ],
                    }
                }
            ]
        }

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        "/api/runtime/agents/coding/conversations",
        headers=user_headers,
        json={"title": "approval", "channel": "web"},
    )
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=user_headers,
        json={"message": "执行命令"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "waiting_approval"
    assert calls == []  # 审批前不会调用 runner
    approval = body["approvals"][0]
    r = await client.post(
        f"/api/runtime/approvals/{approval['id']}/decide",
        headers=user_headers,
        json={"approved": True, "comment": "允许"},
    )
    assert r.status_code == 200, r.text
    run = r.json()["run"]
    assert run["status"] == "completed"
    assert run["output"] == "命令已执行"
    assert calls == [{"tool": "terminal", "credential": None}]

    # Git clone 注入用户短期凭据（不落日志，仅传入 runner）
    from types import SimpleNamespace

    async def fake_runner2(tool, args, workspace_id, *, credential=None):
        calls.append({"tool": tool, "credential": credential})
        return {"ok": True}

    async def fake_credential(db, user):
        return "short-lived-user-token"

    monkeypatch.setattr(coding_tools, "call_coding_runner", fake_runner2)
    monkeypatch.setattr(coding_tools, "resolve_git_credential", fake_credential)
    calls.clear()
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == "user"))
        assert user is not None
        await coding_tools.execute_coding_tool(
            db,
            user,
            SimpleNamespace(),
            "git",
            {"operation": "clone", "repo_url": "https://github.com/demo/repo.git"},
            conversation_id="conv-git",
        )
    assert calls == [{"tool": "git", "credential": "short-lived-user-token"}]


@pytest.mark.asyncio
async def test_coding_runner_client_http_and_auth(monkeypatch):
    seen: dict = {}

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"ok": True, "stdout": "hi"}

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, method, url, headers=None, json=None):
            seen["method"] = method
            seen["url"] = url
            seen["headers"] = headers
            seen["json"] = json
            return Resp()

    monkeypatch.setattr(coding_tools.httpx, "AsyncClient", Client)
    client = coding_tools.CodingRunnerClient(
        base_url="http://runner:8094", token="secret"
    )
    result = await client.call("terminal", {"command": "echo hi"}, "ws-1", credential="tok")
    assert result["stdout"] == "hi"
    assert seen["url"].endswith("/workspaces/ws-1/tools/terminal")
    assert seen["headers"]["X-Runner-Token"] == "secret"
    assert seen["json"]["credential"] == "tok"
