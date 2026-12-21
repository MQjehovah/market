# 治理后台

> **Route:** `/admin`、`/admin/:section`
> **Module:** 治理
> **Generated:** 2026-12-02

## Overview

管理员审核能力、管理用户、登记 MCP 网关、签发服务令牌、查看工作流运行。非管理员进不了这个路由。`/admin` 会按旧的 `tab` 查询转到具体分区，默认是能力管理。

## Layout

分区不在页内再做一套导航，用侧栏切换。内容区标题随分区变化。能力管理顶部有三个统计按钮，下面是审核或已上架列表，选中一条后右侧或下方出详情（介绍、文件预览、校验报告）。用户、网关是表格加弹窗。令牌和运行记录是独立面板。

分区：`caps` 能力管理，`users` 用户管理，`gateway` MCP 网关，`tokens` 服务令牌，`runs` 工作流运行。未知分区会替换成 `/admin/caps`。浏览器标题用分区中文名。

## Fields

### 能力管理

统计：已上架、待审核、次用量。点统计会把列表焦点切到已上架、待审核或用量。

审核子标签：待审核、已拒绝、已打回。已上架子标签：已上架、已下架、全部。

详情子标签：能力介绍、文件预览、校验报告。

| Button | Visibility Condition | Behavior |
|--------|---------------------|----------|
| 拒绝 | 选中待审能力 | 先填意见再确认 |
| 打回 | 同上 | 同上 |
| 通过 | 审核操作里的通过动作 | `review` 的 action 为通过；按钮文案在审核区，与拒绝、打回成组 |
| 认证 / 取消认证 | 已上架列表 | 切换 `verified` |
| 下架 | 「更多」里，且当前已上架 | 确认后改状态 |
| 从注册表导入 | 能力管理工具条 | 展开注册表面板 |

审核意见在确认弹窗里填写。通过、拒绝、打回都走同一个审核接口，用 `action` 区分。

### 用户管理

| Column | Format | Sortable | Filterable | Notes |
|--------|--------|----------|-----------|-------|
| 用户 | 用户名等 | 否 | 页内 [TBC] 是否有搜索框 | 行操作：编辑、更多 |
| 角色 / 状态 | 文本 | 否 | 否 | 更多里切换 |

新增用户弹窗：创建。编辑弹窗标题「编辑用户：用户名」，保存。更多菜单：设为管理员、设为普通用户、禁用或启用、删除。不能把操作对象的管理员切换项用在错误分支：已是管理员则显示「设为普通用户」，否则「设为管理员」。

新增和编辑的具体输入项（用户名、姓名、密码、部门）在弹窗模板中，本次未逐字段核对默认值和必填，标 [TBC]。已确认有创建和保存两个提交。

### MCP 网关

工具条「+ 注册 MCP 服务」。每行：复制 Stream、复制 SSE、测试连接、编辑、删除。弹窗标题是「注册 MCP 服务」或「编辑 MCP 服务」。表单字段包含服务地址和名称，完整项 [TBC]，以弹窗为准。

### 服务令牌

独立面板。打开时拉令牌列表；签发时拉用户列表供选择。操作是创建和撤销。列至少包含令牌标识和状态，明文只在创建成功时出现一次这一行为 [TBC]（面板有创建结果，未逐行核对是否回显）。

### 工作流运行

摘要数字，加上可筛选的运行列表，点开一条看详情。筛选项未逐个列出，[TBC]。

## Interactions

### Page Load

能力管理一次拉四类能力列表（审核中、已驳回、已打回、全部）、用户列表、统计和网关服务。各分区共用这次数据，切换分区不必然重拉。用户分区若数据已在，则直接显示。

### 审核

- **Trigger:** 通过、拒绝或打回。
- **Behavior:** `POST /api/admin/capabilities/{id}/review`，正文 `{ action, comment }`。
- **On success:** 重新加载列表。拒绝和打回先打开确认。

### 上架状态与认证

- **Trigger:** 下架或更多里的状态动作；认证。
- **Behavior:** 状态 `POST /api/admin/capabilities/{id}/{action}`。认证 `POST /api/admin/capabilities/{id}/verify`，正文 `{ verified }`。安装策略若在行上修改，走 `POST /api/capabilities/{id}/install-policy`。

### 用户

- **Trigger:** 创建、保存、改角色、启停、删除。
- **Behavior:** 创建 `POST /api/admin/users`。修改 `PATCH /api/admin/users/{id}`。删除 `DELETE /api/admin/users/{id}`。删除和危险状态变更有确认。

### 网关

- **Trigger:** 保存、删除、测试。
- **Behavior:** 新建 `POST /api/admin/mcp-gateway/servers`，更新 `PUT .../servers/{id}`，删除 `DELETE`，测试 `POST .../test`。复制把 Stream 或 SSE 地址放进剪贴板。

### 注册表导入

搜索 `GET /api/admin/registry/servers`，导入 `POST /api/admin/registry/import`。

## API Dependencies

| API | Method | Path | Trigger | Notes |
|-----|--------|------|---------|-------|
| 按状态列能力 | GET | `/admin/capabilities?status_filter=` | 打开 | reviewing、rejected、returned，以及不带筛选的全部 |
| 统计 | GET | `/admin/stats` | 打开；侧栏也会单独拉待审核数 | |
| 审核记录 | GET | `/admin/capabilities/{id}/reviews` | 打开某条的历史 | 失败可「重试」 |
| 审核 | POST | `/admin/capabilities/{id}/review` | 通过/拒绝/打回 | |
| 改状态 | POST | `/admin/capabilities/{id}/{action}` | 下架等 | |
| 认证 | POST | `/admin/capabilities/{id}/verify` | 认证 | |
| 用户列表 | GET | `/admin/users` | 打开 | 令牌面板也会拉 |
| 新建用户 | POST | `/admin/users` | 创建 | |
| 改用户 | PATCH | `/admin/users/{id}` | 编辑、改角色、启停 | |
| 删用户 | DELETE | `/admin/users/{id}` | 删除 | |
| 网关列表 | GET | `/admin/mcp-gateway/servers` | 打开 | |
| 登记/更新网关 | POST / PUT | `/admin/mcp-gateway/servers` | 保存 | |
| 删除/测试网关 | DELETE / POST | `.../servers/{id}` 与 `.../test` | 行操作 | |
| 服务令牌 | GET / POST | `/admin/service-tokens` | 打开、签发 | |
| 撤销令牌 | POST | `/admin/service-tokens/{id}/revoke` | 撤销 | |
| 运行摘要 | GET | `/admin/workflow-executions/summary` | 运行分区 | |
| 运行列表 | GET | `/admin/workflow-executions` | 运行分区 | 带查询串 |
| 运行详情 | GET | `/admin/workflow-executions/{id}` | 点一条 | |
| 注册表 | GET / POST | `/admin/registry/servers`、`/admin/registry/import` | 导入 | |

## Page Relationships

- **From:** 侧栏治理五项。旧地址 `/admin?tab=` 会转成新分区。
- **To:** 能力详情可以从列表名称进入（若行上有链接）。运行详情留在本页。
- **Data coupling:** 待审核数量同时出现在侧栏徽章和本页统计。作者在「我的能力」提交审核后，项会出现在待审核，本页不自动轮询，需要重新进入或触发加载。

## Business Rules

只有管理员能停留在本页。分区写在地址里，刷新后仍在同一分区。审核必须带动作；拒绝和打回收集意见。下架后能力不再作为可安装的上架项，仍可在已下架里看到（详情页文案如此，治理列表用「已下架」标签）。
