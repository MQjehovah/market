"""IM 通道适配：webhook 验收/签名/幂等、提示词组装、分片回写与 A2A 执行流程。"""

import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.database import SessionLocal
from app.models import User
from app.routers.im_channel import reset_idempotency, verify_im_signature
from app.services import im_channel
from app.services.im_channel import (
    EMPTY_REPLY_TEXT,
    FALLBACK_ERROR_TEXT,
    ImChannelTarget,
    ImEnvelope,
    build_prompt,
    split_text,
)
from app.services.service_tokens import create_service_token
from test_workflow import _agent_zip, _publish_capability

BOT_ID = "bot-user-1"
CONVERSATION_ID = "conv-1"


def _payload(**overrides):
    data = {
        "channel": "im",
        "event": "mention",
        "text": "审计自查 项目X",
        "context": [
            {
                "role": "user",
                "name": "张三",
                "content": "昨天讨论了需求评审记录",
                "timestamp": "2026-12-19T10:00:00+08:00",
            }
        ],
        "identity": {"userId": "u-1", "name": "张三"},
        "reply": {
            "mode": "callback",
            "url": "https://im.test/api/inbound/messages",
            "method": "POST",
            "headers": {"Authorization": "Bearer imcb_x"},
            "bodyTemplate": {
                "target": {"conversationId": CONVERSATION_ID},
                "senderBotId": BOT_ID,
                "type": "text",
                "text": "{{answer}}",
            },
        },
        "metadata": {
            "botId": BOT_ID,
            "botName": "研发审计助手",
            "conversationType": "group",
            "conversationName": "研发治理群",
            "messageId": "msg-1",
            "messageSeq": 10,
        },
    }
    data.update(overrides)
    return data


def _signed(payload, secret: str, ts: int | None = None):
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    timestamp = str(int(time.time()) if ts is None else ts)
    sig = (
        "sha256="
        + hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
    )
    headers = {
        "content-type": "application/json",
        "x-im-timestamp": timestamp,
        "x-im-signature": sig,
        "idempotency-key": "msg-1:bot-1",
    }
    return raw, headers


def _configure(monkeypatch, **overrides):
    settings = get_settings()
    base = {
        "im_channel_enabled": True,
        "im_base_url": "http://im.test",
        "im_app_key": "im_test_key",
        "im_channel_service_token": "",
        "im_channel_bot_id": BOT_ID,
        "im_channel_agent": "研发审计助手",
        "im_channel_webhook_secret": "whsec-test",
        "im_channel_timeout": 30,
        "im_channel_max_concurrency": 2,
        "im_channel_reply_max_chars": 3500,
    }
    base.update(overrides)
    for key, value in base.items():
        monkeypatch.setattr(settings, key, value)
    return settings


