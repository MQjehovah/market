# 接口清单

共 171 个处理函数。路径已拼上路由器前缀。

| Module | Method | Path | Auth |
|--------|--------|------|------|
| admin | GET | `/api/admin/capabilities` | CurrentUser, require_permission(user, "capability.review") |
| admin | GET | `/api/admin/capabilities/{cap_id}/reviews` | CurrentUser |
| admin | POST | `/api/admin/capabilities/{cap_id}/review` | CurrentUser, require_permission(user, "capability.review") |
| admin | POST | `/api/admin/capabilities/{cap_id}/deprecate` | CurrentUser, require_permission(user, "capability.review") |
| admin | POST | `/api/admin/capabilities/{cap_id}/archive` | CurrentUser, require_permission(user, "capability.review") |
| admin | DELETE | `/api/admin/capabilities/{cap_id}` | CurrentUser, require_permission(user, "capability.review") |
| admin | POST | `/api/admin/capabilities/{cap_id}/restore` | CurrentUser, require_permission(user, "capability.review") |
| admin | DELETE | `/api/admin/capabilities/{cap_id}/purge` | CurrentUser, require_admin(user) |
| admin | POST | `/api/admin/capabilities/{cap_id}/verify` | CurrentUser, require_admin(user) |
| admin | GET | `/api/admin/registry/servers` | CurrentUser, require_admin(user) |
| admin | POST | `/api/admin/registry/import` | CurrentUser, require_admin(user) |
| admin | GET | `/api/admin/users` | CurrentUser, require_permission(user, "admin.users") |
| admin | PATCH | `/api/admin/users/{user_id}` | CurrentUser, require_permission(user, "admin.users") |
| admin | DELETE | `/api/admin/users/{user_id}` | CurrentUser, require_permission(user, "admin.users") |
| admin | POST | `/api/admin/users` | CurrentUser, require_permission(user, "admin.users") |
| admin | GET | `/api/admin/stats` | CurrentUser, require_permission(user, "admin.stats") |
| admin | GET | `/api/admin/stats/own` | CurrentUser |
| admin | GET | `/api/admin/permissions` | CurrentUser, require_permission(user, "admin.roles") |
| admin | GET | `/api/admin/roles` | CurrentUser, require_permission(user, "admin.roles") |
| admin | POST | `/api/admin/roles` | CurrentUser, require_permission(user, "admin.roles") |
| admin | PUT | `/api/admin/roles/{name}` | CurrentUser, require_permission(user, "admin.roles") |
| admin | DELETE | `/api/admin/roles/{name}` | CurrentUser, require_permission(user, "admin.roles") |
| admin | POST | `/api/admin/retention/prune` | CurrentUser, require_permission(user, "admin.retention") |
| admin | GET | `/api/admin/service-tokens` | CurrentUser, require_permission(user, "admin.tokens") |
| admin | POST | `/api/admin/service-tokens` | CurrentUser, require_permission(user, "admin.tokens") |
| admin | POST | `/api/admin/service-tokens/{token_id}/revoke` | CurrentUser, require_permission(user, "admin.tokens") |
| admin | GET | `/api/admin/runtime-settings` | CurrentUser, require_permission(user, "admin.runtime") |
| admin | PUT | `/api/admin/runtime-settings` | CurrentUser, require_permission(user, "admin.runtime") |
| admin | GET | `/api/admin/audit-logs` | CurrentUser, require_permission(user, "admin.audit.read") |
| admin | GET | `/api/admin/obo-calls` | CurrentUser, require_permission(user, "admin.audit.read") |
| admin | GET | `/api/admin/workflow-executions` | CurrentUser, require_permission(user, "admin.audit.read") |
| admin | GET | `/api/admin/workflow-executions/summary` | CurrentUser, require_permission(user, "admin.audit.read") |
| admin | GET | `/api/admin/workflow-executions/{exec_id}` | CurrentUser, require_permission(user, "admin.audit.read") |
| editors | GET | `/api/agents/{name}/edit` | OptionalUser |
| editors | PUT | `/api/agents/{name}/edit` | CurrentUser |
| assemble | POST | `/api/assemble/agents` | CurrentUser |
| auth | POST | `/api/auth/login` | 无登录参数 |
| auth | GET | `/api/auth/sso/config` | 无登录参数 |
| auth | GET | `/api/auth/sso/start` | 无登录参数 |
| auth | GET | `/api/auth/oidc/callback` | 无登录参数 |
| auth | GET | `/api/auth/me` | CurrentUser |
| auth | POST | `/api/auth/change-password` | CurrentUser |
| authoring | POST | `/api/authoring/generate` | CurrentUser |
| authoring | POST | `/api/authoring/jobs` | CurrentUser |
| authoring | GET | `/api/authoring/jobs/{job_id}` | CurrentUser |
| bindings | GET | `/api/agents/{name}/bindings` | CurrentUser |
| bindings | POST | `/api/agents/{name}/bindings` | CurrentUser |
| bindings | GET | `/api/agents/{name}/bindings/{binding_id}` | CurrentUser |
| bindings | PUT | `/api/agents/{name}/bindings/{binding_id}` | CurrentUser |
| bindings | DELETE | `/api/agents/{name}/bindings/{binding_id}` | CurrentUser |
| code_graph | GET | `/api/runtime/code/repos` | RuntimeUser |
| code_graph | GET | `/api/runtime/code/repos/{repo_id}` | RuntimeUser |
| code_graph | POST | `/api/runtime/code/search` | RuntimeUser |
| code_graph | GET | `/api/runtime/code/symbol` | RuntimeUser |
| code_graph | GET | `/api/runtime/code/neighbors` | RuntimeUser |
| code_graph | GET | `/api/runtime/code/impact` | RuntimeUser |
| code_graph | POST | `/api/runtime/code/context` | RuntimeUser |
| editors | GET | `/api/rules/{name}/edit` | OptionalUser |
| editors | PUT | `/api/rules/{name}/edit` | CurrentUser |
| editors | GET | `/api/commands/{name}/edit` | OptionalUser |
| editors | PUT | `/api/commands/{name}/edit` | CurrentUser |
| editors | GET | `/api/hooks/{name}/edit` | OptionalUser |
| editors | PUT | `/api/hooks/{name}/edit` | CurrentUser |
| editors | GET | `/api/mcp/{name}/edit` | OptionalUser |
| editors | PUT | `/api/mcp/{name}/edit` | CurrentUser |
| mcp_gateway | GET | `/api/admin/mcp-gateway/servers` | CurrentUser, require_admin(user) |
| mcp_gateway | POST | `/api/admin/mcp-gateway/servers` | CurrentUser, require_admin(user) |
| mcp_gateway | PUT | `/api/admin/mcp-gateway/servers/{server_id}` | CurrentUser, require_admin(user) |
| mcp_gateway | DELETE | `/api/admin/mcp-gateway/servers/{server_id}` | CurrentUser, require_admin(user) |
| mcp_gateway | POST | `/api/admin/mcp-gateway/servers/{server_id}/test` | CurrentUser, require_admin(user) |
| my | GET | `/api/my/capabilities` | CurrentUser |
| my | GET | `/api/my/host-sync` | CurrentUser |
| my | POST | `/api/my/capabilities` | CurrentUser |
| my | PATCH | `/api/my/capabilities/{capability_id}` | CurrentUser |
| my | DELETE | `/api/my/capabilities/{capability_id}` | CurrentUser |
| my | GET | `/api/my/subscriptions` | CurrentUser |
| my | GET | `/api/my/secrets` | CurrentUser |
| my | PUT | `/api/my/secrets` | CurrentUser |
| my | PUT | `/api/my/secrets/bulk` | CurrentUser |
| my | GET | `/api/my/secrets/status` | CurrentUser |
| my | DELETE | `/api/my/secrets/{secret_id}` | CurrentUser |
| portal | GET | `/api/meta/taxonomy` | 无登录参数 |
| portal | GET | `/api/meta/package-templates/{kind}` | 无登录参数 |
| portal | GET | `/api/capabilities` | OptionalUser |
| portal | GET | `/api/capabilities/task-search` | OptionalUser |
| portal | GET | `/api/capabilities/sync` | OptionalUser, require_service_scope(user, "sync") |
| portal | GET | `/api/capabilities/{name}/download` | OptionalUser |
| portal | GET | `/api/meta/categories` | OptionalUser |
| portal | GET | `/api/meta/access-options` | OptionalUser |
| portal | GET | `/api/meta/scopes` | 无登录参数 |
| portal | GET | `/api/meta/tags` | 无登录参数 |
| portal | GET | `/api/capabilities/{cap_id}` | OptionalUser |
| portal | GET | `/api/capabilities/{cap_id}/versions` | OptionalUser |
| portal | GET | `/api/capabilities/{cap_id}/package/tree` | OptionalUser |
| portal | GET | `/api/capabilities/{cap_id}/package/file` | OptionalUser |
| portal | GET | `/api/capabilities/{cap_id}/ratings` | 无登录参数 |
| portal | POST | `/api/capabilities/{cap_id}/ratings` | CurrentUser |
| portal | POST | `/api/subscriptions` | CurrentUser |
| portal | POST | `/api/capabilities/{cap_id}/access` | CurrentUser |
| portal | POST | `/api/capabilities/{cap_id}/install-policy` | CurrentUser |
| portal | POST | `/api/capabilities/{cap_id}/binding` | CurrentUser |
| portal | PUT | `/api/capabilities/{cap_id}/icon` | CurrentUser |
| portal | DELETE | `/api/capabilities/{cap_id}/icon` | CurrentUser |
| portal | GET | `/api/capabilities/{cap_id}/icon` | OptionalUser |
| portal | GET | `/api/capabilities/{cap_id}/platform-secrets` | CurrentUser |
| portal | PUT | `/api/capabilities/{cap_id}/platform-secrets` | CurrentUser |
| portal | DELETE | `/api/capabilities/{cap_id}/platform-secrets/{key_name}` | CurrentUser |
| portal | DELETE | `/api/subscriptions` | CurrentUser |
| portal | GET | `/api/notifications` | CurrentUser |
| portal | POST | `/api/notifications/{notification_id}/read` | CurrentUser |
| portal | POST | `/api/notifications/read-all` | CurrentUser |
| publish | GET | `/api/publish/my` | CurrentUser |
| publish | POST | `/api/publish/capabilities` | CurrentUser |
| publish | PUT | `/api/publish/capabilities/{cap_id}` | CurrentUser |
| publish | POST | `/api/publish/capabilities/{cap_id}/withdraw` | CurrentUser |
| publish | POST | `/api/publish/capabilities/{cap_id}/submit` | CurrentUser |
| publish | POST | `/api/publish/capabilities/{cap_id}/versions` | CurrentUser |
| publish | GET | `/api/publish/capabilities/{cap_id}/next-version` | CurrentUser |
| publish | POST | `/api/publish/capabilities/{cap_id}/edit-draft` | CurrentUser |
| publish | POST | `/api/publish/capabilities/{cap_id}/artifact` | CurrentUser |
| publish | GET | `/api/publish/capabilities/{cap_id}/artifact/download` | CurrentUser |
| publish | DELETE | `/api/publish/capabilities/{cap_id}` | CurrentUser |
| publish | PUT | `/api/publish/capabilities/{cap_id}/package` | CurrentUser |
| publish | POST | `/api/publish/capabilities/{cap_id}/package/file` | CurrentUser |
| publish | GET | `/api/publish/users/search` | CurrentUser |
| publish | GET | `/api/publish/capabilities/{cap_id}/access` | CurrentUser |
| publish | GET | `/api/publish/collaborations` | CurrentUser |
| publish | GET | `/api/publish/capabilities/{cap_id}/collaborators` | CurrentUser |
| publish | POST | `/api/publish/capabilities/{cap_id}/collaborators` | CurrentUser |
| publish | DELETE | `/api/publish/capabilities/{cap_id}/collaborators/{user_id}` | CurrentUser |
| publish | POST | `/api/publish/capabilities/{cap_id}/transfer` | CurrentUser |
| runtime | POST | `/api/runtime/agents/{name}/instances` | RuntimeUser |
| runtime | POST | `/api/runtime/tools/{name}/invoke` | RuntimeUser |
| runtime | POST | `/api/runtime/skills/{name}/activate` | RuntimeUser |
| runtime | GET | `/api/runtime/agents/{name}/persona` | RuntimeUser |
| runtime | POST | `/api/runtime/mcp/{name}/install` | RuntimeUser |
| runtime | POST | `/api/runtime/mcp/{name}/connect` | RuntimeUser |
| runtime | POST | `/api/runtime/mcp/{name}/call` | RuntimeUser |
| runtime | GET | `/api/runtime/mcp/discover` | RuntimeUser |
| runtime | GET | `/api/runtime/health` | 无登录参数 |
| runtime | POST | `/api/runtime/agents/{name}/tasks` | RuntimeUser |
| editors | GET | `/api/skills/{name}/edit` | OptionalUser |
| editors | PUT | `/api/skills/{name}/edit` | CurrentUser |
| editors | GET | `/api/tools/{name}/edit` | OptionalUser |
| editors | PUT | `/api/tools/{name}/edit` | CurrentUser |
| workflows | POST | `/api/workflows` | CurrentUser |
| workflows | GET | `/api/workflows/templates` | 无登录参数 |
| workflows | GET | `/api/workflows/{cap_id}/definition` | CurrentUser |
| workflows | PUT | `/api/workflows/{cap_id}` | CurrentUser |
| workflows | POST | `/api/workflows/{cap_id}/test` | CurrentUser |
| workflows | POST | `/api/runtime/workflows/{name}/executions` | CurrentUser |
| workflows | GET | `/api/runtime/workflows/{name}/run-meta` | CurrentUser |
| workflows | POST | `/api/runtime/workflows/{name}/run` | CurrentUser |
| workflows | GET | `/api/runtime/workflows/{name}/executions` | CurrentUser |
| workflows | POST | `/api/runtime/workflows/{name}/trigger` | 无登录参数 |
| workflows | POST | `/api/runtime/workflows/{name}/chat` | CurrentUser |
| workflows | GET | `/api/runtime/workflows/{name}/conversations` | CurrentUser |
| workflows | GET | `/api/runtime/workflows/conversations/{conversation_id}/messages` | CurrentUser |
| workflows | DELETE | `/api/runtime/workflows/conversations/{conversation_id}` | CurrentUser |
| workflows | GET | `/api/runtime/workflows/approvals` | CurrentUser |
| workflows | POST | `/api/runtime/workflows/executions/{exec_id}/approve` | CurrentUser |
| workflows | GET | `/api/runtime/workflows/executions/{exec_id}` | CurrentUser |
| workflows | POST | `/api/runtime/workflows/executions/{exec_id}/cancel` | CurrentUser |
| a2a | GET | `/api/a2a/agents` | OptionalUser |
| a2a | GET | `/api/a2a/agents/{cap_id}/card` | OptionalUser |
| a2a | GET | `/api/a2a/agents/{cap_id}` | OptionalUser |
| a2a | GET | `/api/a2a/agents/{cap_id}/a2a` | OptionalUser |
| a2a | POST | `/api/a2a/agents/{cap_id}/a2a` | CurrentUser |
| a2a | GET | `/api/a2a/tasks/{task_id}` | CurrentUser |
| a2a | GET | `/api/a2a/meta-card` | OptionalUser |
| a2a | GET | `/.well-known/agent-card.json` | OptionalUser |
