"""发布/更新 Market 连接器能力「im-agent-tools」（公司 IM 只读工具）。

用法（在 market/backend 或容器内执行）::

    python scripts/publish_im_agent_tools.py

可选环境变量（提供时同步写入平台密钥，供 Agent 运行时注入 MCP 子进程）::

    IM_BASE_URL=https://ai.xzrobot.com/im
    IM_APP_KEY=im_xxx

脚本幂等：同名同版本已存在时覆盖能力包并追加新制品；不清理旧制品。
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
from app.services.capability_secrets import upsert_capability_secrets_bulk  # noqa: E402

CAPABILITY_NAME = "im-agent-tools"
CAPABILITY_TITLE = "公司 IM 只读工具"
VERSION = "0.1.0"
SERVER_SOURCE = SCRIPT_DIR / "capabilities" / "im_agent_tools" / "server.py"

TOOLS = [
    {
        "name": "im_list_conversations",
        "description": "列出当前机器人所在的会话（群聊/单聊）及最近消息摘要。只读。",
        "risk": "read",
    },
    {
        "name": "im_get_messages",
        "description": "读取指定会话的历史消息（按 seq 升序），含发送者、时间、正文与附件元数据。只读。",
        "risk": "read",
    },
    {
        "name": "im_search_messages",
        "description": "在机器人可见的会话中搜索消息正文与附件文件名（中文子串匹配），可按会话过滤。只读。",
        "risk": "read",
    },
    {
        "name": "im_list_files",
        "description": "列出指定会话中仍可见的附件消息（群文件）。只读。",
        "risk": "read",
    },
]


def build_package() -> bytes:
    if not SERVER_SOURCE.is_file():
        raise SystemExit(f"缺少 MCP server 源码：{SERVER_SOURCE}")
    server_code = SERVER_SOURCE.read_bytes()
    files: dict[str, bytes] = {
        "mcp.json": json.dumps(
            {
                "name": CAPABILITY_NAME,
                "display_name": CAPABILITY_TITLE,
                "description": "公司 IM 只读工具：以机器人身份列出会话、读取/搜索消息与群文件，用于审计取证。",
                "version": VERSION,
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8"),
        "connection.json": json.dumps(
            {
                "transport": "stdio",
                "command": "python",
                "args": ["implementation/server.py"],
                "env": {
                    "IM_BASE_URL": "${IM_BASE_URL}",
                    "IM_APP_KEY": "${IM_APP_KEY}",
                },
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8"),
        "tools.json": json.dumps({"tools": TOOLS}, ensure_ascii=False, indent=2).encode("utf-8"),
        "security.json": json.dumps(
            {
                "sandbox": False,
                "risk_default": "read",
                "network": ["IM_BASE_URL"],
                "notes": "只读接口；仅能访问机器人作为成员的会话，不提供写操作。",
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8"),
        "README.md": (
            "# 公司 IM 只读工具\n\n"
            "以 IM 机器人身份读取会话、消息与群文件，供研发审计助手取证使用。\n"
            "需在 Market 平台密钥中配置 `IM_BASE_URL` 与 `IM_APP_KEY`。\n"
        ).encode("utf-8"),
        "implementation/server.py": server_code,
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
                        Capability.type == "mcp",
                        Capability.version == VERSION,
                    )
                )
            ).all()
        )
        if rows:
            cap = rows[0]
            cap.display_name = CAPABILITY_TITLE
            cap.description = (
                "公司 IM 只读工具：以机器人身份列出会话、读取/搜索消息与群文件，用于审计取证。"
            )
            cap.category = "研发治理"
            cap.tags = ["im", "审计", "只读", "取证"]
            cap.visibility = "internal"
            cap.distribution = "both"
            cap.binding = "service"
            cap.risk_default = "read"
            cap.access_policy = "open"
            cap.status = "published"
            tag = "updated"
        else:
            cap = Capability(
                name=CAPABILITY_NAME,
                display_name=CAPABILITY_TITLE,
                description=(
                    "公司 IM 只读工具：以机器人身份列出会话、读取/搜索消息与群文件，用于审计取证。"
                ),
                type="mcp",
                version=VERSION,
                status="published",
                category="研发治理",
                tags=["im", "审计", "只读", "取证"],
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

        # 同名的其它已发布版本降级，避免 runtime 解析到旧版本
        for other in (
            await db.scalars(
                select(Capability).where(
                    Capability.name == CAPABILITY_NAME,
                    Capability.type == "mcp",
                    Capability.id != cap.id,
                    Capability.status == "published",
                )
            )
        ).all():
            other.status = "deprecated"

        cap = await apply_package(
            db, author, cap, content, filename=f"{CAPABILITY_NAME}-{VERSION}.zip"
        )

        env_secrets = {
            k: v
            for k, v in {
                "IM_BASE_URL": os.environ.get("IM_BASE_URL", ""),
                "IM_APP_KEY": os.environ.get("IM_APP_KEY", ""),
            }.items()
            if v.strip()
        }
        if env_secrets:
            await upsert_capability_secrets_bulk(
                db, CAPABILITY_NAME, env_secrets, updated_by=author.username
            )
            await db.commit()

        report = cap.validation_report or {}
        print(
            json.dumps(
                {
                    "tag": tag,
                    "id": cap.id,
                    "name": cap.name,
                    "version": cap.version,
                    "status": cap.status,
                    "errors": report.get("errors") or [],
                    "warnings": report.get("warnings") or [],
                    "secrets_set": sorted(env_secrets.keys()),
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
