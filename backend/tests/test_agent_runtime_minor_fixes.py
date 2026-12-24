"""M1 评审 Minor 修复：无状态入口 reasoning/truncated 标记。"""

from __future__ import annotations

import pytest

from app.services import agent_runner
from test_agent_reflective_team_loop import _agent_zip, _fake_credentials
from test_workflow import _publish_capability


@pytest.mark.asyncio
async def test_stateless_records_reasoning_and_truncated_flag(
    client, publisher_headers, admin_headers, monkeypatch
):
    name = "minor-stateless-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        name,
        "agent",
        _agent_zip(name, {"loop": {"max_iterations": 1}}),
    )
    _fake_credentials(monkeypatch)

    async def fake_chat(messages, tools, *, client=None):
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": "先分析再调用工具",
                        "tool_calls": [
                            {
                                "id": "call_x",
                                "type": "function",
                                "function": {"name": "no-such-tool", "arguments": "{}"},
                            }
                        ],
                    }
                }
            ]
        }

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        f"/api/runtime/agents/{name}/tasks?include_trace=true",
        headers=admin_headers,
        json={"task": "做一个任务"},
    )
    assert r.status_code == 200, r.text
    body = r.json()["result"]
    assert body["truncated"] is True
    assert "达到最大迭代次数" in body["output"]
    calls = [s for s in body.get("steps", []) if s.get("kind") == "call"]
    assert calls and calls[0]["reasoning"] == "先分析再调用工具"
