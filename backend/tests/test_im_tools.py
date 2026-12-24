"""IM 工作台工具代理：/api/runtime/im/* 接口与 OBO 服务测试。"""

from types import SimpleNamespace

import pytest

from app.services import im_tools


@pytest.mark.asyncio
async def test_runtime_im_routes_proxy_parameters(client, admin_headers, monkeypatch):
    calls = []

    async def fake_call(user, method, path, *, params=None):
        calls.append((method, path, params))
        if path.endswith("/calendar/events"):
            return 200, {"events": [{"id": "e1", "title": "周会"}]}
        if path.endswith("/drive/items"):
            return 200, {"parentId": params.get("parentId"), "items": []}
        return 200, {"meetings": [{"id": "m1", "title": "评审"}]}

    monkeypatch.setattr("app.routers.im_tools.call_im_tool", fake_call)

    r = await client.get(
        "/api/runtime/im/calendar/events?from=2026-12-24T00:00:00Z&to=2026-12-25T00:00:00Z",
        headers=admin_headers,
    )
    assert r.status_code == 200
    assert r.json()["events"][0]["title"] == "周会"

    r = await client.get("/api/runtime/im/drive/items?parentId=f1", headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["parentId"] == "f1"

    r = await client.get("/api/runtime/im/meetings?limit=10", headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["meetings"][0]["title"] == "评审"
    assert calls == [
        (
            "GET",
            "/api/workspace/calendar/events",
            {"from": "2026-12-24T00:00:00Z", "to": "2026-12-25T00:00:00Z"},
        ),
        ("GET", "/api/workspace/drive/items", {"parentId": "f1"}),
        ("GET", "/api/workspace/meetings", {"limit": 10}),
    ]


@pytest.mark.asyncio
async def test_call_im_tool_uses_obo_token_and_audits(client, monkeypatch):
    monkeypatch.setattr(
        im_tools,
        "resolve_im_user_token",
        lambda user, force=False: im_tools.ImTokenResult("im-user-token", None, "request_exchange"),
    )
    monkeypatch.setattr(im_tools, "im_base_url", lambda: "http://im.test")
    seen = {}

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"events": [{"id": "e1"}]}

    class FakeClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def request(self, method, url, params=None, headers=None):
            seen["method"] = method
            seen["url"] = url
            seen["params"] = params
            seen["headers"] = headers
            return FakeResponse()

    monkeypatch.setattr(im_tools.httpx, "AsyncClient", FakeClient)
    user = SimpleNamespace(id="u1", username="alice")
    status_code, body = await im_tools.call_im_tool(
        user, "GET", "/api/workspace/calendar/events", params={"from": "2026-12-24", "to": ""}
    )
    assert status_code == 200
    assert body["events"][0]["id"] == "e1"
    assert seen["url"] == "http://im.test/api/workspace/calendar/events"
    assert seen["params"] == {"from": "2026-12-24"}
    assert seen["headers"]["Authorization"] == "Bearer im-user-token"


@pytest.mark.asyncio
async def test_call_im_tool_fails_closed_without_token(client, monkeypatch):
    monkeypatch.setattr(
        im_tools,
        "resolve_im_user_token",
        lambda user, force=False: im_tools.ImTokenResult(None, im_tools.USER_TOKEN_HINT, "none"),
    )
    monkeypatch.setattr(im_tools, "im_base_url", lambda: "http://im.test")
    status_code, body = await im_tools.call_im_tool(
        SimpleNamespace(id="u1", username="alice"), "GET", "/api/workspace/meetings"
    )
    assert status_code == 403
    assert "统一登录" in body["error"]
