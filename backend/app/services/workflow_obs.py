"""工作流运行可观测：node_metrics / timeline 写入与预览截断。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from app.models import WorkflowExecution

ProgressSink = Callable[[dict[str, Any]], Awaitable[None] | None]

_TIMELINE_MAX = 500
_PREVIEW_MAX = 500
_ERROR_MAX = 300
_SECRET_KEY_RE = re.compile(
    r"(password|secret|token|api[_-]?key|authorization|ciphertext|credential)",
    re.I,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def preview_value(value: Any, limit: int = _PREVIEW_MAX) -> str:
    """截断预览；对疑似密钥字段做脱敏。"""
    try:
        if isinstance(value, dict):
            cleaned = {
                k: ("***" if _SECRET_KEY_RE.search(str(k) or "") else v)
                for k, v in value.items()
            }
            text = json.dumps(cleaned, ensure_ascii=False, default=str)
        elif isinstance(value, (list, tuple)):
            text = json.dumps(value, ensure_ascii=False, default=str)
        else:
            text = "" if value is None else str(value)
    except Exception:  # noqa: BLE001
        text = str(value)
    text = text.replace("\n", " ").strip()
    return text[:limit]


def ensure_runtime(execution: WorkflowExecution) -> dict[str, Any]:
    rt = execution.runtime
    if not isinstance(rt, dict):
        rt = {}
        execution.runtime = rt
    rt.setdefault("node_metrics", {})
    rt.setdefault("timeline", [])
    rt.setdefault("pending", [])
    rt.setdefault("edge_active", [])
    rt.setdefault("elapsed_ms", 0)
    return rt


def append_timeline(execution: WorkflowExecution, event: dict[str, Any]) -> dict[str, Any]:
    rt = ensure_runtime(execution)
    timeline = rt.get("timeline")
    if not isinstance(timeline, list):
        timeline = []
        rt["timeline"] = timeline
    row = {
        "ts": event.get("ts") or utc_now_iso(),
        "type": str(event.get("type") or ""),
        "node_id": str(event.get("node_id") or ""),
        "status": str(event.get("status") or ""),
        "duration_ms": int(event.get("duration_ms") or 0),
        "error": str(event.get("error") or "")[:_ERROR_MAX],
        "detail": event.get("detail") if isinstance(event.get("detail"), dict) else {},
    }
    timeline.append(row)
    if len(timeline) > _TIMELINE_MAX:
        # 保留首 50 + 尾部，中间丢弃并插标记
        keep_head = 50
        keep_tail = _TIMELINE_MAX - keep_head - 1
        marker = {
            "ts": utc_now_iso(),
            "type": "timeline_truncated",
            "node_id": "",
            "status": "",
            "duration_ms": 0,
            "error": f"dropped {len(timeline) - keep_head - keep_tail} events",
            "detail": {},
        }
        rt["timeline"] = timeline[:keep_head] + [marker] + timeline[-keep_tail:]
    return row


def mark_node_start(
    execution: WorkflowExecution,
    *,
    node_id: str,
    node_type: str = "",
    input_preview: str = "",
    attempt: int = 1,
) -> None:
    rt = ensure_runtime(execution)
    metrics = rt["node_metrics"]
    if not isinstance(metrics, dict):
        metrics = {}
        rt["node_metrics"] = metrics
    prev = metrics.get(node_id) if isinstance(metrics.get(node_id), dict) else {}
    metrics[node_id] = {
        **prev,
        "type": node_type or prev.get("type") or "",
        "started_at": utc_now_iso(),
        "ended_at": "",
        "duration_ms": 0,
        "attempts": max(int(prev.get("attempts") or 0), int(attempt or 1)),
        "status": "running",
        "error": "",
        "input_preview": input_preview or prev.get("input_preview") or "",
        "output_preview": prev.get("output_preview") or "",
    }
    append_timeline(
        execution,
        {
            "type": "node_start" if attempt <= 1 else "node_retry",
            "node_id": node_id,
            "status": "running",
            "detail": {"attempt": attempt, "type": node_type},
        },
    )


def mark_node_end(
    execution: WorkflowExecution,
    *,
    node_id: str,
    status: str,
    started_mono: float | None = None,
    error: str = "",
    output_preview: str = "",
    detail: dict[str, Any] | None = None,
) -> int:
    rt = ensure_runtime(execution)
    metrics = rt.setdefault("node_metrics", {})
    prev = metrics.get(node_id) if isinstance(metrics.get(node_id), dict) else {}
    duration_ms = 0
    if started_mono is not None:
        duration_ms = max(0, int((time.monotonic() - started_mono) * 1000))
    metrics[node_id] = {
        **prev,
        "ended_at": utc_now_iso(),
        "duration_ms": duration_ms,
        "status": status,
        "error": (error or "")[:_ERROR_MAX],
        "output_preview": output_preview or prev.get("output_preview") or "",
    }
    if detail:
        metrics[node_id]["detail"] = detail
    append_timeline(
        execution,
        {
            "type": "node_end",
            "node_id": node_id,
            "status": status,
            "duration_ms": duration_ms,
            "error": error,
            "detail": detail or {},
        },
    )
    return duration_ms


async def emit(sink: ProgressSink | None, event: dict[str, Any]) -> None:
    if sink is None:
        return
    try:
        res = sink(event)
        if hasattr(res, "__await__"):
            await res  # type: ignore[misc]
    except Exception:  # noqa: BLE001
        pass
