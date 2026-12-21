"""MCP 网关治理：限流 + 熔断。

有 REDIS_URL 时跨 worker 共享；否则进程内（单机 MVP）。
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from threading import Lock
from typing import Deque

from app.config import get_settings
from app.services.redis_store import get_redis

_lock = Lock()
_hits: dict[str, Deque[float]] = defaultdict(deque)
_failures: dict[str, int] = defaultdict(int)
_open_until: dict[str, float] = {}

_RL_PREFIX = "mkt:gw:rl:"
_CB_FAIL_PREFIX = "mkt:gw:cb:fail:"
_CB_OPEN_PREFIX = "mkt:gw:cb:open:"


def _now() -> float:
    return time.monotonic()


def check_rate_limit(key: str) -> tuple[bool, str]:
    """返回 (允许, 拒绝原因)。"""
    limit = max(1, get_settings().mcp_gateway_rate_limit_per_minute)
    window = 60
    r = get_redis()
    if r is not None:
        try:
            rk = f"{_RL_PREFIX}{key}"
            count = int(r.incr(rk))
            if r.ttl(rk) < 0:
                r.expire(rk, window)
            if count > limit:
                return False, f"网关限流：每分钟最多 {limit} 次（key={key}）"
            return True, ""
        except Exception:  # noqa: BLE001
            pass  # 回退内存

    now = _now()
    with _lock:
        q = _hits[key]
        while q and now - q[0] > float(window):
            q.popleft()
        if len(q) >= limit:
            return False, f"网关限流：每分钟最多 {limit} 次（key={key}）"
        q.append(now)
    return True, ""


def check_circuit(capability_key: str) -> tuple[bool, str]:
    """熔断打开时拒绝。"""
    r = get_redis()
    if r is not None:
        try:
            ttl = r.ttl(f"{_CB_OPEN_PREFIX}{capability_key}")
            if isinstance(ttl, int) and ttl > 0:
                return False, f"能力熔断中，约 {ttl}s 后恢复（{capability_key}）"
            return True, ""
        except Exception:  # noqa: BLE001
            pass

    now = _now()
    with _lock:
        until = _open_until.get(capability_key, 0.0)
        if until > now:
            remain = int(until - now) + 1
            return False, f"能力熔断中，约 {remain}s 后恢复（{capability_key}）"
        if until and until <= now:
            _open_until.pop(capability_key, None)
            _failures[capability_key] = 0
    return True, ""


def record_success(capability_key: str) -> None:
    r = get_redis()
    if r is not None:
        try:
            r.delete(f"{_CB_FAIL_PREFIX}{capability_key}", f"{_CB_OPEN_PREFIX}{capability_key}")
            return
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        _failures[capability_key] = 0
        _open_until.pop(capability_key, None)


def record_failure(capability_key: str) -> None:
    settings = get_settings()
    threshold = max(1, settings.mcp_gateway_circuit_fail_threshold)
    cooldown = max(1, settings.mcp_gateway_circuit_cooldown_seconds)
    r = get_redis()
    if r is not None:
        try:
            fail_key = f"{_CB_FAIL_PREFIX}{capability_key}"
            n = int(r.incr(fail_key))
            if r.ttl(fail_key) < 0:
                r.expire(fail_key, cooldown * 2)
            if n >= threshold:
                r.setex(f"{_CB_OPEN_PREFIX}{capability_key}", cooldown, "1")
            return
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        _failures[capability_key] = _failures.get(capability_key, 0) + 1
        if _failures[capability_key] >= threshold:
            _open_until[capability_key] = _now() + cooldown


def reset_governance_for_tests() -> None:
    with _lock:
        _hits.clear()
        _failures.clear()
        _open_until.clear()
    r = get_redis()
    if r is None:
        return
    try:
        for pattern in (f"{_RL_PREFIX}*", f"{_CB_FAIL_PREFIX}*", f"{_CB_OPEN_PREFIX}*"):
            for k in r.scan_iter(match=pattern, count=100):
                r.delete(k)
    except Exception:  # noqa: BLE001
        pass
