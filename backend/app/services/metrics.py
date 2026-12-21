"""Prometheus 指标（可选依赖；未安装时 /metrics 返回说明）。"""

from __future__ import annotations

import time
from typing import Any

_STARTED = time.time()

try:
    from prometheus_client import (
        CONTENT_TYPE_LATEST,
        Counter,
        Gauge,
        Histogram,
        generate_latest,
    )

    REQUESTS = Counter(
        "market_http_requests_total",
        "HTTP requests",
        ["method", "path", "status"],
    )
    REQUEST_LATENCY = Histogram(
        "market_http_request_duration_seconds",
        "HTTP request latency",
        ["method", "path"],
        buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 15, 60),
    )
    WF_RUNNING = Gauge("market_workflow_running", "Workflow executions in running state")
    MCP_POOL_SIZE = Gauge("market_mcp_pool_size", "In-process MCP session pool size")
    REDIS_UP = Gauge("market_redis_up", "1 if Redis connected else 0")
    _HAS_PROM = True
except ImportError:  # pragma: no cover
    CONTENT_TYPE_LATEST = "text/plain; charset=utf-8"
    _HAS_PROM = False


def prometheus_available() -> bool:
    return _HAS_PROM


def observe_request(method: str, path: str, status: int, duration_s: float) -> None:
    if not _HAS_PROM:
        return
    parts = [p for p in (path or "").split("/") if p]
    short = "/" + "/".join(parts[:3]) if parts else "/"
    REQUESTS.labels(method=method, path=short, status=str(status)).inc()
    REQUEST_LATENCY.labels(method=method, path=short).observe(duration_s)


def set_runtime_gauges(*, workflow_running: int = 0, mcp_pool: int = 0, redis_up: bool = False) -> None:
    if not _HAS_PROM:
        return
    WF_RUNNING.set(workflow_running)
    MCP_POOL_SIZE.set(mcp_pool)
    REDIS_UP.set(1 if redis_up else 0)


def render_metrics() -> tuple[bytes, str]:
    if not _HAS_PROM:
        body = (
            b"# prometheus_client not installed\n"
            b"# pip install prometheus-client\n"
        )
        return body, "text/plain; charset=utf-8"
    return generate_latest(), CONTENT_TYPE_LATEST


def uptime_seconds() -> float:
    return max(0.0, time.time() - _STARTED)


def _redis_url() -> str:
    from app.config import get_settings

    return (get_settings().redis_url or "").strip()


async def collect_health() -> dict[str, Any]:
    """聚合健康检查（不抛）。"""
    from sqlalchemy import func, select, text

    from app.database import SessionLocal
    from app.services.redis_store import get_redis, redis_enabled

    checks: dict[str, Any] = {"api": "ok"}
    try:
        async with SessionLocal() as db:
            await db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["database"] = f"error: {exc}"

    if _redis_url():
        r = get_redis()
        checks["redis"] = "ok" if r is not None else "error: unavailable"
    else:
        checks["redis"] = "disabled"

    ok = checks.get("database") == "ok" and checks.get("redis") in ("ok", "disabled")

    running = 0
    try:
        from app.models import WorkflowExecution

        async with SessionLocal() as db:
            running = int(
                await db.scalar(
                    select(func.count())
                    .select_from(WorkflowExecution)
                    .where(WorkflowExecution.state == "running")
                )
                or 0
            )
    except Exception:  # noqa: BLE001
        running = 0

    pool_size = 0
    try:
        from app.services.mcp_pool import get_mcp_pool

        pool_size = int(get_mcp_pool().stats().get("size") or 0)
    except Exception:  # noqa: BLE001
        pool_size = 0

    set_runtime_gauges(
        workflow_running=running,
        mcp_pool=pool_size,
        redis_up=redis_enabled(),
    )
    return {
        "status": "ok" if ok else "degraded",
        "service": "marketplace-core",
        "uptime_seconds": round(uptime_seconds(), 1),
        "checks": checks,
        "workflow_running": running,
        "mcp_pool_size": pool_size,
        "redis": redis_enabled(),
        "prometheus": prometheus_available(),
    }
