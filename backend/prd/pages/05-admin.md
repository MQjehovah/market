# 治理

> **Prefix:** `/api/admin`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

治理接口挂在 /api/admin。先要登录，再在函数体内检查权限键。审核类用 capability.review，用户管理用 admin.users，全站统计用 admin.stats，彻底删除和认证用 require_admin（角色含 *）。`/stats/own` 例外：任何登录用户看自己的发布统计，全站数字仍只在 `/stats`。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| GET | `/api/admin/capabilities` | `list_capabilities` | CurrentUser<br>require_permission(user, "capability.review") |
| GET | `/api/admin/capabilities/{cap_id}/reviews` | `list_capability_reviews` | CurrentUser |
| POST | `/api/admin/capabilities/{cap_id}/review` | `review` | CurrentUser<br>require_permission(user, "capability.review") |
| POST | `/api/admin/capabilities/{cap_id}/deprecate` | `deprecate` | CurrentUser<br>require_permission(user, "capability.review") |
| POST | `/api/admin/capabilities/{cap_id}/archive` | `archive` | CurrentUser<br>require_permission(user, "capability.review") |
| DELETE | `/api/admin/capabilities/{cap_id}` | `soft_delete_capability` | CurrentUser<br>require_permission(user, "capability.review") |
| POST | `/api/admin/capabilities/{cap_id}/restore` | `restore_capability` | CurrentUser<br>require_permission(user, "capability.review") |
| DELETE | `/api/admin/capabilities/{cap_id}/purge` | `purge_capability` | CurrentUser<br>require_admin(user) |
| POST | `/api/admin/capabilities/{cap_id}/verify` | `verify` | CurrentUser<br>require_admin(user) |
| GET | `/api/admin/registry/servers` | `registry_servers` | CurrentUser<br>require_admin(user) |
| POST | `/api/admin/registry/import` | `registry_import` | CurrentUser<br>require_admin(user) |
| GET | `/api/admin/users` | `list_users` | CurrentUser<br>require_permission(user, "admin.users") |
| PATCH | `/api/admin/users/{user_id}` | `update_user` | CurrentUser<br>require_permission(user, "admin.users") |
| DELETE | `/api/admin/users/{user_id}` | `delete_user` | CurrentUser<br>require_permission(user, "admin.users") |
| POST | `/api/admin/users` | `create_user` | CurrentUser<br>require_permission(user, "admin.users") |
| GET | `/api/admin/stats` | `global_stats` | CurrentUser<br>require_permission(user, "admin.stats") |
| GET | `/api/admin/stats/own` | `own_stats` | CurrentUser |
| GET | `/api/admin/permissions` | `list_permission_catalog` | CurrentUser<br>require_permission(user, "admin.roles") |
| GET | `/api/admin/roles` | `admin_list_roles` | CurrentUser<br>require_permission(user, "admin.roles") |
| POST | `/api/admin/roles` | `admin_create_role` | CurrentUser<br>require_permission(user, "admin.roles") |
| PUT | `/api/admin/roles/{name}` | `admin_update_role` | CurrentUser<br>require_permission(user, "admin.roles") |
| DELETE | `/api/admin/roles/{name}` | `admin_delete_role` | CurrentUser<br>require_permission(user, "admin.roles") |
| POST | `/api/admin/retention/prune` | `admin_prune_retention` | CurrentUser<br>require_permission(user, "admin.retention") |
| GET | `/api/admin/service-tokens` | `admin_list_service_tokens` | CurrentUser<br>require_permission(user, "admin.tokens") |
| POST | `/api/admin/service-tokens` | `admin_create_service_token` | CurrentUser<br>require_permission(user, "admin.tokens") |
| POST | `/api/admin/service-tokens/{token_id}/revoke` | `admin_revoke_service_token` | CurrentUser<br>require_permission(user, "admin.tokens") |
| GET | `/api/admin/runtime-settings` | `get_runtime_settings` | CurrentUser<br>require_permission(user, "admin.runtime") |
| PUT | `/api/admin/runtime-settings` | `put_runtime_settings` | CurrentUser<br>require_permission(user, "admin.runtime") |
| GET | `/api/admin/audit-logs` | `list_admin_audit_logs` | CurrentUser<br>require_permission(user, "admin.audit.read") |
| GET | `/api/admin/obo-calls` | `list_obo_calls` | CurrentUser<br>require_permission(user, "admin.audit.read") |
| GET | `/api/admin/workflow-executions` | `admin_list_workflow_executions` | CurrentUser<br>require_permission(user, "admin.audit.read") |
| GET | `/api/admin/workflow-executions/summary` | `admin_workflow_executions_summary` | CurrentUser<br>require_permission(user, "admin.audit.read") |
| GET | `/api/admin/workflow-executions/{exec_id}` | `admin_workflow_execution_detail` | CurrentUser<br>require_permission(user, "admin.audit.read") |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
