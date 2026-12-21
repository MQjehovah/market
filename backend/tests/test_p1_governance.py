"""P1：自定义角色、软删/保留、密钥轮换、配额。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from cryptography.fernet import Fernet

from app.services import quota, roles, secret_vault


@pytest.fixture(autouse=True)
def _reset_quota():
    quota.reset_quota_for_tests()
    yield
    quota.reset_quota_for_tests()


@pytest.mark.asyncio
async def test_custom_role_crud_and_permission(client, admin_headers):
    r = await client.get("/api/admin/permissions", headers=admin_headers)
    assert r.status_code == 200, r.text
    keys = {i["key"] for i in r.json()["items"]}
    assert "capability.review" in keys
    assert "admin.audit.read" in keys

    r = await client.post(
        "/api/admin/roles",
        headers=admin_headers,
        json={
            "name": "auditor",
            "label": "审计员",
            "permissions": ["admin.audit.read", "admin.stats"],
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "auditor"
    assert "admin.audit.read" in body["permissions"]
    assert "*" not in body["permissions"]

    # 自定义角色不可授 *
    r = await client.post(
        "/api/admin/roles",
        headers=admin_headers,
        json={"name": "badstar", "permissions": ["*"]},
    )
    assert r.status_code == 422

    r = await client.get("/api/admin/roles", headers=admin_headers)
    assert r.status_code == 200
    names = {x["name"] for x in r.json()}
    assert "admin" in names and "user" in names and "auditor" in names

    assert roles.role_has_permission("auditor", "admin.audit.read")
    assert not roles.role_has_permission("auditor", "admin.users")
    assert roles.role_has_permission("admin", "admin.users")

    r = await client.delete("/api/admin/roles/auditor", headers=admin_headers)
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_soft_delete_capability_and_restore(client, admin_headers, publisher_headers):
    name = "p1-soft-del-skill"
    r = await client.post(
        "/api/publish/capabilities",
        headers=publisher_headers,
        json={
            "name": name,
            "type": "skill",
            "version": "1.0.0",
            "description": "soft",
        },
    )
    assert r.status_code == 201, r.text
    cap_id = r.json()["id"]

    r = await client.delete(f"/api/admin/capabilities/{cap_id}", headers=admin_headers)
    assert r.status_code == 200, r.text
    assert "回收站" in r.json()["message"]

    r = await client.get("/api/admin/capabilities", headers=admin_headers)
    assert r.status_code == 200
    assert all(c["id"] != cap_id for c in r.json())

    r = await client.get(
        "/api/admin/capabilities?include_deleted=true", headers=admin_headers
    )
    assert r.status_code == 200
    assert any(c["id"] == cap_id for c in r.json())

    r = await client.post(
        f"/api/admin/capabilities/{cap_id}/restore", headers=admin_headers
    )
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_retention_prune_endpoint(client, admin_headers):
    r = await client.post("/api/admin/retention/prune", headers=admin_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "pruned" in body
    assert "usage_events" in body["pruned"]


def test_vault_previous_key_rotation(monkeypatch):
    k1 = Fernet.generate_key().decode()
    k2 = Fernet.generate_key().decode()
    monkeypatch.setattr(
        "app.services.secret_vault.get_settings",
        lambda: type(
            "S",
            (),
            {
                "secret_vault_key": k1,
                "secret_vault_key_previous": "",
                "jwt_secret": "unused",
            },
        )(),
    )
    cipher = secret_vault.encrypt_value("rotate-me")
    # 轮换：新主密钥 + 旧密钥作 previous
    monkeypatch.setattr(
        "app.services.secret_vault.get_settings",
        lambda: type(
            "S",
            (),
            {
                "secret_vault_key": k2,
                "secret_vault_key_previous": k1,
                "jwt_secret": "unused",
            },
        )(),
    )
    assert secret_vault.decrypt_value(cipher) == "rotate-me"
    # 新写入用 k2，仅 previous 不够解新密文时仍应成功（主密钥可解）
    cipher2 = secret_vault.encrypt_value("new-plain")
    assert secret_vault.decrypt_value(cipher2) == "new-plain"


def test_secret_expired_flag():
    row = type(
        "R",
        (),
        {
            "expires_at": datetime.utcnow() - timedelta(hours=1),
            "ciphertext": "x",
            "key_name": "K",
            "scope": "",
            "label": "",
            "id": "1",
            "rotated_at": None,
            "updated_at": None,
            "created_at": None,
        },
    )()
    assert secret_vault.secret_is_expired(row) is True


def test_quota_qps_and_trial(monkeypatch):
    monkeypatch.setattr(
        "app.services.quota.get_settings",
        lambda: type(
            "S",
            (),
            {
                "quota_user_qps": 2,
                "quota_user_concurrent": 1,
                "quota_dept_concurrent": 0,
                "quota_trial_daily": 2,
            },
        )(),
    )
    monkeypatch.setattr("app.services.quota.get_redis", lambda: None)
    quota.check_user_qps("u1")
    quota.check_user_qps("u1")
    with pytest.raises(Exception) as e:
        quota.check_user_qps("u1")
    assert e.value.status_code == 429

    quota.check_trial_daily("u2")
    quota.check_trial_daily("u2")
    with pytest.raises(Exception) as e2:
        quota.check_trial_daily("u2")
    assert e2.value.status_code == 429

    with quota.acquire_concurrency(user_id="u3", department=""):
        with pytest.raises(Exception) as e3:
            with quota.acquire_concurrency(user_id="u3", department=""):
                pass
        assert e3.value.status_code == 429
