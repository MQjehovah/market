# 在线编辑

> **Prefix:** `各类型 /edit`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

专家、技能、编排函数、连接器、规则、命令、Hooks 各有一对读草稿和保存。读取带 OptionalUser，未登录也能看已发布内容里允许公开的部分。保存必须登录，且不是作者也不是管理员时不能写。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| GET | `/api/agents/{name}/edit` | `edit_agent` | OptionalUser |
| PUT | `/api/agents/{name}/edit` | `save_agent_edit` | CurrentUser |
| GET | `/api/rules/{name}/edit` | `edit_rule` | OptionalUser |
| PUT | `/api/rules/{name}/edit` | `save_rule` | CurrentUser |
| GET | `/api/commands/{name}/edit` | `edit_command` | OptionalUser |
| PUT | `/api/commands/{name}/edit` | `save_command` | CurrentUser |
| GET | `/api/hooks/{name}/edit` | `edit_hook` | OptionalUser |
| PUT | `/api/hooks/{name}/edit` | `save_hook` | CurrentUser |
| GET | `/api/mcp/{name}/edit` | `edit_mcp` | OptionalUser |
| PUT | `/api/mcp/{name}/edit` | `save_mcp_edit` | CurrentUser |
| GET | `/api/skills/{name}/edit` | `edit_skill` | OptionalUser |
| PUT | `/api/skills/{name}/edit` | `save_skill_edit` | CurrentUser |
| GET | `/api/tools/{name}/edit` | `edit_tool` | OptionalUser |
| PUT | `/api/tools/{name}/edit` | `save_tool_edit` | CurrentUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
