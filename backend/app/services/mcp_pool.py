"""跨任务 MCP 上游会话池：冷启动握手只付一次，后续任务复用。

键 = 能力名 + 传输/命令指纹 + env/user_env 指纹 + 属主（user-bound 按 user_id 隔离）。
同一键共享一条上游会话；``call_tool`` 经会话锁串行。空闲超过 TTL 关闭；池满时驱逐
最久空闲项。``MCP_POOL_ENABLED=0`` 关闭池（每次直连）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

logger = logging.getLogger("market.mcp_pool")

OpenResult = tuple[Any, Any, list[Any]]  # session, context_manager, tools
OpenFactory = Callable[[], Awaitable[OpenResult]]


def pool_enabled() -> bool:
    raw = (os.environ.get("MCP_POOL_ENABLED") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def pool_max_size() -> int:
    try:
        n = int(os.environ.get("MCP_POOL_MAX_SIZE") or "32")
    except ValueError:
        n = 32
    return max(1, min(n, 256))


def pool_idle_ttl() -> float:
    try:
        n = float(os.environ.get("MCP_POOL_IDLE_TTL") or "300")
    except ValueError:
        n = 300.0
    return max(30.0, min(n, 3600.0))


def make_pool_key(
    mcp_name: str,
    config: dict[str, Any],
    *,
    owner_key: str = "",
) -> str:
    """稳定指纹：同能力同凭据同属主 → 同一键。"""
    fingerprint = {
        "name": mcp_name,
        "transport": config.get("transport"),
        "url": config.get("url") or "",
        "command": config.get("command") or "",
        "args": list(config.get("args") or []),
        "cwd": config.get("cwd") or "",
        "headers": config.get("headers") or {},
        "env": config.get("env") or {},
        "server": config.get("name") or "",
        "owner": (owner_key or "").strip(),
    }
    blob = json.dumps(fingerprint, sort_keys=True, ensure_ascii=False, default=str)
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:20]
    owner = (owner_key or "anon").strip() or "anon"
    return f"{mcp_name}|{owner}|{digest}"


@dataclass
class _Entry:
    key: str
    session: Any
    cm: Any
    tools: list[Any]
    call_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    refs: int = 0
    last_used: float = field(default_factory=time.monotonic)
    closing: bool = False
    idle_handle: asyncio.TimerHandle | None = None


class MCPSessionPool:
    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}
        self._lock = asyncio.Lock()
        self._opens: dict[str, asyncio.Future] = {}

    def stats(self) -> dict[str, Any]:
        return {
            "size": len(self._entries),
            "refs": sum(e.refs for e in self._entries.values()),
            "keys": list(self._entries.keys()),
        }

    async def acquire(self, key: str, factory: OpenFactory) -> tuple[_Entry, bool]:
        """取得会话：命中复用；未命中则建连（同键并发建连去重）。

        返回 ``(entry, created)``：``created=False`` 表示池命中（跳过握手）。
        """
        if not pool_enabled():
            session, cm, tools = await factory()
            return _Entry(key=key, session=session, cm=cm, tools=list(tools), refs=1), True

        async with self._lock:
            entry = self._entries.get(key)
            if entry is not None and not entry.closing:
                self._cancel_idle(entry)
                entry.refs += 1
                entry.last_used = time.monotonic()
                return entry, False
            fut = self._opens.get(key)
            if fut is None:
                fut = asyncio.get_running_loop().create_future()
                self._opens[key] = fut
                opener = True
            else:
                opener = False

        if not opener:
            entry = await fut
            async with self._lock:
                if entry.closing or self._entries.get(key) is not entry:
                    pass
                else:
                    self._cancel_idle(entry)
                    entry.refs += 1
                    entry.last_used = time.monotonic()
                    return entry, False
            return await self.acquire(key, factory)

        try:
            await self._ensure_capacity()
            session, cm, tools = await factory()
            entry = _Entry(
                key=key,
                session=session,
                cm=cm,
                tools=list(tools),
                refs=1,
                last_used=time.monotonic(),
            )
            async with self._lock:
                self._entries[key] = entry
                if not fut.done():
                    fut.set_result(entry)
                self._opens.pop(key, None)
            logger.info("MCP 池新建 %s (size=%s)", key, len(self._entries))
            return entry, True
        except Exception as exc:
            async with self._lock:
                if not fut.done():
                    fut.set_exception(exc)
                self._opens.pop(key, None)
            raise

    async def release(self, key: str) -> None:
        """归还引用；refs 归零后启动空闲 TTL 关闭。"""
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            entry.refs = max(0, entry.refs - 1)
            entry.last_used = time.monotonic()
            if entry.refs == 0:
                self._schedule_idle(entry)

    async def discard(self, key: str) -> None:
        """连接失效：立即移出并关闭（忽略 refs）。"""
        async with self._lock:
            entry = self._entries.pop(key, None)
            if entry is None:
                return
            self._cancel_idle(entry)
            entry.closing = True
            entry.refs = 0
        await self._close_entry(entry)

    async def close_all(self) -> None:
        async with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
            for e in entries:
                self._cancel_idle(e)
                e.closing = True
                e.refs = 0
        for e in entries:
            await self._close_entry(e)

    async def _ensure_capacity(self) -> None:
        limit = pool_max_size()
        async with self._lock:
            if len(self._entries) < limit:
                return
            idle = sorted(
                (e for e in self._entries.values() if e.refs == 0 and not e.closing),
                key=lambda e: e.last_used,
            )
            victim = idle[0] if idle else None
            if victim is None:
                return
            self._entries.pop(victim.key, None)
            self._cancel_idle(victim)
            victim.closing = True
        logger.info("MCP 池驱逐空闲 %s", victim.key)
        await self._close_entry(victim)

    def _cancel_idle(self, entry: _Entry) -> None:
        if entry.idle_handle is not None:
            entry.idle_handle.cancel()
            entry.idle_handle = None

    def _schedule_idle(self, entry: _Entry) -> None:
        self._cancel_idle(entry)
        loop = asyncio.get_running_loop()
        ttl = pool_idle_ttl()

        def _fire() -> None:
            asyncio.create_task(self._idle_close(entry.key))

        entry.idle_handle = loop.call_later(ttl, _fire)

    async def _idle_close(self, key: str) -> None:
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry.refs > 0 or entry.closing:
                return
            self._entries.pop(key, None)
            self._cancel_idle(entry)
            entry.closing = True
        logger.info("MCP 池空闲回收 %s", key)
        await self._close_entry(entry)

    @staticmethod
    async def _close_entry(entry: _Entry) -> None:
        try:
            await entry.cm.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            logger.debug("关闭 MCP 池会话失败 key=%s", entry.key, exc_info=True)


_pool: MCPSessionPool | None = None


def get_mcp_pool() -> MCPSessionPool:
    global _pool
    if _pool is None:
        _pool = MCPSessionPool()
    return _pool


def reset_mcp_pool_for_tests() -> None:
    """测试用：丢弃单例（不关闭上游；测试应先 close_all）。"""
    global _pool
    _pool = None
