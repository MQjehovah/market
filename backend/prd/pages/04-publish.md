# 发布与协作

> **Prefix:** `/api/publish`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

作者创建草稿、改资料、上传包、提交、撤回、开新版本、邀请协作者和转让。需要登录。不是作者且不是管理员时，改和删会在函数里拒绝。协作者能否编辑由 `_require_cap_editor` 决定。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| GET | `/api/publish/my` | `my_capabilities` | CurrentUser |
| POST | `/api/publish/capabilities` | `create` | CurrentUser |
| PUT | `/api/publish/capabilities/{cap_id}` | `update` | CurrentUser |
| POST | `/api/publish/capabilities/{cap_id}/withdraw` | `withdraw` | CurrentUser |
| POST | `/api/publish/capabilities/{cap_id}/submit` | `submit` | CurrentUser |
| POST | `/api/publish/capabilities/{cap_id}/versions` | `new_version` | CurrentUser |
| GET | `/api/publish/capabilities/{cap_id}/next-version` | `suggest_version` | CurrentUser |
| POST | `/api/publish/capabilities/{cap_id}/edit-draft` | `edit_draft` | CurrentUser |
| POST | `/api/publish/capabilities/{cap_id}/artifact` | `upload_artifact` | CurrentUser |
| GET | `/api/publish/capabilities/{cap_id}/artifact/download` | `download_artifact` | CurrentUser |
| DELETE | `/api/publish/capabilities/{cap_id}` | `remove_capability` | CurrentUser |
| PUT | `/api/publish/capabilities/{cap_id}/package` | `edit_package` | CurrentUser |
| POST | `/api/publish/capabilities/{cap_id}/package/file` | `upload_package_file` | CurrentUser |
| GET | `/api/publish/users/search` | `search_users` | CurrentUser |
| GET | `/api/publish/capabilities/{cap_id}/access` | `capability_access` | CurrentUser |
| GET | `/api/publish/collaborations` | `my_collaborations` | CurrentUser |
| GET | `/api/publish/capabilities/{cap_id}/collaborators` | `capability_collaborators` | CurrentUser |
| POST | `/api/publish/capabilities/{cap_id}/collaborators` | `add_capability_collaborator` | CurrentUser |
| DELETE | `/api/publish/capabilities/{cap_id}/collaborators/{user_id}` | `remove_capability_collaborator` | CurrentUser |
| POST | `/api/publish/capabilities/{cap_id}/transfer` | `transfer_capability` | CurrentUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
