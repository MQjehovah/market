# Rosiwit AI 能力平台与零号员工目标架构

日期：2026-12-24
状态：已确认，分阶段实施

## 背景与目标

把 Market 演进为公司唯一 AI 能力平台：

- 对外同时提供 **ReAct 封装的智能体能力**（A2A / Agent Runtime API）和 **底层工具能力**（MCP Gateway / 工具调用接口）；
- 零号员工作为 Market 内置的业务 Agent/应用存在，人设、编排、技能/工具绑定、运行时、会话与审批都在 Market；
- IM（Rosiwit Talk）与桌面端零号员工模式是薄客户端，只提供入口、身份、上下文、流式展示、审批交互与结果回写；
- IM 的网盘、日程、会议、群待办、通讯录等能力以 `im-workspace` MCP 注册到 Market；
- 原 `agent/` 仓库保留为本地助手宿主：零号员工模式直接调 Market，本地助手模式使用自带 ReAct loop 与本地工具/MCP/沙箱。

## 总体分层

1. **Market 能力治理平台**：能力目录/版本/审核、MCP 双向网关、凭据托管、访问控制、审计、配额。
2. **Market Agent Runtime**：会话、上下文装配、ReAct/function-calling 循环、流式事件、工具治理接入、审批暂停/恢复、运行轨迹。
3. **Market 编排与触发**：Workflow DAG、触发器、事件投递（已有基础）。
4. **工具治理与审批**：工具级策略（allow/deny/require_approval）、审批状态机、调用审计、管理后台。
5. **IM Workspace MCP 与通道**：IM 提供 MCP 工具面与用户委托身份；IM 壳层只保留入口、上下文、交互。
6. **本地 Agent**：桌面/CLI 本地助手模式保留自有 ReAct loop；零号员工模式切换为 Market 客户端。

## 子项目拆分

- **方案 A（本计划）**：Market Agent Runtime v1 — 会话化聊天、流式输出、工具策略执行、工具审批暂停/恢复、调用审计。
- **方案 B**：工具接入管理与权限矩阵/审批中心后台、MCP Gateway 工具级治理与外部工具调用审批。
- **方案 C**：IM `im-workspace` MCP（网盘/日程/会议/待办/通讯录等）与用户委托身份、IM 侧 AI 入口迁移到 Market。
- **方案 D**：桌面/原 agent 仓库双模式改造与 Python 在线零号员工链路下线/收敛。

## 方案 A 范围（本次）

### 数据模型（Market `models.py`）
- `AgentConversation`：用户与某 Agent 会话（agent_id/name/version、owner、title、channel、context）。
- `AgentMessage`：会话消息（user/assistant，role/content/metadata/run_id）。
- `AgentRun`：一次对话运行（状态 running/waiting_approval/completed/failed/canceled、输入输出、检查点 state JSON、error）。
- `ToolPolicy`：工具策略（agent_name、tool_name、effect=allow/deny/require_approval、enabled）；支持 `*` 通配与特定 Agent 优先。
- `ToolApproval`：审批单（run_id、conversation_id、tool_call_id、tool_name、arguments、状态、审批人、意见）。
- `ToolInvocation`：工具调用审计（run_id、tool_name、status ok/error/denied/rejected/approved?、duration_ms、result_preview、error）。

### 运行时行为
- 会话历史按 `AgentMessage` 持久化；后续轮次把历史 user/assistant 消息带入 LLM。
- 工具执行前查 `ToolPolicy`：
  - `deny`：不执行，返回工具错误结果并记录审计；
  - `require_approval`：若该批工具调用中存在待审批工具，则暂停整批工具执行，写入 `ToolApproval` 与 `AgentRun.state` 检查点，运行置 `waiting_approval`；
  - 无策略/`allow`：保持原有行为直接执行。
- 审批接口决定通过/拒绝；同一 run 的所有审批决定完成后，从检查点恢复执行：
  - 通过的工具执行；拒绝的工具返回拒绝错误；
  - 继续 LLM 循环直至最终回答并持久化。
- SSE 事件沿用现有 `agent_runner` 事件（`round_start/reasoning/token/tool_start/tool_result/done`），新增 `approval_required`。

### 对外接口
- `POST /api/runtime/agents/{name}/conversations` 创建会话
- `GET /api/runtime/agents/{name}/conversations` 当前用户会话列表
- `GET /api/runtime/conversations/{id}/messages` 会话与消息
- `POST /api/runtime/conversations/{id}/messages?stream=false|true` 发送消息
- `GET /api/runtime/approvals` 待审批列表
- `POST /api/runtime/approvals/{id}/decide` 审批并恢复
- `GET/PUT/DELETE /api/admin/tool-policies` 管理工具策略

### 权限与约束
- 会话仅属主或管理员可读写；发送消息复用 `require_runtime_access`。
- 审批仅属主或管理员可决定；同一审批重复决定返回 409。
- 不改变现有 `/api/runtime/agents/{name}/tasks`、A2A、工作流的既有行为与测试。
- 不修改 RAG/数字中台代码。

### 后续迭代
- 方案 A 扩展：流式热等待审批、运行轨迹落库到 UI、会话标题自动摘要、更多 MCP 工具元数据风险默认策略。
- 方案 B/C/D 按独立计划推进。
