# MCP 网关

> **Prefix:** `/api/admin/mcp-gateway`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

登记、修改、删除和测试 MCP 网关服务。需要登录。是否再要求管理员权限要看函数体里的 require_*；本页若未标出，表示签名上只有登录用户。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| GET | `/api/admin/mcp-gateway/servers` | `list_servers` | CurrentUser<br>require_admin(user) |
| POST | `/api/admin/mcp-gateway/servers` | `create_server` | CurrentUser<br>require_admin(user) |
| PUT | `/api/admin/mcp-gateway/servers/{server_id}` | `update_server` | CurrentUser<br>require_admin(user) |
| DELETE | `/api/admin/mcp-gateway/servers/{server_id}` | `delete_server` | CurrentUser<br>require_admin(user) |
| POST | `/api/admin/mcp-gateway/servers/{server_id}/test` | `test_server` | CurrentUser<br>require_admin(user) |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
