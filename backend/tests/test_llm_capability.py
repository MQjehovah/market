"""LLM 能力类型、元数据校验、Gateway 统一调用、凭据选择与 usage 透传。"""

from __future__ import annotations

import io
import json
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import get_settings
from app.database import SessionLocal
from app.models import AgentRun, Capability, User
from app.services import agent_runner, workflows as wfmod
from app.services.agent_runtime import llm as llm_mod
from app.services.agent_runtime.llm import LLMCapabilityExecutor
from test_workflow import _publish_capability


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for fn, data in files.items():
            zf.writestr(fn, data)
    return buf.getvalue()


def _llm_zip(name: str, model: str = "deepseek-flash", **extra) -> bytes:
    meta = {
        "name": name,
        "description": "测试 LLM 能力",
        "version": "1.0.0",
        "model": model,
        "provider": "gateway",
        "context_window": 64000,
        "supports_tools": True,
        "supports_streaming": True,
        "tags": ["llm"],
        **extra,
    }
    return _zip({"llm.json": json.dumps(meta, ensure_ascii=False).encode("utf-8")})


@pytest.mark.asyncio
async def test_llm_package_template_validate_upload_publish(
    client, publisher_headers, admin_headers, monkeypatch
):
    async def _ok(model: str):
        return None

    monkeypatch.setattr(llm_mod, "validate_gateway_model", _ok)
    r = await client.get("/api/meta/package-templates/llm?name=my-llm")
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert "llm.json" in zf.namelist()
        meta = json.loads(zf.read("llm.json").decode("utf-8"))
        assert meta["model"] and meta["name"] == "my-llm"

    # 缺少 model 的包应 422
    bad_zip = _llm_zip("llm-bad", model="")
    r = await client.post(
        "/api/publish/capabilities",
        headers=publisher_headers,
        json={
            "name": "llm-bad",
            "description": "bad",
            "type": "llm",
            "version": "1.0.0",
            "category": "模型",
            "tags": [],
            "visibility": "internal",
        },
    )
    assert r.status_code == 201, r.text
    bad_id = r.json()["id"]
    r = await client.post(
        f"/api/publish/capabilities/{bad_id}/artifact",
        headers=publisher_headers,
        files={"file": ("bad.zip", bad_zip, "application/zip")},
    )
    assert r.status_code == 422, r.text

    # 声明 base_url 的包（绕过 Gateway）应 422
    direct_zip = _llm_zip("llm-direct", base_url="https://vendor.example/v1")
    r = await client.post(
        "/api/publish/capabilities",
        headers=publisher_headers,
        json={
            "name": "llm-direct",
            "description": "direct",
            "type": "llm",
            "version": "1.0.0",
            "category": "模型",
            "tags": [],
            "visibility": "internal",
        },
    )
    assert r.status_code == 201, r.text
    direct_id = r.json()["id"]
    r = await client.post(
        f"/api/publish/capabilities/{direct_id}/artifact",
        headers=publisher_headers,
        files={"file": ("direct.zip", direct_zip, "application/zip")},
    )
    assert r.status_code == 422, r.text

    # 正常 llm 包上传发布并保存元数据
    cap_id = await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        "llm-deepseek",
        "llm",
        _llm_zip("llm-deepseek", model="deepseek-flash"),
    )
    async with SessionLocal() as db:
        cap = await db.get(Capability, cap_id)
        assert cap is not None
        assert cap.type == "llm"
        assert cap.input_schema["model"] == "deepseek-flash", cap.input_schema
        assert cap.input_schema["context_window"] == 64000
        assert cap.executor == "llm"
        meta = llm_mod.load_llm_metadata(cap)
        assert meta["model"] == "deepseek-flash"
        assert meta["supports_tools"] is True


