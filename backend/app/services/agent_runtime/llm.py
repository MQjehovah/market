"""底层 LLM 能力模块（与 agent loop/context/memory 同层的 Runtime 基础模块）。

LLM 模块不是 tool/mcp 之类的市场能力：它由管理员在治理后台登记 Gateway 模型元数据，
Agent 在 plugin.json.runtime.model.module 中引用；所有模型调用统一经 Gateway。
"""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import LLMModule
from app.services import agent_runner
from app.services.capability_secrets import is_service_identity


def normalize_llm_metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, LLMModule) or (
        not isinstance(raw, dict) and hasattr(raw, "model") and hasattr(raw, "name")
    ):
        return {
            "kind": "llm_module",
            "name": str(getattr(raw, "name", "") or ""),
            "display_name": str(
                getattr(raw, "display_name", "") or getattr(raw, "name", "") or ""
            ),
            "version": "",
            "description": str(getattr(raw, "description", "") or ""),
            "model": str(getattr(raw, "model", "") or ""),
            "provider": str(getattr(raw, "provider", "") or "gateway"),
            "context_window": int(getattr(raw, "context_window", 0) or 0),
            "supports_tools": bool(getattr(raw, "supports_tools", True)),
            "supports_streaming": bool(getattr(raw, "supports_streaming", True)),
            "enabled": bool(getattr(raw, "enabled", True)),
            "tags": list(getattr(raw, "tags", None) or []),
        }
    data = raw if isinstance(raw, dict) else {}
    model_raw = data.get("model")
    if isinstance(model_raw, dict):
        model = str(
            model_raw.get("id") or model_raw.get("name") or model_raw.get("model") or ""
        ).strip()
        provider = str(
            model_raw.get("provider") or data.get("provider") or "gateway"
        ).strip()
    else:
        model = str(model_raw or "").strip()
        provider = str(data.get("provider") or "gateway").strip()
    try:
        context_window = max(0, int(data.get("context_window") or 0))
    except (TypeError, ValueError):
        context_window = 0
    return {
        "kind": "llm_module",
        "name": str(data.get("name") or "").strip(),
        "display_name": str(data.get("display_name") or data.get("name") or "").strip(),
        "version": str(data.get("version") or "").strip(),
        "description": str(data.get("description") or "").strip(),
        "model": model,
        "provider": provider or "gateway",
        "context_window": context_window,
        "supports_tools": bool(data.get("supports_tools", True)),
        "supports_streaming": bool(data.get("supports_streaming", True)),
        "enabled": bool(data.get("enabled", True)),
        "tags": list(data.get("tags") or []) if isinstance(data.get("tags"), list) else [],
    }


def load_llm_metadata(module: Any) -> dict[str, Any]:
    if module is None:
        return {}
    return normalize_llm_metadata(module)


async def resolve_llm_module(db: AsyncSession, model_cfg: Any) -> LLMModule | None:
    """解析 Agent runtime.model.module 指向的底层 LLM 模块（兼容旧字段 capability）。"""
    name = str(
        getattr(model_cfg, "module", "")
        or getattr(model_cfg, "capability", "")
        or ""
    ).strip()
    if not name:
        return None
    module = await db.scalar(select(LLMModule).where(LLMModule.name == name))
    if module is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"LLM 模块 {name} 不存在"
        )
    if not module.enabled:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"LLM 模块 {name} 已停用"
        )
    return module


async def list_gateway_models(
    base_url: str | None = None, api_key: str | None = None
) -> list[str]:
    settings = get_settings()
    base = base_url or settings.llm_base_url
    key = api_key or settings.llm_api_key
    if not (base and key):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "未配置模型网关，无法校验 Gateway 模型目录",
        )
    url = f"{base.rstrip('/')}/models"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(url, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"访问 Gateway 模型目录失败：{exc}",
        ) from exc
    if resp.status_code >= 400:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Gateway 模型目录返回 {resp.status_code}: {resp.text[:300]}",
        )
    try:
        body = resp.json()
    except ValueError:
        return []
    rows = body.get("data") if isinstance(body, dict) else body
    if not isinstance(rows, list):
        return []
    models: list[str] = []
    for row in rows:
        if isinstance(row, str):
            models.append(row)
        elif isinstance(row, dict) and row.get("id"):
            models.append(str(row["id"]))
    return models


async def validate_gateway_model(model: str) -> None:
    model_id = str(model or "").strip()
    if not model_id:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "LLM 模块缺少 model 字段"
        )
    models = await list_gateway_models()
    if model_id not in models:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"模型 {model_id} 不在 Gateway 模型目录中",
        )


