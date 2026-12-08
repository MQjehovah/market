"""能力包 `packages/codegraph` 的完整性与打包契约。

包是被上传到市场的产物，不是后端源码：这里锁住三件容易悄悄坏掉的事：
1. MCP 工具名集合与内部映射一致（改了一边没改另一边）；
2. `connection.json` 是 stdio + 平台托管 env 占位符（不能写死地址/密钥）；
3. `--dump-tools` 能跑通（发布脚本靠它现算 tools.json）。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

PKG_DIR = Path(__file__).resolve().parents[2] / "packages" / "codegraph"
ENTRY = PKG_DIR / "implementation" / "codegraph_server.py"


@pytest.fixture(scope="module")
def server():
    spec = importlib.util.spec_from_file_location("codegraph_server_pkg", ENTRY)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_package_files_exist():
    for name in ("mcp.json", "connection.json", "README.md", "implementation/codegraph_server.py"):
        assert (PKG_DIR / name).is_file(), f"包缺少 {name}"


def test_connection_is_stdio_with_managed_env_placeholders():
    conn = json.loads((PKG_DIR / "connection.json").read_text(encoding="utf-8"))
    assert conn["transport"] == "stdio"
    assert conn["args"] == ["implementation/codegraph_server.py"]
    assert conn["command"] == "python"
    # 地址与令牌由内核/市场注入，包里只留占位符
    assert conn["env"] == {"MARKET_URL": "${MARKET_URL}", "MARKET_TOKEN": "${MARKET_TOKEN}"}


def test_mcp_json_has_market_metadata():
    meta = json.loads((PKG_DIR / "mcp.json").read_text(encoding="utf-8"))
    assert meta["name"] == "codegraph"
    assert meta["version"]
    assert meta["description"]


def test_tool_names_match_dispatch(server):
    declared = [tool["name"] for tool in server.TOOLS]
    mapped = [name for name, _args, _desc in server._TOOL_LIST]
    assert declared == mapped, "TOOLS 与 _TOOL_LIST 的工具名必须一一对应"
    # 每个声明的工具都必须有分派分支（否则运行时 500）
    for name in declared:
        try:
            if name == "code_list_repos":
                server._handle_tool(name, {})
            else:
                server._handle_tool(name, {})
        except ValueError as exc:
            assert "未知工具" not in str(exc), f"{name} 没有分派分支"
        except Exception:  # noqa: BLE001 — 真实调用会去 HTTP，这里只验证分派存在
            pass


def test_every_tool_is_read_only(server):
    for tool in server.TOOLS:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["destructiveHint"] is False


def test_dump_tools_runs_and_is_valid_json():
    out = subprocess.run(
        [sys.executable, str(ENTRY), "--dump-tools"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=True,
    ).stdout
    data = json.loads(out)
    assert [t["name"] for t in data["tools"]][:1] == ["code_list_repos"]
    assert len(data["tools"]) == 7


def test_tool_routes_point_at_market_runtime(server, monkeypatch):
    """连接器只认市场（不直连 RAG）：所有调用都落在 /api/runtime/code/*。"""
    seen: list[tuple[str, str]] = []

    def _fake_api(tool, method, path, **kwargs):
        seen.append((method, path))
        return {"ok": True}

    monkeypatch.setattr(server, "_api", _fake_api)
    server._handle_tool("code_list_repos", {})
    server._handle_tool("code_repo_status", {"repo": "r/1"})
    server._handle_tool("code_search", {"query": "q"})
    server._handle_tool("code_symbol", {"name": "f"})
    server._handle_tool("code_neighbors", {"symbol": "f"})
    server._handle_tool("code_impact", {"paths": "a.py"})
    server._handle_tool("code_context", {"symbols": ["f"]})

    assert seen == [
        ("GET", "/api/runtime/code/repos"),
        ("GET", "/api/runtime/code/repos/r%2F1"),  # repo id 里的 / 必须转义
        ("POST", "/api/runtime/code/search"),
        ("GET", "/api/runtime/code/symbol"),
        ("GET", "/api/runtime/code/neighbors"),
        ("GET", "/api/runtime/code/impact"),
        ("POST", "/api/runtime/code/context"),
    ]
