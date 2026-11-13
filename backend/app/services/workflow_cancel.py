"""工作流协作取消：进程内 execution_id → Event。

cancel API 置位后，调度每波检查并对本波 tasks cancel；DB state 仍由调用方写入。
"""

from __future__ import annotations

import asyncio
import threading

_lock = threading.Lock()
_events: dict[str, asyncio.Event] = {}


def register(execution_id: str) -> asyncio.Event:
    eid = (execution_id or "").strip()
    if not eid:
        ev = asyncio.Event()
        return ev
    with _lock:
        ev = _events.get(eid)
        if ev is None:
            ev = asyncio.Event()
            _events[eid] = ev
        return ev


def request_cancel(execution_id: str) -> bool:
    """请求取消；若有注册的 Event 则 set。返回是否找到注册项。"""
    eid = (execution_id or "").strip()
    if not eid:
        return False
    with _lock:
        ev = _events.get(eid)
    if ev is None:
        return False
    ev.set()
    return True


def is_canceled(execution_id: str) -> bool:
    eid = (execution_id or "").strip()
    if not eid:
        return False
    with _lock:
        ev = _events.get(eid)
    return bool(ev and ev.is_set())


def unregister(execution_id: str) -> None:
    eid = (execution_id or "").strip()
    if not eid:
        return
    with _lock:
        _events.pop(eid, None)
