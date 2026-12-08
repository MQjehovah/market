"""用户级连接器的「自家地址 + 调用者令牌」注入。

背景：用户级（`binding=user` / `user_only`）连接器由市场按调用者身份拉起，而不是在
客户端本机跑（网关 relay 对用户级能力一律 403，见 `mcp_gateway.py`）。这类连接器
（如 `codegraph`）需要回调市场拿数据，但它的 env 里没有市场地址与令牌。

桌面内核已经在做同一件事：`localagent/mcps/<name>/connection.json` 里的
`${MARKET_URL}` / `${MARKET_TOKEN}` 由内核托管注入（见 agent `kernel/mcp-env.ts`）。
这里把同一约定补到**服务端执行**路径，让同一份能力包在本机与服务端都能跑。

边界：
- 只在用户级能力上注入，且只注入这两个键；服务端执行、平台身份（服务令牌）不注入
  （服务令牌代表系统，不是提问者本人，注入会让连接器以系统身份回调市场）。
- 令牌只进子进程 env，绝不落日志、不进响应、不进审计。
- 这两个键是平台托管项，永远不算「个人凭据」：`capability_secrets.declared_env_keys`
  会剔除它们，否则用户级能力会被要求先填一堆自己不该管的密钥。
"""
from __future__ import annotations

from app.config import get_settings
from app.services.request_auth import get_request_bearer

# 平台托管键：由内核/市场注入，不是用户个人凭据
SELF_ENV_KEYS: tuple[str, ...] = ("MARKET_URL", "MARKET_TOKEN")


def is_reserved_env_key(key: str) -> bool:
    return str(key or "").strip().upper() in SELF_ENV_KEYS


def self_env_overlay(user=None) -> dict[str, str]:
    """构造注入给用户级连接器的环境变量；缺令牌时只给地址（连接器会 fail-closed）。"""
    from app.services.capability_secrets import is_service_identity

    base = (get_settings().market_self_url or "").strip().rstrip("/")
    env: dict[str, str] = {}
    if base:
        env["MARKET_URL"] = base
    if user is None or is_service_identity(user):
        return env
    bearer = (get_request_bearer() or "").strip()
    if bearer:
        env["MARKET_TOKEN"] = bearer
    return env
