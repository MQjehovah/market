"""发布/更新 Market 连接器能力「im-workspace」（Rosiwit Talk 工作台只读工具）。

用法（在 market/backend 或容器内执行）::

    python scripts/publish_im_workspace.py

能力按用户身份执行（binding=user），不需要平台密钥/个人密钥：
MCP 子进程只拿到平台托管的 MARKET_URL + MARKET_TOKEN，由 Market 换 aud=im 令牌访问 IM。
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

CAPABILITY_NAME = "im-workspace"
CAPABILITY_TITLE = "Rosiwit Talk 工作台工具"
VERSION = "0.1.0"
SERVER_SOURCE = SCRIPT_DIR / "capabilities" / "im_workspace" / "server.py"

TOOLS = [
    {
        "name": "im_list_calendar_events",
        "description": "列出当前用户个人日程（ISO 时间范围，默认现在起 30 天）。只读。",
        "risk": "read",
    },
    {
        "name": "im_list_drive_items",
        "description": "列出当前用户个人云盘指定目录的文件和文件夹。只读。",
        "risk": "read",
    },
    {
        "name": "im_list_meetings",
        "description": "列出当前用户参与过的会议记录（主题、状态、时间、创建者）。只读。",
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
                "description": "Rosiwit Talk 工作台只读工具：以当前用户身份读取个人日程、云盘与会议记录。",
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
                    "MARKET_URL": "${MARKET_URL}",
                    "MARKET_TOKEN": "${MARKET_TOKEN}",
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
                "network": ["MARKET_URL"],
                "notes": "只读；按当前用户身份经 Market OBO 访问 IM，不存储任何 IM 令牌。",
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8"),
        "README.md": (
            "# Rosiwit Talk 工作台工具\n\n"
            "以当前用户身份读取个人日程、云盘与会议记录，供零号员工在对话中按需调用。\n"
            "无需个人密钥；Market 运行时注入调用者 Market 令牌并通过 OBO 换取 IM 访问令牌。\n"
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
            tag = "updated"
        else:
            cap = Capability(
                name=CAPABILITY_NAME,
                display_name=CAPABILITY_TITLE,
                description="Rosiwit Talk 工作台只读工具：以当前用户身份读取个人日程、云盘与会议记录。",
                type="mcp",
                version=VERSION,
                status="published",
                category="办公协同",
                tags=["im", "网盘", "日程", "会议", "只读", "MCP"],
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
        cap.description = "Rosiwit Talk 工作台只读工具：以当前用户身份读取个人日程、云盘与会议记录。"
        cap.category = "办公协同"
        cap.tags = ["im", "网盘", "日程", "会议", "只读", "MCP"]
        cap.visibility = "internal"
        cap.distribution = "both"
        cap.binding = "user"
        cap.risk_default = "read"
        cap.access_policy = "open"
        cap.status = "published"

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

        await apply_package(
            db, author, cap, content, filename=f"{CAPABILITY_NAME}-{VERSION}.zip"
        )
        await db.commit()
        print(f"{tag}: {CAPABILITY_NAME}@{VERSION} ({len(content)} bytes)")


if __name__ == "__main__":
    asyncio.run(main())
