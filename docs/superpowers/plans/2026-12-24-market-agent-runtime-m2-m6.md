# Market 通用 Agent Runtime M2–M6 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 M1 通用 Runtime 之上完成记忆/反思、LLM 能力与 Gateway 统一、Reflective/Team 循环、内置编程 Agent 与 coding-runner、创建向导与零号员工迁移，全部提供后端 API、前端页面与回归测试。

**Architecture:** 所有模型调用统一经 `agent_runtime/llm.py` 的 `LLMCapabilityExecutor` 走 Gateway；记忆/反思/会话摘要复用 `agent_runtime` 服务并通过持久化 `agent_background_jobs` 异步执行；循环策略在 `loop.py` 按 `plugin.json.runtime.loop.strategy` 分发；编程工具作为 `ToolRuntime` 内置工具代理到独立 `coding-runner` HTTP 服务；前端新增 Agent 向导、Agent 编辑/调试页并扩展 LLM 能力类型。

**Tech Stack:** FastAPI + SQLAlchemy async + httpx + pytest；Vue 3 + Vite（纯 JS，无 Element Plus）；独立 FastAPI coding-runner 服务 + Docker Compose。

**Spec:** `docs/superpowers/specs/2026-12-24-market-generic-agent-runtime-design.md`

## Global Constraints

- 只修改 `market/` 仓库；不改 `rag/`、`im/`、`agent/`。
- 个人用户的模型调用与摘要/反思/记忆抽取等辅助调用使用个人 Gateway 密钥，缺失明确失败，不静默回退平台密钥；平台服务身份/系统任务用平台密钥。
- Market 不自建计费口径；gateway usage/request id 仅透传存储为引用；无 usage 记「未提供」。
- 记忆默认按 `Agent + 用户` 隔离；群聊/共享上下文不注入个人记忆。
- 工具调用继续走 ToolPolicy/审批/审计；无状态入口审批 fail-closed。
- 第一版记忆用结构化 + 关键词重排，不引入向量库。
- 编程 Agent 与普通 Agent 同构，`coding-runner` 只执行工具，不含循环/模型调用。
- `coding-runner` 独立部署，不挂 Docker socket；路径越界拒绝；Git 凭据按用户短期注入、不落日志。
- 新前端组件使用原生 `.input/.select/.textarea` 与 `main.css` 变量，不引入 Element Plus。
- 现有测试全部保持通过；新测试命名 `test_<feature>_<behavior>`。

## Review Focus

- 个人用户缺少个人 Gateway 密钥时主调用与辅助调用都必须失败并给出可操作提示，不得命中平台 key。
- 记忆检索/删除不得跨用户或跨 Agent 泄漏 global/user 条目。
- 审批暂停恢复在 Reflective/Team 的任意阶段都必须保留阶段状态与工具上下文，恢复后不重复已执行工具。
- coding-runner 路径穿越（绝对路径、`..`、symlink）与超时/超大输出必须拒绝或截断，不得泄漏宿主文件或凭据。
- 后台任务重复入队/重试必须幂等，失败不阻塞主回复、不丢任务。

---

## M2 记忆与反思

### Task M2-1: 数据表与模型

**Files:**
- Modify: `backend/app/models.py`
- Test: `backend/tests/test_agent_memory.py`（后续任务合并验证）

**Interfaces:**
- 新增 ORM：`AgentMemoryItem`（agent_name/owner_user_id/scope/category/content/source/importance/created_at/updated_at/last_used_at）、`AgentMemoryProposal`、`AgentReflection`、`AgentConversationSummary`、`AgentBackgroundJob`。
- 所有 id 默认 `_uuid()`；JSON 字段用 `MutableDict`/`JSON` 与现有风格一致。

- [ ] 新增模型类并确认 `init_db()` 自动建表。

### Task M2-2: MemoryService 与记忆 API

**Files:**
- Create: `backend/app/services/agent_runtime/memory.py`
- Modify: `backend/app/routers/agent_chat.py` 或新增 `backend/app/routers/agent_memory.py` + `app/main.py`
- Test: `backend/tests/test_agent_memory.py`

