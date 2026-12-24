# Market 通用 Agent Runtime 内核与上下文管理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 Market 现有会话化 Agent 循环抽成通用 `AgentRuntime` 内核（声明式配置 + 上下文压缩 + ReAct 循环 + 工具/审批复用），并让会话、`/tasks`、A2A、工作流 Agent 节点、触发器全部经由同一 Runtime 执行，同时保持现有 API 与测试兼容。

**Architecture:** 新增 `backend/app/services/agent_runtime/` 包：`definition.py` 读取能力包 `plugin.json.runtime`；`context.py` 提供 PromptBuilder 与三层上下文压缩；`tools.py` 复用 MCP/工具/策略/审批/审计；`loop.py` 提供 ReAct 循环与检查点暂停恢复；`service.py` 提供会话回合、恢复与无状态入口适配。`agent_chat.py` 和 `agent_runner.run_agent` 改为委托该包，不改对外路由和返回结构。

**Tech Stack:** Python 3.12、FastAPI、SQLAlchemy Async、httpx、pytest、ruff。

**Spec:** `docs/superpowers/specs/2026-12-24-market-generic-agent-runtime-design.md`（本计划只覆盖 M1：Runtime 内核 + 上下文管理 + 全入口适配；记忆/反思、LLM 能力、编程 Agent、创建向导另出计划）

## Global Constraints

- 不修改 `rag/`、`im/`、`agent/` 仓库；只改 `market/`。
- 现有 `/api/runtime/agents/{name}/conversations*`、`/api/runtime/agents/{name}/tasks*`、A2A、工作流、触发器对外契约与响应结构保持兼容。
- 旧 Agent 能力包没有 `plugin.json.runtime` 时行为与当前一致：默认 `react` 循环、最多 20 条历史消息、无记忆/反思、使用现有全局/个人凭据逻辑。
- 工具策略 `allow/deny/require_approval` 及 `ToolApproval`/`ToolInvocation` 审计行为不变；会话链路 `require_approval` 仍暂停并可恢复，无状态链路仍 fail-closed。
- Python 代码遵循 Ruff（120 字符行宽、import 排序）；注释/日志/UI 文案中文，标识符/docstring 英文。
- 本计划不新增数据库表；上下文统计先存入 `AgentRun.state` 并通过 SSE `context_stats` 事件透出。

## Review Focus

1. 旧能力包缺少或写错 `runtime` 配置时，必须静默回退默认值并保持当前行为，而不是 500 或改变工具/审批语义。
2. 上下文压缩后 tool_calls 与 tool 结果必须保持成对、无孤儿 tool 消息，否则真实 LLM 会返回 400。
3. 会话在 `require_approval` 暂停前若发生过上下文压缩，恢复时必须继续使用压缩后的检查点且审批决定不丢失。
4. `/tasks`、A2A、工作流、触发器经无状态适配层后必须仍返回原 `mode/output/runtime/tool_calls/steps` 结构，且模拟降级/审批拒绝行为不变。
5. 超长单条消息、超长工具结果、空历史、恰好等于压缩阈值的边界不能死循环、崩溃或产生空摘要。

---

### Task 1: Agent 声明式运行时配置与定义加载

**Files:**
- Create: `backend/app/services/agent_runtime/__init__.py`
- Create: `backend/app/services/agent_runtime/definition.py`
- Test: `backend/tests/test_agent_runtime_definition.py`

**Interfaces:**
- Consumes: `app.services.agent_package.load_prompt_deps`、`app.services.capabilities.read_capability_files`、`app.models.Capability`
- Produces:
  - `LoopConfig(strategy="react", max_iterations=None, plan_mode=False)`
  - `ModelConfig(capability="", version="", temperature=None)`
  - `ContextConfig(max_tokens=0, compress_ratio=0.6, sliding_window_size=10, summary_max_chars=6000, tool_collapse_chars=300, text_block_collapse_threshold=3000, text_block_collapse_head=500, text_block_collapse_tail=300, max_history_messages=20)`
  - `MemoryConfig(enabled=False, scope="agent_user", auto_extract=False, injection_limit=24, per_category_limit=5)`
  - `ReflectionConfig(enabled=False, trigger="on_finish", max_rounds=1, save_to_memory=False)`
  - `RuntimeConfig(loop=LoopConfig(), model=ModelConfig(), context=ContextConfig(), memory=MemoryConfig(), reflection=ReflectionConfig())`
  - `AgentDefinition(name, version, description, prompt, dependencies, runtime: RuntimeConfig)`
  - `parse_runtime_config(raw: dict | None) -> RuntimeConfig`
  - `load_agent_definition(cap: Capability) -> AgentDefinition`