def test_verify_im_signature_rejects_tamper_and_expired():
    body = b'{"text":"hi"}'
    ts = int(time.time())
    sig = (
        "sha256="
        + hmac.new(b"secret", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    )
    assert verify_im_signature("secret", str(ts), sig, body) is True
    assert verify_im_signature("secret", str(ts), sig, b'{"text":"hack"}') is False
    assert verify_im_signature("secret", str(ts - 301), sig, body) is False


@pytest.mark.asyncio
async def test_im_webhook_validates_config_signature_bot_and_idempotency(client, monkeypatch):
    reset_idempotency()
    settings = _configure(monkeypatch, im_channel_enabled=False)
    payload = _payload()
    raw, headers = _signed(payload, "whsec-test")
    r = await client.post("/api/channels/im/webhook", content=raw, headers=headers)
    assert r.status_code == 503

    _configure(monkeypatch, im_channel_webhook_secret="whsec-test")
    calls = []
    monkeypatch.setattr(im_channel, "schedule", lambda env, target: calls.append((env, target)))

    # 签名错误 401
    bad_raw, bad_headers = _signed(payload, "wrong-secret")
    r = await client.post("/api/channels/im/webhook", content=bad_raw, headers=bad_headers)
    assert r.status_code == 401

    # 非配置机器人 403
    other = _payload()
    other["metadata"]["botId"] = "other-bot"
    other["reply"]["bodyTemplate"]["senderBotId"] = "other-bot"
    other_raw, other_headers = _signed(other, "whsec-test")
    r = await client.post("/api/channels/im/webhook", content=other_raw, headers=other_headers)
    assert r.status_code == 403

    # 空文本 400
    empty = _payload(text="   ")
    empty_raw, empty_headers = _signed(empty, "whsec-test")
    r = await client.post("/api/channels/im/webhook", content=empty_raw, headers=empty_headers)
    assert r.status_code == 400

    # 正常受理 202，只调度一次
    r = await client.post("/api/channels/im/webhook", content=raw, headers=headers)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["accepted"] is True
    assert len(calls) == 1
    env, target = calls[0]
    assert env.text == "审计自查 项目X"
    assert target.agent == "研发审计助手"
    assert target.bot_user_id == BOT_ID

    # 同一 Idempotency-Key 重放返回 200 duplicate，不重复调度
    replay = await client.post("/api/channels/im/webhook", content=raw, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    assert replay.json()["taskId"] == body["taskId"]
    assert len(calls) == 1
    assert settings.im_channel_enabled is True


@pytest.mark.asyncio
async def test_im_webhook_schedules_background_task(client, monkeypatch):
    reset_idempotency()
    _configure(monkeypatch)
    seen = []

    async def fake_dispatch(envelope, target):
        seen.append((envelope, target))

    monkeypatch.setattr(im_channel, "_dispatch", fake_dispatch)
    payload = _payload()
    raw, headers = _signed(payload, "whsec-test")
    r = await client.post("/api/channels/im/webhook", content=raw, headers=headers)
    assert r.status_code == 202
    await im_channel.wait_for_idle()
    assert len(seen) == 1
    assert seen[0][0].conversation_id() == CONVERSATION_ID


def test_im_prompt_and_split_text():
    envelope = ImEnvelope.model_validate(_payload())
    prompt = build_prompt(envelope, CONVERSATION_ID)
    assert f"conversationId: {CONVERSATION_ID}" in prompt
    assert "研发治理群" in prompt
    assert "[张三 2026-12-19 10:00] 昨天讨论了需求评审记录" in prompt
    assert "现在 张三 问：审计自查 项目X" in prompt

    long_text = "\n".join(f"第{i}行：研发过程审计证据说明" for i in range(1, 30))
    chunks = split_text(long_text, 60)
    assert len(chunks) > 1
    assert all(len(chunk) <= 60 for chunk in chunks)
    assert "".join(chunks).replace("\n", "") == long_text.replace("\n", "")
    assert split_text("   ", 100) == [EMPTY_REPLY_TEXT]


@pytest.mark.asyncio
async def test_send_im_text_uses_bot_app_key_and_chunks(monkeypatch):
    _configure(monkeypatch, im_channel_reply_max_chars=50)
    sent = []

    class FakeResponse:
        status_code = 200
        text = "ok"

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            sent.append((url, headers, json))
            return FakeResponse()

    monkeypatch.setattr(im_channel.httpx, "AsyncClient", FakeClient)
    text = "\n".join(f"第{i}条审计发现说明" for i in range(1, 20))
    ok = await im_channel.send_im_text(CONVERSATION_ID, BOT_ID, text)
    assert ok is True
    assert len(sent) > 1
    for url, headers, body in sent:
        assert url == "http://im.test/api/inbound/messages"
        assert headers["Authorization"] == "Bearer im_test_key"
        assert body["target"] == {"conversationId": CONVERSATION_ID}
        assert body["senderBotId"] == BOT_ID
        assert body["type"] == "text"
        assert len(body["text"]) <= 50


@pytest.mark.asyncio
async def test_process_envelope_runs_agent_and_sends_reply(
    client, publisher_headers, admin_headers, monkeypatch
):
    agent_name = "测试审计助手"
    await _publish_capability(
        client, publisher_headers, admin_headers, agent_name, "agent", _agent_zip(agent_name)
    )
    async with SessionLocal() as db:
        admin = await db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        _, raw_token = await create_service_token(
            db, admin=admin, name="im-channel-test", scopes=["runtime"], user_id=admin.id
        )
    _configure(
        monkeypatch,
        im_channel_agent=agent_name,
        im_channel_service_token=raw_token,
    )

    captured = {}

    async def fake_send_task(
        db, user, agent, *, client_task_id, message, metadata=None, extra_deps=None
    ):
        captured.update(
            agent=agent.name,
            client_task_id=client_task_id,
            text=im_channel.extract_text(message),
            metadata=metadata or {},
        )
        return SimpleNamespace(
            id="task-1",
            state="completed",
            output_message={
                "role": "agent",
                "parts": [{"type": "text", "text": "审计结论：需求评审记录已找到"}],
            },
        )

    monkeypatch.setattr(im_channel, "send_task", fake_send_task)
    replies = []

    async def fake_sender(conversation_id, bot_id, text):
        replies.append((conversation_id, bot_id, text))

    envelope = ImEnvelope.model_validate(_payload())
    await im_channel.process_envelope(
        envelope,
        ImChannelTarget(agent=agent_name, bot_user_id=BOT_ID),
        sender=fake_sender,
    )
    assert captured["agent"] == agent_name
    assert captured["client_task_id"] == "im:msg-1"
    assert f"conversationId: {CONVERSATION_ID}" in captured["text"]
    assert "昨天讨论了需求评审记录" in captured["text"]
    assert captured["metadata"]["source"] == "im"
    assert captured["metadata"]["conversationId"] == CONVERSATION_ID
    assert replies == [(CONVERSATION_ID, BOT_ID, "审计结论：需求评审记录已找到")]


@pytest.mark.asyncio
async def test_process_envelope_failed_task_and_exception_use_short_error(
    client, publisher_headers, admin_headers, monkeypatch
):
    agent_name = "测试审计失败助手"
    await _publish_capability(
        client, publisher_headers, admin_headers, agent_name, "agent", _agent_zip(agent_name)
    )
    async with SessionLocal() as db:
        admin = await db.scalar(select(User).where(User.username == "admin"))
        _, raw_token = await create_service_token(
            db, admin=admin, name="im-channel-test-2", scopes=["runtime"], user_id=admin.id
        )
    _configure(monkeypatch, im_channel_agent=agent_name, im_channel_service_token=raw_token)
    replies = []

    async def fake_sender(conversation_id, bot_id, text):
        replies.append(text)

    async def failed_task(db, user, agent, **kwargs):
        return SimpleNamespace(
            id="task-2",
            state="failed",
            output_message={"role": "agent", "parts": [{"type": "text", "text": "内部堆栈"}]},
        )

    monkeypatch.setattr(im_channel, "send_task", failed_task)
    envelope = ImEnvelope.model_validate(_payload())
    target = ImChannelTarget(agent=agent_name, bot_user_id=BOT_ID)
    await im_channel.process_envelope(envelope, target, sender=fake_sender)
    assert replies[-1] == FALLBACK_ERROR_TEXT

    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(im_channel, "send_task", boom)
    await im_channel.process_envelope(envelope, target, sender=fake_sender)
    assert replies == [FALLBACK_ERROR_TEXT, FALLBACK_ERROR_TEXT]
