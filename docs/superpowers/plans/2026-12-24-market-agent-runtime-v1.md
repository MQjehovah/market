# Market Agent Runtime v1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Market 内实现会话化 Agent 运行时，支持多轮会话、SSE 流式输出、工具策略（allow/deny/require_approval）、工具审批暂停/恢复和调用审计。

**Architecture:** 复用现有 `agent_runner` 的 LLM/MCP/工具执行能力，新增会话/运行/审批/策略模型与 `services/agent_chat.py` 运行时；通过 `/api/runtime/*` 暴露会话、聊天、审批 API，通过 `/api/admin/tool-policies` 管理策略。现有 `/tasks`、A2A、工作流路径保持兼容。

**Tech Stack:** FastAPI、SQLAlchemy async、Pydantic v2、pytest-asyncio、现有 `MCPBridge`/`Marketplace` 服务。

**Spec:** `docs/superpowers/specs/2026-12-24-ai-capability-platform-design.md`

## Global Constraints

- 不修改 RAG 与数字中台（agent）代码；只在 Market 仓库实现。
- 现有 Market 测试保持通过；新增接口不破坏 `/api/runtime/agents/{name}/tasks`、A2A、workflow。
- 会话/审批归属按用户隔离：非属主非管理员访问返回 404/403；管理员可查看/审批全部。
- 工具策略未命中时默认 `allow`（向后兼容）；策略支持 `tool_name="*"` 通配且特定 Agent 优先。
- 所有工具调用都要落 `ToolInvocation` 审计，不记录完整敏感参数以外的东西（参数允许 JSON，但仅内部使用）。

## File Structure

- Modify: `backend/app/models.py` — 新增会话/消息/运行/策略/审批/调用审计模型
- Create: `backend/app/services/tool_governance.py` — 策略匹配、审批查询/决策辅助
- Create: `backend/app/services/agent_chat.py` — 会话化 ReAct 循环、暂停/恢复、消息/运行持久化
- Create: `backend/app/routers/agent_chat.py` — 会话/聊天/审批/策略管理路由
- Modify: `backend/app/schemas.py` — 请求/响应模型
- Modify: `backend/app/main.py` — 注册新路由
- Create: `backend/tests/test_agent_chat_runtime.py` — 运行时与策略/审批测试

## Review Focus

- 审批暂停后同一 run 的每个 tool_call 只创建一条审批单；重复审批/并发审批返回 409。
- `deny` 策略下模型收到工具错误后仍能给出最终回答，且工具未真正执行。
- 会话历史跨轮携带上一条 assistant 回答；不同用户会话不可互读。
- 审批通过后恢复执行时已执行过的工具/消息不重复写入历史。
- 所有策略工具名包含 MCP 暴露名（`mcp_<server>_<tool>`）、市场工具名和 `skill` 元工具。

---

### Task 1: 数据模型与策略服务

**Files:**
- Modify: `backend/app/models.py`
- Create: `backend/app/services/tool_governance.py`
- Test: `backend/tests/test_agent_chat_runtime.py`

**Interfaces:**
- Produces: `AgentConversation`, `AgentMessage`, `AgentRun`, `ToolPolicy`, `ToolApproval`, `ToolInvocation` models
- Produces: `resolve_tool_effect(db, agent_name, tool_name) -> str`
- Produces: `ToolEffect` constants (`allow|deny|require_approval`)

- [x] **Step 1:** 新增模型与策略匹配函数，默认无策略返回 `allow`
- [x] **Step 2:** 写策略匹配/CRUD 测试
- [x] **Step 3:** 运行测试验证通过并提交

### Task 2: 会话化 Agent Chat 运行时与审批暂停/恢复

**Files:**
- Create: `backend/app/services/agent_chat.py`
- Modify: `backend/app/schemas.py`
- Create: `backend/app/routers/agent_chat.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/test_agent_chat_runtime.py`

**Interfaces:**
- Produces: `create_conversation(db, user, cap, title, channel, context) -> AgentConversation`
- Produces: `run_chat_turn(db, user, cap, conversation, message, *, credentials, on_event) -> dict`
- Produces: `resume_run(db, user, run, decisions, *, on_event) -> dict`
- Produces REST routes above

- [x] **Step 1:** 写会话创建/历史注入/工具拒绝/审批恢复/权限隔离测试
- [x] **Step 2:** 实现运行时循环与路由
- [x] **Step 3:** 运行新增测试与既有 `test_agent_runner.py`/`test_workflow_approval.py`

### Task 3: 验证与提交

- [x] **Step 1:** 运行 `python -m pytest tests/test_agent_chat_runtime.py tests/test_agent_runner.py tests/test_workflow_approval.py -q`
- [x] **Step 2:** 运行后端完整测试（或至少相关测试集）并提交