- [ ] **Step 1: Write failing tests for defaults, custom config and invalid values**

```python
# tests/test_agent_runtime_definition.py
import json
from types import SimpleNamespace
from app.services.agent_runtime import definition as defmod
from app.services.agent_runtime.definition import (
    ContextConfig, RuntimeConfig, load_agent_definition, parse_runtime_config,
)

def test_runtime_config_defaults_when_plugin_has_no_runtime():
    assert parse_runtime_config(None) == RuntimeConfig()
    assert ContextConfig().sliding_window_size == 10
    assert ContextConfig().max_history_messages == 20

def test_runtime_config_parses_custom_values():
    cfg = parse_runtime_config({
        "loop": {"strategy": "reflective", "max_iterations": 7},
        "model": {"capability": "llm-deepseek", "version": "1.0.0", "temperature": 0.2},
        "context": {"max_tokens": 64000, "compress_ratio": 0.5, "sliding_window_size": 6},
        "memory": {"enabled": True, "injection_limit": 12},
        "reflection": {"enabled": True, "save_to_memory": True},
    })
    assert cfg.loop.strategy == "reflective" and cfg.loop.max_iterations == 7
    assert cfg.model.capability == "llm-deepseek" and cfg.model.temperature == 0.2
    assert cfg.context.max_tokens == 64000 and cfg.context.sliding_window_size == 6
    assert cfg.memory.enabled is True and cfg.memory.injection_limit == 12
    assert cfg.reflection.enabled is True and cfg.reflection.save_to_memory is True

def test_runtime_config_invalid_values_fall_back_to_defaults():
    cfg = parse_runtime_config({
        "loop": {"strategy": "unknown", "max_iterations": 0},
        "context": {"compress_ratio": 2.0, "sliding_window_size": -1},
        "memory": {"enabled": "yes"},
    })
    assert cfg.loop.strategy == "react"
    assert cfg.loop.max_iterations is None
    assert cfg.context.compress_ratio == 0.6
    assert cfg.context.sliding_window_size == 10
    assert cfg.memory.enabled is False

def test_load_agent_definition_reads_runtime_from_plugin_json(monkeypatch):
    files = {
        "plugin.json": json.dumps({
            "name": "demo",
            "runtime": {"loop": {"strategy": "reflective", "max_iterations": 3}},
        }).encode("utf-8"),
        "agents/demo.md": "---\nname: demo\n---\n你是 demo".encode("utf-8"),
    }
    monkeypatch.setattr(defmod, "read_capability_files", lambda cap: files)
    cap = SimpleNamespace(name="demo", version="1.0.0", description="demo")
    d = load_agent_definition(cap)
    assert d.prompt == "你是 demo"
    assert d.runtime.loop.strategy == "reflective" and d.runtime.loop.max_iterations == 3
```

- [ ] **Step 2: Run tests to verify they fail**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_runtime_definition.py -v`  
Expected: FAIL with `ModuleNotFoundError: app.services.agent_runtime`

- [ ] **Step 3: Implement `definition.py`**

使用冻结 dataclass 定义上述配置；`parse_runtime_config` 逐字段容错：未知 strategy -> `react`，非法/非正数回退默认，布尔只接受 `bool`，`temperature` 限制在 `0.0..2.0`。`load_agent_definition(cap)` 用 `read_capability_files(cap)` 和 `parse_plugin_meta(files)` 取 `runtime`，用 `load_prompt_deps(files, cap.name)` 取 prompt/deps，返回 `AgentDefinition`。`__init__.py` 先导出定义相关类型。

- [ ] **Step 4: Run tests to verify they pass**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_runtime_definition.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/agent_runtime/__init__.py backend/app/services/agent_runtime/definition.py tests/test_agent_runtime_definition.py
git commit -m "feat(agent-runtime): 新增 Agent 声明式运行时配置与定义加载"
```

