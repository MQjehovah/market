"""Agent 创建向导：私有草稿、runtime 配置、属主试聊与零号员工 runtime 迁移。"""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database import SessionLocal
from app.models import Capability
from app.services import agent_runner
from app.services.agent_runtime.definition import load_agent_definition


@pytest.mark.asyncio
async def test_agent_wizard_creates_private_draft_and_owner_can_trial_chat(
    client, user_headers, publisher_headers, monkeypatch
):
    payload = {
        "name": "wizard-assistant",
        "display_name": "向导助手",
        "description": "向导创建的私有助手",
        "prompt": "你是向导助手，回答先给结论。",
        "template": "general",
        "dependencies": [],
        "runtime": {
            "loop": {"strategy": "react", "max_iterations": 4},
            "model": {"temperature": 0.2},
            "memory": {"enabled": True, "injection_limit": 8},
            "reflection": {"enabled": True, "trigger": "on_finish", "save_to_memory": True},
        },
        "visibility": "private",
    }
    r = await client.post("/api/agents/wizard", headers=user_headers, json=payload)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "wizard-assistant"
    assert body["status"] == "draft"
    assert body["visibility"] == "private"
    # 重名 409
    r = await client.post("/api/agents/wizard", headers=user_headers, json=payload)
    assert r.status_code == 409, r.text

    async with SessionLocal() as db:
        cap = await db.scalar(
            select(Capability)
            .options(selectinload(Capability.artifacts))
            .where(Capability.id == body["id"])
        )
        assert cap is not None
        definition = load_agent_definition(cap)
        assert definition.prompt == "你是向导助手，回答先给结论。"
        assert definition.runtime.loop.max_iterations == 4
        assert definition.runtime.model.temperature == 0.2
        assert definition.runtime.memory.enabled is True
        assert definition.runtime.reflection.save_to_memory is True

    # GET 编辑接口返回 runtime
    r = await client.get("/api/agents/wizard-assistant/edit", headers=user_headers)
    assert r.status_code == 200, r.text
    assert r.json()["runtime"]["loop"]["max_iterations"] == 4

    # 非属主普通用户不可见私有草稿
    r = await client.post(
        "/api/runtime/agents/wizard-assistant/conversations",
        headers=publisher_headers,
        json={"title": "hack"},
    )
    assert r.status_code in (403, 404), r.text

    # 属主可以在草稿上直接试聊（持久化会话 Runtime）
    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda u: ("http://gw/v1", "sk-test", "model"),
    )

    async def fake_chat(messages, tools, *, client=None):
        return {"choices": [{"message": {"role": "assistant", "content": "试聊成功"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        "/api/runtime/agents/wizard-assistant/conversations",
        headers=user_headers,
        json={"title": "trial", "channel": "web"},
    )
    assert r.status_code == 201, r.text
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=user_headers,
        json={"message": "你好"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed"
    assert r.json()["output"] == "试聊成功"
    # 会话上下文调试接口
    r = await client.get(
        f"/api/runtime/conversations/{conv_id}/context", headers=user_headers
    )
    assert r.status_code == 200, r.text
    ctx = r.json()
    assert ctx["conversation_id"] == conv_id
    assert "estimated_tokens" in ctx["context_stats"]


@pytest.mark.asyncio
async def test_agent_wizard_coding_template_includes_builtin_tools(
    client, user_headers
):
    payload = {
        "name": "wizard-coding",
        "description": "编程模板",
        "prompt": "",
        "template": "coding",
        "runtime": {},
    }
    r = await client.post("/api/agents/wizard", headers=user_headers, json=payload)
    assert r.status_code == 201, r.text
    async with SessionLocal() as db:
        cap = await db.scalar(
            select(Capability)
            .options(selectinload(Capability.artifacts))
            .where(Capability.id == r.json()["id"])
        )
        assert cap is not None
        definition = load_agent_definition(cap)
        assert definition.runtime.loop.strategy == "reflective"
        builtin = {d["name"] for d in definition.dependencies if d["type"] == "builtin"}
        assert {"file", "edit", "git", "terminal"}.issubset(builtin)
        assert "代码工程师" in definition.prompt


@pytest.mark.asyncio
async def test_zero_employee_package_has_generic_runtime_config(monkeypatch):
    import importlib.util
    from pathlib import Path

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "publish_zero_employee.py"
    spec = importlib.util.spec_from_file_location("publish_zero_employee", script_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    content = module.build_package()
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        plugin = json.loads(zf.read("plugin.json").decode("utf-8"))
    runtime = plugin["runtime"]
    assert runtime["loop"]["strategy"] == "react"
    assert runtime["memory"]["enabled"] is True
    assert runtime["reflection"]["enabled"] is True
    assert runtime["context"]["sliding_window_size"] == 12
