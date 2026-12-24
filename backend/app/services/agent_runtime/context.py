"""Prompt 分层与上下文压缩工具（参考原 agent 项目的 session/prompt 设计）。"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.services.agent_runtime.definition import ContextConfig

DYNAMIC_BOUNDARY = "\n\n---\n\n"
_SUMMARY_PREFIX = "[早期对话摘要"
_SUMMARY_ACK = "已了解早期上下文，继续对话。"
_COMPRESS_TAG = "[旧结果已压缩"
SummaryFn = Callable[[list[dict[str, Any]]], Awaitable[str]]


@dataclass
class _PromptSection:
    name: str
    content: str
    is_static: bool = True
    priority: int = 0


class PromptBuilder:
    """静态/动态 Prompt 分区装配器；同名 section 覆盖并按 priority 排序。"""

    def __init__(self) -> None:
        self._sections: list[_PromptSection] = []

    def add(
        self, name: str, content: str, is_static: bool = True, priority: int = 0
    ) -> None:
        if not content or not content.strip():
            return
        self._sections = [s for s in self._sections if s.name != name]
        self._sections.append(
            _PromptSection(
                name=name,
                content=content.strip(),
                is_static=is_static,
                priority=priority,
            )
        )

    def remove(self, name: str) -> None:
        self._sections = [s for s in self._sections if s.name != name]

    def build(self) -> tuple[str, str]:
        static: list[str] = []
        dynamic: list[str] = []
        for section in sorted(self._sections, key=lambda s: s.priority):
            block = f"## {section.name}\n\n{section.content}"
            if section.is_static:
                static.append(block)
            else:
                dynamic.append(block)
        static_text = "\n\n".join(static)
        dynamic_text = DYNAMIC_BOUNDARY + "\n\n".join(dynamic) if dynamic else ""
        return static_text, dynamic_text

    def build_full(self) -> str:
        static, dynamic = self.build()
        return static + dynamic

    def list_sections(self) -> list[dict[str, Any]]:
        return [
            {
                "name": s.name,
                "is_static": s.is_static,
                "priority": s.priority,
                "chars": len(s.content),
            }
            for s in sorted(self._sections, key=lambda s: s.priority)
        ]


@dataclass
class ContextStats:
    estimated_tokens: int
    max_tokens: int
    message_count: int
    compressed: bool
    layers: list[str] = field(default_factory=list)
    sections: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "estimated_tokens": self.estimated_tokens,
            "max_tokens": self.max_tokens,
            "message_count": self.message_count,
            "compressed": self.compressed,
            "layers": list(self.layers),
            "sections": dict(self.sections),
        }


def _json_bytes(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))
    except Exception:  # noqa: BLE001
        return len(str(value).encode("utf-8"))


def estimate_tokens(
    messages: list[dict[str, Any]], tool_defs: list[dict[str, Any]] | None = None
) -> int:
    payload_bytes = _json_bytes(messages)
    if tool_defs:
        payload_bytes += _json_bytes(tool_defs)
    return max(1, int(payload_bytes / 3.5))


def _tool_call_ids_for(message: dict[str, Any]) -> set[str]:
    if message.get("role") != "assistant":
        return set()
    return {
        str(call["id"])
        for call in (message.get("tool_calls") or [])
        if isinstance(call, dict) and call.get("id")
    }


def sanitize_tool_pairs(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """删除没有对应 assistant tool_call 的孤儿 tool 消息。"""
    declared: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    fixed = 0
    for message in messages:
        role = message.get("role")
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                if isinstance(call, dict) and call.get("id"):
                    declared.add(str(call["id"]))
            cleaned.append(message)
            continue
        if role == "tool":
            call_id = str(message.get("tool_call_id") or "")
            if call_id and call_id in declared:
                cleaned.append(message)
            else:
                fixed += 1
            continue
        cleaned.append(message)
    return cleaned, fixed


def tool_collapse(
    messages: list[dict[str, Any]], clip_chars: int = 300
) -> list[dict[str, Any]]:
    """保留最近一轮工具结果完整，截断更早的超长工具结果。"""
    protect_from = 0
    for idx, message in enumerate(messages):
        if message.get("role") == "assistant" and message.get("tool_calls"):
            protect_from = idx + 1
    result: list[dict[str, Any]] = []
    for idx, message in enumerate(messages):
        if message.get("role") != "tool" or idx >= protect_from:
            result.append(message)
            continue
        content = message.get("content")
        if not isinstance(content, str) or len(content) <= clip_chars:
            result.append(message)
            continue
        if content.startswith(_COMPRESS_TAG):
            result.append(message)
            continue
        name = message.get("name") or "tool"
        updated = dict(message)
        updated["content"] = (
            f"{_COMPRESS_TAG} | 工具: {name} | {content[:clip_chars]}..."
        )
        result.append(updated)
    return result


def sliding_window(
    messages: list[dict[str, Any]],
    window_size: int = 10,
    summary_max_chars: int = 6000,
) -> list[dict[str, Any]]:
    """保留最近 N 条非系统消息并把滑出内容压成摘要，同时保持 tool 配对。"""
    system_msgs = [m for m in messages if m.get("role") == "system"]
    non_system = [m for m in messages if m.get("role") != "system"]
    if len(non_system) <= window_size:
        return messages

    window_size = max(1, int(window_size or 1))
    kept_indices = set(range(len(non_system) - window_size, len(non_system)))
    # 窗口边界可能切开一轮多 tool 调用：补齐其 assistant 与同批所有 tool 结果，
    # 保证 assistant(tool_calls) 与 tool 消息成对且不丢失多 tool 批次。
    changed = True
    while changed:
        changed = False
        declared: set[str] = set()
        for idx in kept_indices:
            declared |= _tool_call_ids_for(non_system[idx])
        for idx in sorted(kept_indices):
            message = non_system[idx]
            if message.get("role") != "tool":
                continue
            call_id = str(message.get("tool_call_id") or "")
            if not call_id or call_id in declared:
                continue
            for prev in range(idx - 1, -1, -1):
                candidate = non_system[prev]
                call_ids = _tool_call_ids_for(candidate)
                if not call_ids or call_id not in call_ids:
                    continue
                if prev not in kept_indices:
                    kept_indices.add(prev)
                    changed = True
                cursor = prev + 1
                while cursor < len(non_system) and non_system[cursor].get("role") == "tool":
                    sibling_id = str(non_system[cursor].get("tool_call_id") or "")
                    if sibling_id in call_ids and cursor not in kept_indices:
                        kept_indices.add(cursor)
                        changed = True
                    cursor += 1
                declared |= call_ids
                break
        # 若保留的 assistant 有 tool_calls，补齐紧随其后的同批 tool 结果
        for idx in sorted(kept_indices):
            call_ids = _tool_call_ids_for(non_system[idx])
            if not call_ids:
                continue
            cursor = idx + 1
            while cursor < len(non_system) and non_system[cursor].get("role") == "tool":
                if str(non_system[cursor].get("tool_call_id") or "") in call_ids:
                    if cursor not in kept_indices:
                        kept_indices.add(cursor)
                        changed = True
                cursor += 1

    kept = [non_system[idx] for idx in sorted(kept_indices)]
    evicted = [non_system[idx] for idx in range(len(non_system)) if idx not in kept_indices]
    filtered = [
        m
        for m in evicted
        if not (
            str(m.get("content") or "").startswith(_SUMMARY_PREFIX)
            or m.get("content") == _SUMMARY_ACK
        )
    ]
    if not filtered:
        return messages

    summary_lines: list[str] = []
    char_count = 0
    for message in filtered:
        role = message.get("role", "unknown")
        name = message.get("name", "")
        prefix = f"[{role}{'/' + name if name else ''}]"
        content = str(message.get("content") or "")
        if not content:
            continue
        snippet = content[:200] + ("..." if len(content) > 200 else "")
        line = f"{prefix} {snippet}"
        if char_count + len(line) > summary_max_chars:
            break
        summary_lines.append(line)
        char_count += len(line)
    if not summary_lines:
        return messages

    summary_msg = {
        "role": "user",
        "content": (
            f"{_SUMMARY_PREFIX} — {len(filtered)} 条消息已压缩]\n"
            + "\n".join(summary_lines)
        ),
    }
    ack_msg = {"role": "assistant", "content": _SUMMARY_ACK}
    return [*system_msgs, summary_msg, ack_msg, *kept]


def context_collapse(
    messages: list[dict[str, Any]],
    threshold: int = 3000,
    head: int = 500,
    tail: int = 300,
) -> list[dict[str, Any]]:
    """折叠超长文本块：保留头尾，标注折叠字符数。"""
    result: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, str) or len(content) <= threshold:
            result.append(message)
            continue
        omitted = len(content) - head - tail
        if omitted <= 0:
            result.append(message)
            continue
        folded = (
            content[:head]
            + f"\n...（已折叠 {omitted} 字符）...\n"
            + (content[-tail:] if tail > 0 else "")
        )
        updated = dict(message)
        updated["content"] = folded
        result.append(updated)
    return result


def _sections(
    messages: list[dict[str, Any]], tool_defs: list[dict[str, Any]] | None
) -> dict[str, int]:
    sections: dict[str, int] = {
        "system": 0,
        "user": 0,
        "assistant": 0,
        "tool": 0,
        "tools": _json_bytes(tool_defs) if tool_defs else 0,
    }
    for message in messages:
        role = str(message.get("role") or "")
        content = message.get("content")
        length = len(content) if isinstance(content, str) else _json_bytes(message)
        if role in sections:
            sections[role] += length
    return sections


class ContextManager:
    """按 token 预算执行上下文压缩并产出统计。"""

    def __init__(
        self, config: ContextConfig, summary_fn: SummaryFn | None = None
    ) -> None:
        self.config = config
        self.summary_fn = summary_fn

    def _stats(
        self,
        messages: list[dict[str, Any]],
        tool_defs: list[dict[str, Any]] | None,
        max_tokens: int,
        layers: list[str],
        compressed: bool,
    ) -> ContextStats:
        return ContextStats(
            estimated_tokens=estimate_tokens(messages, tool_defs),
            max_tokens=max_tokens,
            message_count=len(messages),
            compressed=compressed,
            layers=layers,
            sections=_sections(messages, tool_defs),
        )

    async def compress_if_needed(
        self,
        messages: list[dict[str, Any]],
        tool_defs: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> tuple[list[dict[str, Any]], ContextStats]:
        effective_max = self.config.max_tokens if max_tokens is None else max_tokens
        original = list(messages)
        if effective_max <= 0:
            return original, self._stats(original, tool_defs, effective_max, [], False)
        tokens = estimate_tokens(original, tool_defs)
        if tokens < effective_max * self.config.compress_ratio:
            return original, self._stats(original, tool_defs, effective_max, [], False)

        current = original
        layers: list[str] = []

        collapsed = tool_collapse(current, self.config.tool_collapse_chars)
        if collapsed != current:
            layers.append("tool_collapse")
            current = collapsed

        non_system_count = sum(1 for m in current if m.get("role") != "system")
        if non_system_count > self.config.sliding_window_size:
            windowed = sliding_window(
                current,
                self.config.sliding_window_size,
                self.config.summary_max_chars,
            )
            if windowed != current:
                layers.append("sliding_window")
                current = windowed

        folded = context_collapse(
            current,
            self.config.text_block_collapse_threshold,
            self.config.text_block_collapse_head,
            self.config.text_block_collapse_tail,
        )
        if folded != current:
            layers.append("context_collapse")
            current = folded

        if (
            estimate_tokens(current, tool_defs) > effective_max
            and self.summary_fn is not None
        ):
            try:
                summary = await self.summary_fn(current)
                if isinstance(summary, str) and summary.strip():
                    system_msgs = [m for m in current if m.get("role") == "system"]
                    current = [
                        *system_msgs,
                        {"role": "user", "content": f"[对话历史摘要]\n{summary.strip()}"},
                        {"role": "assistant", "content": _SUMMARY_ACK},
                    ]
                    layers.append("llm_summary")
            except Exception:  # noqa: BLE001 — 摘要失败回退规则压缩
                pass

        current, fixed = sanitize_tool_pairs(current)
        if fixed:
            layers.append("sanitize_tool_pairs")

        compressed = bool(layers) or current != original
        return current, self._stats(
            current, tool_defs, effective_max, layers, compressed
        )
