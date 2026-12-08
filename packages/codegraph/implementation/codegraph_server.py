"""codegraph MCP 连接器（stdio，JSON-RPC 2.0）——市场能力包实现。

本文件是**上传到市场的包内实现**，不是市场后端源码：包 = `server.json/mcp.json`
+ `connection.json` + `implementation/*.py`，由 `scripts/publish_mcp_capability.py
--package-dir packages/codegraph` 打包上传，产物落在市场 artifact 里（与 gitlab、
dingtalk 等连接器同一分发模型）。市场后端只在 `/api/runtime/code/*` 提供一层
OBO 转发，不认识这个文件。

把 RAG 的只读代码图工具包装成 MCP 工具，供 Agent / IDE 自查代码：
    code_list_repos   可见仓库清单（含索引状态）
    code_repo_status  单仓库索引状态
    code_search       跨仓库符号/语义搜索
    code_symbol       按符号名定位定义
    code_neighbors    类型化边邻居（调用/引用/继承…）
    code_impact       变更文件的影响面
    code_context      组装带预算的上下文包

为什么不直连 RAG：本机安装时内核已托管 `${MARKET_URL}` / `${MARKET_TOKEN}`，
连接器不需要用户再存一份会过期的 RAG 令牌；由市场按调用者身份 OBO 换票，
可见域、权限与审计都留在服务端（见市场 `app/services/code_graph.py`）。

环境变量：
    MARKET_URL        市场地址（桌面内核自动托管注入，默认 http://127.0.0.1:8093）
    MARKET_TOKEN      市场 JWT 或 SSO access_token（内核托管；市场侧执行时按调用者注入）
    CODEGRAPH_ACT_AS  OBO 客户端标识前缀，默认 codegraph-mcp

用法：
    set MARKET_URL=http://127.0.0.1:8093
    set MARKET_TOKEN=<token>
    python codegraph_server.py
    python codegraph_server.py --dump-tools   # 打印 tools 清单（打包工具读取）
"""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import quote

import httpx

MARKET_URL = os.environ.get("MARKET_URL", "http://127.0.0.1:8093").rstrip("/")
TOKEN = (
    os.environ.get("MARKET_SSO_TOKEN", "").strip()
    or os.environ.get("MARKET_TOKEN", "").strip()
)
ACT_AS = (os.environ.get("CODEGRAPH_ACT_AS") or "codegraph-mcp").strip()

PROTOCOL_VERSION = "2025-06-18"
SERVER_VERSION = "1.0.0"
CALL_TIMEOUT = 60


def _headers(tool: str) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        # Agent 标识只用于审计与白名单，不参与授权（授权仍按真实用户）
        "X-Act-As": f"{ACT_AS}:{tool}"[:160],
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return headers


def _api(tool: str, method: str, path: str, **kwargs) -> dict:
    """调用市场运行时接口；非 2xx 也返回信封，让 Agent 看到 error_code。"""
    resp = httpx.request(
        method,
        f"{MARKET_URL}{path}",
        headers=_headers(tool),
        timeout=kwargs.pop("timeout", CALL_TIMEOUT),
        **kwargs,
    )
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        return body
    return {
        "ok": False,
        "error_code": "bad_gateway",
        "message": f"市场返回了非 JSON 响应（HTTP {resp.status_code}）：{resp.text[:200]}",
        "items": [],
        "truncated": False,
    }


def _text(value: str) -> dict:
    return {"content": [{"type": "text", "text": value}]}


_TOOL_LIST = [
    ("code_list_repos", {}, "列出你可见的代码仓库（repo_id、默认分支、索引状态）。先看这个再定位仓库。"),
    ("code_repo_status", {"repo": str}, "查询单个仓库的索引状态：文件数、是否截断、最近索引时间。"),
    ("code_search", {"query": str, "repo": str, "limit": int}, "按符号名或语义搜索代码，返回仓库、文件、行号与符号。"),
    ("code_symbol", {"name": str, "repo": str, "limit": int}, "按符号名（支持后缀匹配）定位定义，用于跳转而不是全文搜索。"),
    ("code_neighbors", {"symbol": str, "repo": str, "kinds": str, "direction": str, "depth": int, "limit": int}, "查调用链/引用/继承等类型化边邻居；depth 最多 2。"),
    ("code_impact", {"paths": str, "repo": str, "depth": int, "limit": int}, "给出变更文件列表，返回受影响符号与文件（变更影响面）。"),
    ("code_context", {"symbols": list, "repo": str, "budget_tokens": int}, "按 token 预算组装若干符号的上下文包（签名+邻居+片段）。"),
]

