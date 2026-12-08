# 代码图转发

> **Prefix:** `/api/runtime/code`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

把调用者身份原样转给 RAG 的只读代码图。市场不保存代码库权限。七个接口都用 RuntimeUser。查询参数和返回信封与 RAG 工具契约一致，字段表 [TBC]。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| GET | `/api/runtime/code/repos` | `repos` | RuntimeUser |
| GET | `/api/runtime/code/repos/{repo_id}` | `repo_status` | RuntimeUser |
| POST | `/api/runtime/code/search` | `search` | RuntimeUser |
| GET | `/api/runtime/code/symbol` | `symbol` | RuntimeUser |
| GET | `/api/runtime/code/neighbors` | `neighbors` | RuntimeUser |
| GET | `/api/runtime/code/impact` | `impact` | RuntimeUser |
| POST | `/api/runtime/code/context` | `context` | RuntimeUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
