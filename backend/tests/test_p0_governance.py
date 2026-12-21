"""P0：Redis 治理回退 / healthz+metrics / 管理审计 / 生产 vault+egress。"""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app.services import admin_audit, gateway_governance, metrics, redis_store, secret_vault
from app.services.egress import egress_enforced


@pytest.fixture(autouse=True)
def _reset_governance():
    gateway_governance.reset_governance_for_tests()
    redis_store.reset_redis_for_tests()
    yield
    gateway_governance.reset_governance_for_tests()
    redis_store.reset_redis_for_tests()


def test_rate_limit_memory_fallback(monkeypatch):
    monkeypatch.setattr(
        "app.services.gateway_governance.get_settings",
        lambda: type("S", (), {"mcp_gateway_rate_limit_per_minute": 3})(),
    )
    monkeypatch.setattr("app.services.gateway_governance.get_redis", lambda: None)
    for _ in range(3):
        ok, _ = gateway_governance.check_rate_limit("u1")
        assert ok
    ok, reason = gateway_governance.check_rate_limit("u1")
    assert not ok
    assert "限流" in reason


def test_circuit_memory_fallback(monkeypatch):
    monkeypatch.setattr(
        "app.services.gateway_governance.get_settings",
        lambda: type(
            "S",
            (),
            {
                "mcp_gateway_circuit_fail_threshold": 2,
                "mcp_gateway_circuit_cooldown_seconds": 60,
            },
        )(),
    )
    monkeypatch.setattr("app.services.gateway_governance.get_redis", lambda: None)
    gateway_governance.record_failure("cap-a")
    ok, _ = gateway_governance.check_circuit("cap-a")
    assert ok
    gateway_governance.record_failure("cap-a")
    ok, reason = gateway_governance.check_circuit("cap-a")
    assert not ok
    assert "熔断" in reason
    gateway_governance.record_success("cap-a")
    ok, _ = gateway_governance.check_circuit("cap-a")
    assert ok


def test_secret_vault_blocks_jwt_fallback_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setattr(
        "app.services.secret_vault.get_settings",
        lambda: type(
            "S",
            (),
            {"secret_vault_key": "", "secret_vault_key_previous": "", "jwt_secret": "x" * 40},
        )(),
    )
    with pytest.raises(RuntimeError, match="SECRET_VAULT_KEY"):
        secret_vault.encrypt_value("x")
    monkeypatch.setenv("APP_ENV", "development")


def test_secret_vault_accepts_explicit_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(
        "app.services.secret_vault.get_settings",
        lambda: type(
            "S",
            (),
            {"secret_vault_key": key, "secret_vault_key_previous": "", "jwt_secret": "unused"},
        )(),
    )
    cipher = secret_vault.encrypt_value("hello")
    assert secret_vault.decrypt_value(cipher) == "hello"


def test_egress_production_default(monkeypatch):
    monkeypatch.delenv("MCP_EGRESS_ENFORCE", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    assert egress_enforced() is True
    monkeypatch.setenv("APP_ENV", "development")
    assert egress_enforced() is False


def test_admin_audit_safe_detail_redacts_secrets():
    detail = admin_audit._safe_detail(
        {"name": "ok", "api_token": "secret-token", "password": "p", "note": "x"}
    )
    assert detail["name"] == "ok"
    assert detail["api_token"] == "***"
    assert detail["password"] == "***"
    assert detail["note"] == "x"


@pytest.mark.asyncio
async def test_healthz_and_metrics_and_audit(client, admin_headers):
    r = await client.get("/healthz")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert "checks" in body
    assert body["checks"]["database"] == "ok"

    r = await client.get("/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers.get("content-type", "")

    # 触发一条管理写操作 → 审计
    r = await client.put(
        "/api/admin/runtime-settings",
        headers=admin_headers,
        json={"agent_max_iterations": 25},
    )
    assert r.status_code == 200, r.text

    r = await client.get("/api/admin/audit-logs?limit=20", headers=admin_headers)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] >= 1
    assert any(i["action"] == "runtime_settings.update" for i in data["items"])


def test_prometheus_render_or_fallback():
    body, ctype = metrics.render_metrics()
    assert isinstance(body, (bytes, bytearray))
    assert "text/plain" in ctype or "openmetrics" in ctype
