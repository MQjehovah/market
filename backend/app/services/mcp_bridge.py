"""云端 MCP 桥接：从能力包连接 MCP 服务器，把其工具暴露给 Agent 执行器。

跨任务复用见 ``mcp_pool``：同能力+凭据+属主命中池则跳过握手。
"""

import asyncio
import contextlib
import io
import json
import logging
import re
import shutil
import zipfile
from contextlib import AsyncExitStack
from typing import Any

from app.services.mcp_gateway import connect_upstream
from app.services.mcp_pool import get_mcp_pool, make_pool_key, pool_enabled
from app.storage import get_storage

logger = logging.getLogger("market.mcp_bridge")

CONNECT_TIMEOUT = 30
CALL_TIMEOUT = 60


def _sanitize(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z_]", "_", name)[:32] or "mcp"


def _read_package(cap) -> dict[str, bytes]:
    if not getattr(cap, "artifacts", None):
        return {}
    try:
        content = get_storage().open(cap.artifacts[-1].uri).read()
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            return {name: zf.read(name) for name in zf.namelist() if not name.endswith("/")}
    except Exception:  # noqa: BLE001
        return {}


class MCPBridge:
    """一次 Agent/工作流运行期间的 MCP 工具表；上游会话优先租自跨任务池。"""

    def __init__(
        self,
        gateway_loader=None,
        env: dict[str, str] | None = None,
        owner_key: str = "",
    ) -> None:
        self._stack = AsyncExitStack()
        self._servers: dict[str, dict[str, Any]] = {}
        self._tool_map: dict[str, tuple[str, str]] = {}
        self.tool_defs: list[dict[str, Any]] = []
        self.tool_names: list[str] = []
        self._gateway_loader = gateway_loader
        self._env = dict(env or {})
        self._owner_key = (owner_key or "").strip()
        # 保护 AsyncExitStack / 工具表：握手可并行，注册串行
        self._register_lock = asyncio.Lock()
        # 本桥租用的池键（close 时 release）；非池直连不入此集合
        self._pooled_keys: set[str] = set()

    async def connect_capability(
        self,
        mcp_name: str,
        cap,
        env: dict[str, str] | None = None,
        user_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """连接一个 MCP 能力包，返回连接结果信息。

        env：本次连接的平台密钥覆盖层（能力级），优先于实例级 env。
        user_env：用户级凭据（binding=user 时由调用方按提问者解析）：同名键先从
            包内 env 声明中剔除（禁止包内字面量/平台值兜底），再作为覆盖层注入
            占位符解析与 stdio env。
        """
        from app.services.secret_vault import attach_platform_env, merge_user_env_overlay

        files = _read_package(cap)
        raw = files.get("connection.json")
        if raw is None:
            server_raw = files.get("server.json")
            if server_raw is None:
                return {
                    "name": mcp_name,
                    "connected": False,
                    "error": "能力包缺少 connection.json 或 server.json",
                }
            try:
                server = json.loads(server_raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return {"name": mcp_name, "connected": False, "error": "server.json 解析失败"}
            from app.services.packages import _server_json_connection

            conn = _server_json_connection(server)
        else:
            try:
                conn = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return {"name": mcp_name, "connected": False, "error": "connection.json 解析失败"}
        transport = conn.get("transport", "stdio")
        if transport == "gateway":
            if self._gateway_loader is None:
                return {
                    "name": mcp_name,
                    "connected": False,
                    "error": "网关解析器未注入，无法使用 gateway 传输",
                }
            config = await self._gateway_loader(conn.get("server") or "")
            if config is None:
                return {
                    "name": mcp_name,
                    "connected": False,
                    "error": f"网关服务 {conn.get('server') or ''} 不存在",
                }
        elif transport in ("http", "streamable_http", "sse", "stdio"):
            config = {
                "name": mcp_name,
                "transport": "streamable_http" if transport == "http" else transport,
                "url": conn.get("url", ""),
                "headers": conn.get("headers") or {},
                "command": conn.get("command", "python"),
                "args": list(conn.get("args") or []),
                "env": conn.get("env") or {},
                "cwd": conn.get("cwd", ""),
            }
        else:
            return {
                "name": mcp_name,
                "connected": False,
                "error": f"暂不支持 transport={transport}",
            }
        # 出网白名单(防 SSRF): remotes/url 上游连接前校验(灰度, 见 egress 模块)
        if config.get("url"):
            from app.services.egress import enforce_egress

            try:
                enforce_egress(config["url"])
            except Exception as exc:  # noqa: BLE001 — HTTPException 等
                detail = getattr(exc, "detail", str(exc))
                return {"name": mcp_name, "connected": False, "error": f"出网校验失败: {detail}"}
        merged_env, overlay = merge_user_env_overlay(
            config.get("env"), {**self._env, **(env or {})}, user_env
        )
        config = dict(config)
        config["env"] = merged_env
        config = attach_platform_env(config, overlay)

        prefix = f"mcp_{_sanitize(mcp_name)}"
        # 同桥重复 connect 同名：已注册则跳过
        if prefix in self._servers:
            return {
                "name": mcp_name,
                "connected": True,
                "tools": sum(1 for p, _ in self._tool_map.values() if p == prefix),
                "reused": True,
            }

        pool_key = make_pool_key(mcp_name, config, owner_key=self._owner_key)
        use_pool = pool_enabled()

        async def _open():
            cm = connect_upstream(config, files)
            try:
                async with asyncio.timeout(CONNECT_TIMEOUT):
                    session = await cm.__aenter__()
                    tools = (await session.list_tools()).tools
            except Exception:
                with contextlib.suppress(Exception):
                    await cm.__aexit__(None, None, None)
                raise
            return session, cm, tools

        call_lock = None
        created = True
        try:
            if use_pool:
                pooled_entry, created = await get_mcp_pool().acquire(pool_key, _open)
                session, tools = pooled_entry.session, pooled_entry.tools
                call_lock = pooled_entry.call_lock
                pooled = True
            else:
                session, cm, tools = await _open()
                pooled = False
        except Exception as exc:  # noqa: BLE001
            from app.services.mcp_gateway import format_connect_error

            err = format_connect_error(exc)
            logger.error(f"MCP [{mcp_name}] 连接失败: {err}")
            return {"name": mcp_name, "connected": False, "error": err[:800]}

        async with self._register_lock:
            if pooled:
                self._pooled_keys.add(pool_key)
            else:
                self._stack.push_async_exit(cm.__aexit__)
            self._servers[prefix] = {
                "name": mcp_name,
                "session": session,
                "cwd": None,
                "pool_key": pool_key if pooled else "",
                "call_lock": call_lock,
            }
            for tool in tools:
                exposed = f"{prefix}_{tool.name}"
                self._tool_map[exposed] = (prefix, tool.name)
                self.tool_defs.append(
                    {
                        "type": "function",
                        "function": {
                            "name": exposed,
                            "description": f"[MCP {mcp_name}] {tool.description or tool.name}",
                            "parameters": tool.input_schema,
                        },
                    }
                )
                self.tool_names.append(exposed)
        logger.info(
            "MCP [%s] 已连接（%s%s），暴露 %s 个工具",
            mcp_name,
            "池" if pooled else "直连",
            "命中" if pooled and not created else "",
            len(tools),
        )
        return {
            "name": mcp_name,
            "connected": True,
            "tools": len(tools),
            "pooled": pooled,
            "reused": bool(pooled and not created),
        }

    def has_tool(self, name: str) -> bool:
        return name in self._tool_map

    async def call(self, name: str, args: dict[str, Any]) -> str:
        entry = self._tool_map.get(name)
        if entry is None:
            return json.dumps({"ok": False, "error": f"未知连接器工具 {name}"}, ensure_ascii=False)
        prefix, real_name = entry
        server = self._servers.get(prefix)
        if server is None:
            return json.dumps({"ok": False, "error": "连接器不可用"}, ensure_ascii=False)

        async def _do_call():
            return await asyncio.wait_for(
                server["session"].call_tool(real_name, args), timeout=CALL_TIMEOUT
            )

        try:
            lock = server.get("call_lock")
            if lock is not None:
                async with lock:
                    result = await _do_call()
            else:
                result = await _do_call()
            parts = []
            for item in (result.content if hasattr(result, "content") else []):
                text = getattr(item, "text", None)
                if text is not None:
                    parts.append(str(text))
            return "\n".join(parts) or "执行成功"
        except Exception as exc:  # noqa: BLE001
            pool_key = server.get("pool_key") or ""
            if pool_key:
                with contextlib.suppress(Exception):
                    await get_mcp_pool().discard(pool_key)
                self._pooled_keys.discard(pool_key)
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    async def close(self) -> None:
        keys = list(self._pooled_keys)
        self._pooled_keys.clear()
        for key in keys:
            with contextlib.suppress(Exception):
                await get_mcp_pool().release(key)
        try:
            await self._stack.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass
        for info in self._servers.values():
            cwd = info.get("cwd")
            if cwd:
                shutil.rmtree(cwd, ignore_errors=True)
        self._servers.clear()
        self._tool_map.clear()
        self.tool_defs.clear()
        self.tool_names.clear()
