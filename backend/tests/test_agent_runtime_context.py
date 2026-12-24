import pytest

from app.services.agent_runtime.context import (
    ContextManager,
    PromptBuilder,
    context_collapse,
    estimate_tokens,
    sanitize_tool_pairs,
    sliding_window,
    tool_collapse,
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
    assert out[2]["role"] == "assistant" and "已了解早期上下文" in out[2]["content"]
    assert [m["role"] for m in out[-2:]] == ["user", "assistant"]


def test_context_collapse_and_estimate_tokens_boundary():
    long = "中" * 4000
    out = context_collapse(
        [{"role": "assistant", "content": long}],
        threshold=3000,
        head=100,
        tail=100,
    )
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


def test_context_collapse_skips_when_head_and_tail_cover_content():
    content = "中" * 700
    out = context_collapse(
        [{"role": "assistant", "content": content}],
        threshold=500,
        head=500,
        tail=300,
    )
    assert out[0]["content"] == content


def test_sliding_window_multi_tool_batch_has_no_orphan_tool_messages():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "结果A"},
        {"role": "tool", "tool_call_id": "b", "content": "结果B"},
    ]
    out = sliding_window(msgs, window_size=2)
    declared = {
        call["id"]
        for m in out
        if m.get("role") == "assistant"
        for call in (m.get("tool_calls") or [])
    }
    for m in out:
        if m.get("role") == "tool":
            assert m.get("tool_call_id") in declared


@pytest.mark.asyncio
async def test_context_manager_summary_success_and_empty_history():
    async def summarize(_messages):
        return "压缩摘要"

    cm = ContextManager(ContextConfig(max_tokens=10, sliding_window_size=10), summary_fn=summarize)
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u" * 500},
    ]
    out, stats = await cm.compress_if_needed(messages)
    assert "llm_summary" in stats.layers
    assert any("压缩摘要" in str(m.get("content")) for m in out)
    empty, empty_stats = await cm.compress_if_needed([])
    assert empty == [] and empty_stats.compressed is False


def test_sliding_window_backfills_whole_multi_tool_batch_at_boundary():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "帮我查两个文件"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "结果A"},
        {"role": "tool", "tool_call_id": "b", "content": "结果B"},
    ]
    out = sliding_window(msgs, window_size=2)
    assert out[0] == {"role": "system", "content": "sys"}
    # 窗口边界切开多 tool 批次时，应把 assistant 与同批 a/b 一起补回
    kept = out[2:]
    assert kept[0].get("role") == "assistant"
    assert [m.get("tool_call_id") for m in kept if m.get("role") == "tool"] == ["a", "b"]
    assert any("早期对话摘要" in str(m.get("content") or "") for m in out[1:2])
