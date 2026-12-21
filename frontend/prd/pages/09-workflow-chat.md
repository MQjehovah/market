# 会话调试

> **Route:** `/workflows/:id/chat`
> **Module:** 编排
> **Generated:** 2026-12-02

## Overview

对一条已存在的能力编排做多轮对话。会话和历史由平台保存。必须登录。路由上的 id 是能力 id，真正发消息时用能力的机器名。

## Layout

顶栏左侧是「会话应用」和一句说明，右侧是「能力详情」。下面两列：左边会话列表（约 220px），右边消息和输入。窄布局未在样式里改成单列。

## Fields

### 会话列表

每条是一次历史会话。列表头有新建入口（清空当前会话，不删服务端记录）。具体按钮文案在 `WorkflowChat` 列表头，源码是图标/短标签区域，未见独立中文按钮名，记为「新会话」行为。

### 输入

| Field | Type | Required | Options / Enum | Default | Notes |
|-------|------|----------|---------------|---------|-------|
| 消息 | 文本 | 是 | — | 空 | 空白不能发送；发送中不可再发 |

### 消息

用户消息和助手回复按时间往下排。没有回复正文时显示「(无回复)」。请求失败时追加「（请求失败）」。

## Interactions

### Page Load

用路由 id 取工作流定义。若能力类型不是 `workflow`，显示「该能力不是工作流」并停止。否则用能力名拉会话列表。

### 打开历史会话

- **Trigger:** 点左侧一条。
- **Behavior:** 拉该会话的消息并滚到底。

### 发送

- **Trigger:** 发送非空内容。
- **Behavior:** 先把用户消息放进列表，再 `POST /api/runtime/workflows/{能力名}/chat`，带 `query` 和已有的 `conversation_id`。返回的 `conversation_id` 记下来，`answer` 作为助手回复。若返回里带 `error` 也显示。然后刷新会话列表。
- **Special rules:** 403 显示「无权运行该应用：需管理员，或该应用开放了运行权限。」

## API Dependencies

| API | Method | Path | Trigger | Notes |
|-----|--------|------|---------|-------|
| 工作流定义 | GET | `/workflows/{id}/definition` | 打开 | 校验类型并取 `capability.name` |
| 会话列表 | GET | `/runtime/workflows/{name}/conversations` | 打开、每次发送后 | |
| 会话消息 | GET | `/runtime/workflows/conversations/{id}/messages` | 点历史会话 | |
| 发送 | POST | `/runtime/workflows/{name}/chat` | 发送 | `query`、可选 `conversation_id`；返回 `conversation_id`、`answer`、可选 `error` |

## Page Relationships

- **From:** 能力详情或编排相关入口中带这个路由的链接。本页标题在路由里是「会话调试」，页内标题是「会话应用」。
- **To:** `/capabilities/:id`，id 用路由参数，不是能力机器名。
- **Data coupling:** 与审批中心无直接跳转。对话产生的暂停若需要人工处理，出现在审批中心，本页不展示审批按钮。

## Business Rules

必须先确认这是工作流。发送中禁用输入，避免并发两条。新会话只清本地，不调用删除接口。
