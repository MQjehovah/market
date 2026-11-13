"""可选 Redis：配置 REDIS_URL 后供限流/熔断等跨 worker 共享；未配置则返回 None。"""

from __future__ import annotations

import logging
import threading
from typing import Any

from app.config import get_settings

logger = logging.getLogger("market.redis")

_lock = threading.Lock()
_client: Any | None = None
_tried = False


def get_redis():
    """懒加载同步 Redis 客户端；不可用时返回 None（调用方回退进程内）。"""
    global _client, _tried
    with _lock:
        if _tried:
            return _client
        _tried = True
        url = (get_settings().redis_url or "").strip()
        if not url:
            return None
        try:
            import redis  # type: ignore

            client = redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=1.5)
            client.ping()
            _client = client
            logger.info("Redis 已连接（跨 worker 治理）")
            return _client
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis 不可用，治理回退进程内: %s", exc)
            _client = None
            return None


def reset_redis_for_tests() -> None:
    global _client, _tried
    with _lock:
        if _client is not None:
            try:
                _client.close()
            except Exception:  # noqa: BLE001
                pass
        _client = None
        _tried = False


def redis_enabled() -> bool:
    return get_redis() is not None
