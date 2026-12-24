"""coding-runner：文件/编辑/补丁/搜索/诊断/Git/终端与路径安全。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import pytest

from app.coding_runner import executor as runner
from app.coding_runner.server import create_app


@pytest.mark.asyncio
async def test_coding_runner_file_edit_patch_search_and_diagnostics(tmp_path):
    root = tmp_path / "wsroot"
    ws = runner.ensure_workspace(root, "ws1")
    r = await runner.execute_tool_in_workspace(
        root, "ws1", "file", {"operation": "write", "path": "src/app.py", "content": "def main():\n    return 1\n"}
    )
    assert r["ok"] and r["bytes"] > 0
    r = await runner.execute_tool(
        ws, "ws1", "file", {"operation": "read", "path": "src/app.py"}
    )
    assert "1: def main():" in r["content"]
    r = await runner.execute_tool(
        ws,
        "ws1",
        "edit",
        {"path": "src/app.py", "old_string": "return 1", "new_string": "return 2"},
    )
    assert r["ok"] and r["changed"] is True
    assert "return 2" in (ws / "src/app.py").read_text(encoding="utf-8")
    # 多处匹配时 edit 应拒绝
    (ws / "dup.txt").write_text("x\nx\n", encoding="utf-8")
    with pytest.raises(ValueError):
        await runner.execute_tool(ws, "ws1", "edit", {"path": "dup.txt", "old_string": "x", "new_string": "y"})
    r = await runner.execute_tool(
        ws,
        "ws1",
        "edit",
        {"path": "dup.txt", "old_string": "x", "new_string": "y", "replace_all": True},
    )
    assert r["ok"]
    (ws / "patch.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    patch = "--- a/patch.txt\n+++ b/patch.txt\n@@ -1,3 +1,3 @@\n alpha\n-beta\n+BETA\n gamma\n"
    r = await runner.execute_tool(
        ws, "ws1", "patch", {"path": "patch.txt", "patch": patch}
    )
    assert r["ok"]
    assert "BETA" in (ws / "patch.txt").read_text(encoding="utf-8")
    r = await runner.execute_tool(ws, "ws1", "grep", {"pattern": "BETA", "path": "."})
    assert r["matches"] and r["matches"][0]["path"] == "patch.txt"
    r = await runner.execute_tool(ws, "ws1", "glob", {"pattern": "**/*.py"})
    assert "src/app.py" in r["files"]
    r = await runner.execute_tool(ws, "ws1", "repo_map", {"path": "."})
    assert any(s["name"] == "main" for s in r["symbols"])
    (ws / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    (ws / "bad.json").write_text("{bad json", encoding="utf-8")
    r = await runner.execute_tool(ws, "ws1", "code_diagnostics", {"path": "."})
    assert r["ok"] is False
    assert {i["file"] for i in r["issues"]} >= {"bad.py", "bad.json"}


@pytest.mark.asyncio
async def test_coding_runner_path_traversal_and_symlink_escape(tmp_path):
    root = tmp_path / "wsroot"
    ws = runner.ensure_workspace(root, "ws-safe")
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    for bad in ("../secret.txt", str(secret), "a/../../secret.txt", "C:/Windows/win.ini"):
        with pytest.raises(runner.PathViolation):
            await runner.execute_tool(
                ws, "ws-safe", "file", {"operation": "read", "path": bad}
            )
    # 写入越界同样拒绝
    with pytest.raises(runner.PathViolation):
        await runner.execute_tool(
            ws, "ws-safe", "file", {"operation": "write", "path": "../escape.txt", "content": "x"}
        )
    # symlink 逃逸
    link = ws / "leak"
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        link = None
    if link is not None:
        with pytest.raises(runner.PathViolation):
            await runner.execute_tool(ws, "ws-safe", "file", {"operation": "read", "path": "leak"})
    with pytest.raises(runner.PathViolation):
        runner.ensure_workspace(root, "../bad")
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.asyncio
async def test_coding_runner_terminal_timeout_and_truncation(tmp_path):
    root = tmp_path / "wsroot"
    ws = runner.ensure_workspace(root, "ws-term")
    r = await runner.execute_tool(
        ws,
        "ws-term",
        "terminal",
        {
            "command": f'"{sys.executable}" -c "import time; time.sleep(5)"',
            "timeout": 0.3,
        },
    )
    assert r["timed_out"] is True and r["ok"] is False
    r = await runner.execute_tool(
        ws,
        "ws-term",
        "terminal",
        {
            "command": f'"{sys.executable}" -c "print(\'x\'*50000)"',
            "timeout": 10,
        },
    )
    assert r["ok"]
    assert len(r["stdout"]) <= 20250 and "已截断" in r["stdout"]
    # 终端 cwd 不能越界
    with pytest.raises(runner.PathViolation):
        await runner.execute_tool(
            ws, "ws-term", "terminal", {"command": "echo hi", "cwd": ".."}
        )


@pytest.mark.asyncio
async def test_coding_runner_git_operations_and_clone_whitelist(tmp_path, monkeypatch):
    root = tmp_path / "wsroot"
    ws = runner.ensure_workspace(root, "ws-git")
    init = await runner.execute_tool(ws, "ws-git", "terminal", {"command": "git init"})
    assert init["ok"], init
    (ws / "a.txt").write_text("one\n", encoding="utf-8")
    r = await runner.execute_tool(ws, "ws-git", "git", {"operation": "status"})
    assert r["ok"]
    r = await runner.execute_tool(ws, "ws-git", "git", {"operation": "commit", "message": "init"})
    assert r["ok"], r
    r = await runner.execute_tool(ws, "ws-git", "git", {"operation": "log"})
    assert "init" in r["stdout"]
    # clone 主机白名单与协议校验
    r = await runner.execute_tool(
        ws, "ws-git", "git", {"operation": "clone", "repo_url": "https://evil.example/repo.git"}
    )
    assert r["ok"] is False and "白名单" in r["error"]
    r = await runner.execute_tool(
        ws, "ws-git", "git", {"operation": "clone", "repo_url": "file:///etc/passwd"}
    )
    assert r["ok"] is False and "http" in r["error"]

    # 凭据只在短期 env 中传入，且输出中被脱敏
    captured: dict = {}

    async def fake_run(argv, *, cwd, timeout, shell=False, env=None):
        captured["argv"] = argv
        captured["env"] = dict(env or {})
        return {
            "exit_code": 1,
            "stdout": "token=super-secret-token",
            "stderr": "fatal super-secret-token",
            "timed_out": False,
            "duration_ms": 1,
        }

    monkeypatch.setattr(runner, "_run_process", fake_run)
    r = await runner.execute_tool(
        ws,
        "ws-git",
        "git",
        {"operation": "clone", "repo_url": "https://github.com/demo/repo.git", "path": "clone"},
        credential="super-secret-token",
    )
    assert r["ok"] is False
    assert "super-secret-token" not in r["stdout"]
    assert "super-secret-token" not in r["stderr"]
    assert captured["env"]["GIT_CONFIG_VALUE_0"] == "Authorization: Bearer super-secret-token"
    assert "super-secret-token" not in " ".join(captured["argv"])


@pytest.mark.asyncio
async def test_coding_runner_http_server_auth_and_errors(tmp_path):
    app = create_app(tmp_path / "server-ws", token="runner-secret")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runner") as client:
        r = await client.get("/healthz")
        assert r.status_code == 200
        r = await client.post("/workspaces/ws1/ensure")
        assert r.status_code == 401
        headers = {"X-Runner-Token": "runner-secret"}
        r = await client.post("/workspaces/ws1/ensure", headers=headers)
        assert r.status_code == 200, r.text
        r = await client.post(
            "/workspaces/ws1/tools/file",
            headers=headers,
            json={"args": {"operation": "write", "path": "a.txt", "content": "hello"}},
        )
        assert r.status_code == 200, r.text
        r = await client.post(
            "/workspaces/ws1/tools/file",
            headers=headers,
            json={"args": {"operation": "read", "path": "../escape.txt"}},
        )
        assert r.status_code == 403, r.text
        r = await client.delete("/workspaces/ws1", headers=headers)
        assert r.status_code == 200
        assert not (tmp_path / "server-ws" / "ws1").exists()
    assert Path(tmp_path / "server-ws").exists()
