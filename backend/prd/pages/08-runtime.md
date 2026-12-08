# 运行

> **Prefix:** `/api/runtime`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

按能力名实例化专家、调用编排函数、激活技能、连接并调用 MCP。身份是 RuntimeUser：普通用户用自己的令牌；服务令牌必须带 admin scope，代表平台身份而不是某个员工。调用前还有 require_runtime_access，未加入或无权时拒绝。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| POST | `/api/runtime/agents/{name}/instances` | `instantiate` | RuntimeUser |
| POST | `/api/runtime/tools/{name}/invoke` | `invoke` | RuntimeUser |
| POST | `/api/runtime/skills/{name}/activate` | `activate` | RuntimeUser |
| GET | `/api/runtime/agents/{name}/persona` | `agent_persona` | RuntimeUser |
| POST | `/api/runtime/mcp/{name}/install` | `install` | RuntimeUser |
| POST | `/api/runtime/mcp/{name}/connect` | `mcp_connect` | RuntimeUser |
| POST | `/api/runtime/mcp/{name}/call` | `mcp_call` | RuntimeUser |
| GET | `/api/runtime/mcp/discover` | `discover` | RuntimeUser |
| GET | `/api/runtime/health` | `health` | 无登录参数 |
| POST | `/api/runtime/agents/{name}/tasks` | `run_agent_task` | RuntimeUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
