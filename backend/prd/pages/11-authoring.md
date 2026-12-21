# 起草任务

> **Prefix:** `/api/authoring`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

提交一次生成，或创建可轮询的起草任务。需要登录。任务只能由创建者查询这一点 [TBC]，代码只保证要登录。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| POST | `/api/authoring/generate` | `generate` | CurrentUser |
| POST | `/api/authoring/jobs` | `create_job` | CurrentUser |
| GET | `/api/authoring/jobs/{job_id}` | `get_job` | CurrentUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
