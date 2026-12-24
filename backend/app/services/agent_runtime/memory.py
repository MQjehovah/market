"""长期记忆服务：按 Agent + 用户隔离的结构化记忆与关键词重排。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentMemoryItem

MEMORY_CATEGORIES = (
    "preference",
    "key_info",
    "todo",
    "failure_lesson",
    "correction",
    "reflection",
    "knowledge",
)
CATEGORY_LABELS = {
    "preference": "用户偏好",
    "key_info": "关键信息",
    "todo": "待办",
    "failure_lesson": "失败教训",
    "correction": "用户纠正",
    "reflection": "任务反思",
    "knowledge": "通用知识",
}
_CORRECTION_RE = re.compile(
    r"(不对|不是这样|错了|你理解错|不要这样|应该是|以后不要|下次不要|纠正|更正)",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _normalize_category(category: str | None) -> str:
    value = str(category or "knowledge").strip()
    return value if value in MEMORY_CATEGORIES else "knowledge"


def _query_terms(query: str) -> set[str]:
    text = (query or "").lower()
    terms: set[str] = set(_WORD_RE.findall(text))
    for seg in _CJK_RE.findall(text):
        if len(seg) == 1:
            terms.add(seg)
        else:
            terms.update(seg[i : i + 2] for i in range(len(seg) - 1))
    return terms


def keyword_score(query: str, content: str) -> float:
    """关键词命中率（0..1）：英文词 + 中文二元组，供记忆重排。"""
    terms = _query_terms(query)
    if not terms:
        return 0.0
    text = (content or "").lower()
    hits = sum(text.count(term) for term in terms)
    return min(1.0, hits / max(1, len(terms)))


def _recency_score(updated_at: datetime | None) -> float:
    if updated_at is None:
        return 0.0
    now = _utcnow()
    stamp = updated_at.replace(tzinfo=None) if updated_at.tzinfo else updated_at
    days = max(0.0, (now - stamp).total_seconds() / 86400.0)
    return 1.0 / (1.0 + days / 30.0)


def _serialize(item: AgentMemoryItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "agent_name": item.agent_name,
        "owner_user_id": item.owner_user_id,
        "scope": item.scope,
        "category": item.category,
        "content": item.content,
        "source": item.source,
        "importance": item.importance,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        "last_used_at": item.last_used_at.isoformat() if item.last_used_at else None,
    }


class MemoryService:
    """长期记忆读写/检索/渲染；所有查询强制 Agent 隔离与用户隔离。"""

    @staticmethod
    async def add(
        db: AsyncSession,
        *,
        agent_name: str,
        content: str,
        owner_user_id: str = "",
        scope: str = "user",
        category: str = "knowledge",
        source: str = "manual",
        importance: float = 1.0,
        commit: bool = False,
    ) -> AgentMemoryItem:
        text = (content or "").strip()
        if not text:
            raise ValueError("记忆内容不能为空")
        scope_value = "global" if str(scope).strip() == "global" else "user"
        cat = _normalize_category(category)
        owner = "" if scope_value == "global" else str(owner_user_id or "")
        if scope_value == "user" and not owner:
            raise ValueError("用户私有记忆需要 owner_user_id")
        existing = await db.scalar(
            select(AgentMemoryItem).where(
                AgentMemoryItem.agent_name == agent_name,
                AgentMemoryItem.owner_user_id == owner,
                AgentMemoryItem.scope == scope_value,
                AgentMemoryItem.category == cat,
                AgentMemoryItem.content == text,
            )
        )
        if existing is not None:
            existing.importance = max(float(existing.importance or 0), float(importance or 0))
            existing.source = source or existing.source
            existing.updated_at = _utcnow()
            item = existing
        else:
            item = AgentMemoryItem(
                agent_name=agent_name,
                owner_user_id=owner,
                scope=scope_value,
                category=cat,
                content=text,
                source=source,
                importance=max(0.0, min(10.0, float(importance or 0))),
                created_at=_utcnow(),
                updated_at=_utcnow(),
            )
            db.add(item)
        await db.flush()
        if commit:
            await db.commit()
            await db.refresh(item)
        return item

    @staticmethod
    async def list(
        db: AsyncSession,
        agent_name: str,
        owner_user_id: str,
        *,
        include_global: bool = True,
        category: str | None = None,
        limit: int = 100,
        all_users: bool = False,
    ) -> list[AgentMemoryItem]:
        conditions = [AgentMemoryItem.agent_name == agent_name]
        if not all_users:
            visibility = [
                (AgentMemoryItem.scope == "user")
                & (AgentMemoryItem.owner_user_id == str(owner_user_id or ""))
            ]
            if include_global:
                visibility.append(AgentMemoryItem.scope == "global")
            conditions.append(or_(*visibility))
        if category:
            conditions.append(AgentMemoryItem.category == _normalize_category(category))
        rows = (
            await db.scalars(
                select(AgentMemoryItem)
                .where(*conditions)
                .order_by(AgentMemoryItem.updated_at.desc())
                .limit(max(1, min(int(limit or 100), 500)))
            )
        ).all()
        return list(rows)

    @staticmethod
    async def delete(
        db: AsyncSession,
        memory_id: str,
        *,
        owner_user_id: str,
        is_admin: bool = False,
        agent_name: str | None = None,
    ) -> bool:
        item = await db.get(AgentMemoryItem, memory_id)
        if item is None or (agent_name and item.agent_name != agent_name):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "记忆不存在")
        if not is_admin:
            if item.scope == "global" or item.owner_user_id != str(owner_user_id or ""):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "无权删除该记忆")
        await db.delete(item)
        await db.flush()
        return True

    @staticmethod
    async def search(
        db: AsyncSession,
        agent_name: str,
        owner_user_id: str,
        query: str = "",
        *,
        limit: int = 24,
        per_category_limit: int = 5,
    ) -> list[AgentMemoryItem]:
        rows = await MemoryService.list(
            db,
            agent_name,
            owner_user_id,
            include_global=True,
            limit=500,
        )
        if not rows:
            return []
        scored: list[tuple[float, AgentMemoryItem]] = []
        for item in rows:
            kw = keyword_score(query, item.content) if query else 0.0
            score = (
                kw * 4.0
                + float(item.importance or 0.0) * 0.2
                + _recency_score(item.updated_at) * 0.5
            )
            if item.scope == "global":
                score += 0.1
            scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        max_total = max(1, min(int(limit or 24), 100))
        max_per_cat = max(1, min(int(per_category_limit or 5), 50))
        counts: dict[str, int] = {}
        selected: list[AgentMemoryItem] = []
        for _score, item in scored:
            cat = item.category or "knowledge"
            if counts.get(cat, 0) >= max_per_cat:
                continue
            counts[cat] = counts.get(cat, 0) + 1
            selected.append(item)
            if len(selected) >= max_total:
                break
        now = _utcnow()
        for item in selected:
            item.last_used_at = now
        if selected:
            await db.flush()
        return selected

    @staticmethod
    def render_prompt(items: list[AgentMemoryItem] | list[dict[str, Any]]) -> str:
        if not items:
            return ""
        groups: dict[str, list[str]] = {}
        for item in items:
            if isinstance(item, dict):
                category = str(item.get("category") or "knowledge")
                content = str(item.get("content") or "").strip()
            else:
                category = item.category or "knowledge"
                content = (item.content or "").strip()
            if content:
                groups.setdefault(category, []).append(content)
        if not groups:
            return ""
        lines: list[str] = []
        for category in MEMORY_CATEGORIES:
            values = groups.get(category)
            if not values:
                continue
            lines.append(f"### {CATEGORY_LABELS.get(category, category)}")
            lines.extend(f"- {value}" for value in values[:10])
        return "\n".join(lines)


def serialize_memory(item: AgentMemoryItem) -> dict[str, Any]:
    return _serialize(item)


def detect_correction(text: str) -> bool:
    return bool(_CORRECTION_RE.search(text or ""))


async def record_correction(
    db: AsyncSession,
    *,
    agent_name: str,
    owner_user_id: str,
    content: str,
    source: str = "user_message",
) -> AgentMemoryItem | None:
    text = (content or "").strip()
    if not text:
        return None
    return await MemoryService.add(
        db,
        agent_name=agent_name,
        owner_user_id=owner_user_id,
        scope="user",
        category="correction",
        content=text[:1000],
        source=source,
        importance=1.5,
    )


async def record_failure_lesson(
    db: AsyncSession,
    *,
    agent_name: str,
    owner_user_id: str,
    tool_name: str,
    error: str,
    source: str = "tool_failure",
) -> AgentMemoryItem | None:
    detail = (error or "").strip()
    if not detail:
        return None
    content = f"工具 {tool_name} 调用失败：{detail[:500]}"
    return await MemoryService.add(
        db,
        agent_name=agent_name,
        owner_user_id=owner_user_id,
        scope="user",
        category="failure_lesson",
        content=content,
        source=source,
        importance=1.2,
    )
