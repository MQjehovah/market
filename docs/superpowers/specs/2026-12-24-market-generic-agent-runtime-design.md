# Market 通用 Agent Runtime 与编程 Agent 设计

日期：2026-12-24  
状态：待评审（设计稿）  
关联文档：`2026-12-24-ai-capability-platform-design.md`

## 1. 背景与问题

Market 已有 Agent Runtime v1（`agent_chat.py` + `agent_runner.py`），支持会话、流式输出、工具调用、工具策略、人工审批和调用审计。但它目前仍是一个面向零号员工的专用实现：

- 循环形态基本写死为单一 ReAct；
- 历史只截取最近 20 条消息，没有会话摘要、上下文预算和上下文可视化；
- 没有长期记忆写入/检索，也没有任务后的反思沉淀；
- Agent 定义只有提示词与能力依赖，缺少模型/循环/记忆/反思等运行时配置；
- 没有通用「LLM 能力」概念，模型直接使用全局或用户网关密钥；
- 原 `agent/` 中成熟的编程 Agent 与团队流水线尚未迁入 Market。

目标是把 Agent Runtime 做成 Market 的通用组件：任何用户只需声明人格、工具集、模型能力、循环/记忆/反思配置，就能快速创建并运行自己的 Agent；零号员工、编程 Agent 和用户自建 Agent 共用同一套运行时、治理、审计与计费链路。

## 2. 目标

- **通用运行时**：会话、上下文装配、ReAct/Reflective/Team 循环、工具执行、审批暂停恢复、事件流、记忆、反思统一复用；所有入口（会话、零号员工、编程 Agent、A2A、`/tasks`、工作流 Agent 节点、触发器）最终都通过内部 `AgentRuntime` 执行，原对外契约由适配层保持兼容。
- **声明式 Agent**：人格、工具集、模型能力、循环策略、记忆与反思配置都写在能力包中并随版本管理。
- **上下文管理**：稳定的静态前缀、动态上下文、分层压缩、滚动摘要、记忆召回、上下文用量审计。
- **记忆与反思**：按用户 + Agent 隔离的长期记忆；任务结束后异步反思，沉淀 failure_lesson / correction / reflection。
- **LLM 也是能力**：新增 `llm` 能力类型，所有模型调用经 LLM 能力执行器统一走 Gateway；个人用户使用其个人 Gateway 密钥（辅助调用同规则），Token 用量/配额/计费仍由 Gateway 统一产出，Market 不自行计费。
- **编程 Agent**：与零号员工、用户自建 Agent 同构的内置 Agent 能力包，共用同一 `AgentRuntime`，仅绑定编程工具集、开发技能、人设、工作区执行后端和默认运行时配置；迁移原 `Coding(开发)` 人设、技能与团队流水线。
- **快速搭建**：Market 前端提供创建 Agent 向导（人格/工具集/模型/循环/记忆/反思/试聊），保存为能力包草稿；公开上架复用现有审核流程。
- **兼容性**：现有 `/api/runtime/agents/{name}/conversations`、A2A、`/tasks`、工作流和桌面/IM 客户端接口保持兼容。

## 3. 非目标与反目标

- 不修改 RAG 项目代码；`codegraph` 等通过现有 Market OBO 接口接入。
- 不重写桌面本地助手的 TS ReAct 内核；本次运行时只服务 Market 侧。
- 不把模型调用绕过 Gateway 直连厂商；不允许 Market 自建 token 计费口径。
- 不把记忆做成全局共享的提示词拼盘；默认必须按用户隔离。
- 第一版不做向量数据库/复杂知识图谱；检索先做结构化 + 关键词重排，后续可扩展 embedding。
- 不要求把原 Python agent 仓库整体迁移或删除；只迁需要的能力定义与经验证的设计。

## 4. 参考基线：原 `agent/` 项目

原 `agent/` 已有较完善的循环与上下文经验，Market 实现以其为参考并做异步/Postgres/多租户适配：