**Interfaces:**
- `class MemoryService`：`add(db, *, agent_name, owner_user_id="", scope="user", category="knowledge", content, source="manual", importance=1.0, commit=False) -> AgentMemoryItem`；`list(db, agent_name, owner_user_id, *, include_global=True, category=None, limit=100)`；`delete(db, memory_id, *, owner_user_id, is_admin=False, agent_name=None) -> bool`；`search(db, agent_name, owner_user_id, query, *, limit=24, per_category_limit=5)`；`render_prompt(items) -> str`。
- 模块函数 `keyword_score(query, content) -> float`、`record_failure_lesson(...)`、`detect_correction(text) -> bool`、`record_correction(...)`。
- API：`GET /api/runtime/agents/{name}/memories?scope=&category=&limit=`，`DELETE /api/runtime/agents/{name}/memories/{memory_id}`，`GET /api/runtime/agents/{name}/reflections`。

- [ ] 写失败测试：同 Agent 用户隔离、global 可见、其他 Agent 不可见；关键词重排与每类上限；非属主删除 403、管理员可删；API 返回结构。
- [ ] 实现 MemoryService 与路由并接入 main。
- [ ] 跑通 `pytest tests/test_agent_memory.py` 并提交。

### Task M2-3: 后台任务与 ReflectionService

**Files:**
- Create: `backend/app/services/agent_runtime/background.py`
- Create: `backend/app/services/agent_runtime/reflection.py`
- Modify: `backend/app/config.py`、`backend/app/main.py`、`backend/tests/conftest.py`
- Test: `backend/tests/test_agent_reflection_background.py`

**Interfaces:**
- `enqueue_job(db, job_type, payload, *, idempotency_key=None, available_at=None) -> AgentBackgroundJob`
- `process_due_jobs(db, *, limit=5, worker_id="inline", handlers=None) -> int`（领取 `pending`/到期重试、成功 done、失败重试到 max_attempts 后 failed）
- `start_job_worker()/stop_job_worker()` 后台 asyncio 循环；`agent_background_jobs_in_app` 配置开关，测试 conftest 禁用。
- `parse_reflection_payload(text) -> dict`；`ReflectionService.reflect_on_task(db, *, agent_name, user_id, run_id, conversation_id, task, messages, save_to_memory, llm_executor=None) -> AgentReflection | None`
- handlers：`session_summary` 更新 `AgentConversationSummary`；`task_reflection` 调 LLM 写 `AgentReflection`/记忆；`memory_extract` 写 correction/failure_lesson。

- [ ] 写失败测试：反思 JSON 解析容错、反思落库+save_to_memory、失败工具写 failure_lesson、任务幂等与失败重试、摘要更新。
- [ ] 实现并跑通测试。

### Task M2-4: Runtime 接入记忆/摘要/反思

**Files:**
- Modify: `backend/app/services/agent_runtime/tools.py`、`context.py`、`loop.py`、`service.py`、`app/services/agent_runtime/definition.py`
- Test: `backend/tests/test_agent_memory_integration.py`

**Interfaces:**
- `prepare_runtime(..., task_text="")` 在 `runtime.memory.enabled` 时检索记忆并追加系统动态段；`ContextManager.summary_fn` 使用当前运行凭据调用 LLM。
- `run_chat_turn` 注入 `AgentConversationSummary`；`resume_run` 恢复后同样可入队；完成后按配置异步入队 `session_summary` / `task_reflection`，用户纠正即时写 `correction`，工具失败即时写 `failure_lesson`。
- SSE 新增 `memory_updated` / `reflection` 事件（加载完成后的摘要/反思通知）；`AgentRun.state` 保存 `context_stats`。

- [ ] 写失败测试：开启记忆后 system prompt 注入当前用户记忆且不注入其他用户记忆；完成后任务入队且不阻塞响应；工具失败生成 failure_lesson；摘要注入后续轮次。
- [ ] 实现并跑通回归（agent_runtime / agent_chat / agent_runner 测试）。

---

## M3 LLM 能力与 Gateway 统一

### Task M3-1: LLM 能力包类型与元数据

