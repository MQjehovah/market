"""Agent 创建向导：快速保存私有草稿能力包，自带提示词/依赖/runtime 配置。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.auth import CurrentUser, DbSession
from app.models import Capability
from app.schemas import AgentWizardOut, AgentWizardRequest
from app.services.agent_editor import build_agent_package
from app.services.capability_package import apply_package
from app.services.packages import NAME_RE

router = APIRouter(prefix="/api/agents", tags=["agent-wizard"])

_GENERAL_PROMPT = (
    "你是一名高效、可靠的 AI 助手。先理解用户目标，必要时使用绑定工具获取真实信息，"
    "不要编造数据；回答简洁、结构清晰，涉及高风险操作时说明原因并遵守工具审批与策略。"
)
_CODING_PROMPT = (
    "你是代码工程师。先澄清需求与约束，再制定简要计划；优先用工作区工具阅读代码，"
    "小步修改并运行测试/诊断验证，遵守 TDD 与代码审查要求，最后说明变更与验证结果。"
)
_ZERO_PROMPT = (
    "你是公司的零号员工（Rosiwit AI 工作助手），帮助员工基于日程、云盘、会议与协作工具"
    "完成日常工作。不编造数据，调用工具遵守审批与策略，回答简洁可执行。"
)
_TEMPLATES: dict[str, dict[str, Any]] = {
    "general": {
        "prompt": _GENERAL_PROMPT,
        "runtime": {
            "loop": {"strategy": "react", "max_iterations": 10},
            "memory": {"enabled": True, "auto_extract": True},
            "reflection": {"enabled": True, "trigger": "on_finish", "save_to_memory": True},
        },
    },
    "coding": {
        "prompt": _CODING_PROMPT,
        "runtime": {
            "loop": {"strategy": "reflective", "max_iterations": 20, "plan_mode": True},
            "model": {"module": "", "temperature": 0.2},
            "memory": {"enabled": True, "auto_extract": True},
            "reflection": {"enabled": True, "trigger": "on_finish", "save_to_memory": True},
            "context": {"max_tokens": 0, "sliding_window_size": 12},
        },
        "dependencies": [
            {"name": name, "type": "builtin", "version": "1.0.0"}
            for name in (
                "file",
                "edit",
                "patch",
                "grep",
                "glob",
                "code_search",
                "repo_map",
                "code_diagnostics",
                "git",
                "terminal",
            )
        ],
    },
    "zero-employee": {
        "prompt": _ZERO_PROMPT,
        "runtime": {
            "loop": {"strategy": "react", "max_iterations": 12},
            "memory": {"enabled": True, "auto_extract": True},
            "reflection": {"enabled": True, "trigger": "on_finish", "save_to_memory": True},
        },
    },
}


def _merge_runtime(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base or {})
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged


@router.post("/wizard", response_model=AgentWizardOut, status_code=status.HTTP_201_CREATED)
async def create_agent_wizard(
    data: AgentWizardRequest, db: DbSession, user: CurrentUser
):
    name = (data.name or "").strip()
    if not name or not NAME_RE.match(name):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Agent 名称格式无效（仅允许字母/数字/下划线/连字符/点，支持中文）",
        )
    existing = await db.scalar(
        select(Capability.id).where(
            Capability.name == name, Capability.deleted_at.is_(None)
        )
    )
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"能力名已存在：{name}")
    template_key = (data.template or "general").strip()
    template = _TEMPLATES.get(template_key) or _TEMPLATES["general"]
    prompt = (data.prompt or "").strip() or str(template.get("prompt") or "")
    if not prompt:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "提示词不能为空")
    deps = [dep.model_dump() for dep in data.dependencies if dep.name]
    if not deps and template.get("dependencies"):
        deps = [dict(item) for item in template["dependencies"]]
    runtime = _merge_runtime(
        template.get("runtime") or {}, data.runtime if isinstance(data.runtime, dict) else {}
    )
    visibility = data.visibility if data.visibility in ("private", "team", "internal") else "private"
    cap = Capability(
        name=name,
        display_name=(data.display_name or name).strip(),
        description=(data.description or "").strip(),
        type="agent",
        version="0.1.0",
        category=(data.category or "通用").strip(),
        tags=list(data.tags or []),
        visibility=visibility,
        status="draft",
        author_id=user.id,
        organization=user.department,
        distribution="both",
        binding="user&service",
        risk_default="read",
        access_policy="open",
    )
    db.add(cap)
    await db.flush()
    content = build_agent_package(
        base=None,
        name=name,
        description=cap.description,
        version=cap.version,
        prompt=prompt,
        deps=deps,
        runtime=runtime,
    )
    await apply_package(
        db,
        user,
        cap,
        content,
        filename=f"{name}-0.1.0.zip",
    )
    return AgentWizardOut(
        id=cap.id,
        name=cap.name,
        version=cap.version,
        visibility=visibility,
        status="draft",
    )