| 原 agent 能力 | 参考位置 | Market 借鉴点 |
| --- | --- | --- |
| 内核形态分发 | `src/agent/kernel.py` | `RunContext` + `dispatch`：team / reflective / react |
| ReAct / Reflective / Team 循环 | `src/agent/loop.py` | `run_impl`、`run_impl_reflective`（plan→execute→evaluate→调整）、`team_run_impl` |
| 工具执行管线 | `src/agent/executor.py`、`loop.py` | 参数清洗、并发限流、事务回滚、错误分类/重试、失败反思 |
| 内核事件流 | `src/agent/events.py` | typed AgentEvent + 订阅/环形缓冲，SSE 作为消费者 |
| 分层 Prompt | `src/prompt.py` | static/dynamic 双段、section 优先级、稳定前缀便于 prompt cache |
| 上下文压缩 | `src/agent/session.py` | `estimate_tokens`、`tool_collapse`、`sliding_window`、`context_collapse`、`compress_if_needed` |
| 记忆系统 | `src/memory/manager.py`、`curator.py` | 分类记忆、关键词重排注入、失败经验/纠正写入、通用知识提案 |
| 反思/自学习 | `src/learning/learner.py`、`executor.py` | 后台 `reflect_on_task`、失败记录、用户纠正检测、模式沉淀 |
| 团队编排 | `src/team/orchestrator.py`、`TEAM.md` | pipeline 模式、黑board、阶段反馈、失败回退 |
| 编程 Agent | `config/agents/Coding(开发)/` | 人格、规划/开发/审核三角色、23 个开发技能、编码工具集 |

Constraint：上述是设计参考，不复制 Python 代码；Market 以 `asyncio + SQLAlchemy + MCPBridge + LLM 能力` 重新组织，并保留现有 Market 的工具审批检查点能力。

## 5. 总体架构

```
AgentDefinition (Capability 包版本)
  ├── agents/<name>.md          人格/系统提示
  ├── plugin.json               runtime 配置 + dependencies(tool/mcp/skill/llm)
  ├── TEAM.md / agents/<角色>/   可选团队定义
  └── skills/, mcps/            可选技能/连接器文件
                │
                ▼
        AgentRuntime (统一入口)
  ┌─────────────┼──────────────┬──────────────┬─────────────┐
  │             │              │              │             │
Definition   ContextManager  LoopEngine     ToolRuntime   Memory/Reflection
Loader       (Prompt/压缩)   (React/Reflect/ (MCP/工具/    (读写/召回/反思)
                            Team)          策略/审批/审计)
  │             │              │              │             │
  └─────────────┴──────┬───────┴──────────────┴─────────────┘
                       ▼
             LLMCapabilityExecutor ──▶ Gateway (唯一模型调用出口)
                       │
                       ▼
             EventBus / RunRecorder / SSE / 审计 / usage 引用
```

### 5.1 Agent 定义（能力包）

`plugin.json` 增加可选 `runtime` 字段，旧包缺失时使用默认配置（等价当前行为）：

```json
{
  "loop": {
    "strategy": "react",
    "max_iterations": 20,
    "plan_mode": false
  },
  "model": {
    "capability": "llm-deepseek-flash",
    "version": "",
    "temperature": 0.3
  },
  "context": {
    "max_tokens": 0,
    "compress_ratio": 0.6,
    "sliding_window_size": 10,
    "summary_max_chars": 6000
  },
  "memory": {
    "enabled": true,
    "scope": "agent_user",
    "auto_extract": true,
    "injection_limit": 24,
    "per_category_limit": 5
  },
  "reflection": {
    "enabled": true,
    "trigger": "on_finish",
    "max_rounds": 1,
    "save_to_memory": true
  }
}
```

- `model.capability` 指向 `llm` 能力；缺省走平台默认 LLM 能力。
- 团队配置复用 `TEAM.md` + `agents/<角色>/PROMPT.md`，由 `loop.strategy=team` 激活。
- Agent 编辑接口保存 `runtime` 到能力包；所有配置随能力版本发布/审核/回滚。

### 5.2 同构原则：没有「编程专用运行时」

- Coding Agent、零号员工、用户自建 Agent 都是同一类 `AgentDefinition`，走同一个 `AgentRuntime` 和同一套循环/上下文/记忆/反思/LLM 能力/工具治理链路；
- 差异只来自声明式配置与工具集：人格、技能、依赖的工具/MCP、`loop`/`memory`/`reflection`/`context` 配置；
- `coding-runner` 只是编程工具（文件、Git、终端等）的隔离执行后端，不是另一套 Agent 运行时；模型循环始终在 Market 的通用 Runtime 内执行。

