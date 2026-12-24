"""LLM 能力执行器：解析 llm 能力元数据并统一通过 Gateway 调用模型。"""

from __future__ import annotations

import json
from typing import Any

import httpx
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services import agent_runner
from app.services.capability_secrets import is_service_identity
from app.services.capabilities import read_capability_files
from app.services.marketplace import resolve_capability

ADAPTER_DEFAULT_MODEL = "deepseek-flash"


def normalize_llm_metadata(raw: dict[str, Any] | None) -> dict[str, Any]:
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
        "kind": "llm",
        "name": str(data.get("name") or "").strip(),
        "version": str(data.get("version") or "").strip(),
        "description": str(data.get("description") or "").strip(),
        "model": model,
        "provider": provider or "gateway",
        "context_window": context_window,
        "supports_tools": bool(data.get("supports_tools", True)),
        "supports_streaming": bool(data.get("supports_streaming", True)),
        "tags": list(data.get("tags") or []) if isinstance(data.get("tags"), list) else [],
    }


def load_llm_metadata(cap: Any) -> dict[str, Any]:
    """从 llm 能力行读取模型元数据；优先 input_schema，其次包内 llm.json。"""
    if cap is None:
        return {}
    schema = getattr(cap, "input_schema", None)
    data: dict[str, Any] = {}
    if isinstance(schema, dict) and (schema.get("model") or schema.get("kind") == "llm"):
        data = dict(schema)
    if not data.get("model"):
        try:
            files = read_capability_files(cap)
        except Exception:  # noqa: BLE001
            files = {}
        raw = files.get("llm.json") if isinstance(files, dict) else None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8-sig"))
                if isinstance(parsed, dict):
                    data = {**parsed, **data}
            except Exception:  # noqa: BLE001
                pass
    meta = normalize_llm_metadata(data)
    if not meta.get("name"):
        meta["name"] = str(getattr(cap, "name", "") or "")
    if not meta.get("version"):
        meta["version"] = str(getattr(cap, "version", "") or "")
    if not meta.get("description"):
        meta["description"] = str(getattr(cap, "description", "") or "")
    return meta


async def resolve_llm_capability(
    db: AsyncSession, user: Any, model_cfg: Any
) -> Any:
    """解析 Agent runtime.model 指向的 llm 能力并校验可见性与调用权限。"""
    capability_name = str(getattr(model_cfg, "capability", "") or "").strip()
    if not capability_name:
        return None
    version = str(getattr(model_cfg, "version", "") or "").strip() or None
    cap = await resolve_capability(db, user, capability_name, version)
    if getattr(cap, "type", "") != "llm":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"能力 {capability_name} 不是 LLM 能力（type=llm）",
        )
    from app.permissions import require_runtime_access

    await require_runtime_access(user, cap, db)
    if (getattr(cap, "status", "") or "") not in ("published", "deprecated"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"LLM 能力 {capability_name} 尚未发布，无法绑定",
        )
    return cap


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
            status.HTTP_422_UNPROCESSABLE_ENTITY, "LLM 能力缺少 model 字段"
        )
    models = await list_gateway_models()
    if model_id not in models:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"模型 {model_id} 不在 Gateway 模型目录中",
        )


class LLMCapabilityExecutor:
    """运行时唯一模型调用出口：解析凭据、设置模型覆盖、收集 Gateway usage 引用。"""

    def __init__(
        self,
        db: AsyncSession,
        user: Any,
        *,
        capability: Any = None,
        credentials: tuple[str, str, str] | None = None,
        temperature: float | None = None,
    ) -> None:
        self.db = db
        self.user = user
        self.capability = capability
        self.metadata = load_llm_metadata(capability) if capability is not None else {}
        self.credentials = credentials
        self.temperature = temperature
        self.last_meta: dict[str, Any] = {}

    @property
    def capability_name(self) -> str:
        return str(getattr(self.capability, "name", "") or "")

    def resolve_credentials(self) -> tuple[str, str, str] | None:
        """返回 (base, key, model)；无绑定能力且无显式凭据时返回 None 交由兼容路径。"""
        explicit = self.credentials or agent_runner._llm_ctx.get()
        model_override = str(self.metadata.get("model") or "").strip()
        if explicit:
            base, key, model = explicit
            return base, key, model_override or model
        if self.capability is None:
            return None
        settings = get_settings()
        if is_service_identity(self.user):
            if not (settings.llm_base_url and settings.llm_api_key and settings.llm_model):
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
            "model_capability": self.capability_name,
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


async def execute_llm_capability(
    db: AsyncSession, user: Any, cap: Any, params: dict[str, Any]
) -> dict[str, Any]:
    """能力调用入口：通过绑定的 llm 能力发起一次 Gateway 对话。"""
    params = params or {}
    messages = params.get("messages")
    if not isinstance(messages, list) or not messages:
        messages = []
        system = str(params.get("system") or params.get("system_prompt") or "").strip()
        prompt = str(params.get("prompt") or params.get("input") or params.get("text") or "").strip()
        if system:
            messages.append({"role": "system", "content": system})
        if prompt:
            messages.append({"role": "user", "content": prompt})
    if not messages:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "LLM 调用需要 messages 或 prompt"
        )
    executor = LLMCapabilityExecutor(db, user, capability=cap)
    temperature = params.get("temperature")
    try:
        temperature = float(temperature) if temperature is not None else None
    except (TypeError, ValueError):
        temperature = None
    message = await executor.chat(messages, tools=None, stream=False, temperature=temperature)
    meta = executor.consume_meta()
    return {
        "content": str(message.get("content") or ""),
        "request_id": meta.get("request_id", ""),
        "usage": meta.get("usage", "not_provided"),
        "model": meta.get("exit_model", ""),
        "model_capability": meta.get("model_capability", ""),
    }
