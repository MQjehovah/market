"""公司 IM 只读工具 MCP server（stdio）。

供 Market 专家运行时以机器人身份取证：只读、只访问机器人所在会话。
环境变量（由 Market 平台密钥注入）：

- ``IM_BASE_URL``：IM 服务地址，例如 ``https://ai.xzrobot.com/im`` 或内网地址
- ``IM_APP_KEY``：IM 中该机器人绑定应用的 App Key
"""

from __future__ import annotations

import os
import sys
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.mcpserver import MCPServer

sys.stdout.reconfigure(encoding="utf-8")

mcp = MCPServer("im-agent-tools")

DEFAULT_TIMEOUT = 30.0


def _base_url() -> str:
    return (os.environ.get("IM_BASE_URL") or "").strip().rstrip("/")


def _app_key() -> str:
    return (os.environ.get("IM_APP_KEY") or "").strip()


def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    base = _base_url()
    key = _app_key()
    if not base:
        return {"ok": False, "error": "IM_BASE_URL 未配置"}
    if not key:
        return {"ok": False, "error": "IM_APP_KEY 未配置"}
    clean = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        with httpx.Client(timeout=DEFAULT_TIMEOUT) as client:
            resp = client.get(
                f"{base}{path}",
                params=clean,
                headers={"Authorization": f"Bearer {key}"},
            )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"调用 IM 失败：{exc}"}
    if resp.status_code >= 400:
        detail = ""
        try:
            body = resp.json()
            detail = str(body.get("error") or body) if isinstance(body, dict) else str(body)
        except ValueError:
            detail = resp.text[:300]
        return {"ok": False, "error": f"IM 返回 HTTP {resp.status_code}：{detail[:300]}"}
    try:
        return {"ok": True, "data": resp.json()}
    except ValueError:
        return {"ok": False, "error": "IM 返回内容不是合法 JSON"}


@mcp.tool()
def im_list_conversations(limit: int = 50) -> dict[str, Any]:
    """列出当前机器人所在的会话（群聊/单聊）及最近消息摘要。

    只读工具。只能看到机器人自己作为成员的会话。
    """
    return _get("/api/agent/conversations", {"limit": limit})


@mcp.tool()
def im_get_messages(
    conversation_id: str,
    limit: int = 30,
    before_seq: int | None = None,
) -> dict[str, Any]:
    """读取指定会话的历史消息（按 seq 升序），用于审计取证与上下文核对。

    只读工具。conversation_id 必须来自当前任务提供的 IM 会话信息或会话列表；
    机器人不是该会话成员时返回错误。消息含发送者、时间、正文与附件元数据。
    """
    if not conversation_id.strip():
        return {"ok": False, "error": "conversation_id 不能为空"}
    cid = quote(conversation_id.strip(), safe="")
    return _get(
        f"/api/agent/conversations/{cid}/messages",
        {"limit": limit, "beforeSeq": before_seq},
    )


@mcp.tool()
def im_search_messages(
    query: str,
    conversation_id: str | None = None,
    limit: int = 20,
    before_seq: int | None = None,
) -> dict[str, Any]:
    """在机器人可见的会话中搜索消息正文与附件文件名（中文子串匹配）。

    只读工具。关键词至少 2 个字符；传 conversation_id 可限定到某个会话。
    结果包含消息 ID、会话、发送者、时间与摘要，完整正文请再用 im_get_messages 读取。
    """
    return _get(
        "/api/agent/search/messages",
        {
            "q": query,
            "conversationId": conversation_id,
            "limit": limit,
            "beforeSeq": before_seq,
        },
    )


@mcp.tool()
def im_list_files(
    conversation_id: str,
    limit: int = 50,
    kind: str | None = None,
    before: str | None = None,
) -> dict[str, Any]:
    """列出指定会话中仍可见的附件消息（群文件），用于核对交付物/评审材料。

    只读工具。kind 可选 image/file/voice；已撤回消息的附件不会返回。
    """
    if not conversation_id.strip():
        return {"ok": False, "error": "conversation_id 不能为空"}
    cid = quote(conversation_id.strip(), safe="")
    return _get(
        f"/api/agent/conversations/{cid}/files",
        {"limit": limit, "kind": kind, "before": before},
    )


if __name__ == "__main__":
    mcp.run()