### 5.3 运行时组件职责

- **RunContext**：每次运行独立上下文（run_id、conversation_id、agent、user、凭据、策略、usage、状态、重试信息），使用 `ContextVar`/显式参数保证并发隔离。
- **AgentRuntime**：负责输入清洗、加载定义、构建上下文、分发 LoopStrategy、汇总结果、落库、事件/审计。
- **ContextManager**：Prompt 分层、历史压缩、摘要、记忆注入、token 预算和统计。
- **LoopEngine**：统一 `step`（调用 LLM → 解析 content/tool_calls → 执行工具 → 回写）；在此之上实现 React/Reflective/Team 策略。
- **ToolRuntime**：复用 `MCPBridge`、市场工具、技能、内置工具；统一执行 ToolPolicy（allow/deny/require_approval）、审批检查点、并发上限、超限结果处理、失败记录和审计。
- **LLMCapabilityExecutor**：解析 LLM 能力、选择凭据（按运行身份：个人用户用个人 Gateway 密钥，平台服务身份用平台密钥）、只向 Gateway 发起调用、收集 streaming usage/请求 ID。
- **MemoryService / ReflectionService**：长期记忆、会话摘要、任务反思。
- **EventBus**：保留现有 SSE 兼容事件（`round_start/token/reasoning/tool_start/tool_result/approval_required/done/error`），新增 `context_stats`、`memory_updated`、`reflection` 等事件。

## 6. 上下文管理设计

### 6.1 Prompt 分层

沿用原 `PromptBuilder` 的 static/dynamic 思路：

- **Static（稳定后缀便于 prompt cache）**：人格 PROMPT、行为/安全规则、工具使用指南。
- **Dynamic（每轮可变）**：当前用户画像（非群聊场景）、工作目录/环境信息、可用技能、子 Agent 名单、召回记忆、会话摘要、当前任务/阶段提示。
- 同一 section 同名替换，按 priority 排序。

### 6.2 历史压缩（三层）

参考 `agent/src/agent/session.py`：

1. **Layer 0 `tool_collapse`**：保留最近一轮工具结果完整，更早的超长工具结果截断为摘要（保留工具名 + 截断标记）；
2. **Layer 1 `sliding_window`**：超过窗口大小后将早期消息压缩为 `[早期对话摘要]`，并写入/更新会话摘要记录；
3. **Layer 2 `context_collapse`**：折叠超长普通文本块，保留头尾；
4. 当 token 估算低于阈值（默认上下文窗口 60%）时不做破坏性压缩，保持 cache 稳定性；
5. LLM 摘要失败时降级为纯规则折叠，不阻塞回复；
6. 参考原逻辑保留「最近读取文件」摘要，用于压缩后恢复上下文（编程 Agent 尤其需要）。

### 6.3 Token 预算与统计

- `estimate_tokens(messages, tool_defs)` 作为 v1 估算；
- 每轮记录各段占用（static/dynamic/history/tools/memory/summary）与截断统计到 `AgentRun` / 上下文快照表；SSE 可通过 `context_stats` 事件透出，供调试页和客户端显示；
- `context.max_tokens` 未配置时读取 LLM 能力声明的窗口大小或全局默认值。

### 6.4 会话摘要与长期记忆边界

- 会话摘要属于当前会话（随会话持久化）；
- 长期记忆跨会话，按 `Agent + 用户` 隔离；只有显式抽取/记忆工具/反思结果写入。

## 7. 记忆系统

参考原 `MemoryManager` 的分类与注入策略，落为 Market 表 `agent_memory_items`：

- 字段：`id`、`agent_name`、`owner_user_id`、`scope`（`user` / `global`）、`category`（`preference` / `key_info` / `todo` / `failure_lesson` / `correction` / `reflection` / `knowledge`）、`content`、`source`、`importance`、`created_at`、`updated_at`、`last_used_at`；
- 查询：用户私有 + 该 Agent 的 global 公共记忆；其他 Agent 的记忆默认不可见；
- 注入策略：按任务关键词重排（原 `_keyword_rerank`），再按 category 限量，默认总数 24、每类 5；
- 写入来源：
  - 工具显式写入（未来内置 `memory` 工具）；
  - 失败工具调用生成 `failure_lesson`；
  - 用户纠正信号生成 `correction`；
  - 任务反思生成 `reflection`；
