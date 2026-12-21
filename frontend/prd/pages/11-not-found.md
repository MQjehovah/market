# 找不到页面

> **Route:** 未在路由表中的路径
> **Module:** 发现
> **Generated:** 2026-12-02

## Overview

地址无法匹配任何页面时显示。告诉用户地址可能写错或页面已经挪走，并给一条回发现的路。

## Layout

居中面板：标题、一句说明、主按钮。侧栏仍然在。

## Fields

无输入。

### Actions

| Button | Visibility Condition | Behavior |
|--------|---------------------|----------|
| 回发现 | 始终 | 打开 `/` |

## Interactions

### Page Load

不请求接口。浏览器标题为「找不到页面 · 企业AI能力平台」。

## API Dependencies

无。

## Page Relationships

- **From:** 任意未知地址。
- **To:** 发现页。
- **Data coupling:** 无。

## Business Rules

需要登录的已知路由不会落到这里，它们会先被送到登录页。
