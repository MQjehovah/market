"""独立触发层 API：触发器 CRUD、手动运行、运行记录、入站 webhook。"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.auth import CurrentUser, DbSession
from app.models import Trigger, TriggerRun
from app.services.triggers import (
    execute_trigger,
    map_inbound_input,
    schedule_execution,
    serialize_run,
    serialize_trigger,
    validate_trigger_data,
)

router = APIRouter(prefix="/api/triggers", tags=["triggers"])


class TriggerCreate(BaseModel):
    name: str
    description: str = ""
    source_type: str = "schedule"
    source_config: dict[str, Any] = Field(default_factory=dict)
    filter: dict[str, Any] = Field(default_factory=dict)
    target_type: str = "agent"
    target_name: str
    target_version: str = ""
    target_input: dict[str, Any] = Field(default_factory=dict)
    delivery: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class TriggerUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    source_type: str | None = None
    source_config: dict[str, Any] | None = None
    filter: dict[str, Any] | None = None
    target_type: str | None = None
    target_name: str | None = None
    target_version: str | None = None
    target_input: dict[str, Any] | None = None
    delivery: dict[str, Any] | None = None
    enabled: bool | None = None


class TriggerRunNow(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)


async def _get_trigger(db: DbSession, trigger_id: str) -> Trigger:
    trigger = await db.get(Trigger, trigger_id)
    if trigger is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "触发器不存在")
    return trigger


def _ensure_access(user, trigger: Trigger) -> None:
    if user.role != "admin" and trigger.created_by != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "无权访问该触发器")


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_trigger(data: TriggerCreate, db: DbSession, user: CurrentUser):
    fields = validate_trigger_data(data.model_dump(exclude_unset=True))
    exists = await db.scalar(select(Trigger.id).where(Trigger.name == fields["name"]))
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, f"触发器 {fields['name']} 已存在")
    trigger = Trigger(**fields, created_by=user.id)
    db.add(trigger)
    await db.commit()
    await db.refresh(trigger)
    return serialize_trigger(trigger)


@router.get("")
async def list_triggers(db: DbSession, user: CurrentUser):
    stmt = select(Trigger).order_by(Trigger.created_at.desc())
    if user.role != "admin":
        stmt = stmt.where(Trigger.created_by == user.id)
    rows = (await db.scalars(stmt)).all()
    return {"items": [serialize_trigger(t) for t in rows]}


@router.get("/{trigger_id}")
async def get_trigger(trigger_id: str, db: DbSession, user: CurrentUser):
    trigger = await _get_trigger(db, trigger_id)
    _ensure_access(user, trigger)
    return serialize_trigger(trigger)


@router.patch("/{trigger_id}")
async def update_trigger(
    trigger_id: str, data: TriggerUpdate, db: DbSession, user: CurrentUser
):
    trigger = await _get_trigger(db, trigger_id)
    _ensure_access(user, trigger)
    fields = validate_trigger_data(data.model_dump(exclude_unset=True), existing=trigger)
    if fields["name"] != trigger.name:
        exists = await db.scalar(
            select(Trigger.id).where(Trigger.name == fields["name"], Trigger.id != trigger.id)
        )
        if exists:
            raise HTTPException(status.HTTP_409_CONFLICT, f"触发器 {fields['name']} 已存在")
    for key, value in fields.items():
        setattr(trigger, key, value)
    await db.commit()
    await db.refresh(trigger)
    return serialize_trigger(trigger)


@router.delete("/{trigger_id}")
async def delete_trigger(trigger_id: str, db: DbSession, user: CurrentUser):
    trigger = await _get_trigger(db, trigger_id)
    _ensure_access(user, trigger)
    await db.execute(delete(TriggerRun).where(TriggerRun.trigger_id == trigger.id))
    await db.delete(trigger)
    await db.commit()
    return {"message": "已删除"}


@router.post("/{trigger_id}/run")
async def run_trigger_now(
    trigger_id: str, data: TriggerRunNow, db: DbSession, user: CurrentUser
):
    trigger = await _get_trigger(db, trigger_id)
    _ensure_access(user, trigger)
    event_input = dict(data.input or {})
    event_input.setdefault("source", "manual")
    run = await execute_trigger(db, trigger, event_input, source_type="manual")
    return serialize_run(run)


@router.get("/{trigger_id}/runs")
async def list_trigger_runs(
    trigger_id: str, db: DbSession, user: CurrentUser, limit: int = 20
):
    trigger = await _get_trigger(db, trigger_id)
    _ensure_access(user, trigger)
    limit = max(1, min(int(limit or 20), 100))
    rows = (
        await db.scalars(
            select(TriggerRun)
            .where(TriggerRun.trigger_id == trigger.id)
            .order_by(TriggerRun.started_at.desc())
            .limit(limit)
        )
    ).all()
    return {"items": [serialize_run(r) for r in rows]}


# ---------------------------------------------------------------------- #
#  入站事件：POST /api/triggers/{name}/webhook
# ---------------------------------------------------------------------- #

_IDEM_TTL_SECONDS = 600.0
_IDEM_CAPACITY = 2000
_idem: OrderedDict[str, float] = OrderedDict()


def _duplicate(key: str) -> bool:
    if not key:
        return False
    now = time.monotonic()
    cutoff = now - _IDEM_TTL_SECONDS
    while _idem:
        first_key, created = next(iter(_idem.items()))
        if created >= cutoff:
            break
        _idem.popitem(last=False)
    if key in _idem:
        _idem.move_to_end(key)
        return True
    _idem[key] = now
    while len(_idem) > _IDEM_CAPACITY:
        _idem.popitem(last=False)
    return False


def reset_idempotency() -> None:
    _idem.clear()


@router.post("/{name}/webhook")
async def trigger_webhook(name: str, request: Request, db: DbSession):
    trigger = await db.scalar(select(Trigger).where(Trigger.name == name))
    if trigger is None or not trigger.enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "触发器不存在或未启用")
    if trigger.source_type not in ("webhook", "gitlab"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "该触发器未启用 webhook 触发")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    headers = {k.lower(): v for k, v in request.headers.items()}
    event_input = await map_inbound_input(db, trigger, headers, body)
    idem_key = (request.headers.get("idempotency-key") or "").strip()
    if _duplicate(idem_key):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"accepted": True, "duplicate": True, "trigger": trigger.name},
        )
    schedule_execution(trigger.id, event_input)
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={"accepted": True, "trigger": trigger.name},
    )
