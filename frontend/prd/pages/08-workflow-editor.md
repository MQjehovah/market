# 能力编排

> **Route:** `/workflows/new` 与 `/workflows/:id/edit`
> **Module:** 编排
> **Generated:** 2026-12-02

## Overview

在画布上把节点连成一条能力编排，保存成草稿，提交审核，或对当前图试运行。新建和编辑是同一个页面。已发布版本打开后是只读，要「开新版编辑」才能改。必须登录，布局全宽。

## Layout

顶上一排工具条。下面三列：左侧节点面板（只读时隐藏）、中间画布、右侧属性。选中节点时右侧是节点表单，否则是这条编排的说明、标签和模板。另有 JSON 弹窗和试运行输出区。

## Fields

### 工具条

| Field | Type | Required | Options / Enum | Default | Notes |
|-------|------|----------|---------------|---------|-------|
| 工作流名称 | 文本 | 保存时需要 | — | 空 | 占位「工作流名称」；不可编辑时禁用 |
| 版本 | 文本 | 否 | — | 空，占位 `0.1.0` | |

旁边显示状态徽章（已有 id 时）、节点数和连线数。

### 编排属性（未选中节点）

| Field | Type | Required | Options / Enum | Default | Notes |
|-------|------|----------|---------------|---------|-------|
| 说明 | 多行文本 | 否 | — | 空 | 占位「这个工作流做什么」 |
| 标签 | 文本 | 否 | — | 空 | 占位「如：报表, 自动化」 |

模板以芯片列出，点一下套用。模板名称来自页面内的 `templates`，未在本文逐个抄录。

### 节点属性

选中节点后按节点类型渲染字段。通用控件包括：单行、多行、可增删的列表（「+ 新增」）、键值表（键、值，多项用逗号分隔）。触发器相关字段有令牌（「点击生成或自定义」，可「生成」）和 cron（占位 `0 9 * * *`）。能力引用有版本，占位「最新」。每种节点的完整字段表随调色板定义变化，这里不逐类型展开，避免把调色板抄成未核对的业务规则。

### 试运行状态

等待、执行中、待审批、成功、失败、超时、跳过。

### Actions

| Button | Visibility Condition | Behavior |
|--------|---------------------|----------|
| ← 我的能力 | 始终 | 回 `/my` |
| 查看 JSON | 始终 | 打开 JSON；可编辑时能「应用 JSON」 |
| 保存草稿 | 可编辑 | 保存中显示「保存中…」 |
| 提交审核 | 可编辑、已有 id、状态仍是可编辑草稿 | |
| ▶ 试运行 / ■ 停止 | 允许试运行 | 运行中变成停止 |
| 开新版编辑 | 当前是已发布只读且允许开新版 | 显示「开新版中…」 |
| 删除节点 | 可编辑且选中了节点 | |
| ✕ | 节点面板 | 取消选中 |

不可编辑时工具条注明「已发布版本 · 只读」或「只读查看」。

## Interactions

### Page Load

编辑路由用 id 拉 `GET /api/workflows/{id}/definition` 填画布和元数据。新建路由是空画布。若已有进行中的执行，会再查执行详情。

### 保存

- **Trigger:** 「保存草稿」。
- **Behavior:** 已有 id 时 `PUT /api/workflows/{id}` 写图，并 `PUT /api/publish/capabilities/{id}` 写名称等资料。新建时 `POST /api/workflows`，成功后应进入带 id 的编辑地址。
- **Special rules:** 已发布不能直接改，先开新版。开新版调用 `POST /api/publish/capabilities/{id}/edit-draft`。

### 提交审核

- **Trigger:** 「提交审核」。
- **Behavior:** `POST /api/publish/capabilities/{id}/submit`。

### 试运行

- **Trigger:** 「试运行」。
- **Behavior:** `streamPost` 消费服务端事件流，边收边更新节点状态。停止时 `POST /api/runtime/workflows/executions/{id}/cancel`。
- **Special rules:** 节点若引用连接器，编辑器会 `POST /api/runtime/mcp/{name}/connect`，并可读包内文件。流的具体路径在 `startRun` 里拼接，事件字段以运行时返回为准，[TBC] 每一种事件名。

## API Dependencies

| API | Method | Path | Trigger | Notes |
|-----|--------|------|---------|-------|
| 读取定义 | GET | `/workflows/{id}/definition` | 打开编辑 | |
| 新建 | POST | `/workflows` | 第一次保存 | |
| 更新图 | PUT | `/workflows/{id}` | 保存 | |
| 更新资料 | PUT | `/publish/capabilities/{id}` | 保存 | 名称、说明等 |
| 开新版 | POST | `/publish/capabilities/{id}/edit-draft` | 开新版编辑 | |
| 提交审核 | POST | `/publish/capabilities/{id}/submit` | 提交审核 | |
| 试运行 | POST 流 | 运行时工作流执行 | 试运行 | 事件流 |
| 停止 | POST | `/runtime/workflows/executions/{id}/cancel` | 停止 | |
| 执行详情 | GET | `/runtime/workflows/executions/{id}` | 发现仍在跑的执行 | |
| 连接器连通 | POST | `/runtime/mcp/{name}/connect` | 配置连接器节点 | |

## Page Relationships

- **From:** 我的能力「在线编辑」、发现或详情里的发布编排。
- **To:** 我的能力。会话调试是另一条路由，本页工具条没有直接入口。
- **Data coupling:** 保存的草稿出现在我的能力；提交后状态变为审核中，由治理后台处理。

## Business Rules

只读和可编辑由状态决定，不是由路由决定。`/workflows/new` 与 `/workflows/:id/edit` 共用页面。JSON 视图可以把整张图换掉，取消则不应用。删除节点没有单独的文档级确认文案，按钮是危险样式。
