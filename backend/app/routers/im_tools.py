"""IM 工作台工具运行时接口（供 im-workspace MCP 连接器回调）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.routers.runtime import RuntimeUser
from app.services.im_tools import call_im_tool

router = APIRouter(prefix="/api/runtime/im", tags=["im-tools"])


async def _respond(
    user, method: str, path: str, params: dict[str, Any] | None = None
) -> JSONResponse:
    status_code, body = await call_im_tool(user, method, path, params=params)
    return JSONResponse(status_code=status_code, content=body)


@router.get("/calendar/events")
async def calendar_events(
    user: RuntimeUser,
    from_time: str = Query("", alias="from", max_length=64),
    to_time: str = Query("", alias="to", max_length=64),
):
    return await _respond(user, "GET", "/api/workspace/calendar/events", {"from": from_time, "to": to_time})


@router.get("/drive/items")
async def drive_items(
    user: RuntimeUser,
    parent_id: str = Query("", alias="parentId", max_length=128),
):
    return await _respond(user, "GET", "/api/workspace/drive/items", {"parentId": parent_id})


@router.get("/meetings")
async def meetings(
    user: RuntimeUser,
    limit: int = Query(20, ge=1, le=50),
):
    return await _respond(user, "GET", "/api/workspace/meetings", {"limit": limit})