---

### Task 2: 分层 Prompt 与上下文压缩

**Files:**
- Create: `backend/app/services/agent_runtime/context.py`
- Test: `backend/tests/test_agent_runtime_context.py`

**Interfaces:**
- Consumes: `ContextConfig`（Task 1）
- Produces:
  - `DYNAMIC_BOUNDARY = "\n\n---\n\n"`
  - `PromptBuilder`: `add(name, content, is_static=True, priority=0)`、`remove(name)`、`build() -> tuple[str, str]`、`build_full() -> str`、`list_sections() -> list[dict]`
  - `ContextStats(estimated_tokens, max_tokens, message_count, compressed, layers, sections)` 与 `as_dict() -> dict`
  - `estimate_tokens(messages: list[dict], tool_defs: list[dict] | None = None) -> int`
  - `sanitize_tool_pairs(messages: list[dict]) -> tuple[list[dict], int]`
  - `tool_collapse(messages, clip_chars=300) -> list[dict]`
  - `sliding_window(messages, window_size=10, summary_max_chars=6000) -> list[dict]`
  - `context_collapse(messages, threshold=3000, head=500, tail=300) -> list[dict]`
  - `SummaryFn = Callable[[list[dict]], Awaitable[str]]`
  - `ContextManager(config: ContextConfig, summary_fn: SummaryFn | None = None)` 的 `compress_if_needed(messages, tool_defs=None, *, max_tokens=None) -> tuple[list[dict], ContextStats]`

- [ ] **Step 1: Write failing tests for prompt layering, compression layers and edge cases**

```python
# tests/test_agent_runtime_context.py
import pytest
from app.services.agent_runtime.context import (
    ContextManager, PromptBuilder, context_collapse, estimate_tokens,
    sanitize_tool_pairs, sliding_window, tool_collapse,
)
from app.services.agent_runtime.definition import ContextConfig

def test_prompt_builder_static_dynamic_and_replace_order():
    b = PromptBuilder()
    b.add("人格", "你是助手", is_static=True, priority=10)
    b.add("环境", "cwd=/app", is_static=False, priority=20)
    b.add("人格", "你是新助手", is_static=True, priority=10)
    static, dynamic = b.build()
    assert "你是新助手" in static and "你是助手" not in static
    assert dynamic.startswith("\n\n---\n\n") and "cwd=/app" in dynamic

def test_tool_collapse_keeps_latest_batch_and_truncates_old():
    msgs = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}]},
        {"role": "tool", "tool_call_id": "a", "content": "x" * 500},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "b"}]},
        {"role": "tool", "tool_call_id": "b", "content": "y" * 500},
    ]
    out = tool_collapse(msgs, clip_chars=100)
    assert out[1]["content"].startswith("[旧结果已压缩")
    assert out[3]["content"] == "y" * 500

def test_sliding_window_keeps_tool_pairs_and_removes_orphans():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "旧问题"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "old"}]},
        {"role": "tool", "tool_call_id": "old", "content": "旧结果"},
        {"role": "user", "content": "新问题"},
        {"role": "assistant", "content": "回答"},
    ]
    out = sliding_window(msgs, window_size=2)
    assert out[0] == {"role": "system", "content": "sys"}
    assert out[1]["role"] == "user" and "早期对话摘要" in out[1]["content"]
    assert [m["role"] for m in out[2:]] == ["user", "assistant"]

def test_context_collapse_and_estimate_tokens_boundary():
    long = "中" * 4000
    out = context_collapse([{"role": "assistant", "content": long}], threshold=3000, head=100, tail=100)
    assert len(out[0]["content"]) < 400
    assert estimate_tokens([{"role": "user", "content": "hi"}]) >= 1

@pytest.mark.asyncio
async def test_context_manager_noop_below_threshold_and_compresses_above():
    msgs = [{"role": "system", "content": "s"}] + [
        {"role": "user", "content": f"u{i} " + "x" * 80} for i in range(8)
    ]
    cm = ContextManager(ContextConfig(max_tokens=100000))
    out, stats = await cm.compress_if_needed(msgs)
    assert out == msgs and stats.compressed is False
    cm2 = ContextManager(ContextConfig(max_tokens=200, sliding_window_size=2))
    out2, stats2 = await cm2.compress_if_needed(msgs)
    assert stats2.compressed is True and "sliding_window" in stats2.layers
    assert len(out2) < len(msgs) + 3

@pytest.mark.asyncio
async def test_summary_fn_fallback_on_error_and_orphan_tool_messages():
    msgs = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u" * 500},
        {"role": "tool", "tool_call_id": "missing", "content": "orphan"},
    ]
    cleaned, fixed = sanitize_tool_pairs(msgs)
    assert fixed >= 1 and all(m.get("role") != "tool" for m in cleaned)
    async def boom(_):
        raise RuntimeError("summary down")
    cm = ContextManager(ContextConfig(max_tokens=10, sliding_window_size=1), summary_fn=boom)
    out, stats = await cm.compress_if_needed(msgs)
    assert stats.compressed is True and out
```

