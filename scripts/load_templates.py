"""Validate + load document_templates/ into document_templates.

    make load-templates by=attorney@example.com

The whole package is validated first (manifest, client lists, schema, every template rendered
against the sample case for every client and scenario); any error stops the load and nothing
changes. Then each changed template/settings file becomes a new approved version, approved by
`--by` (must be an active attorney); unchanged ones are skipped, so this is safe to re-run.
New documents use the new versions immediately; documents already made keep theirs.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from app.core.config import get_settings
from app.core.errors import PermissionDeniedError
from app.db.session import Database
from app.documents.library import read_library
from app.documents.repository import require_attorney, sync_document_templates
from app.documents.validation import describe, validate_library


async def main(by: str) -> int:
    settings = get_settings()
    library = read_library()
    report = validate_library(library)
    print(describe(report, library.root))
    for note in library.notes:
        print(f"  NOTE {note}")
    if not report.ok:
        print("Nothing loaded - fix the errors above.", file=sys.stderr)
        return 1
    if settings.app_env in ("staging", "production") and any("EXAMPLE" in n for n in library.notes):
        print("Refusing to load the example firm details outside local/test.", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        async with db.session() as session:
            approver = await require_attorney(session, by)
            sync = await sync_document_templates(session, library, approved_by_user_id=approver)
            await session.commit()
    except PermissionDeniedError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await db.dispose()
    print(
        f"document_templates: {len(sync.created)} new version(s), {len(sync.unchanged)} "
        f"unchanged, {len(sync.retired)} retired (approved by {by})"
    )
    for line in sync.created:
        print(f"  + {line}")
    for line in sync.retired:
        print(f"  - retired {line}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--by", required=True, help="email of the approving attorney")
    sys.exit(asyncio.run(main(parser.parse_args().by)))
