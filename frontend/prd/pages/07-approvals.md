# 审批中心

> **Route:** `/approvals`
> **Module:** 工作台
> **Generated:** 2026-12-02

## Overview

工作流走到「人工审批」节点时会停住。这个页面列出等当前用户处理的项，通过或驳回后流程继续。必须登录。

## Layout

页宽最多 860px。顶栏是标题、说明和「刷新」。下面是错误或空状态，然后每条待办一张卡片：标题、工作流名、节点、指派人、时间、说明、意见框和两个决定按钮。

## Fields

### 待办卡片

| Column | Format | Sortable | Filterable | Notes |
|--------|--------|----------|-----------|-------|
| 标题 | 文本 | 否 | 否 | 空则显示「待审批」 |
| 工作流 | 文本 | 否 | 否 | `workflow_name` |
| 节点 | 文本 | 否 | 否 | `node_id` |
| 指派 | 文本 | 否 | 否 | 有 `assignee` 才显示 |
| 时间 | 日期时间 | 否 | 否 | `created_at` |
| 说明 | 预格式化文本 | 否 | 否 | 有 `description` 才显示 |

### 审批意见

| Field | Type | Required | Options / Enum | Default | Notes |
|-------|------|----------|---------------|---------|-------|
| 审批意见 | 单行文本 | 否 | — | 空 | 占位「审批意见（可选）」；按「执行单 + 节点」分开记 |

### Actions

| Button | Visibility Condition | Behavior |
|--------|---------------------|----------|
| 刷新 | 始终 | 加载中禁用 |
| 通过 | 每条待办 | 该条处理中禁用 |
| 驳回 | 每条待办 | 同上 |

## Interactions

### Page Load

请求待审批列表。加载中显示「加载中…」。空列表显示「暂无待审批项。」403 显示「无权查看待审批项。」其他错误显示接口文案或「加载失败」。

### 通过或驳回

- **Trigger:** 点「通过」或「驳回」。
- **Behavior:** `POST /api/runtime/workflows/executions/{执行单}/approve`，带节点 id、是否通过、意见。成功后清掉这条意见并重新拉列表。
- **Special rules:** 没有二次确认。失败显示「操作失败」或接口文案，列表不刷新。

## API Dependencies

| API | Method | Path | Trigger | Notes |
|-----|--------|------|---------|-------|
| 待审批列表 | GET | `/runtime/workflows/approvals` | 打开、刷新、决定之后 | 数组；字段见上表 |
| 审批决定 | POST | `/runtime/workflows/executions/{id}/approve` | 通过 / 驳回 | `node_id`、`approved`、`comment` |

## Page Relationships

- **From:** 侧栏「审批中心」。
- **To:** 无页面跳转。决定后留在本页。
- **Data coupling:** 与编排试运行的暂停状态对应；本页不打开编排画布。

## Business Rules

同一条待办用执行单 id 加节点 id 区分。处理中的按钮禁用，避免连点。