- [ ] **Step 2: Run tests to verify they fail**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_runtime_context.py -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `context.py`**

规则：

- `estimate_tokens` 按 `len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + tool_defs` / 3.5 估算，最小 1（与 `agent/src/agent/session.py` 一致）。
- `tool_collapse` 保护最后一个 assistant `tool_calls` 之后的全部 tool 结果；更早的超长 tool 结果截断为 `[旧结果已压缩 | 工具: name | <prefix>...]`，保留 `tool_call_id`/`name`。
- `sliding_window` 保留 system；从末尾取 `window_size` 条非 system 消息并向前补齐缺失 tool response；删除孤儿 tool 消息；被滑出消息生成 `[早期对话摘要 — N 条消息已压缩]` user 消息 + `已了解早期上下文，继续对话。` assistant 消息；空摘要时原样返回；最多 `summary_max_chars`。
- `context_collapse` 对 content 超过 `threshold` 的消息保留 head + `\n...（已折叠 N 字符）...\n` + tail。
- `sanitize_tool_pairs` 删除没有对应 assistant tool_call 的孤儿 tool 消息，并清理未闭合 tool_call 对应的 tool 消息；返回 `(cleaned, fixed_count)`。
- `ContextManager.compress_if_needed`：`max_tokens = arg or config.max_tokens`；`<=0` 直接返回不压缩；估算 `< max_tokens * compress_ratio` 直接返回。否则依次 `tool_collapse` → 超过窗口则 `sliding_window` → `context_collapse`；最后仍超过 `max_tokens` 且有 `summary_fn` 时尝试用摘要替换全部非 system 消息，异常/空摘要则回退规则结果；压缩后始终 `sanitize_tool_pairs`。`ContextStats.sections` 记录 `system/user/assistant/tool/tools` 的字符数，`layers` 记录实际执行的层名。

