"""Reflective 阶段机与 Team 流水线：阶段事件、评估调整、审批恢复与审核回退。"""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models import AgentRun
from app.services import agent_runner
from test_workflow import _publish_capability


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for fn, data in files.items():
            zf.writestr(fn, data)
    return buf.getvalue()


def _parse_sse(text: str) -> list[dict]:
    events = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload and payload != "[DONE]":
                events.append(json.loads(payload))
    return events


def _agent_zip(name: str, runtime: dict, extra: dict[str, bytes] | None = None) -> bytes:
    files = {
        "plugin.json": json.dumps(
            {
                "name": name,
                "description": "循环测试",
                "version": "1.0.0",
                "runtime": runtime,
            },
            ensure_ascii=False,
        ).encode("utf-8"),
        f"agents/{name}.md": (
            f"---\nname: {name}\ndescription: 循环测试\n---\n你是{name}。"
        ).encode("utf-8"),
    }
    files.update(extra or {})
    return _zip(files)


def _fake_credentials(monkeypatch):
    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda user: ("http://gw/v1", "sk-test", "model"),
    )


@pytest.mark.asyncio
async def test_reflective_loop_plan_execute_evaluate_and_adjust(
    client, publisher_headers, admin_headers, monkeypatch
):
    name = "reflective-agent"
    runtime = {
        "loop": {
            "strategy": "reflective",
            "max_iterations": 8,
            "max_execute_rounds_before_eval": 3,
        }
    }
    await _publish_capability(
        client, publisher_headers, admin_headers, name, "agent", _agent_zip(name, runtime)
    )
    _fake_credentials(monkeypatch)
    calls = {"execute": 0, "eval": 0}

    async def fake_chat(messages, tools, *, client=None):
        last = str(messages[-1].get("content") or "")
        system = str(messages[0].get("content") or "")
        if "制定计划" in last:
            return {"choices": [{"message": {"role": "assistant", "content": "计划：先分析再回答"}}]}
        if "评估进展" in last:
            calls["eval"] += 1
            if calls["eval"] == 1:
                payload = {
                    "goal_met": False,
                    "assessment": "缺少关键数据",
                    "next_step": "补充数据后重新回答",
                }
            else:
                payload = {
                    "goal_met": True,
                    "assessment": "已满足目标",
                    "next_step": "",
                }
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(payload, ensure_ascii=False),
                        }
                    }
                ]
            }
        raise AssertionError(f"unexpected non-stream call: {system} / {last}")

    async def fake_stream(messages, tools, *, on_event=None, emit_tokens=True, client=None):
        calls["execute"] += 1
        if on_event:
            await on_event({"type": "token", "content": f"候选{calls['execute']}"})
        return {
            "role": "assistant",
            "content": f"候选答案{calls['execute']}",
        }

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    monkeypatch.setattr(agent_runner, "_chat_completion_stream", fake_stream)
    r = await client.post(
        f"/api/runtime/agents/{name}/conversations",
        headers=admin_headers,
        json={"title": "reflective", "channel": "web"},
    )
    assert r.status_code == 201, r.text
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages?stream=true",
        headers=admin_headers,
        json={"message": "回答一个问题"},
    )
    assert r.status_code == 200, r.text
    events = _parse_sse(r.text)
    phases = [e.get("phase") for e in events if e.get("type") == "loop_phase"]
    assert "plan" in phases and "evaluate" in phases and "adjust" in phases
    assert calls["execute"] == 2 and calls["eval"] == 2
    done = next(e for e in events if e["type"] == "done")
    assert done["result"]["output"] == "候选答案2"
    async with SessionLocal() as db:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == done["result"]["run_id"]))
        assert run is not None
        assert run.state["loop_phase"] == "completed"
        assert run.state["plan_text"] == "计划：先分析再回答"
        assert run.state["eval_count"] == 2