- `memory_proposals`：后续管理员审批把用户私有经验提炼为 global 通用知识（参考原 `MemoryCurator`），第一版可先建表不启用定时任务。

## 8. 反思系统与 Reflective Loop

### 8.1 任务反思（Learner）

- 回合结束且未取消时，后台执行（不阻塞最终回答）`reflect_on_task`：
  - 输入：任务、脱敏/截断后的消息摘要（跳过工具噪音与大结果）；
  - 输出：结构化 JSON（失败原因、用户纠正、可复用经验/知识）；
  - 写入 `agent_reflections` 与 `agent_memory_items`（可配置 `save_to_memory`）；
- 失败工具调用和连续错误即时记录 `failure_lesson`；
- 单次反思有独立预算与超时，失败只告警；反思/摘要/记忆抽取作为 `agent_background_jobs` 持久化任务执行（重启可恢复、多 worker 幂等），测试提供可控开关；
- 任务持久化运行身份与凭据引用，后台执行时按原用户规则获取个人 Gateway 密钥（个人用户不静默回退平台密钥）。

### 8.2 Reflective Loop

参考 `run_impl_reflective`：按 agent 配置启用 `strategy=reflective`：

- 阶段：`plan`（先输出计划）→ `execute`（工具调用循环）→ `evaluate`（评估目标达成、障碍、下一步）→ 调整/继续或结束；
- 达到 `max_execute_rounds_before_eval`（默认 3）触发评估；
- 保留原有审批暂停/恢复检查点：在任意工具调用前遇到 `require_approval` 仍暂停整个批次并保存 `AgentRun.state`，审批后恢复阶段状态与上下文。

## 9. LLM 能力与 Gateway 统一输出

### 9.1 `llm` 能力

Market 增加能力类型 `llm`（复用 `capabilities` 表的 `type` 字段，无需新表）：

- 能力包元数据声明：模型名、provider、上下文窗口、是否支持工具调用/流式、描述、标签；
- 访问控制复用 `visibility/access_policy/binding`；管理员或授权发布者可发布，Agent 只能绑定其可见且允许调用的 LLM 能力；
- 版本化：Agent 的 `runtime.model.capability` 可指定版本，未指定时取最新 published。

### 9.2 统一走 Gateway

- `LLMCapabilityExecutor` 是运行时唯一调用模型的地方，内部始终请求 Gateway 的 OpenAI 兼容接口（`/v1/chat/completions`）；
- **模型目录以 Gateway 为准**：`llm` 能力只声明 Gateway 已有模型（模型 ID/名称、窗口、能力标签等元数据）；Market 在保存/发布 `llm` 能力时向 Gateway 模型目录校验，不负责向厂商配置或托管模型 key；
- 凭据选择（已确认）：
  - **个人用户的运行**：使用该用户自己的个人 Gateway 密钥；缺失时直接失败并提示用户配置/登录网关获取个人密钥，不静默回退平台密钥；
  - **辅助 LLM 调用**（滚动摘要、上下文压缩摘要、任务反思、记忆抽取等）沿用所属运行用户的同一规则并归属同一用户/Agent 运行；
  - 平台服务身份/系统后台任务使用平台默认网关密钥；
- 不允许 Agent 配置直连第三方模型地址；能力包只能引用 LLM 能力名；
- Token 用量/配额/费用仍由 **Gateway 统一产出**：
  - Market 透传流式 `usage`（若 Gateway 在末尾 chunk/响应头提供），记录 Gateway 请求 ID、模型能力标识、出口模型名；
  - Market 不自行计算费用、不做二次计费；运行记录中的 usage 仅作为展示/审计引用；
  - 若 Gateway 未返回 usage，Market 记录「未提供」，不用本地估算值替代计费口径；
  - 后台任务需先持久化运行身份与凭据引用（见 §11），避免请求结束后无凭据可用。

## 10. 内置编程 Agent（Coding Agent）

### 10.1 定位：同构的内置 Agent，不是专用引擎

