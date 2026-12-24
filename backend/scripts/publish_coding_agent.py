"""手动确保内置 coding Agent 能力包已发布（与启动期幂等发布等价）。"""

from __future__ import annotations

import asyncio

from app.database import SessionLocal, init_db
from app.coding.builtin import ensure_coding_agent_capability


async def main() -> None:
    await init_db()
    async with SessionLocal() as db:
        cap = await ensure_coding_agent_capability(db)
        print(f"coding capability: {cap.name if cap else 'skipped'}")


if __name__ == "__main__":
    asyncio.run(main())
