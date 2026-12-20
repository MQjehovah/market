"""独立触发层：CRUD/脱敏、agent/workflow 目标、IM 投递、定时调度、webhook 入站。"""

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.routers.triggers import reset_idempotency
from app.services import triggers as trigger_service
from test_workflow import _agent_zip, _publish_capability, _tool_zip


async def _create_agent(client, publisher_headers, admin_headers, name: str) -> str:
    return await _publish_capability(
        client, publisher_headers, admin_headers, name, "agent", _agent_zip(name)
    )


async def _create_trigger(client, admin_headers, **overrides):
    payload = {
        "name": "每日审计巡检",
        "description": "测试",
        "source_type": "schedule",
        "source_config": {"cron": "0 9 * * 1-5", "input": {"project": "云平台"}},
        "target_type": "agent",
        "target_name": "不存在的目标",
        "target_input": {"task": "请检查 ${project} 的证据"},
        "delivery": {},
    }
    payload.update(overrides)
    return await client.post("/api/triggers", headers=admin_headers, json=payload)


@pytest.mark.asyncio
async def test_trigger_crud_validation_and_token_masking(
    client, admin_headers, user_headers
):
    bad_cron = await _create_trigger(
        client, admin_headers, name="bad-cron", source_config={"cron": "0 9 * *"}
    )
    assert bad_cron.status_code == 422

    missing_token = await _create_trigger(
        client, admin_headers, name="bad-hook", source_type="webhook", source_config={}
    )
    assert missing_token.status_code == 422

    created = await _create_trigger(
        client,
        admin_headers,
        name="上线事件巡检",
        source_type="webhook",
        source_config={"token": "very-secret-token"},
        target_input={"task": "检查上线事件"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["source_config"]["token"] == "***"
    trigger_id = body["id"]

    duplicate = await _create_trigger(
        client, admin_headers, name="上线事件巡检", source_type="schedule"
    )
    assert duplicate.status_code == 409

    listed = await client.get("/api/triggers", headers=admin_headers)
    assert listed.status_code == 200
    assert any(item["id"] == trigger_id for item in listed.json()["items"])

    # 非所有者不可见/不可改
    outsider_list = await client.get("/api/triggers", headers=user_headers)
    assert outsider_list.status_code == 200
    assert all(item["id"] != trigger_id for item in outsider_list.json()["items"])
    outsider_get = await client.get(f"/api/triggers/{trigger_id}", headers=user_headers)
    assert outsider_get.status_code == 403

    patched = await client.patch(
        f"/api/triggers/{trigger_id}",
        headers=admin_headers,
        json={"enabled": False, "description": "已停用"},
    )
    assert patched.status_code == 200
    assert patched.json()["enabled"] is False
    assert patched.json()["source_config"]["token"] == "***"

    deleted = await client.delete(f"/api/triggers/{trigger_id}", headers=admin_headers)
    assert deleted.status_code == 200
    missing = await client.get(f"/api/triggers/{trigger_id}", headers=admin_headers)
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_manual_run_agent_target_and_im_delivery(
    client, publisher_headers, admin_headers, monkeypatch
):
    agent_name = "触发测试审计助手"
    await _create_agent(client, publisher_headers, admin_headers, agent_name)
    captured = {}

    async def fake_send_task(
        db, user, agent, *, client_task_id, message, metadata=None, extra_deps=None
    ):
        captured["text"] = trigger_service.extract_text(message)
        captured["metadata"] = metadata or {}
        captured["agent"] = agent.name
        return SimpleNamespace(
            id="a2a-task-1",
            state="completed",
            output_message={
                "role": "agent",
                "parts": [{"type": "text", "text": "发现 2 个审计缺口"}],
            },
        )

    sent = []

    async def fake_send_im_text(conversation_id, bot_id, text, **kwargs):
        sent.append((conversation_id, bot_id, text))
        return True

    monkeypatch.setattr(trigger_service, "send_task", fake_send_task)
    monkeypatch.setattr(trigger_service, "send_im_text", fake_send_im_text)

    created = await _create_trigger(
        client,
        admin_headers,
        name="手动巡检测试",
        target_name=agent_name,
        target_input={"task": "检查项目 ${project}（触发：${trigger.name}）"},
        delivery={
            "channel": "im",
            "conversationId": "conv-audit",
            "botId": "bot-audit",
            "template": "【审计提醒】${result}",
        },
    )
    assert created.status_code == 201, created.text
    trigger_id = created.json()["id"]

    run = await client.post(
        f"/api/triggers/{trigger_id}/run",
        headers=admin_headers,
        json={"input": {"project": "云平台"}},
    )
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["status"] == "succeeded"
    assert body["output_text"] == "发现 2 个审计缺口"
    assert body["target_ref"] == "a2a-task-1"
    assert body["source_type"] == "manual"
    assert body["delivery"]["ok"] is True
    assert captured["text"] == "检查项目 云平台（触发：手动巡检测试）"
    assert captured["metadata"]["source"] == "trigger"
    assert captured["metadata"]["triggerName"] == "手动巡检测试"
    assert sent == [("conv-audit", "bot-audit", "【审计提醒】发现 2 个审计缺口")]

    detail = await client.get(f"/api/triggers/{trigger_id}", headers=admin_headers)
    assert detail.json()["last_status"] == "succeeded"
    assert detail.json()["run_count"] == 1
    runs = await client.get(f"/api/triggers/{trigger_id}/runs", headers=admin_headers)
    assert runs.status_code == 200
    items = runs.json()["items"]
    assert len(items) == 1
    assert items[0]["output_text"] == "发现 2 个审计缺口"


@pytest.mark.asyncio
async def test_failed_agent_task_marks_failed_and_skips_delivery(
    client, publisher_headers, admin_headers, monkeypatch
):
    agent_name = "触发失败助手"
    await _create_agent(client, publisher_headers, admin_headers, agent_name)
    sent = []

    async def fake_send_im_text(conversation_id, bot_id, text, **kwargs):
        sent.append(text)
        return True

    async def failed_task(db, user, agent, **kwargs):
        return SimpleNamespace(
            id="a2a-task-failed",
            state="failed",
            output_message={
                "role": "agent",
                "parts": [{"type": "text", "text": "执行失败：内部堆栈"}],
            },
        )

    monkeypatch.setattr(trigger_service, "send_task", failed_task)
    monkeypatch.setattr(trigger_service, "send_im_text", fake_send_im_text)
    created = await _create_trigger(
        client,
        admin_headers,
        name="失败巡检测试",
        target_name=agent_name,
        target_input={"task": "检查"},
        delivery={"channel": "im", "conversationId": "conv-1"},
    )
    trigger_id = created.json()["id"]
    run = await client.post(
        f"/api/triggers/{trigger_id}/run", headers=admin_headers, json={"input": {}}
    )
    body = run.json()
    assert body["status"] == "failed"
    assert "A2A 任务未完成" in body["error"]
    assert body["delivery"] == {}
    assert sent == []


@pytest.mark.asyncio
async def test_workflow_target_runs_workflow(
    client, publisher_headers, admin_headers, monkeypatch
):
    tool_name = "trg-wf-echo"
    await _publish_capability(
        client, publisher_headers, admin_headers, tool_name, "tool", _tool_zip(tool_name)
    )
    wf_name = "trg-wf-demo"
    workflow = {
        "name": wf_name,
        "description": "触发测试工作流",
        "version": "1.0.0",
        "nodes": [
            {
                "id": "t1",
                "type": "tool",
                "capability": tool_name,
                "params": {"text": "巡检 ${input.project}"},
            }
        ],
        "edges": [],
    }
    created_wf = await client.post(
        "/api/workflows",
        headers=publisher_headers,
        json={
            "name": wf_name,
            "description": "触发测试工作流",
            "version": "1.0.0",
            "workflow": workflow,
        },
    )
    assert created_wf.status_code == 201, created_wf.text
    wf_id = created_wf.json()["id"]
    assert (
        await client.post(f"/api/publish/capabilities/{wf_id}/submit", headers=publisher_headers)
    ).status_code == 200
    assert (
        await client.post(
            f"/api/admin/capabilities/{wf_id}/review",
            headers=admin_headers,
            json={"action": "approve", "comment": "ok"},
        )
    ).status_code == 200

    created = await _create_trigger(
        client,
        admin_headers,
        name="工作流目标触发测试",
        target_type="workflow",
        target_name=wf_name,
        target_input={"project": "${project}"},
    )
    assert created.status_code == 201, created.text
    run = await client.post(
        f"/api/triggers/{created.json()['id']}/run",
        headers=admin_headers,
        json={"input": {"project": "云平台"}},
    )
    body = run.json()
    assert body["status"] == "succeeded", body
    assert body["target_type"] == "workflow"
    assert body["target_ref"]
    assert "巡检 云平台" in body["output_text"]


@pytest.mark.asyncio
async def test_schedule_runner_fires_once_per_minute(
    client, publisher_headers, admin_headers, monkeypatch
):
    agent_name = "定时巡检助手"
    await _create_agent(client, publisher_headers, admin_headers, agent_name)
    captured = []

    async def fake_send_task(db, user, agent, *, message, **kwargs):
        captured.append(trigger_service.extract_text(message))
        return SimpleNamespace(
            id="a2a-sched-1",
            state="completed",
            output_message={"role": "agent", "parts": [{"type": "text", "text": "定时巡检完成"}]},
        )

    monkeypatch.setattr(trigger_service, "send_task", fake_send_task)
    created = await _create_trigger(
        client,
        admin_headers,
        name=f"定时调度单次测试-{uuid4().hex[:8]}",
        source_config={"cron": "* * * * *", "input": {"project": "数据中台"}},
        target_name=agent_name,
        target_input={"task": "巡检 ${project} @ ${triggered_at}"},
    )
    assert created.status_code == 201
    trigger_id = created.json()["id"]

    now = datetime.now().replace(second=0, microsecond=0)
    first = await trigger_service.run_due(now)
    second = await trigger_service.run_due(now)
    assert first >= 1
    assert second == 0
    assert len(captured) == 1
    assert captured[0].startswith("巡检 数据中台 @ ")
    runs = await client.get(f"/api/triggers/{trigger_id}/runs", headers=admin_headers)
    items = runs.json()["items"]
    assert len(items) == 1
    assert items[0]["source_type"] == "schedule"
    assert items[0]["status"] == "succeeded"


@pytest.mark.asyncio
async def test_webhook_auth_background_and_idempotency(
    client, publisher_headers, admin_headers, monkeypatch
):
    reset_idempotency()
    agent_name = "Webhook巡检助手"
    await _create_agent(client, publisher_headers, admin_headers, agent_name)
    captured = []

    async def fake_send_task(db, user, agent, *, message, **kwargs):
        captured.append(trigger_service.extract_text(message))
        return SimpleNamespace(
            id="a2a-hook-1",
            state="completed",
            output_message={"role": "agent", "parts": [{"type": "text", "text": "事件已检查"}]},
        )

    monkeypatch.setattr(trigger_service, "send_task", fake_send_task)
    created = await _create_trigger(
        client,
        admin_headers,
        name="上线事件Webhook测试",
        source_type="webhook",
        source_config={"token": "hook-secret"},
        target_name=agent_name,
        target_input={"task": "处理 ${event}：${project}"},
    )
    assert created.status_code == 201
    trigger_id = created.json()["id"]

    wrong = await client.post(
        f"/api/triggers/{created.json()['name']}/webhook",
        headers={"X-Trigger-Token": "wrong"},
        json={"input": {"event": "上线", "project": "云平台"}},
    )
    assert wrong.status_code == 401

    scheduled = []
    monkeypatch.setattr(
        "app.routers.triggers.schedule_execution",
        lambda trigger_id, event_input: scheduled.append((trigger_id, event_input)),
    )
    payload = {"input": {"event": "上线", "project": "云平台"}}
    headers = {"X-Trigger-Token": "hook-secret", "Idempotency-Key": "evt-1"}
    accepted = await client.post(
        f"/api/triggers/{created.json()['name']}/webhook", headers=headers, json=payload
    )
    assert accepted.status_code == 202, accepted.text
    duplicate = await client.post(
        f"/api/triggers/{created.json()['name']}/webhook", headers=headers, json=payload
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert len(scheduled) == 1
    assert scheduled[0][0] == trigger_id
    assert scheduled[0][1] == {"event": "上线", "project": "云平台"}

    # HTTP 请求结束后再走真实后台执行，避免测试内存 SQLite 单连接并发事务干扰
    await trigger_service.schedule_execution(trigger_id, scheduled[0][1])
    await trigger_service.wait_for_idle()
    assert captured == ["处理 上线：云平台"]
    runs = await client.get(f"/api/triggers/{trigger_id}/runs", headers=admin_headers)
    items = runs.json()["items"]
    assert len(items) == 1
    assert items[0]["status"] == "succeeded"
    assert items[0]["source_type"] == "webhook"


@pytest.mark.asyncio
async def test_gitlab_trigger_maps_event_and_rejects_bad_token(
    client, admin_headers, monkeypatch
):
    reset_idempotency()
    scheduled = []

    def fake_schedule(trigger_id, event_input):
        scheduled.append((trigger_id, event_input))
        return None

    monkeypatch.setattr("app.routers.triggers.schedule_execution", fake_schedule)
    created = await _create_trigger(
        client,
        admin_headers,
        name="GitLabMR事件测试",
        source_type="gitlab",
        source_config={"token": "gl-secret"},
        target_name="任意目标",
        target_input={"task": "检查 MR"},
    )
    assert created.status_code == 201
    name = created.json()["name"]
    body = {
        "object_kind": "merge_request",
        "project": {"id": 7, "path_with_namespace": "ai/platform"},
        "user": {"name": "张三"},
        "object_attributes": {
            "iid": 12,
            "title": "需求评审",
            "action": "open",
            "url": "http://gitlab/mr/12",
        },
    }
    bad = await client.post(
        f"/api/triggers/{name}/webhook", headers={"X-Gitlab-Token": "wrong"}, json=body
    )
    assert bad.status_code == 401
    ok = await client.post(
        f"/api/triggers/{name}/webhook", headers={"X-Gitlab-Token": "gl-secret"}, json=body
    )
    assert ok.status_code == 202, ok.text
    assert len(scheduled) == 1
    _trigger_id, event_input = scheduled[0]
    assert event_input["project"] == "ai/platform"
    assert event_input["mr_iid"] == "12"
    assert event_input["title"] == "需求评审"