编程 Agent 只是 Market 内置的一个 `coding` Agent 能力包，与零号员工、用户自建 Agent 完全同构：

- 共用同一 `AgentRuntime`、`ContextManager`、`LoopEngine`、`ToolRuntime`、`MemoryService`、`ReflectionService`、LLM 能力与 Gateway 调用链路；
- 同样受 `ToolPolicy`/`ToolApproval`/`ToolInvocation` 审计和权限控制；
- 同样通过 `plugin.json.runtime` 配置模型、循环、上下文、记忆和反思；
- 它与其他 Agent 的唯一区别是：人格提示词、绑定的开发技能、工具集（编程工具）、代码工作区执行后端和默认运行时配置不同；
- 不存在独立于通用 Runtime 的「Coding 运行时」或专用循环实现；团队模式也只是选择通用 Runtime 的 `loop.strategy=team`。

### 10.2 能力包

发布内置 `coding`（显示名：编程 Agent/代码工程师）能力包：

- 人设：迁移 `agent/config/agents/Coding(开发)` 的 PROMPT/TEAM 约定；
- 技能：迁移 `config/agents/Coding(开发)/skills/` 下的开发技能（TDD、代码审查、上下文工程、调试、Git 流程、增量实现、性能优化等）；
- 依赖：绑定 Market 的编程工具集（内置工具）及可选 `codegraph` 等 MCP；
- 团队：`TEAM.md` + `agents/软件架构师|代码工程师|测试工程师/PROMPT.md`；开启时仅设置 `loop.strategy=team`，支持 `auto/lite/feedback` 等流水线策略，审核失败回退开发；
- 默认 `loop.strategy=reflective`（单 Agent 回退路径），可按需开启团队；记忆/反思/上下文配置复用通用 schema。

### 10.3 编程工具集

作为 `ToolRuntime` 中的一类工具实现（与普通工具一样注册、授权、审批、审计）：

- 文件/代码：`file`、`edit`、`patch`、`grep`、`glob`、`code_search`、`repo_map`、`code_diagnostics`；
- Git/执行：`git`、`terminal`/`shell`（隔离执行）、`lsp`、`rename_symbol`；
- 协作：`task`/子 Agent 调用（通用工具）；
- 外部：`codegraph` 通过现有 Market `/api/runtime/code/*` OBO 转发；
- 大结果遵循上下文治理：工具结果超出阈值时只回传摘要 + 引用，避免占满上下文。

### 10.4 代码工作区与工具执行后端

- 每个用户 + 会话拥有独立工作区（Market 数据目录下 workspace 或独立卷），支持 `git clone` 接入代码仓库；
- **执行载体**：部署独立的 `coding-runner` 服务（独立容器/服务，Docker Compose 内新增一个 service），Market 通过内部 HTTP 调用它，不向 Market 挂 Docker socket；`coding-runner` 只负责执行编程工具（`file`/`edit`/`patch`/`git`/`terminal` 等），不包含 Agent 循环或模型调用；
- `file`/`edit`/`patch`/`git`/`terminal` 等所有修改工作区的工具都在 `coding-runner` 内针对同一工作区执行，保证文件与 shell 看到一致目录；
- 文件工具做路径越界校验；Git 工具限制在工作区内；`coding-runner` 带超时、资源限制、命令输出截断和会话结束清理；
- **仓库权限与出网（已确认）**：Git 仓库访问权限与使用 Agent 的用户权限统一——Market 按当前用户 OBO/SSO/已授权的 Git 凭据为本次任务注入短期凭据，不使用独立于用户的平台通用仓库权限；`coding-runner` 仅放行白名单仓库及必要依赖源出网，凭据不落日志、任务结束即回收；
- 后续可扩展连接远程开发机/桌面工作区；第一版默认 Market 托管工作区。

## 11. 数据模型变更

新增表（由启动迁移/create_all 创建）：

