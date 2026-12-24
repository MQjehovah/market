# Market 通用 Agent Runtime（M2–M6）运维与使用说明

设计稿见 `docs/superpowers/specs/2026-12-24-market-generic-agent-runtime-design.md`。

## 能力概览

- **统一运行时**：会话、零号员工、编程 Agent、A2A、`/tasks`、工作流 Agent 节点、触发器全部经 `app/services/agent_runtime/`。
- **上下文与循环**：`PromptBuilder` + 三层压缩 + 预算统计；`plugin.json.runtime.loop.strategy` 支持 `react` / `reflective` / `team`。
  - Reflective：`plan → execute → evaluate → adjust/finish`，支持 `max_execute_rounds_before_eval`（默认 3）；审批暂停状态保存在 `AgentRun.state`，恢复后不重跑已完成工具。
  - Team：解析包内 `TEAM.md` 与 `agents/<角色>/PROMPT.md`，按角色流水线隔离上下文；审核失败在 `feedback` 模式回退开发角色（`max_team_loops` 默认 2）；支持团队阶段审批暂停恢复。
- **记忆与反思**：
  - 表：`agent_memory_items`、`agent_memory_proposals`、`agent_reflections`、`agent_conversation_summaries`、`agent_background_jobs`。
  - 记忆默认按 `Agent + 用户` 隔离，`scope=global` 为同 Agent 公共知识；第一版关键词重排 + 分类限量，不引入向量库。
  - 失败工具调用写 `failure_lesson`，用户纠正写 `correction`，任务结束异步入队 `task_reflection` / `session_summary`。
  - 后台任务持久化、幂等键去重、失败重试；个人用户后台任务只使用个人 Gateway 密钥，缺失败告警不静默回退平台密钥。
- **底层 LLM 模块**：LLM 是和 `agent loop` / `context` / `memory` 同层的 Runtime 基础模块，不是 tool/mcp 这类市场能力，也不出现在能力货架/发布弹窗。管理员在治理后台「LLM 模块」（`/admin/llm`，API `/api/admin/llm-modules`）登记 Gateway 模型元数据，登记时校验 Gateway `/models`；Agent 通过 `plugin.json.runtime.model.module` 引用（Auth 用户可在创建向导/编辑页读取 `/api/runtime/llm-modules` 启用模块）。`LLMModuleExecutor` 是运行时模型调用唯一出口，透传并记录 `llm_module`、`gateway_request_id`、`gateway_usage`（无 usage 记 `not_provided`）。
- **内置编程 Agent**：启动幂等发布 `coding`（显示名「编程 Agent」），包内包含人设、TEAM.md、角色 PROMPT 与 23 个开发技能；`runtime.loop.strategy=reflective`，可切换 `team`。
- **编程工具**：内置 `file/edit/patch/grep/glob/code_search/repo_map/code_diagnostics/git/terminal`，经独立 `coding-runner` HTTP 服务执行；路径越界/绝对路径/symlink 逃逸拒绝，终端超时/输出截断，Git clone 主机白名单与用户短期凭据注入（不落日志）。`coding-runner` 不挂 Docker socket，仅工具执行，不含 Agent 循环/模型调用。
- **前端**：`/agents/new` 创建向导（人格模板 → 工具集 → 模型与循环 → 记忆/反思 → 试聊），`/agents/:name/edit` 编辑与记忆/反思查看，`/agents/:name/chat` 通用会话调试页（工具轨迹、上下文统计、阶段事件、审批）；零号员工页复用同一组件。治理后台 `/admin/llm` 管理底层 LLM 模块、`/admin/memory` 审批全局记忆提案；LLM 模块不作为能力市场货架 item 展示。
- **全局记忆提案**：`MemoryCurator` 由后台 worker 按 `AGENT_MEMORY_CURATOR_INTERVAL_HOURS`（默认 24h）周期调度，使用平台服务身份 LLM 从用户私有记忆提炼脱敏通用知识写入 `agent_memory_proposals`（pending），管理员在 `/admin/memory` 审批后写入对应 Agent 的 global 记忆；无网关或失败仅告警重试，不阻塞主流程。

## 新增/扩展 API

- `GET/DELETE /api/runtime/agents/{name}/memories`
- `GET /api/runtime/agents/{name}/reflections`
- `GET /api/runtime/conversations/{id}/context`（最近一次运行的上下文统计、阶段、Gateway 引用）
- `POST /api/agents/wizard`（创建私有草稿 Agent，属主可直接试聊；公开上架仍走审核）
- `GET/PUT /api/admin/llm-modules`、`PATCH/DELETE /api/admin/llm-modules/{id}`（管理员维护底层 LLM 模块）
- `GET /api/runtime/llm-modules`（登录用户/Agent 向导读取启用中的 LLM 模块）
- `GET /api/admin/memory-proposals?status=pending|all`、`POST /api/admin/memory-proposals/{id}/approve|reject`（管理员审批 MemoryCurator 全局记忆提案）
- `GET/PUT /api/agents/{name}/edit` 支持返回/保存 `runtime`
- SSE 新增事件：`context_stats`、`loop_phase`、`team_stage`、`memory_updated`

## 环境变量

见 `backend/.env.example`：`AGENT_DEFAULT_CONTEXT_TOKENS`、`AGENT_BACKGROUND_JOBS_IN_APP`、`AGENT_BACKGROUND_WORKER_INTERVAL`、`AGENT_BACKGROUND_JOB_TIMEOUT`、`CODING_RUNNER_URL`、`CODING_RUNNER_TOKEN`、`CODING_RUNNER_TIMEOUT`、`CODING_ALLOWED_REPO_HOSTS`。

## 部署

`docker compose` 已增加独立 `coding-runner` 服务（`Dockerfile.coding-runner`，卷 `coding_workspaces`，内存/CPU/pids 限额，无 Docker socket）。生产发布时：

```bash
docker compose build market coding-runner
docker compose up -d market coding-runner
docker compose exec market python scripts/publish_zero_employee.py  # 将 runtime 配置重新写入零号员工包
```

内置 `coding` 能力在 Market 启动 lifespan 时自动幂等发布，无需手工执行；`coding-runner` 仅暴露内部端口 8094，Market 通过 `CODING_RUNNER_URL` 调用，建议设置 `CODING_RUNNER_TOKEN`。
