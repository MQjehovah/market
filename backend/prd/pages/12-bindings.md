# 专家绑定

> **Prefix:** `/api/agents/{name}/bindings`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

给某个专家挂上额外的技能、工具或连接器。需要登录。不是创建者且不是管理员时，绑定服务会拒绝改别人的绑定。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| GET | `/api/agents/{name}/bindings` | `agent_bindings` | CurrentUser |
| POST | `/api/agents/{name}/bindings` | `create_agent_binding` | CurrentUser |
| GET | `/api/agents/{name}/bindings/{binding_id}` | `agent_binding_detail` | CurrentUser |
| PUT | `/api/agents/{name}/bindings/{binding_id}` | `update_agent_binding` | CurrentUser |
| DELETE | `/api/agents/{name}/bindings/{binding_id}` | `remove_agent_binding` | CurrentUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
