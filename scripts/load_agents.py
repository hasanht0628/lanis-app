"""Load agents/definitions.yaml into agent_definitions.   Usage: make load-agents

A changed agent gets a new active version; unchanged agents are skipped (safe to re-run).
"""

from __future__ import annotations

import asyncio
import sys

from app.agents.definitions import read_agent_file, sync_agent_definitions
from app.core.config import get_settings
from app.db.session import Database


async def main() -> int:
    db = Database(get_settings().database)
    try:
        async with db.session() as session:
            report = await sync_agent_definitions(session, read_agent_file())
            await session.commit()
    finally:
        await db.dispose()
    print(
        f"agents/definitions.yaml: {len(report.created)} new version(s), "
        f"{len(report.unchanged)} unchanged, {len(report.deactivated)} deactivated"
    )
    for line in report.created:
        print(f"  + {line}")
    for line in report.deactivated:
        print(f"  - deactivated {line} (removed from the file)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