**Files:**
- Modify: `backend/app/schemas.py`、`services/taxonomy.py`、`services/packages.py`、`services/capability_package.py`、`services/agent_editor.py`、`routers/agent_edit.py`、`backend/scripts/publish_zero_employee.py`
- Test: `backend/tests/test_llm_capability.py`

**Interfaces:**
- `CAPABILITY_TYPES` 增加 `"llm"`；`REQUIRED_FILES["llm"] = ["llm.json"]`；`llm.json` 字段：`name, description, version, model, provider, context_window, supports_tools, supports_streaming, tags`。
- `load_llm_metadata(cap) -> dict`（从 `cap.input_schema` 或包内 `llm.json` 读取并规范化）。
- `create_llm_capability_package(...)`/template；Agent 编辑保存保留并更新 `plugin.json.runtime`、`AgentEditSave.runtime`。

- [ ] 写失败测试：llm 包上传/预览/发布、字段校验、模板；agent 编辑保留 runtime。
- [ ] 实现并跑通测试。

### Task M3-2: LLMCapabilityExecutor 与 Gateway 统一

**Files:**
- Create: `backend/app/services/agent_runtime/llm.py`
- Modify: `backend/app/services/agent_runner.py`、`agent_runtime/tools.py`、`agent_runtime/loop.py`、`agent_runtime/service.py`、`services/workflows.py`
- Test: `backend/tests/test_llm_capability.py`

**Interfaces:**
- `resolve_llm_capability(db, user, model_cfg) -> Capability | None`（按 name/version 解析 llm 能力并走访问校验）；`validate_gateway_model(model: str)` 向 Gateway `/models` 校验。
- `class LLMCapabilityExecutor(db, user, capability=None, credentials=None, temperature=None)`：`resolve_endpoint() -> (base, key, model)`；`chat(messages, tools=None, *, stream=False, on_event=None, emit_tokens=True, client=None, temperature=None) -> dict`；`chat_text(...) -> str`；`consume_meta() -> dict`（request_id/usage/model_capability/exit_model）。
- `agent_runner._chat_completion` / `_chat_completion_stream` 记录 `_llm_result_meta`（usage/request id），payload 支持 temperature；错误透传 4xx/429 配额文案。
- 凭据：显式 credentials 优先；服务身份用平台 key；个人用户有绑定 llm 能力且无个人 key 时抛 503 明确提示，不回退平台；无绑定 llm 能力保持兼容路径。
- `AgentRun.state` 记录 `model_capability`、`gateway_request_id`、`gateway_usage`（无 usage 存 `"not_provided"`）；`/tasks` 响应透传这些引用。
- `workflows._llm_chat` 经 `LLMCapabilityExecutor` 走 Gateway（保留模型/temperature 参数）。

- [ ] 写失败测试：只走 Gateway（无直连 base 覆盖）、个人 key 选择与缺失失败、服务身份平台 key、usage/request id 透传、Gateway 校验模型存在、llm 能力无权限 403、workflow llm 节点走 Gateway、AgentRun 引用落库。
- [ ] 实现并跑通测试。

---

## M4 Reflective 与 Team 循环

### Task M4-1: Reflective Loop 阶段机与审批恢复

**Files:**
- Modify: `backend/app/services/agent_runtime/definition.py`（loop 增加 `max_execute_rounds_before_eval` 默认 3）、`loop.py`、`tools.py`、`service.py`
- Test: `backend/tests/test_agent_reflective_loop.py`

**Interfaces:**
- `dispatch_agent_loop(...)` 按 `prepared.definition.runtime.loop.strategy` 分发 react/reflective/team。
- `run_reflective_loop(...)` 阶段 `plan -> execute -> evaluate -> adjust/finish`；每次 evaluate 输出结构化 `{goal_met, assessment, next_step}`；达到 `max_execute_rounds_before_eval` 或候选最终回答触发评估；SSE 发 `loop_phase` 事件；`AgentRun.state` 存 `loop_phase` 等状态。
- `emit_pause(..., extra_state=...)` 保存 loop/team 阶段状态；`resume_run` 恢复。