@pytest.mark.asyncio
async def test_reflective_approval_pause_and_resume_keeps_phase(
    client, publisher_headers, admin_headers, monkeypatch
):
    skill_name = "reflective-skill"
    skill_pkg = _zip(
        {
            "skill.json": json.dumps(
                {"name": skill_name, "description": "测试", "version": "1.0.0"}
            ).encode("utf-8"),
            "SKILL.md": f"# {skill_name}\n\n技能内容".encode("utf-8"),
        }
    )
    await _publish_capability(
        client, publisher_headers, admin_headers, skill_name, "skill", skill_pkg
    )
    name = "reflective-approval-agent"
    agent_pkg = _agent_zip(
        name,
        {"loop": {"strategy": "reflective", "max_iterations": 8}},
        extra={},
    )
    # 注入 skill 依赖
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(agent_pkg)) as zin, zipfile.ZipFile(buf, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "plugin.json":
                meta = json.loads(data)
                meta["dependencies"] = [
                    {"name": skill_name, "type": "skill", "version": "1.0.0"}
                ]
                data = json.dumps(meta, ensure_ascii=False).encode("utf-8")
            zout.writestr(item, data)
    await _publish_capability(
        client, publisher_headers, admin_headers, name, "agent", buf.getvalue()
    )
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": name, "tool_name": "skill", "effect": "require_approval"},
    )
    assert r.status_code == 200, r.text
    _fake_credentials(monkeypatch)
    state = {"called": False}

    async def fake_chat(messages, tools, *, client=None):
        last = str(messages[-1].get("content") or "")
        if "制定计划" in last:
            return {"choices": [{"message": {"role": "assistant", "content": "计划：调用技能"}}]}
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
            assert "技能内容" in str(tool_msgs[-1].get("content") or "")
            return {"choices": [{"message": {"role": "assistant", "content": "已使用技能完成"}}]}
        if not state["called"]:
            state["called"] = True
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_skill_1",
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
        raise AssertionError("unexpected state")

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        f"/api/runtime/agents/{name}/conversations",
        headers=admin_headers,
        json={"title": "reflective approval", "channel": "web"},
    )
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "执行任务"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "waiting_approval"
    async with SessionLocal() as db:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == body["run_id"]))
        assert run is not None
        assert run.state["loop_phase"] == "execute"
        assert run.state["plan_text"] == "计划：调用技能"
    approval = body["approvals"][0]
    r = await client.post(
        f"/api/runtime/approvals/{approval['id']}/decide",
        headers=admin_headers,
        json={"approved": True, "comment": "同意"},
    )
    assert r.status_code == 200, r.text
    resumed = r.json()["run"]
    assert resumed["status"] == "completed"
    assert resumed["output"] == "已使用技能完成"
    async with SessionLocal() as db:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == body["run_id"]))
        assert run is not None
        assert run.state["loop_phase"] == "completed"


def _team_package(name: str) -> bytes:
    team_md = (
        "---\n"
        f"name: {name}\n"
        "description: 测试团队\n"
        "pipeline_mode: feedback\n"
        "pipeline_roles:\n"
        "  - 软件架构师\n"
        "  - 代码工程师\n"
        "  - 测试工程师\n"
        "members:\n"
        "  - name: 软件架构师\n"
        "    role: 负责方案设计\n"
        "  - name: 代码工程师\n"
        "    role: 负责实现\n"
        "  - name: 测试工程师\n"
        "    role: 负责审核\n"
        "---\n"
        "# 团队规范\n\n流水线执行并审核。\n"
    ).encode("utf-8")
    files = {
        "agents/软件架构师/PROMPT.md": "你是软件架构师，只负责设计方案。".encode("utf-8"),
        "agents/代码工程师/PROMPT.md": "你是代码工程师，负责实现修复。".encode("utf-8"),
        "agents/测试工程师/PROMPT.md": "你是测试工程师，负责审核是否通过。".encode("utf-8"),
        "TEAM.md": team_md,
    }
    runtime = {"loop": {"strategy": "team", "max_iterations": 12, "max_team_loops": 2}}
    return _agent_zip(name, runtime, extra=files)


@pytest.mark.asyncio
async def test_team_loop_isolated_context_events_and_review_rollback(
    client, publisher_headers, admin_headers, monkeypatch
):
    name = "team-agent"
    await _publish_capability(
        client, publisher_headers, admin_headers, name, "agent", _team_package(name)
    )
    _fake_credentials(monkeypatch)
    calls: list[dict] = []
    review_n = {"n": 0}

    async def fake_chat(messages, tools, *, client=None):
        system = str(messages[0].get("content") or "")
        user = str(messages[-1].get("content") or "")
        calls.append({"system": system, "user": user, "roles": [m.get("role") for m in messages]})
        if "软件架构师" in system:
            return {"choices": [{"message": {"role": "assistant", "content": "架构方案完成"}}]}
        if "代码工程师" in system:
            if "审核反馈" in user:
                return {"choices": [{"message": {"role": "assistant", "content": "已修复实现"}}]}
            return {"choices": [{"message": {"role": "assistant", "content": "实现完成"}}]}
        if "测试工程师" in system:
            review_n["n"] += 1
            if review_n["n"] == 1:
                return {
                    "choices": [
                        {"message": {"role": "assistant", "content": "审核不通过：缺少边界测试"}}
                    ]
                }
            return {"choices": [{"message": {"role": "assistant", "content": "审核通过"}}]}
        raise AssertionError("unknown role system")

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        f"/api/runtime/agents/{name}/conversations",
        headers=admin_headers,
        json={"title": "team", "channel": "web"},
    )
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "实现一个功能"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["output"] == "审核通过"
    # 上下文隔离：每个角色 system 只包含自己的角色说明，不含其他角色 system
    architect = next(c for c in calls if "软件架构师" in c["system"])
    engineer_fix = next(
        c for c in calls if "代码工程师" in c["system"] and "审核反馈" in c["user"]
    )
    reviewer = next(c for c in calls if "测试工程师" in c["system"])
    assert "代码工程师" not in architect["system"]
    assert "测试工程师" not in engineer_fix["system"]
    assert "软件架构师" not in reviewer["system"]
    assert "架构方案完成" in reviewer["user"]
    assert "实现完成" in reviewer["user"]
    assert "审核不通过" in engineer_fix["user"]
    # 事件包含 stage start/done 与回退
    async with SessionLocal() as db:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == body["run_id"]))
        assert run is not None
        stages = [s for s in run.state["steps"] if s.get("kind") == "team_stage"]
        assert [s["role"] for s in stages] == [
            "软件架构师",
            "代码工程师",
            "测试工程师",
            "代码工程师",
            "测试工程师",
        ]


