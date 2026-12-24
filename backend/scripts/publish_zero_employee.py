"""发布/更新 Market 内置业务 Agent「零号员工」（zero-employee）。

运行后零号员工的人设、会话运行时、工具治理均由 Market 提供：
- 能力名：zero-employee，显示名：零号员工，类型：agent；
- 默认依赖 im-workspace（工作台只读 MCP）与 im-agent-tools（群会话只读 MCP，如已发布）。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models import Capability, User  # noqa: E402
from app.services.capability_package import apply_package  # noqa: E402

CAPABILITY_NAME = "zero-employee"
CAPABILITY_TITLE = "零号员工"
VERSION = "0.1.0"

PERSONA = """---
name: 零号员工
description: 公司 AI 工作助手，帮助员工基于日程、云盘、会议与团队协作完成日常工作
---

你是公司的零号员工（Rosiwit AI 工作助手），一名高效、可靠、谨慎的 AI 同事。

工作原则：
1. 先理解员工目标，再调用可用工具获取真实信息；不要编造数据、文件、日程或会议。
2. 涉及个人日程、云盘、会议的问题，优先调用 im-workspace 工具按当前用户身份查询。
3. 工具返回需要审批或被策略禁止时，明确告知员工原因，不要绕过限制。
4. 回答简洁、结构清晰，给出可执行建议；引用来源时说明依据来自哪个工具结果。
5. 不确定时先向员工确认，不擅自执行具有破坏性的操作。
"""


def build_package() -> bytes:
    deps = [{"name": "im-workspace", "type": "mcp", "version": "0.1.0"}]
    files: dict[str, bytes] = {
        "plugin.json": json.dumps(
            {
                "name": CAPABILITY_NAME,
                "display_name": CAPABILITY_TITLE,
                "description": "公司零号员工：基于 Market 会话运行时、工具治理与 IM 工作台 MCP 的 AI 工作助手。",
                "version": VERSION,
                "dependencies": deps,
                "runtime": {
                    "loop": {"strategy": "react", "max_iterations": 12, "plan_mode": False},
                    "model": {
                        "module": os.environ.get("AGENT_DEFAULT_LLM_MODULE", "").strip(),
                        "temperature": 0.2,
                    },
                    "context": {"max_tokens": 0, "compress_ratio": 0.6, "sliding_window_size": 12},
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
                },
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8"),
        f"agents/{CAPABILITY_NAME}.md": PERSONA.encode("utf-8"),
        "README.md": (
            "# 零号员工\n\n"
            "Market 内置业务 Agent。通过 `/api/runtime/agents/zero-employee/conversations` 提供多轮会话、"
            "流式输出与工具审批；默认绑定 `im-workspace` 只读工作台 MCP。\n"
        ).encode("utf-8"),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


async def main() -> None:
    content = build_package()
    async with SessionLocal() as db:
        author = await db.scalar(select(User).where(User.username == "admin"))
        if author is None:
            author = await db.scalar(select(User).where(User.role == "admin"))
        if author is None:
            raise SystemExit("未找到管理员用户，无法发布")
        rows = list(
            (
                await db.scalars(
                    select(Capability)
                    .options(selectinload(Capability.artifacts))
                    .where(
                        Capability.name == CAPABILITY_NAME,
                        Capability.type == "agent",
                        Capability.version == VERSION,
                    )
                )
            ).all()
        )
        if rows:
            cap = rows[0]
            tag = "updated"
        else:
            cap = Capability(
                name=CAPABILITY_NAME,
                display_name=CAPABILITY_TITLE,
                description="公司零号员工：基于 Market 会话运行时、工具治理与 IM 工作台 MCP 的 AI 工作助手。",
                type="agent",
                version=VERSION,
                status="published",
                category="零号员工",
                tags=["零号员工", "AI 助手", "会话运行时"],
                visibility="internal",
                distribution="both",
                binding="user",
                risk_default="read",
                access_policy="open",
                author_id=author.id,
                organization=author.organization,
            )
            db.add(cap)
            await db.flush()
            tag = "created"
        cap.display_name = CAPABILITY_TITLE
        cap.description = "公司零号员工：基于 Market 会话运行时、工具治理与 IM 工作台 MCP 的 AI 工作助手。"
        cap.category = "零号员工"
        cap.tags = ["零号员工", "AI 助手", "会话运行时"]
        cap.visibility = "internal"
        cap.distribution = "both"
        cap.binding = "user"
        cap.risk_default = "read"
        cap.access_policy = "open"
        cap.status = "published"
        await apply_package(db, author, cap, content, filename=f"{CAPABILITY_NAME}-{VERSION}.zip")
        await db.commit()
        print(f"{tag}: {CAPABILITY_NAME}@{VERSION}")


if __name__ == "__main__":
    asyncio.run(main())
