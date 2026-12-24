import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database import SessionLocal
from app.models import Capability, ToolInvocation, User
from app.services.agent_runtime.context import ContextManager
from app.services.agent_runtime.tools import (
    invocation_status,
    parse_tool_args,
    prepare_runtime,
    record_invocation,
    tool_call_name,
)
from test_workflow import _publish_capability


def _runtime_agent_zip(name: str) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "plugin.json",
            json.dumps(
                {
                    "name": name,
                    "description": "测试人设",
                    "version": "1.0.0",
                    "runtime": {"loop": {"strategy": "reflective", "max_iterations": 4}},
                    "dependencies": [],
                },
                ensure_ascii=False,
            ).encode("utf-8"),
        )
        zf.writestr(
            f"agents/{name}.md",
            f"---\nname: {name}\ndescription: 测试人设\n---\n你是 {name}，负责测试。".encode(
                "utf-8"
            ),
        )
    return buf.getvalue()


def test_tool_call_helpers_handle_missing_and_bad_args():
    tc = {"function": {"name": "skill", "arguments": "{bad"}}
    assert tool_call_name(tc) == "skill"
    assert parse_tool_args(tc) == {}
    assert invocation_status('{"ok": false, "error": "x"}') == "error"
    assert invocation_status('{"ok": true}') == "ok"


@pytest.mark.asyncio
async def test_record_invocation_accepts_plain_run_and_conversation_ids():
    added = []

    class FakeDb:
        def add(self, obj):
            added.append(obj)

    await record_invocation(
        FakeDb(),
        run_id="run-1",
        conversation_id="",
        user_id="u1",
        agent_name="demo",
        tool_name="skill",
        arguments={"skill": "x"},
        status_value="ok",
        result="done",
        duration_ms=5,
    )
    obj = added[0]
    assert isinstance(obj, ToolInvocation)
    assert obj.run_id == "run-1" and obj.conversation_id == "" and obj.status == "ok"


@pytest.mark.asyncio
async def test_prepare_runtime_loads_definition_and_context_manager(
    client, publisher_headers, admin_headers
):
    persona = "runtime-config-agent"
    await _publish_capability(
        client, publisher_headers, admin_headers, persona, "agent", _runtime_agent_zip(persona)
    )
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == "admin"))
        cap = await db.scalar(
            select(Capability)
            .options(selectinload(Capability.artifacts))
            .where(Capability.name == persona, Capability.status == "published")
        )
        prepared = await prepare_runtime(db, user, cap)
        try:
            assert prepared.definition.runtime.loop.strategy == "reflective"
            assert prepared.definition.runtime.loop.max_iterations == 4
            assert isinstance(prepared.context_manager, ContextManager)
            assert "你是 runtime-config-agent" in prepared.system_static
            assert "admin" in prepared.system_dynamic or "管理员" in prepared.system_dynamic
        finally:
            await prepared.bridge.close()


def test_user_context_uses_work_id_not_username():
    from types import SimpleNamespace

    from app.services.agent_runtime.tools import _user_context_text

    text = _user_context_text(
        SimpleNamespace(name="张三", username="zhangsan", work_id="E12345")
    )
    assert "张三" in text and "E12345" in text and "zhangsan" not in text