- [ ] **Step 4: Run tests to verify they pass**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_runtime_context.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/agent_runtime/context.py tests/test_agent_runtime_context.py
git commit -m "feat(agent-runtime): 新增 Prompt 分层与上下文压缩"
```

---

### Task 3: Runtime 装配与工具执行模块

**Files:**
- Create: `backend/app/services/agent_runtime/tools.py`
- Modify: `backend/app/services/agent_runtime/__init__.py`
- Test: `backend/tests/test_agent_runtime_tools.py`

**Interfaces:**
- Consumes: Task 1 `AgentDefinition/load_agent_definition/RuntimeConfig`；Task 2 `ContextManager`、`PromptBuilder`；现有 `MCPBridge`、`_resolve_manifest`、`resolve_capability_env`、`resolve_user_bound_env_for`、`self_env_overlay`、`tool_governance`、`invoke_tool`、`agent_runner._embedded_skill_bodies/_tool_defs/_skill_tool_def/_activate_skill/_system_prompt/_clip`。
- Produces:
  - `@dataclass class PreparedRuntime`: `definition: AgentDefinition`、`runtime: dict`、`embedded: dict[str, str]`、`bridge: MCPBridge`、`tools: list[dict]`、`system_static: str`、`system_dynamic: str`、`context_manager: ContextManager`
  - `tool_call_name(tc) -> str`、`parse_tool_args(tc) -> dict`、`invocation_status(content) -> str`
  - `async def prepare_runtime(db, user, cap, *, extra_deps=None) -> PreparedRuntime`
  - `async def record_invocation(db, *, run_id, conversation_id, user_id, agent_name, tool_name, arguments, status_value, result="", error="", duration_ms=0) -> None`
  - `async def execute_single_tool(db, user, prepared, tool_name, args) -> str`
  - `async def process_tool_batch(db, user, cap, *, run_id, conversation_id, prepared, tool_calls, decisions, steps, on_event) -> tuple[list[str], int]`
  - `async def emit_pause(db, *, run, conversation, user, cap, messages, steps, round_idx, tool_calls_count, tool_calls, on_event, context_stats=None) -> dict`

- [ ] **Step 1: Write failing tests for pure helpers, audit decoupling and prepared runtime config**

```python
# tests/test_agent_runtime_tools.py
import pytest
from app.models import ToolInvocation
from app.services.agent_runtime.tools import (
    invocation_status, parse_tool_args, record_invocation, tool_call_name,
)

def test_tool_call_helpers_handle_missing_and_bad_args():
    tc = {"function": {"name": "skill", "arguments": "{bad"}}
    assert tool_call_name(tc) == "skill"
    assert parse_tool_args(tc) == {}
    assert invocation_status('{"ok": false, "error": "x"}') == "error"
    assert invocation_status('{"ok": true}') == "ok"

@pytest.mark.asyncio
async def test_record_invocation_accepts_plain_run_and_conversation_ids():
    added = []
    class FakeDb:
        def add(self, obj): added.append(obj)
    await record_invocation(
        FakeDb(), run_id="run-1", conversation_id="", user_id="u1",
        agent_name="demo", tool_name="skill", arguments={"skill": "x"},
        status_value="ok", result="done", duration_ms=5,
    )
    obj = added[0]
    assert isinstance(obj, ToolInvocation)
    assert obj.run_id == "run-1" and obj.conversation_id == "" and obj.status == "ok"
```

另外在测试中用真实 `Capability` + 包文件（参考 `tests/test_workflow.py` 的 `_publish_capability` 模式）验证 `prepare_runtime` 返回的 `PreparedRuntime.definition.runtime` 来自 `plugin.json.runtime`，且 `system_static` 包含原 `_system_prompt` 的技能/MCP 说明。

- [ ] **Step 2: Run tests to verify they fail**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_runtime_tools.py -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `tools.py`**

从 `agent_chat.py` 提取 `_prepare_runtime`、`_execute_single_tool`、`_process_tool_batch`、`_emit_pause`、`_record_invocation`、`_tool_call_name`、`_parse_tool_args`、`_invocation_status` 到 `tools.py`；改为使用 `PreparedRuntime`，工具审计只接收字符串 `run_id`/`conversation_id`（不再依赖 ORM 对象的 `.id`）。`emit_pause` 的 `AgentRun.state` 保存 `messages/steps/round_idx/tool_calls_count/pending_tool_calls` 以及可选 `context_stats`。`prepare_runtime` 额外接受 `extra_deps` 合并依赖，生成 `ContextManager` 与基础 system prompt（静态部分复用 `agent_runner._system_prompt`，动态部分暂放当前用户展示名/工号；保持 `system_static + "\n\n" + system_dynamic` 可直接作为单条 system message）。`process_tool_batch` 的 `require_approval` 未批准/拒绝逻辑、deny 逻辑、审计记录和事件发射与当前完全一致。

- [ ] **Step 4: Run tests to verify they pass**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_runtime_tools.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/agent_runtime/tools.py backend/app/services/agent_runtime/__init__.py tests/test_agent_runtime_tools.py
git commit -m "refactor(agent-runtime): 提取运行时装配与工具执行模块"
```

