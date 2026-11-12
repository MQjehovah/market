"""Market→RAG 按用户身份检索：OBO / 托管 SSO，不再用共享 MARKET_RAG_TOKEN。"""

from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace

import pytest

from app.core import sso_auth
from app.services import rag_auth
from app.services.request_auth import set_request_auth
from app.services.secret_vault import encrypt_value


def _fake_jwt(*, aud: str = "market", exp_offset: int = 3600, sub: str = "u1") -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "sub": sub,
                    "aud": aud,
                    "exp": int(time.time()) + exp_offset,
                }
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"{header}.{payload}.sig"


@pytest.fixture(autouse=True)
def _clear_request_auth():
    set_request_auth(None, None)
    yield
    set_request_auth(None, None)


def test_resolve_rejects_service_identity(monkeypatch):
    user = SimpleNamespace(id="svc", role="admin")
    monkeypatch.setattr(
        "app.services.capability_secrets.is_service_identity", lambda _u: True
    )
    token, err = rag_auth.resolve_rag_user_token(user)
    assert token is None
    assert "服务身份" in (err or "")


def test_resolve_exchanges_sso_bearer(monkeypatch):
    user = SimpleNamespace(
        id="u1",
        sso_id_token_ciphertext="",
        sso_refresh_ciphertext="",
    )
    monkeypatch.setattr(
        "app.services.capability_secrets.is_service_identity", lambda _u: False
    )
    set_request_auth("sso-access-token", "sso")

    def _exchange(subject, audience, *, subject_token_type=None, **_kw):
        assert subject == "sso-access-token"
        assert audience == "gateway"
        assert subject_token_type == sso_auth.TOKEN_TYPE_ACCESS
        return "gateway-token"

    monkeypatch.setattr(sso_auth, "exchange_token", _exchange)
    token, err = rag_auth.resolve_rag_user_token(user)
    assert err is None
    assert token == "gateway-token"


def test_resolve_uses_hosted_id_token(monkeypatch):
    id_tok = _fake_jwt(aud="market")
    user = SimpleNamespace(
        id="u1",
        sso_id_token_ciphertext=encrypt_value(id_tok),
        sso_refresh_ciphertext="",
    )
    monkeypatch.setattr(
        "app.services.capability_secrets.is_service_identity", lambda _u: False
    )
    set_request_auth("local-jwt", "jwt")

    def _exchange(subject, audience, *, subject_token_type=None, **_kw):
        assert subject == id_tok
        assert audience == "gateway"
        assert subject_token_type == sso_auth.TOKEN_TYPE_ID
        return "gateway-from-id"

    monkeypatch.setattr(sso_auth, "exchange_token", _exchange)
    token, err = rag_auth.resolve_rag_user_token(user)
    assert err is None
    assert token == "gateway-from-id"


def test_resolve_fail_closed_without_tokens(monkeypatch):
    user = SimpleNamespace(
        id="u1",
        sso_id_token_ciphertext="",
        sso_refresh_ciphertext="",
    )
    monkeypatch.setattr(
        "app.services.capability_secrets.is_service_identity", lambda _u: False
    )
    set_request_auth("local-jwt", "jwt")
    token, err = rag_auth.resolve_rag_user_token(user)
    assert token is None
    assert err == rag_auth.USER_TOKEN_HINT


@pytest.mark.asyncio
async def test_call_rag_search_not_configured(monkeypatch):
    monkeypatch.delenv("MARKET_RAG_URL", raising=False)
    out = await rag_auth.call_rag_search(None, query="q")
    assert out["hits"] == []
    assert "未配置知识库" in out["note"]


@pytest.mark.asyncio
async def test_call_rag_search_posts_with_user_token(monkeypatch):
    monkeypatch.setenv("MARKET_RAG_URL", "http://rag.test")
    monkeypatch.setattr(
        rag_auth,
        "resolve_rag_user_token",
        lambda _u, force=False: ("gw-tok", None),
    )

    class _Resp:
        status_code = 200

        def json(self):
            return {"results": [{"title": "a", "content": "b"}]}

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            assert url == "http://rag.test/api/search"
            assert headers["Authorization"] == "Bearer gw-tok"
            assert json == {"query": "hello", "top_k": 3}
            return _Resp()

    monkeypatch.setattr("httpx.AsyncClient", _Client)
    out = await rag_auth.call_rag_search(SimpleNamespace(id="u"), query="hello", top_k=3)
    assert out["ok"] is True
    assert out["hits"][0]["title"] == "a"


@pytest.mark.asyncio
async def test_knowledge_retrieval_node_uses_rag_auth(monkeypatch):
    from app.services.workflows import _knowledge_retrieval

    async def _fake(user, *, query, top_k=5):
        assert user is not None and user.id == "u9"
        assert query == "q1"
        assert top_k == 2
        return {"hits": [{"title": "t"}], "query": query, "ok": True}

    monkeypatch.setattr("app.services.rag_auth.call_rag_search", _fake)
    user = SimpleNamespace(id="u9")
    out = await _knowledge_retrieval(
        {"query": "${input.query}", "top_k": 2},
        {"input": {"query": "q1"}},
        user,
    )
    assert out["hits"][0]["title"] == "t"


def test_shared_market_rag_token_ignored(monkeypatch):
    """即使环境里残留 MARKET_RAG_TOKEN，也不能当作鉴权捷径。"""
    monkeypatch.setenv("MARKET_RAG_TOKEN", "shared-super-token")
    user = SimpleNamespace(
        id="u1",
        sso_id_token_ciphertext="",
        sso_refresh_ciphertext="",
    )
    monkeypatch.setattr(
        "app.services.capability_secrets.is_service_identity", lambda _u: False
    )
    set_request_auth(None, None)
    token, err = rag_auth.resolve_rag_user_token(user)
    assert token is None
    assert err == rag_auth.USER_TOKEN_HINT
