"""thinking 模型多轮对话必须回传 assistant.reasoning_content。"""

from __future__ import annotations

import json

import pytest

from app.services import agent_runner
from test_agent_reflective_team_loop import _agent_zip, _fake_credentials
from test_workflow import _publish_capability


@pytest.mark.asyncio
async def test_reflective_loop_passes_back_reasoning_content(
    client, publisher_headers, admin_headers, monkeypatch
):
    name = "reasoning-passback-agent"
    await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        name,
        "agent",
        _agent_zip(name, {"loop": {"strategy": "reflective", "max_iterations": 6}}),
    )
    _fake_credentials(monkeypatch)
    calls: list[list[dict]] = []

    async def fake_chat(messages, tools, *, client=None):
        calls.append([dict(m) for m in messages])
        last = str(messages[-1].get("content") or "")
        if "制定计划" in last:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "先思考再回答",
                            "reasoning_content": "plan-reason-token",
                        }
                    }
                ]
            }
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
                            "reasoning_content": "eval-reason-token",
                        }
                    }
                ]
            }
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "最终答案",
                        "reasoning_content": "exec-reason-token",
                    }
                }
            ]
        }

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    r = await client.post(
        f"/api/runtime/agents/{name}/conversations",
        headers=admin_headers,
        json={"title": "reasoning", "channel": "web"},
    )
    assert r.status_code == 201, r.text
    conv_id = r.json()["id"]
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=admin_headers,
        json={"message": "你好"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["output"] == "最终答案"
    # 第二次调用（执行阶段）必须带回计划 assistant 的 reasoning_content
    execute_messages = calls[1]
    assistant_plan = next(
        m for m in execute_messages if m.get("role") == "assistant" and m.get("content") == "先思考再回答"
    )
    assert assistant_plan.get("reasoning_content") == "plan-reason-token"
