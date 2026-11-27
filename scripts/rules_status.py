"""Which firm rules, holiday calendars and document settings in force still need an attorney.

    make rules-status

Lists everything in force marked `needs_attorney_confirmation: true` or `placeholder: true`:
rules and calendars (`policy_rules`) and the template package's settings files (firm, state,
client - the `document_templates` versions in use), each with its source and the For Yale item
it belongs to (docs/case_data_decisions.md). Outside local/test the engine REFUSES to use any of
them (decision D52): an attorney confirms one by removing the flag (rules/*.yaml or the settings
file), then `make load-rules` / `make load-templates` records a new version.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import DocumentTemplate
from app.db.session import Database
from app.documents.repository import part_from_row
from app.rules.repository import load_rule_set, unconfirmed_reason


def _line(kind: str, ref: str, reason: str, params: dict[str, Any], source_key: str) -> str:
    items = ", ".join(params.get("for_yale") or []) or "no For Yale item"
    source = params.get(source_key) or "no source recorded"
    return f"{kind:<9} {ref:<48} {reason:<29} {items}\n          source: {source}"


async def main() -> int:
    settings = get_settings()
    db = Database(settings.database)
    try:
        async with db.session() as session:
            rules = await load_rule_set(session, enforce_confirmation=False)
            rows = (
                await session.scalars(
                    select(DocumentTemplate)
                    .where(
                        DocumentTemplate.kind == "settings", DocumentTemplate.status == "approved"
                    )
                    .order_by(DocumentTemplate.template_key)
                )
            ).all()
    finally:
        await db.dispose()
    lines, flagged, total = [], 0, len(rules.rules) + len(rows)
    for rule in sorted(rules.rules.values(), key=lambda r: r.rule_key):
        if reason := unconfirmed_reason(rule.parameters):
            kind = "calendar" if rule.rule_key.startswith("calendar.") else "rule"
            lines.append(_line(kind, rule.ref, reason, dict(rule.parameters), "source"))
            flagged += 1
    for row in rows:
        values = part_from_row(row).settings()
        if reason := unconfirmed_reason(values):
            lines.append(_line("setting", f"{row.template_key}@v{row.version}", reason, values,
                               "confirmation_source"))  # fmt: skip
            flagged += 1
    print("\n".join(lines))
    gate = "ON - they are refused" if not settings.is_local else "off in local/test"
    print(f"{flagged} of {total} rules, calendars and settings in force need attorney "
          f"confirmation; production gate {gate}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
