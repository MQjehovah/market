# 企业AI能力平台 — 产品需求文档（后端）

> **范围：** 只覆盖 `backend/` 的 HTTP 接口。数据表字段和未在处理函数里写明的校验标 [TBC]。
> **Generated:** 2026-12-02
> **来源：** 按 code-to-prd 的后端资源组走查。`codebase_analyzer.py` 指向 `backend/` 时能认出 FastAPI，但后端路由解析不包含 `@router.get` 这类装饰器，所以脚本结果是 0 个接口。本目录改用源码里的路由表。

## System Overview

后端是 FastAPI 应用，对外前缀是 `/api`（A2A 站点名片除外，在 `/.well-known/agent-card.json`）。它给前端提供目录、发布、治理、编排运行和密钥托管，也给其他系统提供运行时和 A2A 调用。

身份有三种。匿名可以浏览已发布能力。用户 JWT 放在 `Authorization: Bearer`，代表员工本人。服务令牌用于没有员工登录态的系统任务，运行时要求它带 `admin` scope，此时按平台身份执行，而不是某个员工。

权限不是只有「是不是管理员」。治理接口登录之后还要权限键，例如 `capability.review`、`admin.users`、`admin.stats`。`require_admin` 要求角色拥有通配 `*`。作者才能改自己的能力，管理员可以代改。

## Module Overview

| Module | Endpoints | Doc |
|--------|-----------|-----|
| 登录与账号 | 6 | [→](./pages/01-auth.md) |
| 目录、详情与通知 | 30 | [→](./pages/02-portal.md) |
| 我的能力与密钥 | 11 | [→](./pages/03-my.md) |
| 发布与协作 | 20 | [→](./pages/04-publish.md) |
| 治理 | 33 | [→](./pages/05-admin.md) |
| MCP 网关 | 5 | [→](./pages/06-mcp-gateway.md) |
| 能力编排 | 18 | [→](./pages/07-workflows.md) |
| 运行 | 10 | [→](./pages/08-runtime.md) |
| 代码图转发 | 7 | [→](./pages/09-code-graph.md) |
| 组装专家 | 1 | [→](./pages/10-assemble.md) |
| 起草任务 | 3 | [→](./pages/11-authoring.md) |
| 专家绑定 | 5 | [→](./pages/12-bindings.md) |
| 在线编辑 | 14 | [→](./pages/13-editors.md) |
| 代理发现与任务 | 8 | [→](./pages/14-a2a.md) |

合计 171 个处理函数。

## Global Notes

### Permission Model

- 登录签发 JWT。令牌过期由前端在进路由前检查；后端在依赖里再验一次签名和用户是否仍有效。
- 密码登录：同一「用户名 + 来源地址」15 分钟内失败 5 次，返回 429，文案是「登录失败次数过多，请 15 分钟后再试」。失败原因对前端统一成「用户名或密码错误」，不区分用户不存在。
- 禁用账号可以验过密码，然后 403「账号已被禁用」。
- SSO 的 `next` 只接受站内路径。回调成功后 302 到前端，查询参数带 `sso_token` 和 `redirect`。
- 改本站密码要原密码正确。企业统一登录的密码不在这个接口改。
- `/api/admin/stats/own` 给任何登录用户，只统计自己发布的能力。全站统计要 `admin.stats`。

### Common Interaction Patterns

- 写接口成功后由前端再拉一次列表，后端不推送。
- 资源不存在是 404，无权是 403，冲突（用户名或邮箱已用）是 409。
- 能力名在目录里按名称加版本取最新已发布版本。同一逻辑能力不会把旧版本并列给浏览接口。
- 密钥写入后列表不回显明文。
