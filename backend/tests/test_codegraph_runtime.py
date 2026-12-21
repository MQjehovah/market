"""codegraph 市场侧 OBO 转发：fail-closed、信封透出、令牌不外泄。

这里测的是 `services/code_graph.call_code_tool` 的边界，不是 RAG 的查询逻辑
（那部分在 rag 的 `tests/test_codegraph_contract.py`）。重点四条：
1. 没有用户令牌 → 401 `unauthorized`，绝不回落到共享令牌；
2. 请求按工具的 path/query/body 分派，字段名与 RAG 契约一致；
3. RAG 的错误信封原样透出（Agent 只认一套结构）；
4. 上游 401 → 强换一次令牌重试；错误文案里不能出现令牌原文。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import code_graph, rag_auth


@pytest.fixture(autouse=True)
def _noop_audit(monkeypatch):
    calls: list[dict] = []

    async def _audit(**kw):
        calls.append(kw)
        return "audit-id"

    monkeypatch.setattr("app.services.obo_audit.record_obo_call", _audit)
    yield calls


def _token(tok: str = "gw-tok", source: str = "request_exchange"):
    return rag_auth.RagTokenResult(tok, None, source)


class _Resp:
    def __init__(self, status_code: int = 200, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = "" if payload is None else str(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _Client:
    """记录所有请求；按脚本返回响应。"""

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.requests: list[dict] = []

    def __call__(self, *a, **k):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def request(self, method, url, params=None, json=None, headers=None):
        self.requests.append(
            {"method": method, "url": url, "params": params, "json": json, "headers": headers}
        )
        return self.scripts.pop(0)


@pytest.mark.asyncio
async def test_not_configured_returns_503(monkeypatch):
    monkeypatch.delenv("MARKET_RAG_URL", raising=False)
    out = await code_graph.call_code_tool(SimpleNamespace(id="u1"), "repos")
    assert out.status_code == 503
    assert out.body["ok"] is False
    assert out.body["error_code"] == "not_configured"


@pytest.mark.asyncio
async def test_missing_user_token_fails_closed(monkeypatch):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    monkeypatch.setattr(
        rag_auth, "resolve_rag_user_token", lambda *_a, **_k: rag_auth.RagTokenResult(
            None, rag_auth.USER_TOKEN_HINT, "none"
        )
    )
    out = await code_graph.call_code_tool(SimpleNamespace(id="u1"), "search", params={"query": "x"})
    assert out.status_code == 401
    assert out.body["error_code"] == "unauthorized"
    assert out.body["items"] == []
    # 没发出任何上游请求
    assert "SERVER" not in out.body.get("message", "")


@pytest.mark.asyncio
async def test_search_posts_body_with_act_as(monkeypatch):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    monkeypatch.setattr(rag_auth, "resolve_rag_user_token", lambda *_a, **_k: _token())
    client = _Client([_Resp(200, {"ok": True, "items": [{"name": "f"}], "truncated": False})])
    monkeypatch.setattr(code_graph.httpx, "AsyncClient", lambda *a, **k: client)

    out = await code_graph.call_code_tool(
        SimpleNamespace(id="u1"),
        "search",
        params={"query": "Login", "repo": "r1", "limit": 5, "ignored": "drop-me"},
        act_as="codegraph-mcp:search",
    )

    assert out.status_code == 200
    assert out.body["ok"] is True
    assert out.body["items"][0]["name"] == "f"
    req = client.requests[0]
    assert req["method"] == "POST"
    assert req["url"] == "http://rag.test/api/code/tools/search"
    assert req["json"] == {"query": "Login", "repo": "r1", "limit": 5}  # 未声明字段被丢弃
    assert req["headers"]["Authorization"] == "Bearer gw-tok"
    assert req["headers"]["X-Act-As"] == "codegraph-mcp:search"


@pytest.mark.asyncio
async def test_repo_status_uses_path_and_drops_empty_params(monkeypatch):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    monkeypatch.setattr(rag_auth, "resolve_rag_user_token", lambda *_a, **_k: _token())
    client = _Client([_Resp(200, {"ok": True, "repo": {"id": "r1"}})])
    monkeypatch.setattr(code_graph.httpx, "AsyncClient", lambda *a, **k: client)

    await code_graph.call_code_tool(SimpleNamespace(id="u1"), "repo_status", params={"repo_id": "r1"})
    req = client.requests[0]
    assert req["url"] == "http://rag.test/api/code/tools/repos/r1"
    assert req["params"] is None  # repo="" 之类空值不发下去


@pytest.mark.asyncio
async def test_upstream_error_envelope_is_passed_through(monkeypatch):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    monkeypatch.setattr(rag_auth, "resolve_rag_user_token", lambda *_a, **_k: _token())
    client = _Client(
        [
            _Resp(
                404,
                {
                    "ok": False,
                    "error_code": "repo_not_found",
                    "message": "仓库不存在或不可见",
                    "items": [],
                    "truncated": False,
                },
            )
        ]
    )
    monkeypatch.setattr(code_graph.httpx, "AsyncClient", lambda *a, **k: client)

    out = await code_graph.call_code_tool(SimpleNamespace(id="u1"), "repos")
    # 只换了状态码，信封一字不改
    assert out.status_code == 404
    assert out.body["error_code"] == "repo_not_found"


@pytest.mark.asyncio
async def test_upstream_401_forces_one_retry(monkeypatch):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    seen: list[bool] = []

    def _resolve(_u, force: bool = False):
        seen.append(force)
        return _token("tok-new" if force else "tok-old", "hosted_id" if force else "request_exchange")

    monkeypatch.setattr(rag_auth, "resolve_rag_user_token", _resolve)
    client = _Client(
        [
            _Resp(401, {"ok": False, "error_code": "unauthorized", "message": "expired"}),
            _Resp(200, {"ok": True, "items": []}),
        ]
    )
    monkeypatch.setattr(code_graph.httpx, "AsyncClient", lambda *a, **k: client)

    out = await code_graph.call_code_tool(SimpleNamespace(id="u1"), "repos")
    assert out.status_code == 200
    assert seen == [False, True]
    assert client.requests[1]["headers"]["Authorization"] == "Bearer tok-new"


@pytest.mark.asyncio
async def test_token_is_redacted_from_error_message(monkeypatch):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    monkeypatch.setattr(rag_auth, "resolve_rag_user_token", lambda *_a, **_k: _token("secret-token-123"))
    client = _Client([_Resp(500, None)])
    client.scripts[0].text = "boom secret-token-123 leaked"
    monkeypatch.setattr(code_graph.httpx, "AsyncClient", lambda *a, **k: client)

    out = await code_graph.call_code_tool(SimpleNamespace(id="u1"), "repos")
    assert out.status_code == 502
    assert "secret-token-123" not in out.body["message"]
    assert "***" in out.body["message"]


@pytest.mark.asyncio
async def test_unknown_tool_is_404_without_calling_upstream(monkeypatch):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    out = await code_graph.call_code_tool(SimpleNamespace(id="u1"), "nope")
    assert out.status_code == 404
    assert out.body["error_code"] == "unknown_tool"


@pytest.mark.asyncio
async def test_runtime_route_requires_auth(client):
    r = await client.get("/api/runtime/code/repos")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_runtime_route_not_configured_returns_envelope(client, user_headers, monkeypatch):
    monkeypatch.delenv("MARKET_RAG_URL", raising=False)
    r = await client.get("/api/runtime/code/repos", headers=user_headers)
    assert r.status_code == 503
    body = r.json()
    assert body["ok"] is False
    assert body["error_code"] == "not_configured"
    assert body["items"] == []


@pytest.mark.asyncio
async def test_runtime_route_forwards_act_as(client, user_headers, monkeypatch):
    """/api/runtime/code/* 把调用方的 X-Act-As 原样带到 RAG（审计用）。"""
    from app.services import code_graph as cg

    captured: dict = {}

    async def _fake(user, tool, *, params=None, act_as="", conversation_id="", execution_id=""):
        captured.update(tool=tool, params=params, act_as=act_as)
        return cg.CodeToolResult(200, {"ok": True, "items": [], "truncated": False})

    monkeypatch.setattr("app.routers.code_graph.call_code_tool", _fake)
    r = await client.get(
        "/api/runtime/code/symbol?name=login&limit=3",
        headers={**user_headers, "X-Act-As": "codegraph-mcp:symbol"},
    )
    assert r.status_code == 200
    assert captured["tool"] == "symbol"
    assert captured["params"]["name"] == "login"
    assert captured["params"]["limit"] == 3
    assert captured["act_as"] == "codegraph-mcp:symbol"


@pytest.mark.asyncio
async def test_audit_written_with_rag_target(monkeypatch, _noop_audit):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    monkeypatch.setattr(rag_auth, "resolve_rag_user_token", lambda *_a, **_k: _token())
    client = _Client([_Resp(200, {"ok": True, "items": [1, 2]})])
    monkeypatch.setattr(code_graph.httpx, "AsyncClient", lambda *a, **k: client)

    await code_graph.call_code_tool(SimpleNamespace(id="u1"), "symbol", params={"name": "f"})
    assert _noop_audit, "每次调用都应写一条 OBO 审计"
    row = _noop_audit[-1]
    assert row["target"] == "rag:/api/code/tools/symbol"
    assert row["hit_count"] == 2
    assert row["ok"] is True
