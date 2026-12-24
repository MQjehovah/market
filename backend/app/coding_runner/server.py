"""coding-runner 独立 HTTP 服务：只执行编程工具，不包含 Agent 循环或模型调用。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field

from app.coding_runner.executor import (
    PathViolation,
    delete_workspace,
    ensure_workspace,
    execute_tool_in_workspace,
)


class ToolCallRequest(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)
    credential: str | None = None


def _workspace_root(override: str | Path | None = None) -> Path:
    raw = override or os.environ.get("CODING_WORKSPACE_ROOT") or "./data/coding-workspaces"
    path = Path(raw)
    if not path.is_absolute():
        path = Path.cwd() / path
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def create_app(workspace_root: str | Path | None = None, token: str | None = None) -> FastAPI:
    app = FastAPI(title="Market Coding Runner", version="0.1.0")
    root = _workspace_root(workspace_root)
    app.state.workspace_root = root
    app.state.token = (
        token if token is not None else os.environ.get("CODING_RUNNER_TOKEN", "")
    ).strip()

    def check_token(x_runner_token: str | None = Header(default=None)) -> None:
        expected = app.state.token
        if expected and (x_runner_token or "").strip() != expected:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "coding-runner 令牌无效")

    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "service": "coding-runner"}

    @app.post("/workspaces/{workspace_id}/ensure", dependencies=[Depends(check_token)])
    async def ensure(workspace_id: str):
        try:
            ensure_workspace(app.state.workspace_root, workspace_id)
        except PathViolation as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        return {"ok": True, "workspace_id": workspace_id}

    @app.post("/workspaces/{workspace_id}/tools/{tool}", dependencies=[Depends(check_token)])
    async def run_tool(workspace_id: str, tool: str, data: ToolCallRequest):
        try:
            result = await execute_tool_in_workspace(
                app.state.workspace_root,
                workspace_id,
                tool,
                data.args,
                credential=data.credential,
            )
            return result
        except PathViolation as exc:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"路径越界：{exc}") from exc
        except (ValueError, FileNotFoundError, IsADirectoryError) as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"工具执行失败：{exc}") from exc

    @app.delete("/workspaces/{workspace_id}", dependencies=[Depends(check_token)])
    async def remove_workspace(workspace_id: str):
        try:
            await delete_workspace(app.state.workspace_root, workspace_id)
        except PathViolation as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        return {"ok": True}

    return app


app = create_app()
