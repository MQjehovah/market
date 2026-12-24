import json
from types import SimpleNamespace

from app.services.agent_runtime import definition as defmod
from app.services.agent_runtime.definition import (
    ContextConfig,
    RuntimeConfig,
    load_agent_definition,
    parse_runtime_config,
)


def test_runtime_config_defaults_when_plugin_has_no_runtime():
    assert parse_runtime_config(None) == RuntimeConfig()
    assert ContextConfig().sliding_window_size == 10
    assert ContextConfig().max_history_messages == 20


def test_runtime_config_parses_custom_values():
    cfg = parse_runtime_config(
        {
            "loop": {"strategy": "reflective", "max_iterations": 7},
            "model": {
                "capability": "llm-deepseek",
                "version": "1.0.0",
                "temperature": 0.2,
            },
            "context": {
                "max_tokens": 64000,
                "compress_ratio": 0.5,
                "sliding_window_size": 6,
            },
            "memory": {"enabled": True, "injection_limit": 12},
            "reflection": {"enabled": True, "save_to_memory": True},
        }
    )
    assert cfg.loop.strategy == "reflective" and cfg.loop.max_iterations == 7
    assert cfg.model.capability == "llm-deepseek" and cfg.model.temperature == 0.2
    assert cfg.context.max_tokens == 64000 and cfg.context.sliding_window_size == 6
    assert cfg.memory.enabled is True and cfg.memory.injection_limit == 12
    assert cfg.reflection.enabled is True and cfg.reflection.save_to_memory is True


def test_runtime_config_invalid_values_fall_back_to_defaults():
    cfg = parse_runtime_config(
        {
            "loop": {"strategy": "unknown", "max_iterations": 0},
            "context": {"compress_ratio": 2.0, "sliding_window_size": -1},
            "memory": {"enabled": "yes"},
        }
    )
    assert cfg.loop.strategy == "react"
    assert cfg.loop.max_iterations is None
    assert cfg.context.compress_ratio == 0.6
    assert cfg.context.sliding_window_size == 10
    assert cfg.memory.enabled is False


def test_load_agent_definition_reads_runtime_from_plugin_json(monkeypatch):
    files = {
        "plugin.json": json.dumps(
            {
                "name": "demo",
                "runtime": {
                    "loop": {"strategy": "reflective", "max_iterations": 3}
                },
            }
        ).encode("utf-8"),
        "agents/demo.md": "---\nname: demo\n---\n你是 demo".encode("utf-8"),
    }
    monkeypatch.setattr(defmod, "read_capability_files", lambda cap: files)
    cap = SimpleNamespace(name="demo", version="1.0.0", description="demo")
    d = load_agent_definition(cap)
    assert d.prompt == "你是 demo"
    assert d.runtime.loop.strategy == "reflective"
    assert d.runtime.loop.max_iterations == 3


def test_runtime_config_non_dict_and_malformed_sections_fallback():
    assert parse_runtime_config("oops") == RuntimeConfig()
    assert parse_runtime_config({"loop": "bad", "context": "bad"}) == RuntimeConfig()


def test_dependency_without_type_is_preserved(monkeypatch):
    files = {
        "plugin.json": json.dumps(
            {
                "name": "demo",
                "dependencies": [{"name": "skill-x"}],
            }
        ).encode("utf-8"),
        "agents/demo.md": "---\nname: demo\n---\n你是 demo".encode("utf-8"),
    }
    monkeypatch.setattr(defmod, "read_capability_files", lambda cap: files)
    cap = SimpleNamespace(name="demo", version="1.0.0", description="demo")
    d = load_agent_definition(cap)
    assert d.dependencies == [{"name": "skill-x", "type": "", "version": ""}]


def test_runtime_config_rejects_non_finite_numbers():
    cfg = parse_runtime_config(
        {
            "loop": {"max_iterations": float("nan")},
            "model": {"temperature": float("inf")},
            "context": {
                "max_tokens": float("nan"),
                "compress_ratio": float("-inf"),
                "sliding_window_size": float("inf"),
                "summary_max_chars": float("nan"),
                "max_history_messages": float("inf"),
            },
            "memory": {"injection_limit": float("inf")},
            "reflection": {"max_rounds": float("nan")},
        }
    )
    assert cfg.loop.max_iterations is None
    assert cfg.model.temperature is None
    assert cfg.context.max_tokens == 0
    assert cfg.context.compress_ratio == 0.6
    assert cfg.context.sliding_window_size == 10
    assert cfg.context.summary_max_chars == 6000
    assert cfg.context.max_history_messages == 20
    assert cfg.memory.injection_limit == 24
    assert cfg.reflection.max_rounds == 1


def test_load_agent_definition_uses_plugin_name_for_prompt_lookup(monkeypatch):
    files = {
        "plugin.json": json.dumps({"name": "plugin-name", "runtime": {}}).encode("utf-8"),
        "agents/plugin-name.md": "---\nname: plugin-name\n---\n来自 plugin 名称的提示词".encode(
            "utf-8"
        ),
    }
    monkeypatch.setattr(defmod, "read_capability_files", lambda cap: files)
    cap = SimpleNamespace(name="capability-name", version="1.0.0", description="demo")
    d = load_agent_definition(cap)
    assert d.prompt == "来自 plugin 名称的提示词"