---

### Task 4: ReAct 循环、上下文接入与会话 API 委托

**Files:**
- Create: `backend/app/services/agent_runtime/loop.py`
- Create: `backend/app/services/agent_runtime/service.py`
- Modify: `backend/app/services/agent_chat.py`
- Modify: `backend/tests/test_agent_chat_runtime.py`

**Interfaces:**
- Consumes: Task 1-3 的类型与函数，现有 `agent_runner._chat_completion/_chat_completion_stream/_emit/_clip`、`agent_max_iterations`、`resolve_tool_effect`、`record_usage`。
- Produces:
  - `async def run_react_loop(db, user, cap, prepared, *, run_id, conversation_id, run=None, conversation=None, messages, steps, round_idx, tool_calls_count, on_event, pending_tool_calls=None, decisions=None, approval_mode="pause", started_mono=None)`：返回现有 `AgentChatOut` 字典或暂停结果。
  - `async def run_chat_turn(db, user, cap, conversation, message, *, credentials=None, on_event=None) -> dict`（签名同现有）
  - `async def resume_run(db, run, *, credentials=None, on_event=None) -> dict`（签名同现有）
  - `agent_chat.py` 的 `run_chat_turn`/`resume_run` 改为从 `agent_runtime.service` 导入的同名函数（保持路由 import 不变）。

- [ ] **Step 1: Write failing integration tests**

在 `backend/tests/test_agent_chat_runtime.py` 增加：

```python
@pytest.mark.asyncio
async def test_custom_runtime_max_iterations_and_context_stats(
    client, publisher_headers, admin_headers, monkeypatch
):
    # 发布带 plugin.json runtime.loop.max_iterations=2 的 agent 包
    # fake_chat 每次都返回同一个 tool_call（如 "不存在的工具"）
    # POST /api/runtime/agents/{persona}/conversations 创建会话
    # POST .../messages?stream=true
    # 断言：fake_chat 调用次数 == 2
    #      SSE 事件包含 type == "context_stats" 且含 estimated_tokens/max_tokens
    #      最终 done.result.output 包含 "最大工具调用轮数" 或当前截断文案

@pytest.mark.asyncio
async def test_require_approval_resume_survives_context_compression(
    client, publisher_headers, admin_headers, monkeypatch
):
    # 发布带 runtime.context.max_tokens=200, compress_ratio=0.0, sliding_window_size=2
    # 且依赖一个 skill 的 agent；对 skill 配置 require_approval
    # 先构造多轮历史消息（多次会话消息），再发起会触发 skill 的回合
    # 断言 status == waiting_approval；审批通过后恢复执行并最终 status == completed
    # 断言恢复轮次 fake_chat 仍能收到合法消息（无孤儿 tool 消息）且审批技能正文执行
```

