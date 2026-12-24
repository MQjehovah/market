"""任务反思、会话滚动摘要与后台任务处理器。"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import (
    AgentConversationSummary,
    AgentMessage,
    AgentReflection,
    User,
)
from app.services import agent_runner
from app.services.agent_runtime.memory import MemoryService

logger = logging.getLogger("market.agent_reflection")

REFLECT_SYSTEM_PROMPT = (
    "你是任务反思助手。请根据用户任务、对话与工具结果总结可复用的经验，"
    "只输出一个 JSON 对象，不要输出解释。格式："
    '{"summary":"一句话总结","score":0.0,'
    '"items":[{"knowledge":"可复用经验","category":"failure_lesson|knowledge|reflection",'
    '"importance":1}],"skip":false}。'
    "没有可沉淀内容时 skip=true 且 items 为空。"
)
SUMMARY_SYSTEM_PROMPT = (
    "你是对话摘要助手。请用简洁中文总结以下对话的已完成事项、关键结论、用户偏好和待办，"
    "只输出摘要正文，不超过 600 字。"
)
_MAX_SUMMARY_INPUT = 6000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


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


def _normalize_items(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        knowledge = str(raw.get("knowledge") or raw.get("content") or "").strip()
        if not knowledge:
            continue
        category = str(raw.get("category") or "reflection").strip()
        if category not in ("failure_lesson", "knowledge", "reflection"):
            category = "reflection"
        raw_importance = raw.get("importance")
        if raw_importance is None or raw_importance == "":
            raw_importance = 3
        try:
            importance = int(float(raw_importance))
        except (TypeError, ValueError):
            importance = 3
        items.append(
            {
                "knowledge": knowledge[:1000],
                "category": category,
                "importance": max(1, min(5, importance)),
            }
        )
    return items


def parse_reflection_payload(text: str) -> dict[str, Any]:
    """解析反思 JSON，兼容 Markdown 代码围栏与多余文本。"""
    data = _extract_json(text)
    if data is None:
        return {"summary": "", "score": 0.0, "items": [], "skip": True}
    summary = str(data.get("summary") or "").strip()
    items = _normalize_items(data.get("items"))
    try:
        score = float(data.get("score") or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    score = max(0.0, min(1.0, score))
    skip = bool(data.get("skip")) and not items
    if not summary and items:
        summary = items[0]["knowledge"]
    return {"summary": summary[:2000], "score": score, "items": items, "skip": skip}


def summarize_messages(messages: list[dict[str, Any]], limit: int = _MAX_SUMMARY_INPUT) -> str:
    lines: list[str] = []
    used = 0
    for message in messages or []:
        role = str(message.get("role") or "")
        if role == "system":
            continue
        content = str(message.get("content") or "").strip()
        if not content:
            if message.get("tool_calls"):
                names = [
                    str(((tc.get("function") or {}).get("name") or ""))
                    for tc in message.get("tool_calls") or []
                    if isinstance(tc, dict)
                ]
                content = "调用工具：" + "、".join(name for name in names if name)
            if not content:
                continue
        prefix = {"user": "用户", "assistant": "助手", "tool": "工具"}.get(role, role or "消息")
        if role == "tool":
            content = content[:300]
        else:
            content = content[:500]
        line = f"{prefix}: {content}"
        if used + len(line) > limit:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


async def conversation_messages(
    db: AsyncSession, conversation_id: str, limit: int = 100
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(AgentMessage)
            .where(AgentMessage.conversation_id == conversation_id)
            .order_by(AgentMessage.created_at.asc())
        )
    ).all()
    messages = [
        {"role": row.role, "content": row.content}
        for row in rows
        if row.role in ("user", "assistant") and (row.content or "").strip()
    ]
    return messages[-limit:] if limit > 0 else messages


async def _message_content(response: Any) -> str:
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        if "choices" in response:
            choice = (response.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            return str(message.get("content") or "")
        return str(response.get("content") or "")
    return str(response or "")


class _SimpleExecutor:
    """轻量同步执行器：供背景任务复用已有 Gateway 客户端。"""

    def __init__(self, credentials: tuple[str, str, str]) -> None:
        self.credentials = credentials
        self.last_meta: dict[str, Any] = {}

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        stream: bool = False,
        on_event: Any = None,
        emit_tokens: bool = True,
        client: Any = None,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        token = agent_runner._llm_ctx.set(self.credentials)
        try:
            data = await agent_runner._chat_completion(messages, tools or [], client=client)
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            return message if isinstance(message, dict) else {"role": "assistant", "content": str(message)}
        finally:
            agent_runner._llm_ctx.reset(token)

    async def chat_text(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
    ) -> str:
        message = await self.chat(messages)
        return await _message_content(message)


async def _background_executor(db: AsyncSession, payload: dict[str, Any]) -> Any:
    """按运行身份解析后台任务凭据：个人用户只用个人 key，系统任务用平台 key。"""
    service_identity = bool(payload.get("service_identity"))
    if service_identity:
        settings = get_settings()
        if not (
            settings.llm_base_url and settings.llm_api_key and settings.llm_model
        ):
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "后台任务未配置平台模型网关",
            )
        return _SimpleExecutor(
            (settings.llm_base_url, settings.llm_api_key, settings.llm_model)
        )
    user_id = str(payload.get("user_id") or "")
    user = await db.get(User, user_id) if user_id else None
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "后台任务所属用户不存在")
    from app.services.router_key import personal_gateway_credentials

    credentials = personal_gateway_credentials(user)
    if not credentials:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "缺少个人 Gateway 密钥，请先完成企业登录或个人网关密钥配置",
        )
    return _SimpleExecutor(credentials)


class ReflectionService:
    """任务反思：调用 LLM 抽取经验，写入 reflections 与可选长期记忆。"""

    @staticmethod
    async def reflect_on_task(
        db: AsyncSession,
        *,
        agent_name: str,
        user_id: str,
        run_id: str = "",
        conversation_id: str = "",
        task: str,
        messages: list[dict[str, Any]] | None = None,
        save_to_memory: bool = False,
        llm_executor: Any = None,
    ) -> AgentReflection | None:
        if llm_executor is None:
            raise ValueError("llm_executor is required")
        summary_text = summarize_messages(messages or [])
        prompt = (
            f"Agent：{agent_name}\n任务：{(task or '')[:1000]}\n\n"
            f"对话摘要：\n{summary_text}\n\n请输出反思 JSON。"
        )
        response = await llm_executor.chat(
            [
                {"role": "system", "content": REFLECT_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            tools=None,
            stream=False,
        )
        parsed = parse_reflection_payload(await _message_content(response))
        if parsed.get("skip") and not parsed.get("items") and not parsed.get("summary"):
            return None
        reflection = AgentReflection(
            run_id=run_id,
            conversation_id=conversation_id,
            agent_name=agent_name,
            user_id=user_id,
            summary=parsed["summary"] or "任务已完成",
            lessons=parsed["items"],
            score=parsed["score"],
            created_at=_utcnow(),
        )
        db.add(reflection)
        if save_to_memory:
            for item in parsed["items"]:
                await MemoryService.add(
                    db,
                    agent_name=agent_name,
                    owner_user_id=user_id,
                    scope="user",
                    category=item["category"],
                    content=item["knowledge"],
                    source="reflection",
                    importance=float(item["importance"]),
                )
        await db.flush()
        return reflection

    @staticmethod
    async def summarize_conversation(
        db: AsyncSession,
        *,
        conversation_id: str,
        agent_name: str = "",
        llm_executor: Any = None,
        messages: list[dict[str, Any]] | None = None,
    ) -> AgentConversationSummary:
        rows = messages
        if rows is None:
            rows = await conversation_messages(db, conversation_id)
        summary_text = ""
        if llm_executor is not None and rows:
            try:
                summary_text = (
                    await llm_executor.chat_text(
                        [
                            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
                            {
                                "role": "user",
                                "content": summarize_messages(rows, _MAX_SUMMARY_INPUT),
                            },
                        ]
                    )
                ).strip()
            except Exception:  # noqa: BLE001 — 摘要失败降级规则摘要
                logger.warning("conversation summary LLM failed", exc_info=True)
        if not summary_text:
            summary_text = summarize_messages(rows, 2000) or "暂无历史对话"
        row = await db.scalar(
            select(AgentConversationSummary).where(
                AgentConversationSummary.conversation_id == conversation_id
            )
        )
        if row is None:
            row = AgentConversationSummary(
                conversation_id=conversation_id,
                summary=summary_text,
                message_count=len(rows),
                created_at=_utcnow(),
                updated_at=_utcnow(),
            )
            db.add(row)
        else:
            row.summary = summary_text
            row.message_count = len(rows)
            row.updated_at = _utcnow()
        await db.flush()
        return row


async def handle_task_reflection_job(db: AsyncSession, payload: dict[str, Any]) -> None:
    executor = await _background_executor(db, payload)
    await ReflectionService.reflect_on_task(
        db,
        agent_name=str(payload.get("agent_name") or ""),
        user_id=str(payload.get("user_id") or ""),
        run_id=str(payload.get("run_id") or ""),
        conversation_id=str(payload.get("conversation_id") or ""),
        task=str(payload.get("task") or ""),
        messages=list(payload.get("messages") or []),
        save_to_memory=bool(payload.get("save_to_memory")),
        llm_executor=executor,
    )


async def handle_session_summary_job(db: AsyncSession, payload: dict[str, Any]) -> None:
    conversation_id = str(payload.get("conversation_id") or "")
    if not conversation_id:
        return
    executor = None
    try:
        executor = await _background_executor(db, payload)
    except HTTPException:
        # 凭据缺失等不静默回退平台；规则摘要仍可保存，避免阻塞主流程
        logger.warning("session summary fallback to rule summary", exc_info=True)
    await ReflectionService.summarize_conversation(
        db,
        conversation_id=conversation_id,
        agent_name=str(payload.get("agent_name") or ""),
        llm_executor=executor,
    )


async def handle_memory_extract_job(db: AsyncSession, payload: dict[str, Any]) -> None:
    agent_name = str(payload.get("agent_name") or "")
    user_id = str(payload.get("owner_user_id") or payload.get("user_id") or "")
    entries = list(payload.get("items") or [])
    if not entries and payload.get("content"):
        entries = [
            {
                "category": payload.get("category", "knowledge"),
                "content": payload.get("content"),
                "importance": payload.get("importance", 1.0),
                "source": payload.get("source", "memory_extract"),
            }
        ]
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        content = str(entry.get("content") or "").strip()
        if not content:
            continue
        await MemoryService.add(
            db,
            agent_name=agent_name,
            owner_user_id=user_id,
            scope="user",
            category=str(entry.get("category") or "knowledge"),
            content=content,
            source=str(entry.get("source") or "memory_extract"),
            importance=float(entry.get("importance") or 1.0),
        )


# 兼容模块级调用
parse_llm_json = parse_reflection_payload
__all__ = [
    "ReflectionService",
    "parse_reflection_payload",
    "parse_llm_json",
    "summarize_messages",
    "handle_task_reflection_job",
    "handle_session_summary_job",
    "handle_memory_extract_job",
]
