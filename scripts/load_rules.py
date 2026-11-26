"""Load rules/*.yaml into policy_rules.   Usage: make load-rules

Changed rules become new versions (previous version retired with an end date); unchanged rules
are skipped, so this is safe to re-run.
"""

from __future__ import annotations

import asyncio
import sys

from app.core.config import PROJECT_ROOT, get_settings
from app.db.session import Database
from app.rules.repository import RuleSyncError, read_rule_files, sync_rules

RULES_DIR = PROJECT_ROOT / "rules"


async def main() -> int:
    db = Database(get_settings().database)
    try:
        files = sorted(RULES_DIR.glob("*.yaml"))
        # All files are synced together: a rule missing from EVERY file is retired.
        try:
            specs = read_rule_files(RULES_DIR)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        sources = ", ".join(path.relative_to(PROJECT_ROOT).as_posix() for path in files)
        async with db.session() as session:
            # The complete set (every rules file): a rule missing from all of them is retired.
            # A rule naming a calendar that would not be in force refuses the whole sync.
            try:
                report = await sync_rules(session, specs, source=sources, retire_missing=True)
            except RuleSyncError as exc:
                raise SystemExit(f"{exc}\nNothing was loaded.") from None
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
