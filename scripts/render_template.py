"""Render a template to a PDF with the SYNTHETIC sample case - a preview, not a case document.

    make render-template id=L01 [client=bank_of_america] [scenario=attorney_copy,boa] [out=x.pdf]

Uses the template versions loaded in the database (run `make load-templates` first) and
document_templates/samples/ for the data. Writes the PDF (default: .data/rendered/) and prints
the versions used. Unfilled `[Insert ...]` wording is allowed here so you can see where it goes.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from app.core.config import PROJECT_ROOT, get_settings
from app.core.errors import LanisError
from app.db.session import Database
from app.documents.library import DEFAULT_CLIENT_SETTINGS, read_library, sample_data
from app.documents.pdf import html_to_pdf
from app.documents.render import render_html
from app.documents.repository import current_template_set


async def main(template: str, client: str, scenarios: list[str], out: Path | None) -> int:
    settings = get_settings()
    db = Database(settings.database)
    try:
        async with db.session() as session:
            parts = await current_template_set(session, template, client)
        data = sample_data(read_library(), scenarios)
        html = render_html(parts, data, allow_placeholders=True)
        pdf = await html_to_pdf(settings, html)
    except LanisError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await db.dispose()
    if out is None:
        suffix = "".join(f"-{s}" for s in [client, *scenarios] if s != DEFAULT_CLIENT_SETTINGS)
        out = PROJECT_ROOT / ".data" / "rendered" / f"{template}{suffix}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(pdf)
    print(f"{out}  ({len(pdf):,} bytes)")
    print("versions: " + ", ".join(part.label for part in parts.parts()))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("template", help="template id, e.g. L01")
    parser.add_argument("--client", default=DEFAULT_CLIENT_SETTINGS)
    parser.add_argument("--scenario", default="", help="comma-separated sample scenarios")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    scenarios = [s for s in args.scenario.split(",") if s]
    sys.exit(asyncio.run(main(args.template, args.client, scenarios, args.out)))
