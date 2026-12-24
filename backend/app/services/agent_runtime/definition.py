"""Agent 能力包的声明式运行时配置与定义加载。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from app.services.agent_package import load_prompt_deps, parse_plugin_meta
from app.services.capabilities import read_capability_files

_VALID_LOOP_STRATEGIES = frozenset({"react", "reflective", "team"})


@dataclass(frozen=True)
class LoopConfig:
    strategy: str = "react"
    max_iterations: int | None = None
    plan_mode: bool = False
    max_execute_rounds_before_eval: int = 3
    max_team_loops: int = 2


@dataclass(frozen=True)
class ModelConfig:
    # LLM 是底层 Runtime 模块（与 loop/context 同层）；module 为主字段，
    # capability 仅为旧配置兼容别名。
    module: str = ""
    capability: str = ""
    version: str = ""
    temperature: float | None = None


@dataclass(frozen=True)
class ContextConfig:
    max_tokens: int = 0
    compress_ratio: float = 0.6
    sliding_window_size: int = 10
    summary_max_chars: int = 6000
    tool_collapse_chars: int = 300
    text_block_collapse_threshold: int = 3000
    text_block_collapse_head: int = 500
    text_block_collapse_tail: int = 300
    max_history_messages: int = 20


@dataclass(frozen=True)
class MemoryConfig:
    enabled: bool = False
    scope: str = "agent_user"
    auto_extract: bool = False
    injection_limit: int = 24
    per_category_limit: int = 5


@dataclass(frozen=True)
class ReflectionConfig:
    enabled: bool = False
    trigger: str = "on_finish"
    max_rounds: int = 1
    save_to_memory: bool = False


@dataclass(frozen=True)
class RuntimeConfig:
    loop: LoopConfig = field(default_factory=LoopConfig)
    model: ModelConfig = field(default_factory=ModelConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    reflection: ReflectionConfig = field(default_factory=ReflectionConfig)


@dataclass(frozen=True)
class AgentDefinition:
    name: str
    version: str
    description: str
    prompt: str
    dependencies: list[dict[str, str]]
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def _positive_int(value: Any, default: int | None) -> int | None:
    parsed = _finite_number(value)
    if parsed is None:
        return default
    result = int(parsed)
    return result if result > 0 else default


def _non_negative_int(value: Any, default: int) -> int:
    parsed = _finite_number(value)
    if parsed is None:
        return default
    result = int(parsed)
    return result if result >= 0 else default


def _ratio(value: Any, default: float) -> float:
    parsed = _finite_number(value)
    if parsed is None:
        return default
    return parsed if 0.0 <= parsed <= 1.0 else default


def _bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _str(value: Any, default: str = "") -> str:
    return value.strip() if isinstance(value, str) and value.strip() else default


def _parse_loop(raw: Any) -> LoopConfig:
    data = _as_dict(raw)
    strategy = _str(data.get("strategy"), "react")
    if strategy not in _VALID_LOOP_STRATEGIES:
        strategy = "react"
    return LoopConfig(
        strategy=strategy,
        max_iterations=_positive_int(data.get("max_iterations"), None),
        plan_mode=_bool(data.get("plan_mode"), False),
        max_execute_rounds_before_eval=(
            _positive_int(data.get("max_execute_rounds_before_eval"), 3) or 3
        ),
        max_team_loops=_non_negative_int(data.get("max_team_loops"), 2),
    )


def _parse_model(raw: Any) -> ModelConfig:
    data = _as_dict(raw)
    temperature: float | None = None
    value = _finite_number(data.get("temperature"))
    if value is not None and 0.0 <= value <= 2.0:
        temperature = value
    module_name = _str(data.get("module"), "") or _str(data.get("capability"), "")
    return ModelConfig(
        module=module_name,
        capability=module_name,
        version=_str(data.get("version"), ""),
        temperature=temperature,
    )


def _parse_context(raw: Any) -> ContextConfig:
    data = _as_dict(raw)
    defaults = ContextConfig()
    return ContextConfig(
        max_tokens=_non_negative_int(data.get("max_tokens"), defaults.max_tokens),
        compress_ratio=_ratio(data.get("compress_ratio"), defaults.compress_ratio),
        sliding_window_size=_positive_int(
            data.get("sliding_window_size"), defaults.sliding_window_size
        )
        or defaults.sliding_window_size,
        summary_max_chars=_positive_int(
            data.get("summary_max_chars"), defaults.summary_max_chars
        )
        or defaults.summary_max_chars,
        tool_collapse_chars=_non_negative_int(
            data.get("tool_collapse_chars"), defaults.tool_collapse_chars
        ),
        text_block_collapse_threshold=_positive_int(
            data.get("text_block_collapse_threshold"),
            defaults.text_block_collapse_threshold,
        )
        or defaults.text_block_collapse_threshold,
        text_block_collapse_head=_positive_int(
            data.get("text_block_collapse_head"), defaults.text_block_collapse_head
        )
        or defaults.text_block_collapse_head,
        text_block_collapse_tail=_non_negative_int(
            data.get("text_block_collapse_tail"), defaults.text_block_collapse_tail
        ),
        max_history_messages=_positive_int(
            data.get("max_history_messages"), defaults.max_history_messages
        )
        or defaults.max_history_messages,
    )


def _parse_memory(raw: Any) -> MemoryConfig:
    data = _as_dict(raw)
    defaults = MemoryConfig()
    return MemoryConfig(
        enabled=_bool(data.get("enabled"), defaults.enabled),
        scope=_str(data.get("scope"), defaults.scope),
        auto_extract=_bool(data.get("auto_extract"), defaults.auto_extract),
        injection_limit=_positive_int(
            data.get("injection_limit"), defaults.injection_limit
        )
        or defaults.injection_limit,
        per_category_limit=_positive_int(
            data.get("per_category_limit"), defaults.per_category_limit
        )
        or defaults.per_category_limit,
    )


def _parse_reflection(raw: Any) -> ReflectionConfig:
    data = _as_dict(raw)
    defaults = ReflectionConfig()
    return ReflectionConfig(
        enabled=_bool(data.get("enabled"), defaults.enabled),
        trigger=_str(data.get("trigger"), defaults.trigger),
        max_rounds=_positive_int(data.get("max_rounds"), defaults.max_rounds)
        or defaults.max_rounds,
        save_to_memory=_bool(data.get("save_to_memory"), defaults.save_to_memory),
    )


def parse_runtime_config(raw: dict | None) -> RuntimeConfig:
    """解析 plugin.json.runtime；缺失或非法字段回退默认值。"""
    data = _as_dict(raw)
    return RuntimeConfig(
        loop=_parse_loop(data.get("loop")),
        model=_parse_model(data.get("model")),
        context=_parse_context(data.get("context")),
        memory=_parse_memory(data.get("memory")),
        reflection=_parse_reflection(data.get("reflection")),
    )


def load_agent_definition(cap: Any) -> AgentDefinition:
    """从能力包读取人格、依赖与运行时配置。"""
    files = read_capability_files(cap)
    meta = parse_plugin_meta(files)
    prompt_name = str(meta.get("name") or cap.name)
    prompt, deps = load_prompt_deps(files, prompt_name)
    dependencies = [
        {
            "name": str(d.get("name") or ""),
            "type": str(d.get("type") or ""),
            "version": str(d.get("version") or ""),
        }
        for d in deps
        if isinstance(d, dict) and d.get("name")
    ]
    return AgentDefinition(
        name=cap.name,
        version=str(getattr(cap, "version", "") or ""),
        description=str(getattr(cap, "description", "") or ""),
        prompt=prompt,
        dependencies=dependencies,
        runtime=parse_runtime_config(meta.get("runtime")),
    )
