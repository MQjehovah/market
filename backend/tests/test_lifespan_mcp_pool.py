import pytest

from app import main as main_mod
from app.services import mcp_pool


@pytest.mark.asyncio
async def test_lifespan_shutdown_closes_mcp_pool(monkeypatch):
    async def noop(*args, **kwargs):
        return None

    class DummySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def commit(self):
            return None

    closed = []

    class FakePool:
        async def close_all(self):
            closed.append(True)

    monkeypatch.setattr(main_mod, "init_db", noop)
    monkeypatch.setattr(main_mod, "SessionLocal", lambda: DummySession())
    monkeypatch.setattr(main_mod, "seed_if_empty", noop)
    monkeypatch.setattr(
        "app.dws.builtin.ensure_dingtalk_capabilities", noop
    )
    monkeypatch.setattr(
        "app.coding.builtin.ensure_coding_agent_capability", noop
    )
    monkeypatch.setattr(
        "app.services.workflow_triggers.start_scheduler", lambda: None
    )
    monkeypatch.setattr(
        "app.services.workflow_triggers.stop_scheduler", noop
    )
    monkeypatch.setattr(
        "app.services.triggers.start_trigger_scheduler", lambda: None
    )
    monkeypatch.setattr(
        "app.services.triggers.stop_trigger_scheduler", noop
    )
    monkeypatch.setattr(main_mod.gateway_registry, "shutdown", noop)
    monkeypatch.setattr(mcp_pool, "get_mcp_pool", lambda: FakePool())

    async with main_mod.lifespan(main_mod.app):
        pass

    assert closed == [True]
