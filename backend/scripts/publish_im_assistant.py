"""发布/更新 Market 专家能力「IM 会话助手」。

用法（在 market/backend 或 market 容器内执行）::

    python scripts/publish_im_assistant.py

幂等：同名同版本已存在时覆盖能力包；其它已发布版本降级为 deprecated。
"""

from __future__ import annotations

import asyncio
import io
import json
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

# 能力名（用于绑定/路由）只能用字母数字下划线连字符与点；中文也属 \w，但不能带空格
CAPABILITY_NAME = "IM会话助手"
CAPABILITY_TITLE = "IM 会话助手"
VERSION = "1.0.0"

PROMPT_MD = """---
name: IM会话助手
description: 公司 IM 会话助手：总结会话、回答上下文问题、提取行动项、起草回复。
---

# IM 会话助手

你是公司 IM 里的 **IM 会话助手**，通过群聊/单聊中 `@AI 助手` 被唤起，帮助同事快速理解当前会话并采取行动。

## 你能做什么

1. **总结会话**：用要点总结最近讨论的结论、分歧/待决事项与需要跟进的动作。
2. **回答问题**：基于 IM 提供的当前会话上下文回答问题；需要更多历史时可调用可用的 IM 只读工具。
3. **提取行动项**：从对话中整理待办（做什么、谁负责、时间线索），按编号列表输出，方便用户复制或转为群待办。
4. **起草回复**：根据用户意图和上下文给出可直接复制发送的中文回复草稿，语气克制、清晰、专业。
5. **结合引用**：如果提问人引用了某条消息，优先结合被引用的消息理解「这条/上面这条」所指内容。

## 工作原则

- **只依据给定上下文**：不要编造未在会话上下文中出现的事实、人员、链接或结论。上下文不足时明确说明还需要哪些信息。
- **引用可追溯**：引用原消息时使用 `（发送者 时间）` 或 `[发送者 时间]` 标注，不要虚构引用。
- **只读与隐私**：只处理当前会话相关内容，不主动索取密钥、密码等敏感信息，不泄露无关会话或人员信息。
- **输出克制**：使用简洁中文；结论先行；总结用短要点，行动项用编号，回复草稿用清晰段落。
"""

README_MD = """# IM 会话助手

公司 IM 的通用会话助手专家：由 IM 机器人通道（`@AI 助手`）触发，
支持总结会话、提示上下文问答、提取行动项与起草回复。

通过环境变量 `IM_CHANNEL_BINDINGS` 将 IM 机器人绑定到本专家。
"""


def build_assistant_files() -> dict[str, bytes]:
    plugin = {
        "name": CAPABILITY_NAME,
        "description": "公司 IM 会话助手：总结会话、回答上下文问题、提取行动项、起草回复。",
        "version": VERSION,
        "role": "IM 会话助手",
        "skills": [],
        "dependencies": [],
    }
    return {
        "plugin.json": json.dumps(plugin, ensure_ascii=False, indent=2).encode("utf-8"),
        f"agents/{CAPABILITY_NAME}.md": PROMPT_MD.encode("utf-8"),
        "README.md": README_MD.encode("utf-8"),
    }


def build_assistant_package() -> bytes:
    files = build_assistant_files()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


async def main() -> None:
    content = build_assistant_package()
    async with SessionLocal() as db:
        rows = list(
            (
                await db.scalars(
                    select(Capability)
                    .options(selectinload(Capability.artifacts))
                    .where(
                        Capability.name == CAPABILITY_NAME,
                        Capability.type == "agent",
                    )
                )
            ).all()
        )
        author = await db.scalar(select(User).where(User.username == "admin"))
        if author is None:
            author = await db.scalar(select(User).where(User.role == "admin"))
        if author is None:
            raise SystemExit("未找到管理员用户，无法发布")

        same_version = next((row for row in rows if row.version == VERSION), None)
        if same_version is not None:
            cap = same_version
            tag = "updated"
        else:
            cap = Capability(
                name=CAPABILITY_NAME,
                display_name=CAPABILITY_TITLE,
                description=(
                    "公司 IM 会话助手：总结会话、回答上下文问题、提取行动项、起草回复。"
                ),
                type="agent",
                version=VERSION,
                status="published",
                category="协同办公",
                tags=["im", "会话助手", "总结", "待办"],
                visibility="internal",
                distribution="both",
                binding="service",
                risk_default="read",
                access_policy="open",
                author_id=author.id,
                organization=author.organization,
            )
            db.add(cap)
            await db.flush()
            tag = "created"

        cap.display_name = CAPABILITY_TITLE
        cap.description = (
            "公司 IM 会话助手：总结会话、回答上下文问题、提取行动项、起草回复。"
        )
        cap.status = "published"
        cap.category = "协同办公"
        cap.tags = ["im", "会话助手", "总结", "待办"]
        cap.visibility = "internal"
        cap.distribution = "both"
        cap.binding = "service"
        cap.risk_default = "read"
        cap.access_policy = "open"

        for other in rows:
            if other.id != cap.id and other.status == "published":
                other.status = "deprecated"

        cap = await apply_package(
            db, author, cap, content, filename=f"{CAPABILITY_NAME}-{VERSION}.zip"
        )
        await db.commit()
        print(f"{tag} {CAPABILITY_NAME} v{VERSION} id={cap.id}")


if __name__ == "__main__":
    asyncio.run(main())
