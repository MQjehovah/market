"""MCP 跨任务连接池：复用、并发去重、失效丢弃、关闭开关。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
import pytest

from app.services.mcp_pool import (
    MCPSessionPool,
    get_mcp_pool,
    make_pool_key,
    reset_mcp_pool_for_tests,
)


@pytest.fixture(autouse=True)
async def _isolated_pool(monkeypatch):
    monkeypatch.setenv("MCP_POOL_ENABLED", "1")
    monkeypatch.setenv("MCP_POOL_MAX_SIZE", "8")
    monkeypatch.setenv("MCP_POOL_IDLE_TTL", "60")
    reset_mcp_pool_for_tests()
    pool = get_mcp_pool()
    yield pool
    await pool.close_all()
    reset_mcp_pool_for_tests()


class _FakeCM:
    def __init__(self, session):
        self.session = session
        self.exited = False

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *a):
        self.exited = True


class _FakeSession:
    def __init__(self, tools=None):
        self._tools = tools or [SimpleNamespace(name="echo", description="d", input_schema={})]
        self.calls = 0

    async def list_tools(self):
        return SimpleNamespace(tools=self._tools)

    async def call_tool(self, name, args):
        self.calls += 1
        return SimpleNamespace(content=[SimpleNamespace(text=f"{name}:{args}")])


def test_make_pool_key_stable_and_owner_isolated():
    cfg = {"transport": "stdio", "command": "python", "args": ["a.py"], "env": {"K": "1"}}
    a = make_pool_key("dingtalk", cfg, owner_key="user:1")
    b = make_pool_key("dingtalk", cfg, owner_key="user:1")
    c = make_pool_key("dingtalk", cfg, owner_key="user:2")
    d = make_pool_key("dingtalk", {**cfg, "env": {"K": "2"}}, owner_key="user:1")
    assert a == b
    assert a != c
    assert a != d


@pytest.mark.asyncio
async def test_acquire_reuses_session(_isolated_pool):
    pool: MCPSessionPool = _isolated_pool
    opens = 0
    session = _FakeSession()
    cm = _FakeCM(session)

    async def factory():
        nonlocal opens
        opens += 1
        return session, cm, session._tools

    e1, created1 = await pool.acquire("k1", factory)
    e2, created2 = await pool.acquire("k1", factory)
    assert created1 is True
    assert created2 is False
    assert e1 is e2
    assert e1.refs == 2
    assert opens == 1

    await pool.release("k1")
    await pool.release("k1")
    assert e1.refs == 0
    assert cm.exited is False  # 仍在 TTL 内


@pytest.mark.asyncio
async def test_concurrent_acquire_dedupes_open(_isolated_pool):
    pool: MCPSessionPool = _isolated_pool
    opens = 0
    gate = asyncio.Event()
    session = _FakeSession()
    cm = _FakeCM(session)

    async def factory():
        nonlocal opens
        opens += 1
        await gate.wait()
        return session, cm, session._tools

    t1 = asyncio.create_task(pool.acquire("same", factory))
    # 等 opener 挂上 _opens
    for _ in range(50):
        if "same" in pool._opens:
            break
        await asyncio.sleep(0.01)
    t2 = asyncio.create_task(pool.acquire("same", factory))
    await asyncio.sleep(0.02)
    gate.set()
    (e1, c1), (e2, c2) = await asyncio.gather(t1, t2)
    assert opens == 1
    assert e1 is e2
    assert {c1, c2} == {True, False}
    assert e1.refs == 2
    await pool.release("same")
    await pool.release("same")


@pytest.mark.asyncio
async def test_discard_closes_immediately(_isolated_pool):
    pool: MCPSessionPool = _isolated_pool
    session = _FakeSession()
    cm = _FakeCM(session)

    async def factory():
        return session, cm, session._tools

    await pool.acquire("x", factory)
    await pool.discard("x")
    assert cm.exited is True
    assert pool.stats()["size"] == 0


@pytest.mark.asyncio
async def test_bridge_reuses_across_instances(monkeypatch, _isolated_pool):
    from app.services.mcp_bridge import MCPBridge

    opens = 0
    session = _FakeSession()
    cm = _FakeCM(session)

    class _Upstream:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            nonlocal opens
            opens += 1
            return session

        async def __aexit__(self, *a):
            cm.exited = True

    monkeypatch.setattr("app.services.mcp_bridge.connect_upstream", lambda *a, **k: _Upstream())
    monkeypatch.setattr("app.services.mcp_bridge._read_package", lambda _c: {
        "connection.json": b'{"transport":"stdio","command":"python","args":[]}'
    })

    cap = SimpleNamespace(artifacts=None)
    b1 = MCPBridge(owner_key="user:u1")
    r1 = await b1.connect_capability("demo", cap)
    assert r1["connected"] and r1.get("reused") is False
    await b1.close()

    b2 = MCPBridge(owner_key="user:u1")
    r2 = await b2.connect_capability("demo", cap)
    assert r2["connected"] and r2.get("reused") is True
    assert opens == 1
    text = await b2.call("mcp_demo_echo", {"q": 1})
    assert "echo" in text
    await b2.close()


@pytest.mark.asyncio
async def test_pool_disabled_does_not_reuse(monkeypatch):
    monkeypatch.setenv("MCP_POOL_ENABLED", "0")
    reset_mcp_pool_for_tests()
    from app.services.mcp_bridge import MCPBridge

    opens = 0
    session = _FakeSession()

    class _Upstream:
        async def __aenter__(self):
            nonlocal opens
            opens += 1
            return session

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr("app.services.mcp_bridge.connect_upstream", lambda *a, **k: _Upstream())
    monkeypatch.setattr("app.services.mcp_bridge._read_package", lambda _c: {
        "connection.json": b'{"transport":"stdio","command":"python","args":[]}'
    })
    cap = SimpleNamespace(artifacts=None)
    b1 = MCPBridge(owner_key="user:u1")
    await b1.connect_capability("demo", cap)
    await b1.close()
    b2 = MCPBridge(owner_key="user:u1")
    await b2.connect_capability("demo", cap)
    await b2.close()
    assert opens == 2
