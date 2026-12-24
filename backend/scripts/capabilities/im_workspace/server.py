"""Rosiwit Talk（公司 IM）工作台只读 MCP server（stdio）。

供零号员工/专家以当前用户身份读取个人日程、云盘、会议历史：
连接器本身不持有 IM 令牌，只携带调用者的 Market 令牌回调
`/api/runtime/im/*`，由 Market 用 OBO 换取 aud=im 的 SSO 令牌访问 IM。

环境变量（由 Market 平台运行时注入）：
- MARKET_URL：Market 服务地址，例如 https://ai.xzrobot.com/market
- MARKET_TOKEN：当前调用者的 Market Bearer（平台托管，按用户注入）
"""

from __future__ import annotations

import os
import sys
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

sys.stdout.reconfigure(encoding="utf-8")

mcp = MCPServer("im-workspace")
DEFAULT_TIMEOUT = 30.0


def _base_url() -> str:
    return (os.environ.get("MARKET_URL") or "").strip().rstrip("/")


def _token() -> str:
    return (os.environ.get("MARKET_TOKEN") or "").strip()


def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    base = _base_url()
    token = _token()
    if not base:
        return {"ok": False, "error": "MARKET_URL 未配置"}
    if not token:
        return {"ok": False, "error": "MARKET_TOKEN 未配置，请使用用户身份调用"}
    clean = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        with httpx.Client(timeout=DEFAULT_TIMEOUT) as client:
            resp = client.get(
                f"{base}{path}",
                params=clean or None,
                headers={"Authorization": f"Bearer {token}"},
            )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"调用 Market 失败：{exc}"}
    try:
        body = resp.json()
    except ValueError:
        body = None
    if resp.status_code >= 400:
        detail = ""
        if isinstance(body, dict):
            detail = str(body.get("error") or body.get("detail") or body)
        else:
            detail = resp.text[:300]
        return {"ok": False, "error": f"Market 返回 HTTP {resp.status_code}：{detail[:300]}"}
    return {"ok": True, "data": body}


@mcp.tool()
def im_list_calendar_events(
    from_time: str = "",
    to_time: str = "",
) -> dict[str, Any]:
    """列出当前用户指定时间范围内的个人日程。

    只读。时间使用 ISO 8601（例如 2026-12-24T00:00:00+08:00）；留空默认现在起 30 天。
    """
    return _get(
        "/api/runtime/im/calendar/events",
        {"from": from_time, "to": to_time},
    )


@mcp.tool()
def im_list_drive_items(parent_id: str = "") -> dict[str, Any]:
    """列出当前用户个人云盘指定目录下的文件和文件夹。

    只读。parent_id 留空列出根目录；只返回当前用户自己的云盘条目。
    """
    return _get("/api/runtime/im/drive/items", {"parentId": parent_id})


@mcp.tool()
def im_list_meetings(limit: int = 20) -> dict[str, Any]:
    """列出当前用户参与过的会议记录（按最近时间倒序，最多 50 条）。

    只读。返回会议主题、状态、时间、创建者等元数据，不含录音/转写。
    """
    return _get("/api/runtime/im/meetings", {"limit": limit})


if __name__ == "__main__":
    mcp.run()
