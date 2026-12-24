"""全局记忆提案提炼（MemoryCurator）：把用户私有经验提炼为待审批的 global 知识提案。"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentMemoryItem, AgentMemoryProposal

logger = logging.getLogger("market.memory_curator")

CURATE_SYSTEM_PROMPT = (
    "你是企业知识提炼助手。请从给定的一组用户私有记忆中提炼可复用、脱敏的通用知识，"
    "不要包含具体用户隐私、工号、密钥或单次任务细节。只输出 JSON 对象："
    '{"items":[{"content":"通用知识条目","reason":"提炼理由",'
    '"category":"knowledge|failure_lesson|reflection","importance":1-5}]}。'
    "没有可提炼内容时返回 {\"items\":[]}。"
)
_ALLOWED_CATEGORIES = ("knowledge", "failure_lesson", "reflection")
_MAX_CONTENT_CHARS = 500


def _extract_json(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL | re.IGNORECASE)
    candidates = [fence.group(1)] if fence else []
    candidates.append(raw)
    brace = re.search(r"\{.*\}", raw, re.DOTALL)
    if brace:
        candidates.append(brace.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None


def normalize_curator_items(text: str) -> list[dict[str, Any]]:
    data = _extract_json(text) or {}
    raw_items = data.get("items") if isinstance(data, dict) else []
    if not isinstance(raw_items, list):
        return []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        content = str(raw.get("content") or raw.get("knowledge") or "").strip()
        if not content:
            continue
        content = content[:_MAX_CONTENT_CHARS]
        if content in seen:
            continue
        seen.add(content)
        category = str(raw.get("category") or "knowledge").strip()
        if category not in _ALLOWED_CATEGORIES:
            category = "knowledge"
        try:
            importance = int(float(raw.get("importance") or 4))
        except (TypeError, ValueError):
            importance = 4
        items.append(
            {
                "content": content,
                "reason": str(raw.get("reason") or "")[:500],
                "category": category,
                "importance": max(1, min(5, importance)),
            }
        )
    return items


class MemoryCurator:
    """从用户私有记忆中提炼 global 记忆提案，供管理员审批后再写入 global。"""

    @staticmethod
    async def curate_once(
        db: AsyncSession,
        *,
        llm_executor: Any,
        limit: int = 200,
        max_items: int = 20,
    ) -> int:
        rows = list(
            (
                await db.scalars(
                    select(AgentMemoryItem)
                    .where(AgentMemoryItem.scope == "user")
                    .order_by(AgentMemoryItem.updated_at.desc())
                    .limit(max(1, min(int(limit or 200), 500)))
                )
            ).all()
        )
        if not rows:
            return 0
        by_agent: dict[str, list[AgentMemoryItem]] = {}
        for row in rows:
            by_agent.setdefault(row.agent_name, []).append(row)
        created = 0
        for agent_name, memories in by_agent.items():
            if created >= max_items:
                break
            existing_global = {
                (item or "").strip()
                for item in (
                    await db.scalars(
                        select(AgentMemoryItem.content).where(
                            AgentMemoryItem.agent_name == agent_name,
                            AgentMemoryItem.scope == "global",
                        )
                    )
                ).all()
            }
            pending = {
                (item or "").strip()
                for item in (
                    await db.scalars(
                        select(AgentMemoryProposal.content).where(
                            AgentMemoryProposal.agent_name == agent_name,
                            AgentMemoryProposal.status == "pending",
                        )
                    )
                ).all()
            }
            lines = []
            used = 0
            for memory in memories:
                content = (memory.content or "").strip()[:400]
                if not content:
                    continue
                line = f"- [{memory.category}] {content}"
                if used + len(line) > 6000:
                    break
                lines.append(line)
                used += len(line)
            if not lines:
                continue
            prompt = (
                f"Agent：{agent_name}\n\n用户私有记忆：\n"
                + "\n".join(lines)
                + "\n\n请提炼可复用的企业通用知识。"
            )
            try:
                response = await llm_executor.chat_text(
                    [
                        {"role": "system", "content": CURATE_SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ]
                )
            except Exception:  # noqa: BLE001
                logger.warning("memory curator LLM call failed for %s", agent_name, exc_info=True)
                continue
            for item in normalize_curator_items(response):
                content = item["content"]
                if content in existing_global or content in pending:
                    continue
                db.add(
                    AgentMemoryProposal(
                        agent_name=agent_name,
                        owner_user_id="",
                        source_memory_id=memories[0].id if memories else "",
                        category=item["category"],
                        content=content,
                        status="pending",
                    )
                )
                pending.add(content)
                created += 1
                if created >= max_items:
                    break
        if created:
            await db.flush()
        return created


async def handle_memory_curator_job(db: AsyncSession, payload: dict[str, Any]) -> None:
    from app.services.agent_runtime.reflection import _background_executor

    executor = await _background_executor(
        db, {"service_identity": bool(payload.get("service_identity", True))}
    )
    await MemoryCurator.curate_once(db, llm_executor=executor)
