"""按用户/部门配额：QPS、并发、试用日额度。Redis 优先，否则进程内。"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from contextlib import contextmanager
from threading import Lock
from typing import Deque, Iterator

from fastapi import HTTPException, status

from app.config import get_settings
from app.services.redis_store import get_redis

_lock = Lock()
_hits: dict[str, Deque[float]] = defaultdict(deque)
_concurrency: dict[str, int] = defaultdict(int)
_trial_day: dict[str, tuple[str, int]] = {}  # key -> (yyyymmdd, count)

_QPS_PREFIX = "mkt:quota:qps:"
_CONC_PREFIX = "mkt:quota:conc:"
_TRIAL_PREFIX = "mkt:quota:trial:"


def _day_key() -> str:
    return time.strftime("%Y%m%d", time.gmtime())


def check_user_qps(user_id: str) -> None:
    limit = int(get_settings().quota_user_qps or 0)
    if limit <= 0:
        return
    key = f"u:{user_id}"
    r = get_redis()
    if r is not None:
        try:
            rk = f"{_QPS_PREFIX}{key}"
            n = int(r.incr(rk))
            if r.ttl(rk) < 0:
                r.expire(rk, 1)
            if n > limit:
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    f"用户 QPS 超限（每秒最多 {limit} 次）",
                )
            return
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            pass
    now = time.monotonic()
    with _lock:
        q = _hits[key]
        while q and now - q[0] > 1.0:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"用户 QPS 超限（每秒最多 {limit} 次）",
            )
        q.append(now)


def _bump_concurrency(key: str, delta: int, limit: int) -> None:
    r = get_redis()
    if r is not None:
        try:
            rk = f"{_CONC_PREFIX}{key}"
            n = int(r.incrby(rk, delta))
            if delta > 0 and n == 1:
                r.expire(rk, 3600)
            if delta > 0 and n > limit:
                r.incrby(rk, -delta)
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    f"并发超限（最多 {limit}）",
                )
            if delta < 0 and n <= 0:
                r.delete(rk)
            return
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        cur = _concurrency.get(key, 0) + delta
        if delta > 0 and cur > limit:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"并发超限（最多 {limit}）",
            )
        _concurrency[key] = max(0, cur)


@contextmanager
def acquire_concurrency(*, user_id: str, department: str = "") -> Iterator[None]:
    """占用用户/部门并发槽；退出时释放。limit<=0 跳过该维度。"""
    settings = get_settings()
    user_limit = int(settings.quota_user_concurrent or 0)
    dept_limit = int(settings.quota_dept_concurrent or 0)
    grabbed: list[tuple[str, int]] = []
    try:
        if user_limit > 0:
            _bump_concurrency(f"u:{user_id}", 1, user_limit)
            grabbed.append((f"u:{user_id}", user_limit))
        dept = (department or "").strip()
        if dept and dept_limit > 0:
            _bump_concurrency(f"d:{dept}", 1, dept_limit)
            grabbed.append((f"d:{dept}", dept_limit))
        yield
    finally:
        for key, _lim in reversed(grabbed):
            try:
                _bump_concurrency(key, -1, 10**9)
            except Exception:  # noqa: BLE001
                pass


def check_trial_daily(user_id: str) -> None:
    limit = int(get_settings().quota_trial_daily or 0)
    if limit <= 0:
        return
    day = _day_key()
    key = f"{user_id}:{day}"
    r = get_redis()
    if r is not None:
        try:
            rk = f"{_TRIAL_PREFIX}{key}"
            n = int(r.incr(rk))
            if n == 1:
                r.expire(rk, 86400)
            if n > limit:
                r.decr(rk)
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    f"今日试用次数已达上限（{limit}）",
                )
            return
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        prev_day, count = _trial_day.get(user_id, ("", 0))
        if prev_day != day:
            count = 0
        if count >= limit:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"今日试用次数已达上限（{limit}）",
            )
        _trial_day[user_id] = (day, count + 1)


def reset_quota_for_tests() -> None:
    with _lock:
        _hits.clear()
        _concurrency.clear()
        _trial_day.clear()
