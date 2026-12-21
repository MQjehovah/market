# 登录

> **Route:** `/login`
> **Module:** 账号
> **Generated:** 2026-12-02

## Overview

用企业账号进入平台。支持本站用户名密码，也支持跳到公司统一登录（钉钉扫码或工号密码）。这一页不显示侧栏。

## Layout

页面垂直居中，卡片最宽 380px。上方是回到发现页的品牌（标志 +「企业AI能力平台」），然后是标题、一句说明、错误条、密码表单、分隔「或」、SSO 按钮和说明。

## Fields

### 密码登录

| Field | Type | Required | Options / Enum | Default | Notes |
|-------|------|----------|---------------|---------|-------|
| 用户名 | 文本 | 提交时未在前端单独校验空值 | — | 空 | 占位「请输入用户名」 |
| 密码 | 密码 | 同上 | — | 空 | 占位「请输入密码」 |

前端不检查用户名或密码是否为空，空表单也会提交，由接口返回错误。

### Actions

| Button | Visibility Condition | Behavior |
|--------|---------------------|----------|
| 登录 | 始终 | 提交中变为「登录中…」并禁用 |
| 企业 SSO 登录 | 仅当 `/auth/sso/config` 返回 `enabled` | 跳转到统一登录；进行中显示「正在跳转…」并禁用 |

## Interactions

### Page Load

先处理地址上的 SSO 回调，再询问是否开启企业登录。询问失败时不显示 SSO 按钮。若回调已经写出错误，不再请求配置。

### 密码登录

- **Trigger:** 提交表单。
- **Behavior:** `POST /api/auth/login`，正文是用户名和密码。成功后记下 `access_token` 和 `user`，跳到安全的 `redirect`，否则回发现。
- **Special rules:** 失败把接口文案显示在红条里，按钮恢复。

### 企业 SSO

- **Trigger:** 点击「企业 SSO 登录」。
- **Behavior:** 浏览器转到 `{前缀}/api/auth/sso/start`。若有合法 `redirect`，加上 `next`。
- **On return:** 地址带 `sso_token` 时先写入一个临时用户（角色暂记普通用户），再 `GET /api/auth/me` 换成真实资料并离开登录页。`error` 查询参数直接显示。换资料失败则退出并留在登录页。

## API Dependencies

| API | Method | Path | Trigger | Notes |
|-----|--------|------|---------|-------|
| 登录 | POST | `/auth/login` | 提交表单 | 成功体含 `access_token`、`user` |
| SSO 配置 | GET | `/auth/sso/config` | 打开页面 | 读 `enabled` |
| 当前用户 | GET | `/auth/me` | SSO 回调 | 补全用户资料 |
| 发起 SSO | 浏览器跳转 | `/auth/sso/start` | 点 SSO | 不是 fetch |

## Page Relationships

- **From:** 未登录访问受保护页、侧栏「登录」、改密码成功。可带 `redirect`。
- **To:** `redirect` 指向的站内地址，或发现页。品牌文字链回发现。
- **Data coupling:** 成功后全站请求开始带令牌；侧栏换成已登录导航。

## Business Rules

`redirect` 必须是单个 `/` 开头的站内路径。`//`、反斜杠、`://`、以及登录页自身都回发现页。已登录用户打开登录页且没有新的 `sso_token` 时，不停留在登录页。
