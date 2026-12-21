# 能力平台

> **Route:** `/`
> **Module:** 发现
> **Generated:** 2026-12-02

## Overview

平台首页，用来发现已经上架的能力。没有关键词、没有选定类型或货架时，先展示精选、热门和高分。一旦搜索或筛选，改成目录列表或按任务分组的结果。未登录可以浏览；加入和发布会先去登录。

## Layout

上半是标题和主搜索。无筛选时还有「看热门」和「发布能力」。中间是错误条。发现态分三块卡片：精选推荐、近期热门、高分能力。任务搜索态按专家、技能、连接器、其它分组。目录态是筛选条、结果标题、卡片和分页。

## Fields

### 搜索与筛选

| Field | Type | Required | Options / Enum | Default | Notes |
|-------|------|----------|---------------|---------|-------|
| 想办什么事 | 文本 | 否 | — | 空 | 占位「例如：处理工单、查知识库」。出现在首屏和目录筛选条 |
| 业务领域 | 下拉 | 否 | 当前可见类型的领域并集，见枚举 | 空（全部） | |
| 标签 | 下拉 | 否 | `/meta/tags` 去掉类型词等噪声 | 空 | |
| 排序 | 下拉 | 是 | 最新发布 / 使用最多 / 评分最高 | 最新发布 | 变更即搜索 |
| 按 Skill 名 | 文本 | 否 | — | 空 | 在「高级」里 |
| 按连接器名 | 文本 | 否 | — | 空 | 在「高级」里 |

货架和类型主要来自地址查询（`type`、`shelf`、`tab`、`q`、`sort`），页面上还有「去逛技能 / 去逛专家 / 去逛连接器」。

### 卡片

每张卡展示能力名称、类型、摘要和加入入口。字段细节在卡片组件里，点进去是能力详情。精选优先取评分不低于 4 的，不足 3 条则用高分列表顶上，最多 6 条。热门和高分各请求 6 条，并去掉已出现在精选里的项。

### Actions

| Button | Visibility Condition | Behavior |
|--------|---------------------|----------|
| 搜索 | 首屏和筛选条 | 应用当前条件 |
| 看热门 | 发现态 | 排序改为使用最多 |
| 发布能力 | 已登录 | 打开发布弹窗 |
| 查看更多 | 热门块、高分块 | 切到对应排序的目录 |
| 重置 | 目录筛选条 | 清空条件 |
| 高级 | 目录筛选条 | 展开 Skill 名和连接器名 |
| 应用 | 高级区 | 同搜索 |
| 上一页 / 下一页 | 目录且超过一页 | 每页 12 条 |
| 重试 | 加载失败 | 再请求 |
| 去逛技能 / 专家 / 连接器 | 空结果引导 | 改类型筛选 |

## Interactions

### Page Load

读地址上的筛选。无搜索且是默认浏览时加载三块推荐；有关键词且走任务搜索时请求任务分组；否则拉目录。已登录同时拉「已加入」id，用来标记卡片。标签下拉单独请求。

### 搜索

- **Trigger:** 提交搜索或点「搜索」。
- **Behavior:** 关键词走任务搜索 `GET /api/capabilities/task-search`，结果分成专家、技能、连接器、其它。能力包即使被检索到也不展示成分组。
- **Special rules:** 目录搜索走 `GET /api/capabilities`，带 `q`、`type` 或 `shelf`、`category`、`tag`、`skill`、`mcp`、`sort`、`page`、`page_size=12`。选了「全部货架」或标签时带 `include_bricks=true`。

### 加入

- **Trigger:** 卡片上的加入。
- **Behavior:** 未登录转到登录页并记住当前地址。已登录 `POST /api/my/capabilities`，正文 `{ capability_id }`，然后刷新已加入集合。

### 发布

- **Trigger:** 「发布能力」。
- **Behavior:** 弹窗里选类型。能力编排走 `POST /api/workflows`，其他类型走 `POST /api/publish/capabilities`。若选了访问范围，再 `POST /api/capabilities/{id}/access`。类型和访问选项来自 `/meta/access-options`。弹窗字段未在本页逐项展开，以弹窗组件为准。

## API Dependencies

| API | Method | Path | Trigger | Notes |
|-----|--------|------|---------|-------|
| 目录 | GET | `/capabilities` | 目录、推荐 | 查询参数见上；返回 `items`、`total` |
| 任务搜索 | GET | `/capabilities/task-search` | 有关键词的任务搜索 | `agents`、`skills`、`mcps`、`others` |
| 标签 | GET | `/meta/tags` | 打开页面 | 过滤噪声标签 |
| 已加入 | GET | `/my/capabilities?scope=added` | 已登录打开 | 只取 id |
| 加入 | POST | `/my/capabilities` | 点加入 | |
| 访问选项 | GET | `/meta/access-options` | 打开发布弹窗 | |
| 创建编排 | POST | `/workflows` | 发布弹窗选编排 | |
| 创建能力 | POST | `/publish/capabilities` | 发布弹窗选其他类型 | |

## Page Relationships

- **From:** 侧栏「发现」、找不到页面、登录后的默认落点。
- **To:** `/capabilities/:id`。发布成功后的去向在弹窗内，[TBC] 是否自动进入详情。
- **Data coupling:** 加入后详情页和「我的能力」会看到同一条加入记录。

## Business Rules

默认逛店种类是专家、技能、连接器。精选、热门、高分只在「发现态」出现，一搜索或改筛选就换成列表。加载失败清空列表并弹出错误提示。
