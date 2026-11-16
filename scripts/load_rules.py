"""Load rules/*.yaml into policy_rules.   Usage: make load-rules

Changed rules become new versions (previous version retired with an end date); unchanged rules
are skipped, so this is safe to re-run.
"""

from __future__ import annotations

import asyncio
import sys

from app.core.config import PROJECT_ROOT, get_settings
from app.db.session import Database
from app.rules.repository import read_rule_file, sync_rules

RULES_DIR = PROJECT_ROOT / "rules"


async def main() -> int:
    db = Database(get_settings().database)
    try:
        files = sorted(RULES_DIR.glob("*.yaml"))
        # All files are synced together: a rule missing from EVERY file is retired.
        specs = [spec for path in files for spec in read_rule_file(path)]
        keys = [spec["rule_key"] for spec in specs]
        if len(keys) != len(set(keys)):
            raise SystemExit("The same rule_key appears in more than one rules file")
        sources = ", ".join(path.relative_to(PROJECT_ROOT).as_posix() for path in files)
        async with db.session() as session:
            report = await sync_rules(session, specs, source=sources)
            await session.commit()
        print(
            f"{sources}: {len(report.created)} new version(s), "
            f"{len(report.unchanged)} unchanged, {len(report.retired)} retired"
        )
        for line in report.created:
            print(f"  + {line}")
        for line in report.retired:
            print(f"  - retired {line}")
        return 0
    finally:
        await db.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
