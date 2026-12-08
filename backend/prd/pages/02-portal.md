# 目录、详情与通知

> **Prefix:** `/api`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

对外的目录和详情。浏览、任务搜索、同步、下载、分类、标签、访问选项对未登录开放（OptionalUser 或无用户参数）。评分、订阅、改访问策略、改安装策略、改绑定、上传图标、平台密钥和通知需要登录。作者或管理员才能改图标、访问策略和平台密钥，具体判断在处理函数里。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| GET | `/api/meta/taxonomy` | `taxonomy` | 无登录参数 |
| GET | `/api/meta/package-templates/{kind}` | `package_template` | 无登录参数 |
| GET | `/api/capabilities` | `browse_capabilities` | OptionalUser |
| GET | `/api/capabilities/task-search` | `task_search_capabilities` | OptionalUser |
| GET | `/api/capabilities/sync` | `sync_capabilities` | OptionalUser<br>require_service_scope(user, "sync") |
| GET | `/api/capabilities/{name}/download` | `download_capability` | OptionalUser |
| GET | `/api/meta/categories` | `categories` | OptionalUser |
| GET | `/api/meta/access-options` | `access_options` | OptionalUser |
| GET | `/api/meta/scopes` | `scopes_meta` | 无登录参数 |
| GET | `/api/meta/tags` | `tags_meta` | 无登录参数 |
| GET | `/api/capabilities/{cap_id}` | `capability_detail` | OptionalUser |
| GET | `/api/capabilities/{cap_id}/versions` | `capability_versions` | OptionalUser |
| GET | `/api/capabilities/{cap_id}/package/tree` | `capability_package_tree` | OptionalUser |
| GET | `/api/capabilities/{cap_id}/package/file` | `capability_package_file` | OptionalUser |
| GET | `/api/capabilities/{cap_id}/ratings` | `capability_ratings` | 无登录参数 |
| POST | `/api/capabilities/{cap_id}/ratings` | `create_rating` | CurrentUser |
| POST | `/api/subscriptions` | `subscribe` | CurrentUser |
| POST | `/api/capabilities/{cap_id}/access` | `update_access_policy` | CurrentUser |
| POST | `/api/capabilities/{cap_id}/install-policy` | `update_install_policy` | CurrentUser |
| POST | `/api/capabilities/{cap_id}/binding` | `update_binding` | CurrentUser |
| PUT | `/api/capabilities/{cap_id}/icon` | `upload_capability_icon` | CurrentUser |
| DELETE | `/api/capabilities/{cap_id}/icon` | `delete_capability_icon` | CurrentUser |
| GET | `/api/capabilities/{cap_id}/icon` | `get_capability_icon` | OptionalUser |
| GET | `/api/capabilities/{cap_id}/platform-secrets` | `get_platform_secrets` | CurrentUser |
| PUT | `/api/capabilities/{cap_id}/platform-secrets` | `put_platform_secrets` | CurrentUser |
| DELETE | `/api/capabilities/{cap_id}/platform-secrets/{key_name}` | `remove_platform_secret` | CurrentUser |
| DELETE | `/api/subscriptions` | `unsubscribe` | CurrentUser |
| GET | `/api/notifications` | `notifications` | CurrentUser |
| POST | `/api/notifications/{notification_id}/read` | `read_notification` | CurrentUser |
| POST | `/api/notifications/read-all` | `read_all_notifications` | CurrentUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
