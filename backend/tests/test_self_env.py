"""用户级连接器的平台托管 env：注入规则与「不算个人凭据」。

codegraph 这类连接器要回调市场，市场地址 + 调用者令牌必须由平台给，而不是让
用户在「我的密钥」里填。这里锁住两个方向：
- 注入：只有用户级 + 用户身份（非服务令牌）才注入令牌；
- 不注入时：`declared_env_keys` 也绝不能把这两个键当成个人凭据，否则用户级能力
  会在 `require_user_bound_env` 直接 403。
"""

from __future__ import annotations

from types import SimpleNamespace

from app.services.capability_secrets import declared_env_keys
from app.services.self_env import SELF_ENV_KEYS, is_reserved_env_key, self_env_overlay
from app.services.request_auth import set_request_auth


def _user(uid: str = "u1"):
    return SimpleNamespace(id=uid, username=uid)


def _mcp_cap(env: dict | None = None, required: list | None = None):
    schema = {"kind": "mcp"}
    if env is not None:
        schema["env"] = env
    if required is not None:
        schema["required_env"] = required
    return SimpleNamespace(name="codegraph", type="mcp", input_schema=schema, binding="user")


def test_reserved_keys_are_the_kernel_managed_pair():
    assert set(SELF_ENV_KEYS) == {"MARKET_URL", "MARKET_TOKEN"}
    assert is_reserved_env_key("market_token")
    assert not is_reserved_env_key("RAG_TOKEN")


def test_overlay_injects_url_and_caller_token(monkeypatch):
    set_request_auth("user-jwt", "jwt")
    try:
        env = self_env_overlay(_user())
    finally:
        set_request_auth(None, None)
    assert env["MARKET_URL"].startswith("http")
    assert env["MARKET_TOKEN"] == "user-jwt"


def test_overlay_skips_token_for_service_identity(monkeypatch):
    monkeypatch.setattr(
        "app.services.capability_secrets.is_service_identity", lambda _u: True
    )
    set_request_auth("service-token", "service_token")
    try:
        env = self_env_overlay(_user("svc"))
    finally:
        set_request_auth(None, None)
    assert "MARKET_URL" in env
    assert "MARKET_TOKEN" not in env, "服务身份不能把系统令牌交给连接器"


def test_overlay_without_bearer_still_gives_url():
    set_request_auth(None, None)
    env = self_env_overlay(_user())
    assert "MARKET_URL" in env
    assert "MARKET_TOKEN" not in env


def test_declared_env_keys_ignores_managed_keys():
    cap = _mcp_cap(env={"MARKET_URL": "${MARKET_URL}", "MARKET_TOKEN": "${MARKET_TOKEN}"})
    assert declared_env_keys(cap) == []


def test_declared_env_keys_keeps_real_credentials():
    cap = _mcp_cap(env={"MARKET_TOKEN": "${MARKET_TOKEN}", "GITLAB_TOKEN": "${GITLAB_TOKEN}"})
    assert declared_env_keys(cap) == ["GITLAB_TOKEN"]


def test_declared_env_keys_filters_from_input_schema_too():
    cap = _mcp_cap(required=["MARKET_URL", "MARKET_TOKEN", "JIRA_TOKEN"])
    assert declared_env_keys(cap) == ["JIRA_TOKEN"]
