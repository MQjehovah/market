"""codegraph 运行时接口（`/api/runtime/code/*`）。

市场把 RAG 的只读代码图工具以「调用者身份」暴露出来，供 MCP 连接器
`codegraph` 使用。这里不做业务计算，只做三件事：参数收敛、OBO 转发、信封透出。

授权：前置 `code.read` 由 RAG 判（市场没有代码库概念，也不该有一份会漂移的
权限副本）；市场只保证「一定用调用者自己的身份去问」。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Query
from fastapi.responses import JSONResponse

from app.routers.runtime import RuntimeUser
from app.services.code_graph import call_code_tool

router = APIRouter(prefix="/api/runtime/code", tags=["codegraph"])


def _respond(status_code: int, body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=body)


async def _call(
    user,
    tool: str,
    params: dict[str, Any],
    x_act_as: str | None,
) -> JSONResponse:
    result = await call_code_tool(user, tool, params=params, act_as=x_act_as or "")
    return _respond(result.status_code, result.body)


@router.get("/repos")
async def repos(
    user: RuntimeUser,
    x_act_as: str | None = Header(default=None, alias="X-Act-As"),
):
    return await _call(user, "repos", {}, x_act_as)


@router.get("/repos/{repo_id}")
async def repo_status(
    repo_id: str,
    user: RuntimeUser,
    x_act_as: str | None = Header(default=None, alias="X-Act-As"),
):
    return await _call(user, "repo_status", {"repo_id": repo_id}, x_act_as)


@router.post("/search")
async def search(
    body: dict[str, Any],
    user: RuntimeUser,
    x_act_as: str | None = Header(default=None, alias="X-Act-As"),
):
    return await _call(user, "search", body or {}, x_act_as)


@router.get("/symbol")
async def symbol(
    user: RuntimeUser,
    name: str = Query(..., description="符号名，支持后缀匹配"),
    repo: str = Query("", description="仓库 id"),
    limit: int = Query(20, ge=1, le=50),
    x_act_as: str | None = Header(default=None, alias="X-Act-As"),
):
    return await _call(
        user, "symbol", {"name": name, "repo": repo, "limit": limit}, x_act_as
    )


@router.get("/neighbors")
async def neighbors(
    user: RuntimeUser,
    symbol: str = Query(..., description="符号名或 node_key"),
    repo: str = Query("", description="仓库 id"),
    kinds: str = Query("", description="边类型，逗号分隔"),
    direction: str = Query("both", pattern="^(out|in|both)$"),
    depth: int = Query(1, ge=1, le=2),
    limit: int = Query(200, ge=1, le=500),
    x_act_as: str | None = Header(default=None, alias="X-Act-As"),
):
    return await _call(
        user,
        "neighbors",
        {
            "symbol": symbol,
            "repo": repo,
            "kinds": kinds,
            "direction": direction,
            "depth": depth,
            "limit": limit,
        },
        x_act_as,
    )


@router.get("/impact")
async def impact(
    user: RuntimeUser,
    paths: str = Query(..., description="变更文件相对路径，逗号分隔"),
    repo: str = Query("", description="仓库 id"),
    depth: int = Query(2, ge=1, le=3),
    limit: int = Query(200, ge=1, le=500),
    x_act_as: str | None = Header(default=None, alias="X-Act-As"),
):
    return await _call(
        user,
        "impact",
        {"paths": paths, "repo": repo, "depth": depth, "limit": limit},
        x_act_as,
    )


@router.post("/context")
async def context(
    body: dict[str, Any],
    user: RuntimeUser,
    x_act_as: str | None = Header(default=None, alias="X-Act-As"),
):
    return await _call(user, "context", body or {}, x_act_as)
