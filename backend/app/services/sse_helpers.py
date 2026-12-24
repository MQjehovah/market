"""SSE 流式响应公共工具：队列等待超时发送心跳帧，避免长时间无数据被代理/网络设备断开。"""

from __future__ import annotations

import asyncio
import os
from typing import Any

HEARTBEAT_FRAME = ": keep-alive\n\n"


def heartbeat_interval_seconds() -> float:
    """心跳间隔（秒），SSE_HEARTBEAT_SECONDS <= 0 时关闭。"""
    raw = (os.environ.get("SSE_HEARTBEAT_SECONDS") or "15").strip()
    try:
        value = float(raw)
    except ValueError:
        return 15.0
    return max(0.0, value)


async def queue_get_or_heartbeat(
    queue: asyncio.Queue[dict[str, Any] | None],
    interval: float,
) -> tuple[bool, dict[str, Any] | None]:
    """返回 (是否拿到真实事件, 事件)。等待超时返回 (False, None)，由调用方发送心跳帧。"""
    if interval <= 0:
        return True, await queue.get()
    try:
        return True, await asyncio.wait_for(queue.get(), timeout=interval)
    except asyncio.TimeoutError:
        return False, None
