# 登录与账号

> **Prefix:** `/api/auth`
> **Module:** 后端
> **Generated:** 2026-12-02

## Overview

本站用户名密码登录、企业 SSO、读取当前用户、修改本站密码。密码登录对同一用户名加来源地址，15 分钟内失败 5 次后拒绝，直到窗口滑出。成功签发本系统 JWT。禁用账号返回 403。SSO 未配置时配置接口仍返回 enabled=false，发起接口返回 404。回调失败时 302 回前端登录页并带 error，不把 JSON 丢给浏览器。新开的 SSO 用户会开通一次默认能力。改密码要验原密码，成功文案要求重新登录，但接口本身不使旧令牌失效。

## Endpoints

| Method | Path | Handler | Auth seen in code |
|--------|------|---------|-------------------|
| POST | `/api/auth/login` | `login` | 无登录参数 |
| GET | `/api/auth/sso/config` | `sso_config` | 无登录参数 |
| GET | `/api/auth/sso/start` | `sso_start` | 无登录参数 |
| GET | `/api/auth/oidc/callback` | `oidc_callback` | 无登录参数 |
| GET | `/api/auth/me` | `me` | CurrentUser |
| POST | `/api/auth/change-password` | `change_password` | CurrentUser |

## Fields

请求体和响应字段以对应的 Pydantic schema 为准。除登录模块已在源码里核对的规则外，这里不逐字段抄写，避免把没读到的校验写成事实。缺的标 [TBC]。

## Page Relationships

- 前端对应页面见 `frontend/prd`。同一条业务在两边的路径应当一致。
- 写操作失败时返回 HTTP 错误和 `detail` 文案，前端直接展示。
