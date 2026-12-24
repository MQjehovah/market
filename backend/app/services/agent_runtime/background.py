"""持久化后台任务：摘要、任务反思、记忆抽取。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import SessionLocal
from app.models import AgentBackgroundJob

logger = logging.getLogger("market.agent_background")

JobHandler = Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]
_worker_task: asyncio.Task | None = None
_handlers: dict[str, JobHandler] = {}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def register_handler(job_type: str, handler: JobHandler) -> None:
    _handlers[job_type] = handler


def _default_handlers() -> dict[str, JobHandler]:
    if _handlers:
        return dict(_handlers)
    from app.services.agent_runtime import memory_curator, reflection

    register_handler("session_summary", reflection.handle_session_summary_job)
    register_handler("task_reflection", reflection.handle_task_reflection_job)
    register_handler("memory_extract", reflection.handle_memory_extract_job)
    register_handler("memory_curator", memory_curator.handle_memory_curator_job)
    return dict(_handlers)


async def enqueue_job(
    db: AsyncSession,
    job_type: str,
    payload: dict[str, Any],
    *,
    idempotency_key: str | None = None,
    available_at: datetime | None = None,
    max_attempts: int | None = None,
) -> AgentBackgroundJob:
    """入队后台任务；相同 idempotency_key 幂等返回已有任务。"""
    if idempotency_key:
        existing = await db.scalar(
            select(AgentBackgroundJob).where(
                AgentBackgroundJob.idempotency_key == idempotency_key
            )
        )
        if existing is not None:
            return existing
    job = AgentBackgroundJob(
        job_type=job_type,
        status="pending",
        idempotency_key=idempotency_key,
        payload=dict(payload or {}),
        attempts=0,
        max_attempts=max(1, int(max_attempts or 3)),
        available_at=available_at or _utcnow(),
        created_at=_utcnow(),
        updated_at=_utcnow(),
    )
    db.add(job)
    await db.flush()
    return job


def _due_filter(now: datetime):
    from sqlalchemy import or_

    return or_(
        AgentBackgroundJob.available_at.is_(None),
        AgentBackgroundJob.available_at <= now,
    )


async def process_due_jobs(
    db: AsyncSession,
    *,
    limit: int = 5,
    worker_id: str = "inline",
    handlers: dict[str, JobHandler] | None = None,
) -> int:
    """领取并处理到期任务；返回处理数量（供测试与后台 worker 共用）。"""
    handler_map = handlers if handlers is not None else _default_handlers()
    settings = get_settings()
    processed = 0
    for _ in range(max(1, limit)):
        now = _utcnow()
        stmt = (
            select(AgentBackgroundJob)
            .where(
                AgentBackgroundJob.status == "pending",
                _due_filter(now),
            )
            .order_by(AgentBackgroundJob.created_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        job = await db.scalar(stmt)
        if job is None:
            break
        job.status = "running"
        job.locked_by = worker_id
        job.locked_at = now
        job.attempts = int(job.attempts or 0) + 1
        job.updated_at = now
        job_id = job.id
        job_type = job.job_type
        payload = dict(job.payload or {})
        await db.commit()
        handler = handler_map.get(job_type)
        try:
            if handler is None:
                raise RuntimeError(f"未知后台任务类型：{job_type}")
            await asyncio.wait_for(
                handler(db, payload),
                timeout=max(1, int(settings.agent_background_job_timeout or 90)),
            )
            job = await db.get(AgentBackgroundJob, job_id)
            if job is not None:
                job.status = "succeeded"
                job.error = ""
                job.finished_at = _utcnow()
                job.locked_by = ""
                job.updated_at = _utcnow()
                await db.commit()
        except Exception as exc:  # noqa: BLE001 — 单任务失败不影响其他任务
            logger.warning("agent background job %s (%s) failed", job_id, job_type, exc_info=True)
            with contextlib.suppress(Exception):
                await db.rollback()
            job = await db.get(AgentBackgroundJob, job_id)
            if job is not None:
                attempts = int(job.attempts or 0)
                job.error = str(exc)[:1000]
                job.locked_by = ""
                job.locked_at = None
                job.updated_at = _utcnow()
                if attempts >= int(job.max_attempts or 3):
                    job.status = "failed"
                    job.finished_at = _utcnow()
                else:
                    job.status = "pending"
                    job.available_at = _utcnow() + timedelta(
                        seconds=min(300, 15 * attempts)
                    )
                await db.commit()
        processed += 1
    return processed


async def run_worker_once(worker_id: str = "", limit: int = 5) -> int:
    worker = worker_id or f"worker-{os.getpid()}"
    async with SessionLocal() as db:
        return await process_due_jobs(db, limit=limit, worker_id=worker)


async def schedule_periodic_jobs() -> None:
    """按配置周期创建定时后台任务（MemoryCurator 全局记忆提案提炼）。"""
    settings = get_settings()
    if not settings.agent_memory_curator_enabled:
        return
    interval_hours = max(1, int(settings.agent_memory_curator_interval_hours or 24))
    now = _utcnow()
    async with SessionLocal() as db:
        latest = await db.scalar(
            select(AgentBackgroundJob)
            .where(AgentBackgroundJob.job_type == "memory_curator")
            .order_by(AgentBackgroundJob.created_at.desc())
            .limit(1)
        )
        if latest is not None and latest.created_at is not None:
            created = latest.created_at.replace(tzinfo=None)
            if created > now - timedelta(hours=interval_hours):
                return
        await enqueue_job(
            db,
            "memory_curator",
            {"service_identity": True},
            idempotency_key=f"memory-curator:{now.strftime('%Y%m%d%H')}",
        )
        await db.commit()


async def _worker_loop() -> None:
    settings = get_settings()
    interval = max(1, int(settings.agent_background_worker_interval or 5))
    while True:
        try:
            await schedule_periodic_jobs()
            await asyncio.sleep(interval)
            await run_worker_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("agent background worker loop error", exc_info=True)


def start_job_worker() -> None:
    global _worker_task
    if _worker_task is not None and not _worker_task.done():
        return
    _worker_task = asyncio.create_task(_worker_loop())


async def stop_job_worker() -> None:
    global _worker_task
    task = _worker_task
    _worker_task = None
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task