- `agent_memory_items`：长期记忆条目（见 §7）；
- `agent_memory_proposals`：待审批的 global 记忆提案；
- `agent_reflections`：`run_id`、`conversation_id`、`agent_name`、`user_id`、summary、lessons(JSON)、score、created_at；
- `agent_conversation_summaries`：或扩展 `AgentConversation` 摘要字段，保存滚动摘要与更新时间；
- `agent_context_snapshots`（可选）：记录每轮上下文分段统计，或直接写入 `AgentRun.state`/新增 JSON 列；
- `agent_background_jobs`：后台任务（会话摘要、任务反思、记忆抽取/通用知识提炼）的持久化队列表，字段含 `job_type`、`status`、`idempotency_key`、`payload`、`attempts`、`available_at`、`locked_by`、`locked_at`、`finished_at`；worker 通过 `FOR UPDATE SKIP LOCKED` 领取，保证重启后恢复和多 worker 下不重复执行。

对现有表：

- `AgentRun` 增加/复用 JSON 字段保存：loop 阶段、context_stats、model_capability、gateway_request_id、gateway usage 引用；
- `AgentMessage` 保持 user/assistant 可见消息，工具轨迹继续走 `ToolInvocation` 与 `AgentRun.state`；
- `Capability.type` 扩展 `llm`；`plugin.json` 扩展 `runtime` 配置；不破坏旧包解析。

## 12. 对外 API 与前端

### 12.1 运行时 API（兼容现有）

- 所有入口统一收口到内部 `AgentRuntime`：
  - 会话式入口（零号员工、用户自建 Agent、编程 Agent、IM/桌面）：走会话 API 与持久化上下文/记忆；
  - A2A、`/tasks`、工作流 Agent 节点、触发器：保留现有对外契约，通过适配层构造 `RunContext` 后调用同一 `AgentRuntime`；无状态运行默认使用临时运行上下文（不自动写会话记忆，除非 Agent 配置显式允许），其审批/拒绝仍按原有 fail-closed 语义处理；
- 现有会话/消息/审批接口保持不变；
- 扩展 SSE 事件：`context_stats`、`memory_updated`、`reflection`（客户端可忽略未知事件）；
- 新增记忆/反思查询管理接口（当前用户或管理员）：
  - `GET/DELETE /api/runtime/agents/{name}/memories`
  - `GET /api/runtime/agents/{name}/reflections`
- 新增/扩展能力编辑接口保存 `runtime` 配置；
- 新增 `llm` 能力类型的管理/查询/发布接口（复用现有能力上传/发布流程）。

### 12.2 快速搭建 Agent 前端

- 新增「创建 Agent」向导：人格（名称/描述/提示词/模板）→ 工具集（tool/mcp/skill/llm 多选）→ 模型与循环（LLM 能力、温度、最大轮数、React/Reflective/Team）→ 记忆与反思开关 → 试聊；
- 试聊直接调用会话 API，展示工具轨迹、上下文用量和审批；
- 保存为能力包草稿；默认个人私有可见可使用，公开上架走现有审核；
- 编辑页可查看 Agent 当前 runtime 配置、绑定的 LLM 能力、记忆条目与最近反思。

## 13. 分阶段实施

1. **M1：Runtime 抽象与上下文管理**
   - 抽出 Definition Loader、RunContext、ContextManager、LoopEngine（ReAct 优先）、EventBus；
   - 迁移现有会话走同一接口，并为 A2A/`/tasks`/工作流/触发器提供统一 Runtime 适配层，保持原契约与现有测试通过；
   - 实现三层压缩、预算统计、上下文事件。
2. **M2：记忆与反思**
   - 表与 MemoryService、Learner/ReflectionService（后台任务与超时预算）、失败/纠正/反思写入、记忆注入与 API；
   - 日志/审计/开关，不阻塞主回复。
3. **M3：LLM 能力与 Gateway 统一**
   - 新增 `llm` 能力类型、LLMCapabilityExecutor、能力绑定与发布；
   - Gateway-only 调用、usage/request id 引用、配额错误透传；
   - 前端支持 LLM 能力展示与创建（管理员/授权用户）。
4. **M4：Reflective/Team 循环**
   - Reflective loop 阶段机与审批检查点融合；
   - TEAM.md 解析、TeamOrchestrator、子 Agent 工具与团队事件；
   - 审批在团队/子 Agent 场景的上下文隔离。
