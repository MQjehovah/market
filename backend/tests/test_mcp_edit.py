"""MCP 在线编辑：读取 connection、保存新版本草稿、附属文件保留。"""

import io
import json
import zipfile

import pytest


def _mcp_zip(name: str, *, with_server: bool = False) -> bytes:
    files = {
        "mcp.json": json.dumps(
            {"name": name, "description": "测试 MCP", "version": "1.0.0", "category": "MCP"}
        ).encode("utf-8"),
        "connection.json": json.dumps(
            {
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "demo-mcp"],
                "env": {"API_KEY": ""},
            }
        ).encode("utf-8"),
        "tools.json": json.dumps([{"name": "ping", "description": "ping"}]).encode("utf-8"),
        "security.json": json.dumps({"allow": ["ping"]}).encode("utf-8"),
    }
    if with_server:
        files["implementation/server.py"] = b"print('old-server')\n"
        files["implementation/helpers.py"] = b"X = 1\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for fn, data in files.items():
            zf.writestr(fn, data)
    return buf.getvalue()


async def _publish_mcp(
    client, publisher_headers, admin_headers, name: str, *, with_server: bool = False
) -> str:
    r = await client.post(
        "/api/publish/capabilities",
        headers=publisher_headers,
        json={
            "name": name,
            "description": "测试 MCP",
            "type": "mcp",
            "version": "1.0.0",
            "category": "MCP",
            "tags": ["测试"],
            "visibility": "internal",
        },
    )
    assert r.status_code == 201, r.text
    cap_id = r.json()["id"]
    r = await client.post(
        f"/api/publish/capabilities/{cap_id}/artifact",
        headers=publisher_headers,
        files={"file": ("mcp.zip", _mcp_zip(name, with_server=with_server), "application/zip")},
    )
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/publish/capabilities/{cap_id}/submit", headers=publisher_headers)
    assert r.status_code == 200
    r = await client.post(
        f"/api/admin/capabilities/{cap_id}/review",
        headers=admin_headers,
        json={"action": "approve", "comment": "ok"},
    )
    assert r.status_code == 200, r.text
    return cap_id


