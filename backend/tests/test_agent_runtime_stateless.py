import io
import json
import zipfile

import pytest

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
