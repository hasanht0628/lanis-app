"""Load workflow_definitions/*.yaml into workflow_definitions.   Usage: make load-workflows

Every file is validated first (against the firm rules in force - run `make load-rules` before);
an invalid file stops the load and nothing changes. A changed definition becomes a new version;
unchanged ones are skipped, so this is safe to re-run. Running cases keep their version.
"""

from __future__ import annotations

import asyncio
import sys

from app.core.config import get_settings
from app.db.session import Database
from app.lifecycle.repository import (
    InvalidDefinitionError,
    read_definition_files,
    sync_workflow_definitions,
)


async def main() -> int:
    db = Database(get_settings().database)
    try:
        files = read_definition_files()
        async with db.session() as session:
            report = await sync_workflow_definitions(session, files)
            await session.commit()
    except InvalidDefinitionError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await db.dispose()
    print(
        f"workflow_definitions/: {len(report.created)} new version(s), "
        f"{len(report.unchanged)} unchanged, {len(report.retired)} retired"
    )
    for line in report.created:
        print(f"  + {line}")
    for line in report.retired:
        print(f"  - retired {line}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
