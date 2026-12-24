"""内置编程 Agent 能力包构建与幂等发布。"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Capability, User

CODING_AGENT_NAME = "coding"
CODING_AGENT_VERSION = "0.1.0"
BUILTIN_TOOL_DEPENDENCIES = (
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
DEFAULT_RUNTIME = {
    "loop": {
        "strategy": "reflective",
        "max_iterations": 20,
        "plan_mode": True,
        "max_execute_rounds_before_eval": 3,
        "max_team_loops": 2,
    },
    "model": {"capability": "", "version": "", "temperature": 0.2},
    "context": {
        "max_tokens": 0,
        "compress_ratio": 0.6,
        "sliding_window_size": 12,
        "summary_max_chars": 6000,
    },
    "memory": {
        "enabled": True,
        "scope": "agent_user",
        "auto_extract": True,
        "injection_limit": 24,
        "per_category_limit": 5,
    },
    "reflection": {
        "enabled": True,
        "trigger": "on_finish",
        "max_rounds": 1,
        "save_to_memory": True,
    },
}


def coding_package_dir() -> Path:
    # backend/app/coding/builtin.py -> market root / packages / coding
    return Path(__file__).resolve().parents[3] / "packages" / "coding"


def build_coding_package() -> bytes:
    root = coding_package_dir()
    if not root.is_dir():
        raise FileNotFoundError(f"内置 coding 能力包源目录缺失：{root}")
    files: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == "plugin.json":
            continue
        files[rel] = path.read_bytes()
    from app.config import get_settings

    runtime = {
        **DEFAULT_RUNTIME,
        "model": {
            **DEFAULT_RUNTIME["model"],
            "module": (get_settings().agent_default_llm_module or "").strip(),
        },
    }
    plugin = {
        "name": CODING_AGENT_NAME,
        "description": "内置编程 Agent（代码工程师）：规划、实现、测试与代码审核流水线",
        "version": CODING_AGENT_VERSION,
        "role": "coding",
        "editable": True,
        "builtin_tools": list(BUILTIN_TOOL_DEPENDENCIES),
        "dependencies": [
            {"name": tool, "type": "builtin", "version": "1.0.0"}
            for tool in BUILTIN_TOOL_DEPENDENCIES
        ],
        "runtime": runtime,
    }
    files["plugin.json"] = json.dumps(plugin, ensure_ascii=False, indent=2).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


async def ensure_coding_agent_capability(db: AsyncSession) -> Capability | None:
    """启动幂等发布内置 coding Agent 能力包。"""
    existing = await db.scalar(
        select(Capability)
        .options(selectinload(Capability.artifacts))
        .where(
            Capability.name == CODING_AGENT_NAME,
            Capability.type == "agent",
            Capability.status == "published",
        )
    )
    from app.config import get_settings

    desired_module = (get_settings().agent_default_llm_module or "").strip()
    author = await db.scalar(
        select(User).where(User.role == "admin", User.is_active.is_(True)).limit(1)
    )
    if author is None:
        return existing
    try:
        content = build_coding_package()
    except FileNotFoundError:
        return existing
    if existing is not None:
        from app.services.agent_package import parse_plugin_meta
        from app.services.capabilities import read_capability_files
        from app.services.capability_package import apply_package

        try:
            meta = parse_plugin_meta(read_capability_files(existing) or {})
            model_cfg = (
                (meta.get("runtime") or {}).get("model")
                if isinstance(meta.get("runtime"), dict)
                else {}
            )
            current_module = ""
            if isinstance(model_cfg, dict):
                current_module = str(
                    model_cfg.get("module") or model_cfg.get("capability") or ""
                ).strip()
        except Exception:  # noqa: BLE001
            current_module = ""
        if current_module == desired_module:
            return existing
        return await apply_package(
            db,
            author,
            existing,
            content,
            filename=f"{CODING_AGENT_NAME}-{CODING_AGENT_VERSION}.zip",
        )
    cap = Capability(
        name=CODING_AGENT_NAME,
        display_name="编程 Agent",
        description="内置代码工程师：规划、实现、测试与代码审核",
        type="agent",
        version=CODING_AGENT_VERSION,
        category="编程",
        tags=["coding", "内置"],
        visibility="internal",
        status="published",
        author_id=author.id,
        organization=author.department,
        distribution="both",
        binding="user",
        risk_default="write",
        access_policy="open",
    )
    db.add(cap)
    await db.flush()
    from app.services.capability_package import apply_package

    applied = await apply_package(
        db,
        author,
        cap,
        content,
        filename=f"{CODING_AGENT_NAME}-{CODING_AGENT_VERSION}.zip",
    )
    return applied