@pytest.mark.asyncio
async def test_gateway_model_catalog_validation(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "http://gw/v1")
    monkeypatch.setattr(settings, "llm_api_key", "sk-platform")

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"data": [{"id": "deepseek-flash"}, {"id": "qwen-max"}]}

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            assert url == "http://gw/v1/models"
            assert headers["Authorization"] == "Bearer sk-platform"
            return Resp()

    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", Client)
    assert await llm_mod.list_gateway_models() == ["deepseek-flash", "qwen-max"]
    await llm_mod.validate_gateway_model("deepseek-flash")
    with pytest.raises(HTTPException) as excinfo:
        await llm_mod.validate_gateway_model("not-in-catalog")
    assert excinfo.value.status_code == 422


@pytest.mark.asyncio
async def test_agent_edit_preserves_and_updates_runtime(
    client, publisher_headers, admin_headers
):
    name = "llm-edit-agent"
    pkg = _zip(
        {
            "plugin.json": json.dumps(
                {
                    "name": name,
                    "description": "edit runtime",
                    "version": "1.0.0",
                    "runtime": {
                        "loop": {"strategy": "react", "max_iterations": 5},
                        "model": {"capability": "", "temperature": 0.2},
                        "memory": {"enabled": True},
                    },
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            f"agents/{name}.md": (
                f"---\nname: {name}\ndescription: edit runtime\n---\n你是测试助手。"
            ).encode("utf-8"),
        }
    )
    await _publish_capability(
        client, publisher_headers, admin_headers, name, "agent", pkg
    )
    r = await client.get(f"/api/agents/{name}/edit", headers=publisher_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["runtime"]["model"]["temperature"] == 0.2
    assert body["runtime"]["memory"]["enabled"] is True

    r = await client.put(
        f"/api/agents/{name}/edit",
        headers=publisher_headers,
        json={
            "prompt": "新的提示词",
            "dependencies": [],
            "runtime": {
                "loop": {"strategy": "reflective", "max_iterations": 8},
                "model": {"capability": "llm-deepseek", "temperature": 0.4},
                "memory": {"enabled": True, "injection_limit": 12},
            },
        },
    )
    assert r.status_code == 200, r.text
    runtime = r.json()["runtime"]
    assert runtime["loop"]["strategy"] == "reflective"
    assert runtime["model"]["capability"] == "llm-deepseek"
    assert runtime["model"]["temperature"] == 0.4
    assert runtime["memory"]["injection_limit"] == 12

    # 不传 runtime 时保留已保存配置
    r = await client.put(
        f"/api/agents/{name}/edit",
        headers=publisher_headers,
        json={"prompt": "再改一次提示词", "dependencies": []},
    )
    assert r.status_code == 200, r.text
    assert r.json()["runtime"]["model"]["capability"] == "llm-deepseek"


def _llm_cap(model: str = "gateway-model-1") -> SimpleNamespace:
    return SimpleNamespace(
        id="llm-cap-1",
        name="llm-test",
        version="1.0.0",
        type="llm",
        description="test",
        status="published",
        input_schema={
            "kind": "llm",
            "model": model,
            "provider": "gateway",
            "context_window": 32000,
            "supports_tools": True,
            "supports_streaming": True,
        },
    )


@pytest.mark.asyncio
async def test_llm_executor_personal_and_service_credentials(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "http://platform/v1")
    monkeypatch.setattr(settings, "llm_api_key", "sk-platform")
    monkeypatch.setattr(settings, "llm_model", "platform-model")
    user = SimpleNamespace(id="u1", username="user", role="user")

    calls: dict = {}

    async def fake_chat(messages, tools, *, client=None):
        calls["endpoint"] = agent_runner._llm_endpoint()
        calls["options"] = dict(agent_runner._llm_options.get() or {})
        return {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda u: ("http://gw/v1", "sk-personal", "default-model"),
    )
    monkeypatch.setattr(llm_mod, "is_service_identity", lambda u: False)
    executor = LLMCapabilityExecutor(
        None, user, capability=_llm_cap(), temperature=0.3
    )
    message = await executor.chat([{"role": "user", "content": "hi"}])
    assert message["content"] == "ok"
    assert calls["endpoint"] == ("http://gw/v1", "sk-personal", "gateway-model-1")
    assert calls["options"]["temperature"] == 0.3
    meta = executor.consume_meta()
    assert meta["usage"] == "not_provided"
    assert meta["model_capability"] == "llm-test"
    assert meta["exit_model"] == "gateway-model-1"

    # 个人用户缺少个人 key：绑定 LLM 能力时必须失败，不得回退平台 key
    calls.clear()
    monkeypatch.setattr("app.services.router_key.personal_gateway_credentials", lambda u: None)
    executor2 = LLMCapabilityExecutor(None, user, capability=_llm_cap())
    with pytest.raises(HTTPException) as excinfo:
        await executor2.chat([{"role": "user", "content": "hi"}])
    assert excinfo.value.status_code == 503
    assert "个人 Gateway 密钥" in str(excinfo.value.detail)
    assert calls == {}

    # 服务身份使用平台 key
    monkeypatch.setattr(llm_mod, "is_service_identity", lambda u: True)
    executor3 = LLMCapabilityExecutor(None, user, capability=_llm_cap())
    await executor3.chat([{"role": "user", "content": "hi"}])
    assert calls["endpoint"] == (
        "http://platform/v1",
        "sk-platform",
        "gateway-model-1",
    )


@pytest.mark.asyncio
async def test_gateway_usage_and_request_id_passthrough(monkeypatch):
    class Resp:
        status_code = 200
        headers = {"x-request-id": "req-123"}
        text = ""

        def json(self):
            return {
                "model": "gateway-model-1",
                "choices": [{"message": {"role": "assistant", "content": "hi"}}],
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 7,
                    "total_tokens": 18,
                },
            }

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            assert json["model"] == "gateway-model-1"
            assert json["temperature"] == 0.5
            return Resp()

    monkeypatch.setattr(agent_runner.httpx, "AsyncClient", Client)
    user = SimpleNamespace(id="u1", username="user", role="user")
    executor = LLMCapabilityExecutor(
        None,
        user,
        capability=_llm_cap(),
        credentials=("http://gw/v1", "sk-test", "ignored"),
        temperature=0.5,
    )
    message = await executor.chat([{"role": "user", "content": "hi"}])
    assert message["content"] == "hi"
    meta = executor.consume_meta()
    assert meta["request_id"] == "req-123"
    assert meta["usage"] == {
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "total_tokens": 18,
    }
    assert meta["exit_model"] == "gateway-model-1"


@pytest.mark.asyncio
async def test_llm_executor_stream_usage(monkeypatch):
    lines = [
        'data: {"model":"gateway-model-1","choices":[{"delta":{"content":"你"}}]}',
        'data: {"choices":[{"delta":{"content":"好"}}],"usage":{"prompt_tokens":2,"completion_tokens":3,"total_tokens":5}}',
        "data: [DONE]",
        "",
    ]

    class Resp:
        status_code = 200
        headers = {"x-request-id": "req-stream"}

        async def aiter_lines(self):
            for line in lines:
                yield line

        async def aread(self):
            return b""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, *a, **k):
            return Resp()

    monkeypatch.setattr(agent_runner.httpx, "AsyncClient", Client)
    monkeypatch.setattr(agent_runner, "_llm_endpoint", lambda: ("http://gw/v1", "sk", "m"))
    events = []

    async def on_event(ev):
        events.append(ev)

    executor = LLMCapabilityExecutor(
        None,
        SimpleNamespace(id="u1"),
        capability=_llm_cap(),
        credentials=("http://gw/v1", "sk", "m"),
    )
    message = await executor.chat(
        [{"role": "user", "content": "hi"}],
        stream=True,
        on_event=on_event,
    )
    assert message["content"] == "你好"
    meta = executor.consume_meta()
    assert meta["request_id"] == "req-stream"
    assert meta["usage"]["total_tokens"] == 5
    assert any(e["type"] == "token" for e in events)


@pytest.mark.asyncio
async def test_agent_run_records_gateway_references_and_rejects_unjoined_llm(
    client, publisher_headers, admin_headers, user_headers, monkeypatch
):
    # 发布 llm 能力（绕过 Gateway 目录校验）
    async def _ok(model: str):
        return None

    monkeypatch.setattr(llm_mod, "validate_gateway_model", _ok)
    llm_id = await _publish_capability(
        client,
        publisher_headers,
        admin_headers,
        "llm-bound",
        "llm",
        _llm_zip("llm-bound", model="gateway-model-1"),
    )
    agent_name = "llm-bound-agent"
    agent_pkg = _zip(
        {
            "plugin.json": json.dumps(
                {
                    "name": agent_name,
                    "description": "绑定 LLM",
                    "version": "1.0.0",
                    "runtime": {
                        "model": {"capability": "llm-bound", "temperature": 0.1},
                        "context": {"max_tokens": 32000},
                    },
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            f"agents/{agent_name}.md": (
                f"---\nname: {agent_name}\ndescription: 绑定 LLM\n---\n你是测试助手。"
            ).encode("utf-8"),
        }
    )
    agent_id = await _publish_capability(
        client, publisher_headers, admin_headers, agent_name, "agent", agent_pkg
    )
    r = await client.post(
        "/api/my/capabilities", headers=user_headers, json={"capability_id": agent_id}
    )
    assert r.status_code == 201, r.text

    monkeypatch.setattr(agent_runner, "is_llm_configured", lambda: True)
    monkeypatch.setattr(
        "app.services.router_key.personal_gateway_credentials",
        lambda u: ("http://gw/v1", "sk-user", "default-model"),
    )
    monkeypatch.setattr(llm_mod, "is_service_identity", lambda u: False)
    seen: list = []

    async def fake_chat(messages, tools, *, client=None):
        seen.append(agent_runner._llm_endpoint())
        agent_runner._record_llm_meta(
            {
                "request_id": "req-run",
                "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
                "model": "gateway-model-1",
            }
        )
        return {"choices": [{"message": {"role": "assistant", "content": "完成"}}]}

    monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)

    r = await client.post(
        f"/api/runtime/agents/{agent_name}/conversations",
        headers=user_headers,
        json={"title": "", "channel": "web"},
    )
    assert r.status_code == 201, r.text
    conv_id = r.json()["id"]

    # 未加入 LLM 能力时运行应 403（访问控制复用能力权限）
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=user_headers,
        json={"message": "你好"},
    )
    assert r.status_code == 403, r.text

    # 加入 LLM 能力后可运行，runtime 记录 Gateway 引用
    r = await client.post(
        "/api/my/capabilities", headers=user_headers, json={"capability_id": llm_id}
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        f"/api/runtime/conversations/{conv_id}/messages",
        headers=user_headers,
        json={"message": "你好"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model_capability"] == "llm-bound"
    assert body["gateway_request_id"] == "req-run"
    assert body["gateway_usage"]["total_tokens"] == 7
    assert seen[0] == ("http://gw/v1", "sk-user", "gateway-model-1")
    async with SessionLocal() as db:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == body["run_id"]))
        assert run is not None
        assert run.state["gateway_request_id"] == "req-run"
        assert run.state["gateway_usage"]["prompt_tokens"] == 3


@pytest.mark.asyncio
async def test_workflow_llm_node_uses_personal_gateway_credentials(client, monkeypatch):
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.username == "user"))
        assert user is not None
        seen: dict = {}

        async def fake_chat(messages, tools, *, client=None):
            seen["endpoint"] = agent_runner._llm_endpoint()
            return {"choices": [{"message": {"role": "assistant", "content": "节点回答"}}]}

        monkeypatch.setattr(agent_runner, "_chat_completion", fake_chat)
        monkeypatch.setattr(
            "app.services.router_key.personal_gateway_credentials",
            lambda u: ("http://gw/v1", "sk-workflow", "default-model"),
        )
        monkeypatch.setattr(llm_mod, "is_service_identity", lambda u: False)
        text = await wfmod._llm_chat(
            {"system": "你是助手", "prompt": "问题", "temperature": 0.3},
            {"__runtime": {"db": db, "user": user}},
        )
        assert text == "节点回答"
        assert seen["endpoint"] == ("http://gw/v1", "sk-workflow", "default-model")