@pytest.mark.asyncio
async def test_team_approval_pause_isolated_and_resumed(
    client, publisher_headers, admin_headers, monkeypatch
):
    skill_name = "team-skill"
    skill_pkg = _zip(
        {
            "skill.json": json.dumps(
                {"name": skill_name, "description": "团队技能", "version": "1.0.0"}
            ).encode("utf-8"),
            "SKILL.md": f"# {skill_name}\n\n团队技能内容".encode("utf-8"),
        }
    )
    await _publish_capability(
        client, publisher_headers, admin_headers, skill_name, "skill", skill_pkg
    )
    name = "team-approval-agent"
    pkg = _team_package(name)
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(pkg)) as zin, zipfile.ZipFile(buf, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "plugin.json":
                meta = json.loads(data)
                meta["dependencies"] = [
                    {"name": skill_name, "type": "skill", "version": "1.0.0"}
                ]
                data = json.dumps(meta, ensure_ascii=False).encode("utf-8")
            zout.writestr(item, data)
    # 只保留开发+审核两个角色，便于验证审批位于代码工程师阶段
    simple_team = (
        "---\nname: team-approval\npipeline_mode: feedback\npipeline_roles:\n"
        "  - 代码工程师\n  - 测试工程师\nmembers:\n  - name: 代码工程师\n    role: 实现\n"
        "  - name: 测试工程师\n    role: 审核\n---\n# 规范\n"
    )
    buf2 = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zin, zipfile.ZipFile(buf2, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "TEAM.md":
                data = simple_team.encode("utf-8")
            zout.writestr(item, data)
    await _publish_capability(
        client, publisher_headers, admin_headers, name, "agent", buf2.getvalue()
    )
    r = await client.put(
        "/api/admin/tool-policies",
        headers=admin_headers,
        json={"agent_name": name, "tool_name": "skill", "effect": "require_approval"},
    )
    assert r.status_code == 200, r.text
    _fake_credentials(monkeypatch)
    phase = {"n": 0}

    async def fake_chat(messages, tools, *, client=None):
        system = str(messages[0].get("content") or "")
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if "测试工程师" in system:
            return {"choices": [{"message": {"role": "assistant", "content": "审核通过"}}]}
        if "代码工程师" in system:
            if tool_msgs:
                assert "团队技能内容" in str(tool_msgs[-1].get("content") or "")
                return {"choices": [{"message": {"role": "assistant", "content": "实现完成"}}]}
            phase["n"] += 1
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_team_skill",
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
        raise AssertionError("unknown role")

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        f"/api/runtime/agents/{name}/conversations",
        headers=admin_headers,
        json={"title": "team approval", "channel": "web"},
    )
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "实现功能"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "waiting_approval"
    async with SessionLocal() as db:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == body["run_id"]))
        assert run is not None
        state = run.state
        assert state["loop_phase"] == "team"
        assert state["team_state"]["role_index"] == 0
        # 暂停消息仅包含当前角色上下文，不包含其他角色
        system = str(state["messages"][0].get("content") or "")
        assert "代码工程师" in system
        assert "测试工程师" not in system
    approval = body["approvals"][0]
    r = await client.post(
        f"/api/runtime/approvals/{approval['id']}/decide",
        headers=admin_headers,
        json={"approved": True, "comment": "同意"},
    )
    assert r.status_code == 200, r.text
    resumed = r.json()["run"]
    assert resumed["status"] == "completed"
    assert resumed["output"] == "审核通过"
