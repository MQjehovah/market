# 组装专家

> **Prefix:** `/api/assemble`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

用已有能力组装一个新专家。需要登录。依赖哪些类型、缺包时如何失败，以组装服务的返回为准，请求字段 [TBC]。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| POST | `/api/assemble/agents` | `create_assembled_agent` | CurrentUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
