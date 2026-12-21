"""IM 机器人通道 webhook：接收 IM 通用信封，后台运行 Market 专家并回写。

端点（无用户登录态，靠机器人 webhookSecret 签名保护；未配置 secret 时仅限内网）：

- ``POST /api/channels/im/webhook``

响应约定与零号员工 Channel API 对齐：立即 202 受理，后台执行；失败只记日志，
由适配层决定是否发一条简短失败提示。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import uuid
from collections import OrderedDict

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.config import get_settings
from app.services import im_channel
from app.services.im_channel import ImEnvelope, resolve_channel_target

logger = logging.getLogger("market.im_channel_router")

router = APIRouter(prefix="/api/channels/im", tags=["im-channel"])

SIGNATURE_TOLERANCE_SECONDS = 300
IDEMPOTENCY_TTL_SECONDS = 600.0
IDEMPOTENCY_CAPACITY = 2000


class _IdempotencyStore:
    """进程内 LRU 幂等表（webhook 重放保护；IM 侧还有 60 秒投递幂等）。"""

    def __init__(self, ttl_seconds: float = IDEMPOTENCY_TTL_SECONDS, capacity: int = IDEMPOTENCY_CAPACITY):
        self.ttl_seconds = ttl_seconds
        self.capacity = max(1, capacity)
        self._items: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def _prune(self) -> None:
        cutoff = time.monotonic() - self.ttl_seconds
        while self._items:
            _key, (_task_id, created) = next(iter(self._items.items()))
            if created >= cutoff:
                break
            self._items.popitem(last=False)

    def get(self, key: str) -> str | None:
        if not key:
            return None
        self._prune()
        item = self._items.get(key)
        if item is None:
            return None
        self._items.move_to_end(key)
        return item[0]

    def put(self, key: str, task_id: str) -> None:
        if not key:
            return
        self._prune()
        self._items[key] = (task_id, time.monotonic())
        self._items.move_to_end(key)
        while len(self._items) > self.capacity:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()


_idempotency = _IdempotencyStore()


def reset_idempotency() -> None:
    """测试辅助：清空幂等表。"""
    _idempotency.clear()


def verify_im_signature(
    secret: str,
    timestamp: str,
    signature: str,
    body: bytes,
    *,
    now: float | None = None,
) -> bool:
    """校验 IM webhook 签名：``sha256=HMAC-SHA256(secret, f"{timestamp}." + body)``。"""
    if not secret or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - ts) > SIGNATURE_TOLERANCE_SECONDS:
        return False
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"), f"{ts}.".encode() + body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


@router.post("/webhook")
async def im_webhook(request: Request):
    settings = get_settings()
    if not settings.im_channel_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "IM 通道未配置")
    if not (settings.im_channel_bindings or "").strip() and (
        not settings.im_channel_agent or not settings.im_channel_bot_id
    ):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "IM 通道未配置")

    raw = await request.body()
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请求体不是合法 JSON") from exc
    try:
        envelope = ImEnvelope.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        detail = str(first.get("msg") or "信封字段不合法")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"请求体有误：{detail}") from exc

    try:
        target = resolve_channel_target(envelope, settings)
    except ValueError:
        logger.exception("IM 通道绑定配置有误")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "IM 通道配置有误") from None
    if target is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "机器人未配置 IM 通道")

    secret = (target.webhook_secret or "").strip()
    if secret:
        if not verify_im_signature(
            secret,
            request.headers.get("x-im-timestamp", ""),
            request.headers.get("x-im-signature", ""),
            raw,
        ):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "IM 通道签名校验失败")

    if not envelope.conversation_id():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "缺少会话 ID")

    idem_key = (request.headers.get("idempotency-key") or "").strip()
    existing = _idempotency.get(idem_key)
    if existing is not None:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"accepted": True, "duplicate": True, "taskId": existing},
        )

    task_id = str(uuid.uuid4())
    _idempotency.put(idem_key, task_id)
    im_channel.schedule(envelope, target)
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={"accepted": True, "taskId": task_id},
    )
