"""Market 内置编程工具：tool defs、工作区 key 与 coding-runner HTTP 客户端。"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import User, UserSecret

logger = logging.getLogger("market.coding_tools")

CODING_TOOL_NAMES = (
    "file",
    "edit",
    "patch",
    "grep",
    "glob",
    "code_search",
    "repo_map",
    "code_diagnostics",
    "git",
    "terminal",
)


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(required or []),
            },
        },
    }


CODING_TOOL_SCHEMAS: list[dict[str, Any]] = [
    _fn(
        "file",
        "读写/列举工作区文件（operation=read/write/append/delete/list/exists）",
        {
            "operation": {"type": "string", "enum": ["read", "write", "append", "delete", "list", "exists"]},
            "path": {"type": "string"},
            "content": {"type": "string"},
            "offset": {"type": "integer"},
            "limit": {"type": "integer"},
        },
        ["operation", "path"],
    ),
    _fn(
        "edit",
        "精确替换文件内容（多处匹配需 replace_all 或提供 edits 列表）",
        {
            "path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"},
            "replace_all": {"type": "boolean"},
            "edits": {"type": "array", "items": {"type": "object"}},
        },
        ["path"],
    ),
    _fn(
        "patch",
        "按多个编辑或 unified diff 原子修改文件",
        {
            "path": {"type": "string"},
            "edits": {"type": "array", "items": {"type": "object"}},
            "patch": {"type": "string"},
        },
        [],
    ),
    _fn(
        "grep",
        "在工作区按正则搜索文件内容",
        {"pattern": {"type": "string"}, "path": {"type": "string"}, "glob": {"type": "string"}, "limit": {"type": "integer"}},
        ["pattern"],
    ),
    _fn(
        "glob",
        "按 glob 模式查找工作区文件",
        {"pattern": {"type": "string"}, "path": {"type": "string"}, "limit": {"type": "integer"}},
        ["pattern"],
    ),
    _fn(
        "code_search",
        "代码内容搜索（工作区内，等价于按正则 grep）",
        {"pattern": {"type": "string"}, "path": {"type": "string"}, "glob": {"type": "string"}, "limit": {"type": "integer"}},
        ["pattern"],
    ),
    _fn(
        "repo_map",
        "生成工作区 Python 文件符号地图（类/函数）",
        {"path": {"type": "string"}, "max_files": {"type": "integer"}},
        [],
    ),
    _fn(
        "code_diagnostics",
        "对工作区 Python/JSON 做静态语法诊断",
        {"path": {"type": "string"}},
        [],
    ),
    _fn(
        "git",
        "工作区内 Git 操作（status/diff/log/add/commit/branch/checkout/clone）",
        {
            "operation": {"type": "string", "enum": ["status", "diff", "log", "add", "commit", "branch", "checkout", "clone"]},
            "message": {"type": "string"},
            "path": {"type": "string"},
            "repo_url": {"type": "string"},
            "branch": {"type": "string"},
            "timeout": {"type": "number"},
        },
        ["operation"],
    ),
    _fn(
        "terminal",
        "在工作区隔离容器内执行命令（带超时与输出截断）",
        {"command": {"type": "string"}, "cwd": {"type": "string"}, "timeout": {"type": "number"}},
        ["command"],
    ),
]

_SCHEMA_BY_NAME = {item["function"]["name"]: item for item in CODING_TOOL_SCHEMAS}


def is_coding_tool(name: str) -> bool:
    return str(name or "") in _SCHEMA_BY_NAME


def coding_tool_def(name: str) -> dict[str, Any] | None:
    return _SCHEMA_BY_NAME.get(str(name or ""))


def workspace_id_for(
    user: Any, conversation_id: str = "", run_id: str = ""
) -> str:
    user_id = str(getattr(user, "id", "") or getattr(user, "username", "") or "")
    scope = str(conversation_id or run_id or "default")
    digest = hashlib.sha256(f"{user_id}:{scope}".encode("utf-8")).hexdigest()
    return f"ws-{digest[:24]}"


class CodingRunnerClient:
    """独立 coding-runner 服务内部 HTTP 客户端。"""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.coding_runner_url or "").rstrip("/")
        self.token = token if token is not None else settings.coding_runner_token
        self.timeout = float(timeout or settings.coding_runner_timeout or 120)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-Runner-Token"] = self.token
        return headers

    async def _request(self, method: str, path: str, *, json_body: dict | None = None) -> dict[str, Any]:
        if not self.base_url:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "未配置 coding-runner 服务地址（CODING_RUNNER_URL）",
            )
        url = f"{self.base_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.request(
                    method, url, headers=self._headers(), json=json_body
                )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                f"coding-runner 服务不可用：{exc}",
            ) from exc
        if resp.status_code >= 400:
            try:
                detail = str(resp.json().get("detail") or "")
            except ValueError:
                detail = resp.text[:300]
            if resp.status_code in (401, 403, 422, 400):
                raise HTTPException(resp.status_code, detail or "coding-runner 拒绝请求")
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"coding-runner 返回 {resp.status_code}: {detail[:300]}",
            )
        try:
            body = resp.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {"result": body}

    async def ensure(self, workspace_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/workspaces/{workspace_id}/ensure")

    async def call(
        self,
        tool: str,
        args: dict[str, Any],
        workspace_id: str,
        *,
        credential: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"args": args or {}}
        if credential:
            body["credential"] = credential
        return await self._request(
            "POST", f"/workspaces/{workspace_id}/tools/{tool}", json_body=body
        )

    async def delete(self, workspace_id: str) -> dict[str, Any]:
        return await self._request("DELETE", f"/workspaces/{workspace_id}")


def get_runner_client() -> CodingRunnerClient:
    return CodingRunnerClient()


async def resolve_git_credential(db: AsyncSession, user: Any) -> str:
    """按用户解析短期 Git 凭据（个人密钥/SSO），不落日志、不设平台通用仓库权限。"""
    from app.services.secret_vault import decrypt_value, secret_is_expired

    user_id = str(getattr(user, "id", "") or "")
    if not user_id:
        return ""
    rows = (
        await db.scalars(
            select(UserSecret)
            .where(UserSecret.user_id == user_id)
            .order_by(UserSecret.updated_at.desc())
        )
    ).all()
    for row in rows:
        key = (row.key_name or "").upper()
        if key not in ("GIT_TOKEN", "GITLAB_TOKEN", "GITHUB_TOKEN", "GIT_CREDENTIAL"):
            continue
        if secret_is_expired(row):
            continue
        try:
            value = decrypt_value(row.ciphertext)
        except Exception:  # noqa: BLE001
            continue
        if value:
            return value
    ciphertext = str(getattr(user, "sso_id_token_ciphertext", "") or "")
    if ciphertext:
        try:
            value = decrypt_value(ciphertext)
        except Exception:  # noqa: BLE001
            value = ""
        if value:
            return value
    return ""


def _clip_result(result: Any, limit: int = 12000) -> str:
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return text
    return text[:limit] + f"…（结果已截断，共 {len(text)} 字符）"


async def call_coding_runner(
    tool: str,
    args: dict[str, Any],
    workspace_id: str,
    *,
    credential: str | None = None,
) -> dict[str, Any]:
    client = get_runner_client()
    return await client.call(tool, args, workspace_id, credential=credential)


async def execute_coding_tool(
    db: AsyncSession,
    user: User,
    prepared: Any,
    tool_name: str,
    args: dict[str, Any],
    *,
    conversation_id: str = "",
    run_id: str = "",
) -> str:
    if not is_coding_tool(tool_name):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"未知编程工具：{tool_name}")
    workspace_id = workspace_id_for(user, conversation_id, run_id)
    credential = None
    if tool_name == "git" and str(args.get("operation") or args.get("action") or "status").lower() == "clone":
        credential = await resolve_git_credential(db, user)
    result = await call_coding_runner(
        tool_name, args or {}, workspace_id, credential=credential
    )
    return _clip_result(result)


async def delete_workspace_for_conversation(user_id: str, conversation_id: str) -> None:
    """会话删除时尽力清理工作区，runner 不可用不影响主流程。"""
    if not conversation_id:
        return
    class _UserRef:
        id = user_id

    workspace_id = workspace_id_for(_UserRef(), conversation_id, "")
    try:
        client = get_runner_client()
        if not client.base_url:
            return
        await client.delete(workspace_id)
    except Exception:  # noqa: BLE001
        logger.warning("coding workspace cleanup failed", exc_info=True)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
