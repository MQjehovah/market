"""工作流触发器 + code 沙箱单测。"""
from datetime import datetime

import pytest

from app.services.sandbox import run_code
from app.services.workflow_triggers import cron_due, gitlab_trigger_input


@pytest.mark.asyncio
async def test_run_code_python_main():
    res = await run_code("python", "def main(a):\n    return {'doubled': a * 2}\n", {"a": 4})
    assert res["result"] == {"doubled": 8}


@pytest.mark.asyncio
async def test_run_code_result_var_and_failure():
    res = await run_code("python", "result = 1 + 2\n", {})
    assert res["result"] == 3
    with pytest.raises(Exception):
        await run_code("python", "raise ValueError('boom')\n", {})
    with pytest.raises(Exception):
        await run_code("node", "console.log(1)", {})


def test_cron_due():
    now = datetime(2026, 1, 1, 8, 30)
    assert cron_due("30 8 * * *", now) is True
    assert cron_due("*/15 8 * * *", now) is True
    assert cron_due("0 8 * * *", now) is False
    assert cron_due("30 0 * * *", now) is False
    assert cron_due("bad expr", now) is False


@pytest.mark.asyncio
async def test_gitlab_trigger_input_mapping_and_token():
    trig = {"type": "gitlab", "token": "sec-token"}
    mr = {
        "object_kind": "merge_request",
        "project": {"id": 7, "path_with_namespace": "demo/api"},
        "user": {"name": "张三"},
        "object_attributes": {
            "iid": 12, "title": "add feature", "source_branch": "feat",
            "target_branch": "main", "action": "open", "url": "http://g/mr/12",
        },
    }
    with pytest.raises(Exception):
        await gitlab_trigger_input(None, trig, {"x-gitlab-token": "wrong"}, mr)
    out = await gitlab_trigger_input(None, trig, {"x-gitlab-token": "sec-token"}, mr)
    assert out["project"] == "demo/api"
    assert out["mr_iid"] == "12"
    assert out["title"] == "add feature"
    assert out["diff"] == ""  # 未配置 gitlab 凭据时回退空

    push = {
        "object_kind": "push",
        "project": {"id": 7, "path_with_namespace": "demo/api"},
        "user_name": "李四",
        "ref": "refs/heads/main",
        "before": "0" * 40, "after": "a" * 40,
        "commits": [{"id": "a" * 40, "message": "fix bug"}],
    }
    out = await gitlab_trigger_input(None, trig, {"x-gitlab-token": "sec-token"}, push)
    assert out["event"] == "push"
    assert out["commit"] == "a" * 40
    assert out["commit_message"] == "fix bug"


def _gitlab_workflow() -> dict:
    return {
        "name": "gl-demo",
        "trigger": {"type": "gitlab", "token": "sec-token"},
        "nodes": [
            {"id": "start", "type": "start", "params": {"fields": ["project", "mr_iid", "diff"]}},
            {"id": "echo", "type": "template", "params": {"template": "${start.project}!${start.mr_iid}:${start.diff}"}},
            {"id": "end", "type": "end", "params": {"outputs": {"result": "${echo.text}"}}},
        ],
        "edges": [{"from": "start", "to": "echo"}, {"from": "echo", "to": "end"}],
    }


async def _publish(client, headers, admin_headers, name, workflow):
    r = await client.post(
        "/api/workflows", headers=headers,
        json={"name": name, "version": "1.0.0", "category": "能力编排", "workflow": workflow},
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert (await client.post(f"/api/publish/capabilities/{cid}/submit", headers=headers)).status_code == 200
    r = await client.post(
        f"/api/admin/capabilities/{cid}/review", headers=admin_headers,
        json={"action": "approve", "comment": "ok"},
    )
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_gitlab_trigger_route(client, publisher_headers, admin_headers):
    name = "gl-demo"
    await _publish(client, publisher_headers, admin_headers, name, _gitlab_workflow())
    payload = {
        "object_kind": "merge_request",
        "project": {"id": 7, "path_with_namespace": "demo/api"},
        "object_attributes": {"iid": 12, "title": "t", "action": "open"},
    }
    # 错误 token → 401
    r = await client.post(
        f"/api/runtime/workflows/{name}/trigger",
        headers={"X-Gitlab-Token": "wrong"}, json=payload,
    )
    assert r.status_code == 401
    # 正确 token → 触发并映射入参
    r = await client.post(
        f"/api/runtime/workflows/{name}/trigger",
        headers={"X-Gitlab-Token": "sec-token"}, json=payload,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "succeeded", body
    assert body["outputs"]["end"]["result"] == "demo/api!12:"


def _webhook_workflow() -> dict:
    return {
        "name": "wh-demo",
        "trigger": {"type": "webhook"},
        "nodes": [
            {"id": "start", "type": "start", "params": {"fields": ["ticket_id"]}},
            {"id": "echo", "type": "template", "params": {"template": "ticket:${start.ticket_id}"}},
            {"id": "end", "type": "end", "params": {"outputs": {"result": "${echo.text}"}}},
        ],
        "edges": [{"from": "start", "to": "echo"}, {"from": "echo", "to": "end"}],
    }


async def _service_token(client, admin_headers, scopes):
    import uuid

    r = await client.post(
        "/api/admin/service-tokens",
        headers=admin_headers,
        json={"name": f"wf-{uuid.uuid4().hex[:8]}", "scopes": scopes},
    )
    assert r.status_code == 201, r.text
    return r.json()["token"]


@pytest.mark.asyncio
async def test_webhook_trigger_token_runtime_service_token(
    client, publisher_headers, admin_headers
):
    name = "wh-demo"
    await _publish(client, publisher_headers, admin_headers, name, _webhook_workflow())

    # 服务令牌缺 runtime/admin scope → 403
    sync_token = await _service_token(client, admin_headers, ["sync"])
    r = await client.get(
        f"/api/runtime/workflows/{name}/trigger-token",
        headers={"Authorization": f"Bearer {sync_token}"},
    )
    assert r.status_code == 403

    # 服务令牌（runtime scope）可读取后端管理的随机令牌
    svc_token = await _service_token(client, admin_headers, ["runtime"])
    r = await client.get(
        f"/api/runtime/workflows/{name}/trigger-token",
        headers={"Authorization": f"Bearer {svc_token}"},
    )
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["type"] == "webhook"
    assert info["header"] == "X-Workflow-Token"
    assert info["path"] == f"/api/runtime/workflows/{name}/trigger"
    assert info["token"] and len(info["token"]) >= 32

    # 用拉取到的令牌触发成功
    r = await client.post(
        info["path"],
        headers={"X-Workflow-Token": info["token"]},
        json={"input": {"ticket_id": "215261"}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["outputs"]["end"]["result"] == "ticket:215261"

    # 工作流作者（普通用户）也可读取同一令牌
    r = await client.get(
        f"/api/runtime/workflows/{name}/trigger-token", headers=publisher_headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["token"] == info["token"]

    # 未登录 → 401
    r = await client.get(f"/api/runtime/workflows/{name}/trigger-token")
    assert r.status_code == 401