5. **M5：编程 Agent 与工作区**
   - 迁移 `Coding(开发)` 为内置 `coding` Agent 能力包（复用通用 Runtime，仅配置人格/技能/工具集/工作区执行后端）；
   - 补齐 Market 内置编程工具及 `coding-runner` 工具执行后端、工作区/路径安全/Git 约束；
   - 发布内置 `coding` 能力并前端试聊。
6. **M6：创建向导、零号员工迁移与部署**
   - Agent 创建向导、记忆/上下文调试 UI、模板；
   - 零号员工改用通用 runtime 配置；
   - 文档、测试、生产部署与冒烟。

## 14. 安全与治理约束

- 所有工具调用继续受 `ToolPolicy`/`ToolApproval`/`ToolInvocation` 约束，记忆和反思不能绕过策略；
- 记忆默认按 `Agent + 用户` 隔离；群聊/共享上下文不注入个人记忆（沿用原 agent 规则）；
- 编程工作区路径隔离；terminal 执行隔离并限制资源；禁止访问宿主敏感路径；
- LLM 能力访问受能力和网关双重鉴权；不泄露用户密钥到日志/响应；
- 后台反思/摘要任务不阻塞请求，异常只告警；对并发 run 使用独立上下文避免串号。

## 15. 验收与测试

- 现有 Market 测试（agent_chat/agent_runner/mcp_gateway/workflow/a2a）全部通过；
- 新增单测：上下文压缩与预算、滚动摘要、记忆隔离/召回、反思 JSON 解析与写入、Reflective 阶段切换、审批暂停恢复在 Reflective/Team 下仍正确；
- LLM 能力：仅 Gateway 出口、usage 透传引用、无权限绑定拒绝、服务/用户凭据选择；
- 编程 Agent：文件/编辑/Git/诊断工具、路径越界拒绝、隔离执行超时、团队审核回退；
- 前端 `npm run build` 通过；生产部署后冒烟：零号员工会话、编程 Agent 会话、记忆/上下文查询、审批链路。

## 15.1 实施补充决策（2026-12-24）

- **LLM 模块定位修正**：LLM 是底层 Runtime 能力模块，与 `loop`/`context`/`memory`/`reflection` 同层，不是 `tool`/`mcp` 这类市场能力，也不进入能力货架、能力包类型或普通「发布能力」弹窗。
- 管理员在治理后台「LLM 模块」（`/admin/llm`）维护 `llm_modules` 表（名称、Gateway 模型 ID、provider、上下文窗口、工具/流式支持等），保存时向 Gateway `/models` 校验模型存在；Agent 在 `plugin.json.runtime.model.module` 中引用（兼容旧字段 `capability`）。
- 运行时仍只通过 `LLMModuleExecutor` 走 Gateway，透传并记录 `llm_module`、`gateway_request_id`、`gateway_usage`；LLM 模块不需用户加入「我的能力」。

## 16. 已确认决策与默认取舍

### 已确认（需求方）

- 所有入口统一收口到通用 `AgentRuntime`，保留原接口契约和适配层；
- 编程 Agent 与其他 Agent 同构，共用同一 Runtime，仅人格、工具集和运行时配置不同；`coding-runner` 只是编程工具的执行后端；
- 个人用户的模型调用和辅助调用使用个人 Gateway 密钥；平台服务身份/系统后台任务使用平台密钥；
- Git 仓库访问权限与使用 Agent 的用户权限统一，不设独立的平台仓库权限；
- 编程 Agent 的代码工作区由 Market 托管并支持 `git clone` 接入仓库；
- 原 `agent/` 项目的 loop / 上下文压缩 / 记忆 / 反思 / 团队编排作为主要设计参考，不整体搬迁代码；
- 所有 LLM 调用统一走 Gateway，Token 与计费口径由 Gateway 统一产出；
- 第一版长期记忆先做结构化 + 关键词重排，不引入向量库；
- 任何用户创建的 Agent 默认私有直接使用，公开到能力市场再走审核。

### 设计默认（可实施时调整）

- `llm` 能力以 Gateway 模型目录为唯一事实源，Market 只保存元数据、权限和引用，保存/发布时校验模型存在；
- `coding-runner` 是独立部署服务，Market 不直接挂载 Docker socket；
- 摘要/反思/记忆抽取走 `agent_background_jobs` 持久化任务表，支持重启恢复和多 worker 幂等领取。