- [ ] 写失败测试：plan/execute/evaluate 事件与 state、未达标调整后完成、达到最大轮数截断、工具审批在 execute 阶段暂停并恢复、恢复不重复已执行工具。
- [ ] 实现并跑通测试。

### Task M4-2: TEAM.md 解析与 TeamOrchestrator

**Files:**
- Create: `backend/app/services/agent_runtime/team.py`
- Modify: `backend/app/services/agent_runtime/loop.py`
- Test: `backend/tests/test_agent_team_loop.py`

**Interfaces:**
- `parse_team_definition(cap_or_files) -> TeamDefinition(roles=[TeamRole(name, prompt, stage)], mode="pipeline"|"auto"|"lite"|"feedback", review_role="", dev_role="")`；解析 `TEAM.md` 与 `agents/<角色>/PROMPT.md`，兼容 `agents/<角色>.md` 文件。
- `TeamOrchestrator` 顺序执行角色；每角色独立 messages（自身 prompt + 共享黑board + 任务），工具集复用 PreparedRuntime；emits `team_stage`；审核失败在 feedback 模式下回退开发角色重做（有限次数）；最终输出最终角色结果。
- Team 审批暂停时 `state["team_state"]` 保存角色、角色消息、黑board；恢复后继续当前角色，不重跑已完成角色。

- [ ] 写失败测试：TEAM 解析、角色上下文隔离、team_stage 事件、审核失败回退、team 审批暂停恢复、缺少 TEAM.md 时回退 reflective/react。
- [ ] 实现并跑通测试。

---

## M5 编程 Agent 与 coding-runner

### Task M5-1: coding-runner 独立服务与执行器

**Files:**
- Create: `backend/app/coding_runner/__init__.py`、`backend/app/coding_runner/executor.py`、`backend/app/coding_runner/server.py`
- Create: `backend/Dockerfile.coding-runner`（或 `coding_runner.Dockerfile`）
- Modify: `docker-compose.yml`、`backend/app/config.py`
- Test: `backend/tests/test_coding_runner.py`

**Interfaces:**
- 独立 FastAPI app（uvicorn 8094）：`GET /healthz`、`POST /workspaces/{workspace_id}/ensure`、`POST /workspaces/{workspace_id}/tools/{tool}`、`DELETE /workspaces/{workspace_id}`，可选 `X-Runner-Token` 校验。
- `executor.execute_tool(root, tool, args, *, timeout=30) -> dict` 支持 `file`（read/write/list/stat）、`edit`、`patch`、`grep`、`glob`、`code_diagnostics`、`git`、`terminal`、`code_search`、`repo_map`；所有路径在工作区内（拒绝绝对路径、`..`、symlink 逃逸）；terminal 超时 kill、输出截断；git 仅工作区操作，clone 校验 `CODING_ALLOWED_REPO_HOSTS`，token 经请求短期传入且不出现在输出/日志。
- 工作区 key 规则 `workspace_id = "ws-" + sha256(user_id + ":" + (conversation_id or run_id))[:24]`。

- [ ] 写失败测试：file/edit/patch/grep/glob/diagnostics、路径穿越拒绝、symlink 逃逸、terminal 超时与截断、git status/diff/commit、clone host 白名单、runner token、凭据不泄漏。
- [ ] 实现并跑通测试。

### Task M5-2: Market 编程工具接入与内置 coding Agent

**Files:**
- Create: `backend/app/services/coding_tools.py`、`backend/app/coding/builtin.py`
- Modify: `backend/app/services/agent_runtime/tools.py`、`definition.py`、`main.py`、`app/services/agent_chat.py`（删除会话清理工作区）
- Test: `backend/tests/test_coding_agent.py`

**Interfaces:**
- `CODING_TOOL_SCHEMAS` 与 `is_coding_tool(name)`；`CodingRunnerClient.call(tool, args, workspace_id, credential=None)`；`execute_coding_tool(db, user, prepared, tool_name, args, *, conversation_id, run_id)`。
- `prepare_runtime` 识别 dependencies 中 `type=="builtin"` 的编程工具并注入 tool defs；`execute_single_tool` 路由到 coding-runner；工具策略/审批/审计照常。
- `ensure_coding_agent_capability(db)` 启动幂等发布内置 `coding`（display_name 编程 Agent，版本 0.1.0）包：`plugin.json`（runtime reflective、memory/reflection enabled、builtin tools）、`agents/coding.md`、`TEAM.md`、角色 prompts、开发技能 `skills/*/SKILL.md`；默认 reflective，可改 team。
- `agent/` 中 Coding(开发) 人设/技能/TEAM 内容复制进 market 包。