- [ ] **Step 2: Run tests to verify they fail**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_chat_runtime.py -v`  
Expected: 新增用例失败（旧运行时不识别 `runtime` 配置且不发 `context_stats`）

- [ ] **Step 3: Implement `loop.py` 与 `service.py`，并改 `agent_chat.py` 委托**

- `loop.py`：
  - 每次 LLM 调用前调用 `prepared.context_manager.compress_if_needed(messages, prepared.tools)`；用返回消息替换本轮 `messages`；发出 `{"type": "context_stats", "stats": stats.as_dict()}`（仅当 `on_event` 非空）；把最后 `context_stats` 放进 `run.state`（若 `run` 存在）。
  - `iterations = prepared.definition.runtime.loop.max_iterations or agent_max_iterations() or agent_runner.DEFAULT_MAX_ITERATIONS`；其余循环、工具调用、审批暂停/恢复逻辑从现有 `agent_chat._execute_loop` 搬迁，调用 `tools.process_tool_batch`/`emit_pause`；工具审计用 `run_id=run.id if run else ...`、`conversation_id=conversation.id if conversation else ""`。
  - `approval_mode="pause"` 时遇到 `require_approval` 调 `emit_pause`；`approval_mode="reject"` 时按旧 `_run_agent_llm` 语义返回未审批错误（供 Task 5 使用）。
- `service.py`：
  - `run_chat_turn` 从 `agent_chat.py` 搬迁：加载 `AgentDefinition` 由 `prepare_runtime` 完成；history 由 `_history_messages` 按 `definition.runtime.context.max_history_messages` 截取；system message 用 `prepared.system_static` + 动态部分（保持单条 system，兼容现有模型/测试）；调 `run_react_loop`。
  - `resume_run` 从 `agent_chat.py` 搬迁，读取 state 中 `messages/pending_tool_calls/steps/round_idx/tool_calls_count/context_stats`，重新 `prepare_runtime` 后调 `run_react_loop`（`approval_mode="pause"`）。
  - `_history_messages` 支持 `limit` 参数。
- `agent_chat.py`：删除被搬迁的 `_prepare_runtime`、`_execute_loop`、`_process_tool_batch`、`_emit_pause`、`_record_invocation`、`_execute_single_tool`、`_finish_with_output`、`run_chat_turn`、`resume_run` 等实现（`decide_approval`、CRUD、审批查询保留），改为 `from app.services.agent_runtime.service import run_chat_turn, resume_run`；保留 `decide_approval` 中对 `resume_run` 的调用。删除未使用的 import 保持 ruff 通过。

- [ ] **Step 4: Run tests to verify they pass**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_chat_runtime.py tests/test_agent_runtime_tools.py tests/test_agent_runtime_context.py tests/test_agent_runtime_definition.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/agent_runtime/loop.py backend/app/services/agent_runtime/service.py backend/app/services/agent_chat.py tests/test_agent_chat_runtime.py
git commit -m "refactor(agent-runtime): 会话运行改用通用 ReAct 内核与上下文管理"
```

---

### Task 5: 无状态 Runtime 适配层（`/tasks`、A2A、工作流、触发器）

**Files:**
- Modify: `backend/app/services/agent_runtime/service.py`
- Modify: `backend/app/services/agent_runtime/__init__.py`
- Modify: `backend/app/services/agent_runner.py`
- Test: `backend/tests/test_agent_runtime_stateless.py`（新增；并跑现有入口测试）

**Interfaces:**
- Consumes: Task 3 `prepare_runtime`、Task 4 `run_react_loop`，现有 `agent_runner._llm_ctx`、`is_llm_configured`、`_emit`、`_clip`、`_chat_completion/_chat_completion_stream`、`record_usage`、`DEFAULT_MAX_ITERATIONS`。
- Produces:
  - `async def run_stateless_agent(db, user, cap, task_text, *, max_iterations=None, extra_deps=None, credentials=None, on_event=None) -> dict`：返回 `{"mode": "llm", "output": ..., "runtime": dict, "tool_calls": int, "steps": list}`（与旧 `_run_agent_llm` 一致）。
  - `agent_runner.run_agent(...)` 保留原签名和模拟降级行为，真实执行分支委托 `run_stateless_agent`。

- [ ] **Step 1: Write failing test for custom runtime config through `/tasks`**

```python
# tests/test_agent_runtime_stateless.py
@pytest.mark.asyncio
async def test_tasks_uses_generic_runtime_custom_loop_limit(
    client, publisher_headers, admin_headers, monkeypatch
):
    # 发布 agent 包：plugin.json 带 runtime.loop.max_iterations = 1
    # fake_chat 总返回 tool_call（不存在的工具）；is_llm_configured=True；
    # monkeypatch personal_gateway_credentials 返回测试凭据
    # POST /api/runtime/agents/{persona}/tasks {task: "试一下"}
    # 断言 status 200，result["mode"] == "llm"
    # 断言 fake_chat 恰好被调用 1 次
    # 断言 result["output"] 含 "最大工具调用轮数" 或 "达到最大迭代次数"
```

- [ ] **Step 2: Run test to verify it fails**

