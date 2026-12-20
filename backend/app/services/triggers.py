"""独立触发层：Trigger（何时/事件）→ Target（agent/workflow）→ Delivery。

与旧 workflow 内置触发器并行存在：本模块只处理 `triggers` 表，不扫描/修改
`workflow.json.trigger`，避免同一工作流被两条链路重复触发。
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
from datetime import datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.a2a.protocol import extract_text
from app.a2a.service import send_task
from app.config import get_settings
from app.database import SessionLocal
from app.models import Trigger, TriggerRun, User
from app.permissions import require_runtime_access, require_workflow_run
from app.services.im_channel import send_im_text
from app.services.marketplace import resolve_capability
from app.services.workflow_triggers import _claim, cron_due, gitlab_trigger_input
from app.services.workflows import execute_workflow, render_value

logger = logging.getLogger("market.triggers")

SOURCE_TYPES = frozenset({"schedule", "webhook", "gitlab"})
TARGET_TYPES = frozenset({"agent", "workflow"})
_NAME_RE = re.compile(r"^[\w.\-]+$", re.UNICODE)
_EVENT_MAX_CHARS = 1000
_OUTPUT_MAX_CHARS = 20000


# ---------------------------------------------------------------------- #
#  校验与序列化
# ---------------------------------------------------------------------- #


def validate_trigger_data(data: dict[str, Any], *, existing: Trigger | None = None) -> dict[str, Any]:
    """合并 existing 后校验并返回规范化字段；非法抛 HTTPException(422)。"""

    def _pick(key: str, default: Any) -> Any:
        if key in data and data[key] is not None:
            return data[key]
        if existing is not None:
            return getattr(existing, key)
        return default

    name = str(_pick("name", "") or "").strip()
    if not name or len(name) > 128 or not _NAME_RE.match(name):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "触发器名称须为 1-128 位字母/数字/下划线/连字符/点（可含中文）",
        )
    source_type = str(_pick("source_type", "schedule") or "").strip().lower()
    if source_type not in SOURCE_TYPES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"不支持的触发源：{source_type}（可选 {sorted(SOURCE_TYPES)}）",
        )
    source_config = _pick("source_config", {})
    if not isinstance(source_config, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "source_config 必须是对象")
    source_config = dict(source_config)
    if source_type == "schedule":
        cron = str(source_config.get("cron") or "").strip()
        if len(cron.split()) != 5:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "schedule 触发器的 source_config.cron 必须是 5 字段 cron",
            )
        source_config["cron"] = cron
        if "input" in source_config and not isinstance(source_config.get("input"), dict):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "source_config.input 必须是对象")
    else:
        token = str(source_config.get("token") or "").strip()
        if not token:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"{source_type} 触发器的 source_config.token 不能为空",
            )
        source_config["token"] = token

    target_type = str(_pick("target_type", "agent") or "").strip().lower()
    if target_type not in TARGET_TYPES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"不支持的目标类型：{target_type}（可选 {sorted(TARGET_TYPES)}）",
        )
    target_name = str(_pick("target_name", "") or "").strip()
    if not target_name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "target_name 不能为空")
    target_version = str(_pick("target_version", "") or "").strip()

    target_input = _pick("target_input", {})
    if target_input is None:
        target_input = {}
    if not isinstance(target_input, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "target_input 必须是对象")

    filter_data = _pick("filter", {})
    if filter_data is None:
        filter_data = {}
    if not isinstance(filter_data, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "filter 必须是对象")

    delivery = _pick("delivery", {})
    if delivery is None:
        delivery = {}
    if not isinstance(delivery, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "delivery 必须是对象")
    delivery = dict(delivery)
    if delivery:
        channel = str(delivery.get("channel") or "").strip().lower()
        if channel != "im":
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"暂只支持 delivery.channel=im（收到：{channel or '空'}）",
            )
        delivery["channel"] = "im"
        if not str(delivery.get("conversationId") or "").strip():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "delivery.conversationId 不能为空"
            )
        if delivery.get("template") is not None and not isinstance(delivery.get("template"), str):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "delivery.template 必须是字符串")

    enabled = _pick("enabled", True)
    if not isinstance(enabled, bool):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enabled 必须是布尔值")
    description = str(_pick("description", "") or "")

    return {
        "name": name,
        "description": description,
        "source_type": source_type,
        "source_config": source_config,
        "filter": dict(filter_data),
        "target_type": target_type,
        "target_name": target_name,
        "target_version": target_version,
        "target_input": dict(target_input),
        "delivery": delivery,
        "enabled": enabled,
    }


def mask_source_config(source_type: str, source_config: dict[str, Any] | None) -> dict[str, Any]:
    """对外展示脱敏：token 永不回显。"""
    cfg = dict(source_config or {})
    if "token" in cfg:
        cfg["token"] = "***"
    return cfg


def serialize_trigger(trigger: Trigger) -> dict[str, Any]:
    return {
        "id": trigger.id,
        "name": trigger.name,
        "description": trigger.description or "",
        "source_type": trigger.source_type,
        "source_config": mask_source_config(trigger.source_type, trigger.source_config),
        "filter": dict(trigger.filter or {}),
        "target_type": trigger.target_type,
        "target_name": trigger.target_name,
        "target_version": trigger.target_version or "",
        "target_input": dict(trigger.target_input or {}),
        "delivery": dict(trigger.delivery or {}),
        "enabled": bool(trigger.enabled),
        "created_by": trigger.created_by,
        "created_at": trigger.created_at.isoformat() if trigger.created_at else "",
        "updated_at": trigger.updated_at.isoformat() if trigger.updated_at else "",
        "last_run_at": trigger.last_run_at.isoformat() if trigger.last_run_at else "",
        "last_status": trigger.last_status or "",
        "last_error": trigger.last_error or "",
        "run_count": int(trigger.run_count or 0),
    }


def serialize_run(run: TriggerRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "trigger_id": run.trigger_id,
        "trigger_name": run.trigger_name,
        "source_type": run.source_type,
        "event": dict(run.event or {}),
        "status": run.status,
        "target_type": run.target_type,
        "target_name": run.target_name,
        "target_ref": run.target_ref or "",
        "output_text": run.output_text or "",
        "error": run.error or "",
        "delivery": dict(run.delivery or {}),
        "created_by": run.created_by or "",
        "started_at": run.started_at.isoformat() if run.started_at else "",
        "finished_at": run.finished_at.isoformat() if run.finished_at else "",
    }


# ---------------------------------------------------------------------- #
#  输入渲染与执行
# ---------------------------------------------------------------------- #


def _trim_value(value: Any, depth: int = 0) -> Any:
    """事件入参入审计记录前裁剪：避免 GitLab diff 等大字段撑爆 run 记录。"""
    if depth > 4:
        return "…"
    if isinstance(value, str):
        return value if len(value) <= _EVENT_MAX_CHARS else value[:_EVENT_MAX_CHARS] + "…"
    if isinstance(value, dict):
        items = list(value.items())[:50]
        return {str(k): _trim_value(v, depth + 1) for k, v in items}
    if isinstance(value, (list, tuple)):
        return [_trim_value(v, depth + 1) for v in list(value)[:20]]
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return str(value)[:_EVENT_MAX_CHARS]


def _render_input(template: Any, event_input: dict[str, Any], trigger: Trigger) -> Any:
    ctx: dict[str, Any] = dict(event_input or {})
    ctx["input"] = event_input or {}
    ctx["trigger"] = {
        "id": trigger.id,
        "name": trigger.name,
        "source_type": trigger.source_type,
    }
    return render_value(template, ctx)


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _agent_task(params: dict[str, Any]) -> tuple[str, list[dict[str, str]] | None]:
    text = params.get("task")
    if text is None:
        text = params.get("text")
    if text is None:
        text = params.get("prompt")
    if text is None:
        text = json.dumps(params, ensure_ascii=False)
    extra = params.get("extra_deps") if isinstance(params.get("extra_deps"), list) else None
    return _stringify(text), extra


def _workflow_output_text(execution: Any) -> str:
    outputs = execution.outputs if isinstance(getattr(execution, "outputs", None), dict) else {}
    answer = outputs.get("_answer")
    if isinstance(answer, str) and answer.strip():
        return answer[:_OUTPUT_MAX_CHARS]
    raw = json.dumps(outputs, ensure_ascii=False)
    return raw[:_OUTPUT_MAX_CHARS]


def _error_text(exc: Exception) -> str:
    if isinstance(exc, HTTPException):
        return str(exc.detail)[:1000]
    return (str(exc) or type(exc).__name__)[:1000]


async def _deliver(
    trigger: Trigger, event_input: dict[str, Any], output_text: str
) -> dict[str, Any]:
    cfg = trigger.delivery or {}
    channel = str(cfg.get("channel") or "").strip().lower()
    if not channel:
        return {}
    if channel != "im":
        return {"channel": channel, "ok": False, "error": f"不支持的投递通道：{channel}"}
    conversation_id = str(cfg.get("conversationId") or "").strip()
    if not conversation_id:
        return {"channel": "im", "ok": False, "error": "缺少 conversationId"}
    bot_id = str(cfg.get("botId") or get_settings().im_channel_bot_id or "").strip()
    text = output_text
    template = cfg.get("template")
    if isinstance(template, str) and template.strip():
        ctx: dict[str, Any] = dict(event_input or {})
        ctx.update(
            {
                "result": output_text,
                "output": output_text,
                "input": event_input or {},
                "trigger": {"id": trigger.id, "name": trigger.name},
            }
        )
        rendered = render_value(template, ctx)
        text = rendered if isinstance(rendered, str) else _stringify(rendered)
    if not (text or "").strip():
        text = "（无输出）"
    try:
        ok = bool(await send_im_text(conversation_id, bot_id, text))
        return {
            "channel": "im",
            "conversationId": conversation_id,
            "botId": bot_id,
            "ok": ok,
            "error": "" if ok else "IM 回写失败",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "channel": "im",
            "conversationId": conversation_id,
            "botId": bot_id,
            "ok": False,
            "error": _error_text(exc),
        }


async def execute_trigger(
    db: AsyncSession,
    trigger: Trigger,
    event_input: dict[str, Any] | None = None,
    *,
    source_type: str | None = None,
) -> TriggerRun:
    """执行一次触发器：落 TriggerRun、运行目标 agent/workflow、按配置投递。"""
    event_input = dict(event_input or {})
    run = TriggerRun(
        trigger_id=trigger.id,
        trigger_name=trigger.name,
        source_type=source_type or trigger.source_type,
        event=_trim_value(event_input),
        status="running",
        target_type=trigger.target_type,
        target_name=trigger.target_name,
        created_by=trigger.created_by,
    )
    db.add(run)
    await db.flush()

    output_text = ""
    error_text = ""
    target_ref = ""
    delivery_result: dict[str, Any] = {}
    try:
        user = await db.get(User, trigger.created_by)
        if user is None or not user.is_active:
            raise RuntimeError("触发器所属用户不存在或已禁用")
        if trigger.target_type == "agent":
            cap = await resolve_capability(
                db, user, trigger.target_name, trigger.target_version or None
            )
            if cap.type != "agent":
                raise RuntimeError(f"目标能力 {trigger.target_name} 不是 agent")
            await require_runtime_access(user, cap, db)
            params = _render_input(trigger.target_input or {}, event_input, trigger)
            if not isinstance(params, dict):
                raise RuntimeError("target_input 渲染结果必须是对象")
            task_text, extra_deps = _agent_task(params)
            task = await send_task(
                db,
                user,
                cap,
                client_task_id=f"trg:{trigger.id}:{run.id}"[:128],
                message={"role": "user", "parts": [{"type": "text", "text": task_text}]},
                metadata={
                    "source": "trigger",
                    "triggerId": trigger.id,
                    "triggerName": trigger.name,
                    "triggerRunId": run.id,
                },
                extra_deps=extra_deps,
            )
            target_ref = task.id
            output_text = extract_text(task.output_message or {})[:_OUTPUT_MAX_CHARS]
            if task.state != "completed":
                raise RuntimeError(f"A2A 任务未完成（{task.state}）：{output_text[:300]}")
        elif trigger.target_type == "workflow":
            cap = await resolve_capability(
                db, user, trigger.target_name, trigger.target_version or None
            )
            if cap.type != "workflow":
                raise RuntimeError(f"目标能力 {trigger.target_name} 不是 workflow")
            await require_workflow_run(user, cap, db)
            params = _render_input(trigger.target_input or {}, event_input, trigger)
            if not isinstance(params, dict):
                params = {"input": params}
            execution = await execute_workflow(db, user, cap, params)
            target_ref = execution.id
            output_text = _workflow_output_text(execution)
            if execution.state != "succeeded":
                detail = (execution.error or "").strip()
                raise RuntimeError(f"工作流执行未成功（{execution.state}）{('：' + detail) if detail else ''}")
        else:
            raise RuntimeError(f"未知目标类型：{trigger.target_type}")
        run.status = "succeeded"
    except Exception as exc:  # noqa: BLE001
        error_text = _error_text(exc)
        run.status = "failed"
        run.error = error_text
        logger.warning("触发器执行失败 %s: %s", trigger.name, error_text)

    if run.status == "succeeded" and trigger.delivery:
        delivery_result = await _deliver(trigger, event_input, output_text)

    run.output_text = output_text
    run.target_ref = target_ref
    run.error = error_text
    run.delivery = delivery_result
    run.finished_at = datetime.now()
    trigger.last_run_at = run.finished_at
    trigger.last_status = run.status
    trigger.last_error = error_text[:1000]
    trigger.run_count = int(trigger.run_count or 0) + 1
    await db.commit()
    await db.refresh(run)
    return run


# ---------------------------------------------------------------------- #
#  入站事件映射
# ---------------------------------------------------------------------- #


async def map_inbound_input(
    db: AsyncSession,
    trigger: Trigger,
    headers: dict[str, str],
    body: Any,
) -> dict[str, Any]:
    """按触发器 source_type 校验入站凭据并映射为事件输入。"""
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if trigger.source_type == "gitlab":
        cfg = dict(trigger.source_config or {})
        return await gitlab_trigger_input(db, {"token": cfg.get("token") or ""}, headers, body or {})
    if trigger.source_type == "webhook":
        token = str((trigger.source_config or {}).get("token") or "")
        provided = headers.get("x-trigger-token") or ""
        if not token or not hmac.compare_digest(token, provided):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "无效的 X-Trigger-Token")
        data = body if isinstance(body, dict) else {}
        inp = data.get("input")
        return inp if isinstance(inp, dict) else data
    raise HTTPException(status.HTTP_403_FORBIDDEN, "该触发器未启用 webhook 触发")


# ---------------------------------------------------------------------- #
#  后台执行（webhook 立即 202）
# ---------------------------------------------------------------------- #

_bg_tasks: set[asyncio.Task[Any]] = set()


def schedule_execution(trigger_id: str, event_input: dict[str, Any]) -> asyncio.Task[Any]:
    async def _runner() -> None:
        try:
            async with SessionLocal() as db:
                trigger = await db.get(Trigger, trigger_id)
                if trigger is None or not trigger.enabled:
                    logger.warning("触发器不存在或已停用，跳过后台执行：%s", trigger_id)
                    return
                await execute_trigger(db, trigger, event_input)
        except Exception:  # noqa: BLE001
            logger.exception("触发器后台执行异常：%s", trigger_id)

    task = asyncio.create_task(_runner(), name=f"trigger-run-{trigger_id[:8]}")
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task


async def wait_for_idle() -> None:
    """等待当前进程内所有后台触发任务结束（测试用）。"""
    while _bg_tasks:
        await asyncio.gather(*list(_bg_tasks), return_exceptions=True)


# ---------------------------------------------------------------------- #
#  定时调度（独立于旧 workflow trigger 扫描）
# ---------------------------------------------------------------------- #

_sched_task: asyncio.Task[Any] | None = None
_sched_stop: asyncio.Event | None = None
_last_stamp: dict[str, str] = {}


async def run_due(now: datetime | None = None) -> int:
    """扫描启用中的 schedule 触发器并执行到期项；同一 (触发器, 分钟) 只跑一次。"""
    current = (now or datetime.now()).replace(second=0, microsecond=0)
    stamp = current.strftime("%Y-%m-%d %H:%M")
    ran = 0
    async with SessionLocal() as db:
        triggers = (
            await db.scalars(
                select(Trigger).where(
                    Trigger.enabled.is_(True), Trigger.source_type == "schedule"
                )
            )
        ).all()
        for trigger in triggers:
            expr = str((trigger.source_config or {}).get("cron") or "")
            if not expr or not cron_due(expr, current):
                continue
            if _last_stamp.get(trigger.id) == stamp:
                continue
            if not _claim(f"trigger-{trigger.id}", stamp):
                continue
            _last_stamp[trigger.id] = stamp
            event_input = dict((trigger.source_config or {}).get("input") or {})
            event_input.setdefault("triggered_at", current.isoformat(timespec="seconds"))
            event_input.setdefault("source", "schedule")
            try:
                await execute_trigger(db, trigger, event_input)
                ran += 1
            except Exception:  # noqa: BLE001
                logger.exception("定时触发器执行异常：%s", trigger.name)
    return ran


def start_trigger_scheduler() -> None:
    global _sched_task, _sched_stop
    if _sched_task is not None:
        return
    stop = asyncio.Event()
    _sched_stop = stop

    async def _loop() -> None:
        while True:
            try:
                await run_due()
            except Exception:  # noqa: BLE001
                logger.warning("触发层调度循环异常", exc_info=True)
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
                return
            except asyncio.TimeoutError:
                continue

    _sched_task = asyncio.create_task(_loop(), name="trigger-scheduler")
    logger.info("触发层定时调度已启动（每 60s 扫描 triggers 表）")


async def stop_trigger_scheduler(timeout: float = 5.0) -> None:
    global _sched_task, _sched_stop
    task, _sched_task = _sched_task, None
    stop, _sched_stop = _sched_stop, None
    if task is None:
        return
    if stop is not None:
        stop.set()
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout)
    except asyncio.TimeoutError:
        logger.warning("触发层调度停止超时，强制取消")
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