class LLMModuleExecutor:
    """Runtime 唯一模型调用出口：解析底层 LLM 模块、凭据与 Gateway usage 引用。"""

    def __init__(
        self,
        db: AsyncSession | None,
        user: Any,
        *,
        module: Any = None,
        credentials: tuple[str, str, str] | None = None,
        temperature: float | None = None,
    ) -> None:
        self.db = db
        self.user = user
        self.module = module
        self.metadata = load_llm_metadata(module) if module is not None else {}
        self.credentials = credentials
        self.temperature = temperature
        self.last_meta: dict[str, Any] = {}

    @property
    def module_name(self) -> str:
        return str(getattr(self.module, "name", "") or "")

    def resolve_credentials(self) -> tuple[str, str, str] | None:
        """返回 (base, key, model)；无绑定模块且无显式凭据时返回 None 交由兼容路径。"""
        explicit = self.credentials or agent_runner._llm_ctx.get()
        model_override = str(self.metadata.get("model") or "").strip()
        if explicit:
            base, key, model = explicit
            return base, key, model_override or model
        settings = get_settings()
        platform_configured = bool(
            settings.llm_base_url and settings.llm_api_key and settings.llm_model
        )
        if self.module is None:
            if is_service_identity(self.user):
                if not platform_configured:
                    return None
                return (
                    settings.llm_base_url,
                    settings.llm_api_key,
                    settings.llm_model,
                )
            # 兼容未配置任何网关的模拟降级路径；一旦平台配置了网关，
            # 个人用户必须显式提供个人 Gateway 密钥，不得静默回退平台密钥。
            if not platform_configured:
                return None
            from app.services.router_key import personal_gateway_credentials

            personal = personal_gateway_credentials(self.user)
            if not personal:
                raise HTTPException(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "缺少个人 Gateway 密钥，请先完成企业登录或在个人中心配置个人网关密钥",
                )
            base, key, model = personal
            return base, key, model_override or model
        if is_service_identity(self.user):
            if not platform_configured:
                raise HTTPException(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "Agent 运行时未配置平台模型网关",
                )
            base, key, model = (
                settings.llm_base_url,
                settings.llm_api_key,
                settings.llm_model,
            )
        else:
            from app.services.router_key import personal_gateway_credentials

            personal = personal_gateway_credentials(self.user)
            if not personal:
                raise HTTPException(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "缺少个人 Gateway 密钥，请先完成企业登录或在个人中心配置个人网关密钥",
                )
            base, key, model = personal
        return base, key, model_override or model

    def consume_meta(self) -> dict[str, Any]:
        meta = dict(self.last_meta or {})
        self.last_meta = {}
        return meta

    def _remember_meta(self, raw: dict[str, Any], exit_model: str) -> dict[str, Any]:
        usage = raw.get("usage")
        if not isinstance(usage, dict) or not usage:
            usage_value: Any = "not_provided"
        else:
            usage_value = {
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
            }
        meta = {
            "request_id": str(raw.get("request_id") or ""),
            "usage": usage_value,
            "llm_module": self.module_name,
            "exit_model": exit_model,
        }
        self.last_meta = meta
        return meta

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        stream: bool = False,
        on_event: Any = None,
        emit_tokens: bool = True,
        client: httpx.AsyncClient | None = None,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        endpoint = self.resolve_credentials()
        ctx_token = agent_runner._llm_ctx.set(endpoint) if endpoint is not None else None
        options_token = agent_runner._llm_options.set(
            {"temperature": temperature if temperature is not None else self.temperature}
        )
        meta_token = agent_runner._llm_result_meta.set({})
        try:
            if stream:
                message = await agent_runner._chat_completion_stream(
                    messages,
                    tools or [],
                    on_event=on_event,
                    emit_tokens=emit_tokens,
                    client=client,
                )
            else:
                data = await agent_runner._chat_completion(
                    messages, tools or [], client=client
                )
                if isinstance(data, dict) and "choices" in data:
                    choice = (data.get("choices") or [{}])[0]
                    message = choice.get("message") or {}
                else:
                    message = data if isinstance(data, dict) else {}
            raw_meta = agent_runner._llm_result_meta.get() or {}
        finally:
            agent_runner._llm_result_meta.reset(meta_token)
            agent_runner._llm_options.reset(options_token)
            if ctx_token is not None:
                agent_runner._llm_ctx.reset(ctx_token)
        exit_model = endpoint[2] if endpoint else str(raw_meta.get("model") or "")
        self._remember_meta(raw_meta if isinstance(raw_meta, dict) else {}, exit_model)
        return message if isinstance(message, dict) else {"role": "assistant", "content": str(message)}

    async def chat_text(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
    ) -> str:
        message = await self.chat(
            messages, tools=[], stream=False, temperature=temperature
        )
        return str(message.get("content") or "")


__all__ = [
    "LLMModuleExecutor",
    "load_llm_metadata",
    "normalize_llm_metadata",
    "resolve_llm_module",
    "list_gateway_models",
    "validate_gateway_model",
]