- [ ] 写失败测试：coding 能力自动存在且为 published、tool defs 含编程工具、coding-runner HTTP 调用走工具策略/审批/审计、路径越界拒绝、会话工作区稳定与删除清理、团队审核失败回退（配置 team 后）。
- [ ] 实现并跑通测试。

---

## M6 创建向导、零号员工迁移与部署

### Task M6-1: 后端 Agent 向导与调试支持

**Files:**
- Create: `backend/app/routers/agent_wizard.py`
- Modify: `backend/app/main.py`、`backend/app/services/agent_editor.py`、`backend/app/routers/agent_edit.py`、`backend/app/routers/agent_chat.py`
- Test: `backend/tests/test_agent_wizard.py`

**Interfaces:**
- `POST /api/agents/wizard`：{name, display_name, description, prompt, template, dependencies, runtime, visibility} → 默认 private draft，构建包并落盘，返回 {id, name, version}。
- 草稿属主可进行试聊：会话/`/tasks` 解析 Agent 时允许作者对自己的 draft 运行（保持既有 published 行为）；`GET /api/agents/{name}/edit` 返回 runtime；`PUT` 保存 runtime。
- `GET /api/runtime/agents/{name}/context` 或会话消息 meta 提供上下文统计（复用 run.state context_stats）。

- [ ] 写失败测试：向导创建私有草稿、runtime 配置写入包、属主试聊成功、非属主 403/404、公开上架仍走审核。
- [ ] 实现并跑通测试。

### Task M6-2: 前端 LLM 能力、Agent 向导/编辑/调试页

**Files:**
- Modify: `frontend/src/utils/format.js`、`components/CreateCapabilityModal.vue`、`router/index.js`、`components/ZeroEmployeeChat.vue`、`components/AppHeader.vue`、`views/CapabilityDetailView.vue`
- Create: `frontend/src/views/AgentWizardView.vue`、`frontend/src/views/AgentEditView.vue`、`frontend/src/views/AgentChatView.vue`
- Test: `npm run build`

**Interfaces:**
- `TYPE_LABELS["llm"]="LLM 能力"`、货架/提示/模板；CreateCapabilityModal 可创建 llm 能力（llm.json 模板）。
- `/agents/new` 多步向导：人格模板 → 工具集（tool/mcp/skill/llm 多选）→ 模型/循环（llm 能力、temperature、max_iterations、react/reflective/team）→ 记忆/反思开关 → 试聊（复用通用会话 API）→ 保存草稿；提供模板（通用助手/编程 Agent/零号员工）。
- `/agents/:name/edit` 编辑 prompt/deps/runtime，显示绑定 LLM 能力、记忆列表（可删除）、最近反思；`/agents/:name/chat` 通用 Agent 调试会话，展示工具轨迹、context_stats、审批；零号员工页复用该组件（零号员工配置）。
- 详情页 agent 增加进入会话/编辑入口。

- [ ] 实现前端；`npm run build` 通过。

### Task M6-3: 零号员工迁移、全量验证与部署

**Files:**
- Modify: `backend/scripts/publish_zero_employee.py`、`docker-compose.yml`、`README.md`/`docs`
- Test: full pytest + frontend build + smoke

**Interfaces:**
- 零号员工插件包增加 `runtime`（react/memory/reflection/context）并通过脚本重新发布；启动确保内置 `coding` 能力。
- 部署配置补充 `CODING_RUNNER_URL`、`CODING_RUNNER_TOKEN`、coding-runner service；文档更新 API/运维说明。

- [ ] 更新零号员工脚本与文档；全量 pytest、前端 build；生产部署与冒烟（零号员工会话、coding 会话、记忆/上下文、审批链路）。