# 上面这张表只用于人读的概览；MCP 实际暴露的 schema 在 TOOLS，两者由
# tests/test_codegraph_package.py 校验键集合一致，避免改了名字只改一边。



def _string(description: str) -> dict:
    return {"type": "string", "description": description}


def _integer(description: str, default: int | None = None) -> dict:
    schema: dict = {"type": "integer", "description": description}
    if default is not None:
        schema["default"] = default
    return schema


TOOLS = [
    {
        "name": "code_list_repos",
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "description": "列出你可见的代码仓库（repo_id、默认分支、索引状态）。先看这个再定位仓库。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "code_repo_status",
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "description": "查询单个仓库的索引状态：文件数、是否截断、最近索引时间。",
        "inputSchema": {
            "type": "object",
            "properties": {"repo": _string("仓库 id")},
            "required": ["repo"],
        },
    },
    {
        "name": "code_search",
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "description": "按符号名或语义搜索代码，返回仓库、文件、行号与符号。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": _string("自然语言或符号名片段"),
                "repo": _string("仓库 id；留空且只有一个可见仓库时自动选中"),
                "limit": _integer("返回条数", 8),
            },
            "required": ["query"],
        },
    },
    {
        "name": "code_symbol",
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "description": "按符号名（支持后缀匹配）定位定义，用于跳转而不是全文搜索。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": _string("符号名，支持后缀匹配"),
                "repo": _string("仓库 id"),
                "limit": _integer("返回条数", 20),
            },
            "required": ["name"],
        },
    },
    {
        "name": "code_neighbors",
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "description": "查调用链/引用/继承等类型化边邻居；depth 最多 2。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": _string("符号名或 node_key"),
                "repo": _string("仓库 id"),
                "kinds": _string("边类型，逗号分隔；留空表示全部结构边"),
                "direction": {
                    "type": "string",
                    "enum": ["out", "in", "both"],
                    "description": "边的方向",
                    "default": "both",
                },
                "depth": _integer("扩展层数，1–2", 1),
                "limit": _integer("返回条数上限", 200),
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "code_impact",
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "description": "给出变更文件列表，返回受影响符号与文件（变更影响面）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": _string("变更文件相对路径，逗号分隔"),
                "repo": _string("仓库 id"),
                "depth": _integer("扩散层数，1–3", 2),
                "limit": _integer("返回条数上限", 200),
            },
            "required": ["paths"],
        },
    },
    {
        "name": "code_context",
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "description": "按 token 预算组装若干符号的上下文包（签名+邻居+片段）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "符号名或 node_key 列表",
                },
                "repo": _string("仓库 id"),
                "budget_tokens": _integer("上下文预算（token）", 1200),
            },
            "required": ["symbols"],
        },
    },
]