Run (workdir `market/backend`): `python -m pytest tests/test_agent_runtime_stateless.py -v`  
Expected: FAIL（旧 `_run_agent_llm` 使用全局迭代数而非 runtime 配置）

- [ ] **Step 3: Implement `run_stateless_agent` 并改 `agent_runner.run_agent` 委托**

- `run_stateless_agent`：
  - `prepared = await prepare_runtime(db, user, cap, extra_deps=extra_deps)`；
  - `messages = [{"role": "system", "content": combined_system}, {"role": "user", "content": task_text}]`；
  - 调 `run_react_loop(..., run_id=f"task:{uuid4()}", conversation_id="", run=None, conversation=None, approval_mode="reject", started_mono=time.monotonic())`；
  - 在得到最终输出时调用 `record_usage(db, user, cap, "agent_run", ...)` 并 `db.commit()`，返回旧形状；异常/超限结果保持旧 `output` 文案；finally 关闭 `prepared.bridge`。
  - `approval_mode="reject"` 时 `require_approval` 工具返回旧文案 `工具调用需要人工审批，请使用 Market 会话运行时或审批中心后重试：{tool_name}` 且不执行、记录审计（status="error"）。
- `agent_runner.run_agent`：
  - 保留现有模拟降级判断与提示文案；
  - 保留 `_llm_ctx` 设置/重置和 `_run_agent_llm` 名称兼容（可直接委托 `run_stateless_agent`，或删除 `_run_agent_llm` 并确认无外部引用）；
  - 不再在 `agent_runner` 内重复实现工具循环；保留其公共/测试用 helper（`_chat_completion`、`_chat_completion_stream`、`_emit`、`_tool_defs`、`_skill_tool_def`、`_activate_skill`、`_system_prompt`、`_embedded_skill_bodies`、`_clip`、`_llm_ctx`），因为运行时和现有测试会 monkeypatch/使用它们。

- [ ] **Step 4: Run tests for all stateless entry points**

Run:  
`python -m pytest tests/test_agent_runtime_stateless.py tests/test_agent_runner.py tests/test_a2a.py tests/test_agent_chat_runtime.py tests/test_workflow_approval.py tests/test_triggers.py tests/test_im_channel.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/agent_runtime/service.py backend/app/services/agent_runtime/__init__.py backend/app/services/agent_runner.py tests/test_agent_runtime_stateless.py
git commit -m "refactor(agent-runtime): 无状态入口统一经通用 Runtime 适配执行"
```

---

### Task 6: 回归验证、文档同步与全量检查

**Files:**
- Modify: `docs/superpowers/specs/2026-12-24-market-generic-agent-runtime-design.md`（仅当实现过程发现需补充接口说明时；不改变已确认决策）
- No production code changes unless regression fixes.

- [ ] **Step 1: Run lint and relevant full test suite**

Run:  
`ruff check app tests`  
`python -m pytest tests/test_agent_runtime_definition.py tests/test_agent_runtime_context.py tests/test_agent_runtime_tools.py tests/test_agent_chat_runtime.py tests/test_agent_runtime_stateless.py tests/test_agent_runner.py tests/test_a2a.py tests/test_workflow_approval.py tests/test_triggers.py tests/test_im_channel.py tests/test_mcp_gateway_governance.py -q`  
Expected: ruff 无错误；所有测试 PASS（已知基线 `tests/test_mcp_gateway.py::test_upstream_session_survives_beyond_connect_timeout` 不在本次命令内）。

- [ ] **Step 2: Smoke check imports / route wiring**

Run: `python -c "from app.services.agent_runtime import load_agent_definition, ContextManager, run_chat_turn, resume_run, run_stateless_agent"`  
Expected: 无报错。

- [ ] **Step 3: Commit any fixes**

```bash
git add backend/app/services/agent_runtime backend/app/services/agent_chat.py backend/app/services/agent_runner.py backend/tests docs/superpowers/specs/2026-12-24-market-generic-agent-runtime-design.md
git commit -m "test(agent-runtime): 完成 Runtime 内核与全入口回归验证"
```
