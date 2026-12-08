# 能力编排

> **Prefix:** `/api 与 /api/runtime/workflows`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

创建和更新编排定义、试运行、正式运行、会话、人工审批和取消。除模板列表和外部触发器外都要登录。触发器 `POST /trigger` 签名上没有当前用户，用请求里的令牌鉴权，细节 [TBC]。审批列表是当前用户能处理的暂停节点。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| POST | `/api/workflows` | `create_workflow` | CurrentUser |
| GET | `/api/workflows/templates` | `workflow_templates` | 无登录参数 |
| GET | `/api/workflows/{cap_id}/definition` | `workflow_definition` | CurrentUser |
| PUT | `/api/workflows/{cap_id}` | `update_workflow` | CurrentUser |
| POST | `/api/workflows/{cap_id}/test` | `test_workflow` | CurrentUser |
| POST | `/api/runtime/workflows/{name}/executions` | `run_workflow` | CurrentUser |
| GET | `/api/runtime/workflows/{name}/run-meta` | `workflow_run_meta` | CurrentUser |
| POST | `/api/runtime/workflows/{name}/run` | `run_workflow_app` | CurrentUser |
| GET | `/api/runtime/workflows/{name}/executions` | `list_workflow_executions` | CurrentUser |
| POST | `/api/runtime/workflows/{name}/trigger` | `trigger_workflow` | 无登录参数 |
| POST | `/api/runtime/workflows/{name}/chat` | `chat_workflow` | CurrentUser |
| GET | `/api/runtime/workflows/{name}/conversations` | `list_conversations` | CurrentUser |
| GET | `/api/runtime/workflows/conversations/{conversation_id}/messages` | `conversation_messages` | CurrentUser |
| DELETE | `/api/runtime/workflows/conversations/{conversation_id}` | `delete_conversation` | CurrentUser |
| GET | `/api/runtime/workflows/approvals` | `list_approvals` | CurrentUser |
| POST | `/api/runtime/workflows/executions/{exec_id}/approve` | `approve_execution` | CurrentUser |
| GET | `/api/runtime/workflows/executions/{exec_id}` | `execution_detail` | CurrentUser |
| POST | `/api/runtime/workflows/executions/{exec_id}/cancel` | `cancel_execution` | CurrentUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
