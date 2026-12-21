"""IM 通道适配：接收 IM 机器人的通用信封，后台运行 Market A2A 专家并回写 IM。

与零号员工 Channel API 的差异：这里不运行通用根 Agent，而是直接按能力名运行
Market 上的指定专家（人设 + 内嵌技能 + MCP 依赖都在 Market 侧）；回复使用机器人
自己的 App Key（IM 回调令牌只有 60 秒，长任务不可靠）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.a2a.protocol import extract_text
from app.a2a.service import get_a2a_agents, send_task
from app.config import get_settings
from app.database import SessionLocal
from app.permissions import require_runtime_access
from app.services.service_tokens import resolve_service_token

logger = logging.getLogger("market.im_channel")

EMPTY_REPLY_TEXT = "我没能生成有效回答，请换个问法"
FALLBACK_ERROR_TEXT = "抱歉，本次处理失败，请稍后重试或联系管理员。"


class ImContextItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: str = ""
    name: str = ""
    content: str = ""
    timestamp: str = ""


class ImIdentity(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    user_id: str = Field(default="", alias="userId")
    name: str = ""


class ImQuotedMessage(BaseModel):
    """触发消息引用的原消息（IM 信封可选字段）。"""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    message_id: str = Field(default="", alias="messageId")
    seq: int = 0
    sender_name: str = Field(default="", alias="senderName")
    text: str = ""


class ImEnvelope(BaseModel):
    """IM 投递的通用通道信封（见 im/apps/server/src/chat/bots.ts）。"""

    model_config = ConfigDict(extra="allow")

    channel: str = ""
    event: str = ""
    text: str
    quoted: ImQuotedMessage | None = None
    context: list[ImContextItem] = Field(default_factory=list, max_length=100)
    identity: ImIdentity = Field(default_factory=ImIdentity)
    reply: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("text")
    @classmethod
    def _non_empty_text(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("text 不能为空")
        return text

    def bot_id(self) -> str:
        raw = self.metadata.get("botId")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
        template = self.reply.get("bodyTemplate") if isinstance(self.reply, dict) else None
        if isinstance(template, dict):
            raw = template.get("senderBotId")
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
        return ""

    def conversation_id(self) -> str:
        template = self.reply.get("bodyTemplate") if isinstance(self.reply, dict) else None
        if isinstance(template, dict):
            target = template.get("target")
            if isinstance(target, dict):
                raw = target.get("conversationId")
                if isinstance(raw, str) and raw.strip():
                    return raw.strip()
        raw = self.metadata.get("conversationId")
        return raw.strip() if isinstance(raw, str) else ""


@dataclass(frozen=True)
class ImChannelTarget:
    agent: str
    bot_user_id: str
    webhook_secret: str = ""
    app_key: str = ""


@dataclass(frozen=True)
class ImChannelBinding:
    bot_id: str
    agent: str
    app_key: str = ""
    webhook_secret: str = ""


def parse_im_channel_bindings(raw: str) -> list[ImChannelBinding]:
    """解析 IM_CHANNEL_BINDINGS：空串 -> []；非法 JSON/缺字段/重复 botId 抛 ValueError。"""
    text = (raw or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError("IM_CHANNEL_BINDINGS 不是合法 JSON") from exc
    if not isinstance(data, list):
        raise ValueError("IM_CHANNEL_BINDINGS 必须是 JSON 数组")
    bindings: list[ImChannelBinding] = []
    seen: set[str] = set()
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"IM_CHANNEL_BINDINGS[{index}] 必须是对象")
        bot_id = str(item.get("botId") or "").strip()
        agent = str(item.get("agent") or "").strip()
        if not bot_id or not agent:
            raise ValueError(f"IM_CHANNEL_BINDINGS[{index}] 缺少 botId 或 agent")
        if bot_id in seen:
            raise ValueError(f"IM_CHANNEL_BINDINGS 中 botId 重复：{bot_id}")
        seen.add(bot_id)
        bindings.append(
            ImChannelBinding(
                bot_id=bot_id,
                agent=agent,
                app_key=str(item.get("appKey") or "").strip(),
                webhook_secret=str(item.get("webhookSecret") or "").strip(),
            )
        )
    return bindings


def resolve_channel_target(envelope: ImEnvelope, settings: Any) -> ImChannelTarget | None:
    """按配置解析机器人绑定：bindings 非空时按 botId 匹配；否则走旧单机器人配置。"""
    bindings = parse_im_channel_bindings(getattr(settings, "im_channel_bindings", "") or "")
    global_secret = getattr(settings, "im_channel_webhook_secret", "") or ""
    global_app_key = getattr(settings, "im_app_key", "") or ""
    if bindings:
        bot_id = envelope.bot_id()
        for binding in bindings:
            if binding.bot_id == bot_id:
                return ImChannelTarget(
                    agent=binding.agent,
                    bot_user_id=binding.bot_id,
                    webhook_secret=binding.webhook_secret or global_secret,
                    app_key=binding.app_key or global_app_key,
                )
        return None
    legacy_bot = (getattr(settings, "im_channel_bot_id", "") or "").strip()
    legacy_agent = (getattr(settings, "im_channel_agent", "") or "").strip()
    if not legacy_bot or not legacy_agent or envelope.bot_id() != legacy_bot:
        return None
    return ImChannelTarget(
        agent=legacy_agent,
        bot_user_id=legacy_bot,
        webhook_secret=global_secret,
        app_key=global_app_key,
    )


# ---------------------------------------------------------------------- #
#  按提问人限流（进程内滑动窗口；生产单 worker）
# ---------------------------------------------------------------------- #

RATE_LIMITED_TEXT = "AI 助手请求过于频繁，请约 {seconds} 秒后再试。"
_user_rate_events: dict[str, deque[float]] = {}


def reset_user_rate_limit() -> None:
    _user_rate_events.clear()


def check_user_rate_limit(
    key: str,
    *,
    limit: int,
    window_seconds: float,
    now: float | None = None,
) -> tuple[bool, int]:
    """滑动窗口限流：返回 (是否允许, 建议等待秒数)；limit<=0 或 window<=0 表示关闭。"""
    if limit <= 0 or window_seconds <= 0:
        return True, 0
    current = time.monotonic() if now is None else now
    events = _user_rate_events.setdefault(key, deque())
    cutoff = current - window_seconds
    while events and events[0] <= cutoff:
        events.popleft()
    if len(events) < limit:
        events.append(current)
        return True, 0
    retry = math.ceil(events[0] + window_seconds - current)
    return False, max(1, retry)


def _format_time(raw: str) -> str:
    if not raw:
        return ""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return raw


def build_prompt(envelope: ImEnvelope, conversation_id: str) -> str:
    """组装给专家的任务文本：明确会话信息 + 最近消息 + 当前问题。"""
    meta = envelope.metadata or {}
    requester = (envelope.identity.name or "未知").strip()
    lines = [
        "以下是公司 IM 提供的当前会话信息（只读上下文）：",
        f"- conversationId: {conversation_id}",
        f"- 会话类型: {meta.get('conversationType') or '未知'}",
        f"- 会话名称: {meta.get('conversationName') or '未命名'}",
        f"- 机器人: {meta.get('botName') or envelope.bot_id() or '未知'}",
        f"- 当前提问人: {requester} ({envelope.identity.user_id or '未知'})",
        "",
        "如需查询本会话或其他群的历史消息、群文件，请调用 IM 只读工具，并把上面的 conversationId 作为 conversation_id 传入。",
        "",
    ]
    quoted = envelope.quoted
    if quoted is not None and (quoted.text.strip() or quoted.sender_name.strip()):
        lines.append("提问人引用的消息：")
        lines.append(f"[{quoted.sender_name or '未知'} #{quoted.seq}] {quoted.text}")
        lines.append("请结合这条被引用的消息理解提问人所说的「这条/上面这条」。")
        lines.append("")
    lines.append("最近消息（按时间顺序）：")
    if envelope.context:
        for item in envelope.context:
            who = (item.name or item.role or "未知").strip()
            ts = _format_time(item.timestamp)
            lines.append(f"[{who} {ts}] {item.content}".rstrip())
    else:
        lines.append("（无更早的上下文记录）")
    lines.extend(["", f"现在 {requester} 问：{envelope.text}"])
    return "\n".join(lines)


def split_text(text: str, limit: int) -> list[str]:
    """按 IM 正文上限分片：优先在换行处切，保证每片不超过 limit 字符。"""
    content = (text or "").strip()
    if not content:
        return [EMPTY_REPLY_TEXT]
    limit = max(1, int(limit or 3500))
    if len(content) <= limit:
        return [content]
    chunks: list[str] = []
    remaining = content
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        piece = remaining[:cut].strip()
        if piece:
            chunks.append(piece)
        remaining = remaining[cut:].lstrip("\n")
    tail = remaining.strip()
    if tail:
        chunks.append(tail)
    return chunks or [content[:limit]]


async def send_im_text(
    conversation_id: str,
    bot_id: str,
    text: str,
    *,
    base_url: str | None = None,
    app_key: str | None = None,
    max_chars: int | None = None,
) -> bool:
    """用机器人 App Key 调 IM 入站接口回写文本（超长自动分片）。"""
    settings = get_settings()
    base = (base_url if base_url is not None else settings.im_base_url or "").strip().rstrip("/")
    key = (app_key if app_key is not None else settings.im_app_key or "").strip()
    limit = max_chars or settings.im_channel_reply_max_chars or 3500
    if not base or not key:
        logger.warning("IM 回写配置缺失（IM_BASE_URL / IM_APP_KEY）")
        return False
    chunks = split_text(text, limit)
    ok = True
    async with httpx.AsyncClient(timeout=30.0) as client:
        for chunk in chunks:
            payload = {
                "target": {"conversationId": conversation_id},
                "senderBotId": bot_id,
                "type": "text",
                "text": chunk,
            }
            try:
                resp = await client.post(
                    f"{base}/api/inbound/messages",
                    headers={"Authorization": f"Bearer {key}"},
                    json=payload,
                )
                if resp.status_code >= 400:
                    logger.warning(
                        "回写 IM 失败 status=%s body=%s", resp.status_code, resp.text[:200]
                    )
                    ok = False
            except Exception:  # noqa: BLE001
                logger.warning("回写 IM 异常", exc_info=True)
                ok = False
                break
    return ok


Sender = Callable[[str, str, str], Awaitable[Any]]


async def process_envelope(
    envelope: ImEnvelope,
    target: ImChannelTarget,
    *,
    sender: Sender | None = None,
    session_factory: Callable[[], Any] | None = None,
) -> None:
    """执行一次 IM 事件：解析服务身份 → 运行指定专家（A2A 同款 send_task）→ 回写 IM。"""
    settings = get_settings()
    conversation_id = envelope.conversation_id()
    bot_id = target.bot_user_id or envelope.bot_id()
    if not conversation_id:
        logger.warning("IM 事件缺少会话 ID，忽略")
        return

    prompt = build_prompt(envelope, conversation_id)
    message_id = str((envelope.metadata or {}).get("messageId") or uuid.uuid4().hex)
    meta = envelope.metadata or {}

    async def _send(text: str) -> None:
        if sender is not None:
            await sender(conversation_id, bot_id, text)
        else:
            await send_im_text(
                conversation_id, bot_id, text, app_key=(target.app_key or None)
            )

    requester = (envelope.identity.user_id or "").strip() or f"anon:{conversation_id}"
    allowed, retry_after = check_user_rate_limit(
        requester,
        limit=settings.im_channel_user_rate_limit,
        window_seconds=settings.im_channel_user_window_seconds,
    )
    if not allowed:
        await _send(RATE_LIMITED_TEXT.format(seconds=retry_after))
        return

    try:
        async with asyncio.timeout(max(1, settings.im_channel_timeout or 300)):
            async with (session_factory or SessionLocal)() as db:
                token = (settings.im_channel_service_token or "").strip()
                if not token:
                    raise RuntimeError("IM_CHANNEL_SERVICE_TOKEN 未配置")
                user = await resolve_service_token(db, token)
                if user is None:
                    raise RuntimeError("IM_CHANNEL_SERVICE_TOKEN 无效或已吊销")
                agents = await get_a2a_agents(db, user)
                agent = next(
                    (c for c in agents if c.name == target.agent or c.id == target.agent),
                    None,
                )
                if agent is None:
                    raise RuntimeError(f"专家 {target.agent} 不存在或未启用 A2A")
                await require_runtime_access(user, agent, db)
                task = await send_task(
                    db,
                    user,
                    agent,
                    client_task_id=f"im:{message_id}"[:128],
                    message={
                        "role": "user",
                        "parts": [{"type": "text", "text": prompt}],
                    },
                    metadata={
                        "source": "im",
                        "conversationId": conversation_id,
                        "conversationType": meta.get("conversationType") or "",
                        "conversationName": meta.get("conversationName") or "",
                        "botId": bot_id,
                        "messageId": message_id,
                        "requesterId": envelope.identity.user_id,
                        "requesterName": envelope.identity.name,
                    },
                )
        if task.state == "completed":
            text = extract_text(task.output_message or {}) or EMPTY_REPLY_TEXT
        else:
            logger.warning("IM 通道 A2A 任务未完成：task=%s state=%s", task.id, task.state)
            text = FALLBACK_ERROR_TEXT
    except Exception:  # noqa: BLE001
        logger.exception("IM 通道处理失败")
        text = FALLBACK_ERROR_TEXT
    await _send(text)


# ---------------------------------------------------------------------- #
#  后台任务与并发控制（每个 worker 进程内）
# ---------------------------------------------------------------------- #

_tasks: set[asyncio.Task[Any]] = set()
_semaphore: asyncio.Semaphore | None = None
_semaphore_loop: asyncio.AbstractEventLoop | None = None


def _semaphore_for(limit: int) -> asyncio.Semaphore:
    global _semaphore, _semaphore_loop
    loop = asyncio.get_running_loop()
    if _semaphore is None or _semaphore_loop is not loop:
        _semaphore = asyncio.Semaphore(max(1, int(limit or 1)))
        _semaphore_loop = loop
    return _semaphore


async def _dispatch(envelope: ImEnvelope, target: ImChannelTarget) -> None:
    await process_envelope(envelope, target)


async def _run(
    envelope: ImEnvelope, target: ImChannelTarget, concurrency: int
) -> None:
    async with _semaphore_for(concurrency):
        try:
            await _dispatch(envelope, target)
        except Exception:  # noqa: BLE001 — 后台任务异常不能刷屏或泄漏到事件循环
            logger.exception("IM 通道后台任务异常")


def schedule(envelope: ImEnvelope, target: ImChannelTarget) -> asyncio.Task[Any]:
    """后台执行一次 IM 事件（不阻塞 webhook 响应）。"""
    settings = get_settings()
    task = asyncio.create_task(
        _run(envelope, target, settings.im_channel_max_concurrency),
        name=f"im-channel-{envelope.conversation_id()[:12]}",
    )
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


async def wait_for_idle() -> None:
    """等待当前所有后台通道任务结束（测试/优雅停机用）。"""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


def pending_count() -> int:
    return len(_tasks)