@pytest.mark.asyncio
async def test_mcp_edit_read_and_save_new_version(client, publisher_headers, admin_headers):
    name = "editable-mcp"
    await _publish_mcp(client, publisher_headers, admin_headers, name)

    r = await client.get(f"/api/mcp/{name}/edit", headers=publisher_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["capability"]["version"] == "1.0.0"
    assert body["connection"]["command"] == "npx"
    assert any(f["path"] == "security.json" for f in body["files"])
    assert body["implementations"]
    assert body["implementations"][0]["path"] == "implementation/server.py"

    r = await client.put(
        f"/api/mcp/{name}/edit",
        headers=publisher_headers,
        json={
            "connection": {
                "transport": "http",
                "url": "https://example.com/mcp",
                "headers": {"Authorization": "Bearer x"},
            },
            "description": "更新后的 MCP",
            "tags": ["测试", "在线编辑"],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["capability"]["version"] == "1.0.1"
    assert body["capability"]["status"] == "draft"
    assert body["connection"]["url"] == "https://example.com/mcp"
    assert body["capability"]["input_schema"]["transport"] == "http"
    assert any(f["path"] == "security.json" for f in body["files"])
    draft_id = body["capability"]["id"]

    r = await client.get(
        f"/api/publish/capabilities/{draft_id}/artifact/download",
        headers=publisher_headers,
    )
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        names = set(zf.namelist())
        assert "security.json" in names
        assert "tools.json" in names
        conn = json.loads(zf.read("connection.json").decode("utf-8"))
        assert conn["transport"] == "http"
        assert conn["url"] == "https://example.com/mcp"

    r = await client.post(f"/api/publish/capabilities/{draft_id}/submit", headers=publisher_headers)
    assert r.status_code == 200
    r = await client.post(
        f"/api/admin/capabilities/{draft_id}/review",
        headers=admin_headers,
        json={"action": "approve", "comment": "ok"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "published"


@pytest.mark.asyncio
async def test_mcp_edit_implementation_py(client, publisher_headers, admin_headers):
    name = "mcp-with-py"
    await _publish_mcp(client, publisher_headers, admin_headers, name, with_server=True)

    r = await client.get(f"/api/mcp/{name}/edit", headers=publisher_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    paths = {f["path"] for f in body["implementations"]}
    assert paths == {"implementation/server.py", "implementation/helpers.py"}
    assert "old-server" in body["implementations"][0]["content"]
    assert not any(f["path"].startswith("implementation/") for f in body["files"])

    r = await client.put(
        f"/api/mcp/{name}/edit",
        headers=publisher_headers,
        json={
            "connection": {
                "transport": "stdio",
                "command": "python",
                "args": ["server.py"],
            },
            "implementations": [
                {"path": "implementation/server.py", "content": "print('new-server')\n"},
                {"path": "implementation/utils.py", "content": "Y = 2\n"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["capability"]["version"] == "1.0.1"
    assert {f["path"] for f in body["implementations"]} == {
        "implementation/server.py",
        "implementation/utils.py",
    }
    draft_id = body["capability"]["id"]

    r = await client.get(
        f"/api/publish/capabilities/{draft_id}/artifact/download",
        headers=publisher_headers,
    )
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        names = set(zf.namelist())
        assert "implementation/server.py" in names
        assert "implementation/utils.py" in names
        assert "implementation/helpers.py" not in names
        assert zf.read("implementation/server.py").decode("utf-8") == "print('new-server')\n"
        assert "security.json" in names


@pytest.mark.asyncio
async def test_mcp_edit_requires_owner(client, publisher_headers, admin_headers, user_headers):
    name = "owner-mcp"
    await _publish_mcp(client, publisher_headers, admin_headers, name)

    r = await client.put(
        f"/api/mcp/{name}/edit",
        headers=user_headers,
        json={"connection": {"transport": "stdio", "command": "echo"}},
    )
    assert r.status_code == 403


def _zip_placeholder() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "server.json",
            json.dumps(
                {
                    "name": "local.placeholder-mcp",
                    "title": "占位连接器",
                    "version": "0.1.0",
                    "remotes": [{"type": "streamable-http", "url": "https://example.invalid/mcp"}],
                },
                ensure_ascii=False,
            ),
        )
    return buf.getvalue()


@pytest.mark.asyncio
async def test_mcp_placeholder_url_blocks_submit_and_approve(client, publisher_headers, admin_headers):
    """模板里的 example.invalid 可以保存，不能提交，也不能被勾选后上架。"""
    r = await client.post(
        "/api/publish/capabilities",
        headers=publisher_headers,
        json={
            "name": "placeholder-mcp",
            "description": "示例地址",
            "type": "mcp",
            "version": "0.1.0",
            "category": "MCP",
            "tags": [],
            "visibility": "internal",
        },
    )
    assert r.status_code == 201, r.text
    cap_id = r.json()["id"]
    pkg = _zip_placeholder()
    r = await client.post(
        f"/api/publish/capabilities/{cap_id}/artifact",
        headers=publisher_headers,
        files={"file": ("mcp.zip", pkg, "application/zip")},
    )
    assert r.status_code == 200, r.text
    report = r.json()["validation_report"]
    assert report["ok"] is True
    assert any("example.invalid" in w for w in report["warnings"])
    r = await client.post(f"/api/publish/capabilities/{cap_id}/submit", headers=publisher_headers)
    assert r.status_code == 422
    assert "example.invalid" in r.json()["detail"]
    r = await client.post(
        f"/api/admin/capabilities/{cap_id}/review",
        headers=admin_headers,
        json={"action": "approve", "comment": "ok"},
    )
    assert r.status_code == 422
    assert "example.invalid" in r.json()["detail"]