def _handle_tool(name: str, args: dict) -> dict:
    """把 MCP 工具名映射到市场运行时接口。"""
    if name == "code_list_repos":
        return _api("list_repos", "GET", "/api/runtime/code/repos")

    if name == "code_repo_status":
        repo = str(args.get("repo") or "").strip()
        if not repo:
            raise ValueError("repo 不能为空")
        return _api("repo_status", "GET", f"/api/runtime/code/repos/{quote(repo, safe='')}")

    if name == "code_search":
        query = str(args.get("query") or "").strip()
        if not query:
            raise ValueError("query 不能为空")
        payload = {"query": query}
        if str(args.get("repo") or "").strip():
            payload["repo"] = str(args["repo"]).strip()
        if args.get("limit") is not None:
            payload["limit"] = int(args["limit"])
        return _api("search", "POST", "/api/runtime/code/search", json=payload)

    if name == "code_symbol":
        symbol_name = str(args.get("name") or "").strip()
        if not symbol_name:
            raise ValueError("name 不能为空")
        params = {"name": symbol_name}
        if str(args.get("repo") or "").strip():
            params["repo"] = str(args["repo"]).strip()
        if args.get("limit") is not None:
            params["limit"] = int(args["limit"])
        return _api("symbol", "GET", "/api/runtime/code/symbol", params=params)

    if name == "code_neighbors":
        symbol_name = str(args.get("symbol") or "").strip()
        if not symbol_name:
            raise ValueError("symbol 不能为空")
        params = {"symbol": symbol_name}
        for key in ("repo", "kinds", "direction"):
            if str(args.get(key) or "").strip():
                params[key] = str(args[key]).strip()
        for key in ("depth", "limit"):
            if args.get(key) is not None:
                params[key] = int(args[key])
        return _api("neighbors", "GET", "/api/runtime/code/neighbors", params=params)

    if name == "code_impact":
        paths = str(args.get("paths") or "").strip()
        if not paths:
            raise ValueError("paths 不能为空")
        params = {"paths": paths}
        if str(args.get("repo") or "").strip():
            params["repo"] = str(args["repo"]).strip()
        for key in ("depth", "limit"):
            if args.get(key) is not None:
                params[key] = int(args[key])
        return _api("impact", "GET", "/api/runtime/code/impact", params=params)

    if name == "code_context":
        symbols = args.get("symbols") or []
        if not isinstance(symbols, list):
            raise ValueError("symbols 必须是字符串数组")
        payload = {"symbols": [str(item) for item in symbols if str(item).strip()]}
        if not payload["symbols"]:
            raise ValueError("symbols 不能为空")
        if str(args.get("repo") or "").strip():
            payload["repo"] = str(args["repo"]).strip()
        if args.get("budget_tokens") is not None:
            payload["budget_tokens"] = int(args["budget_tokens"])
        return _api("context", "POST", "/api/runtime/code/context", json=payload)

    raise ValueError(f"未知工具：{name}")


def _render(body: dict) -> dict:
    """信封 → MCP 结果：ok=false 一律 isError，文案带上 error_code。"""
    text = json.dumps(body, ensure_ascii=False, indent=2)
    result = _text(text)
    result["isError"] = body.get("ok") is False
    return result


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    if "--dump-tools" in sys.argv[1:]:
        # 供打包脚本（scripts/publish_mcp_capability.py --package-dir）生成 tools.json，
        # 避免 schema 抄一份到 JSON 里、改了实现忘了改元数据。
        print(json.dumps({"tools": TOOLS}, ensure_ascii=False, indent=2))
        return 0

    if not TOKEN:
        sys.stderr.write(
            "[codegraph-mcp] 未设置 MARKET_TOKEN / MARKET_SSO_TOKEN；"
            "调用将被市场拒绝（401）。\n"
        )

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        method = msg.get("method")
        msg_id = msg.get("id")

        if method == "initialize":
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "protocolVersion": PROTOCOL_VERSION,
                            "capabilities": {"tools": {"listChanged": False}},
                            "serverInfo": {
                                "name": "codegraph-mcp",
                                "version": SERVER_VERSION,
                            },
                        },
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            continue

        if method in ("notifications/initialized", "notifications/cancelled"):
            continue

        if method == "ping":
            print(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": {}}), flush=True)
            continue

        if method == "tools/list":
            print(
                json.dumps(
                    {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}},
                    ensure_ascii=False,
                ),
                flush=True,
            )
            continue

        if method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name", "")
            arguments = params.get("arguments") or {}
            try:
                result = _render(_handle_tool(name, arguments))
            except Exception as exc:  # noqa: BLE001
                result = _text(f"调用失败：{exc}")
                result["isError"] = True
            print(
                json.dumps(
                    {"jsonrpc": "2.0", "id": msg_id, "result": result},
                    ensure_ascii=False,
                ),
                flush=True,
            )
            continue

        print(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            ),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
