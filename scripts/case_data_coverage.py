"""Which of the 56 templates the case data builder can build today, and what blocks the rest.

    make case-data-coverage              # static: template fields vs what the builder supplies
    make case-data-coverage case=SYN-00002   # also try every template against one case

Static mode reads the template package from disk (document_templates/) and needs no database.
A template is "buildable" when every section it reads is supported and every field has a
source; whether a particular case has the data is what `case=` checks (it builds each
template's case data from the database as of now - nothing is generated or stored).
Problems name fields and reasons only, never values.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import LanisError
from app.db.models import Case
from app.db.session import Database
from app.documents.case_data import CaseDataError, build_case_data, coverage
from app.documents.fields import template_fields
from app.documents.library import read_library


def static_report() -> tuple[list[str], int]:
    library = read_library()
    lines = ["template | buildable | sections not supported yet | fields with no source yet"]
    ready = 0
    for key, part in library.templates.items():
        sections, unsourced = coverage(template_fields(part))
        ok = not sections and not unsourced
        ready += ok
        lines.append(
            f"{key:<6} | {'yes' if ok else 'no ':<3} | {', '.join(sections) or '-'} | "
            f"{', '.join(unsourced) or '-'}"
        )
    lines.append(f"{ready} of {len(library.templates)} templates buildable from the builder's side")
    return lines, ready


async def case_report(case_number: str) -> int:
    settings = get_settings()
    db = Database(settings.database)
    library = read_library()
    try:
        async with db.session() as session:
            case_id = await session.scalar(select(Case.id).where(Case.case_number == case_number))
        if case_id is None:
            print(f"No case {case_number}", file=sys.stderr)
            return 1
        built = 0
        as_of = datetime.now(UTC)
        print(f"\n{case_number} as of {as_of.isoformat(timespec='seconds')}:")
        for key in library.templates:
            try:
                await build_case_data(db, case_id, key, as_of=as_of)
            except CaseDataError as exc:
                print(f"  {key:<6} no  ({len(exc.problems)}): " + "; ".join(exc.problems))
                continue
            except LanisError as exc:
                print(f"  {key:<6} no  {type(exc).__name__}: {exc}")
                continue
            built += 1
            print(f"  {key:<6} yes")
        print(f"{built} of {len(library.templates)} templates have complete data for this case")
        return 0
    finally:
        await db.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", help="case number to try every template against")
    args = parser.parse_args()
    lines, _ = static_report()
    print("\n".join(lines))
    if args.case:
        return asyncio.run(case_report(args.case))
    return 0


if __name__ == "__main__":
    sys.exit(main())
