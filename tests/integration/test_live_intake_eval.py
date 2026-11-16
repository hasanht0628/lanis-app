"""LIVE eval: real Claude extracts facts for the 22 NPF test cases; firm rules decide.

Run with `make eval-intake` (marker live_llm, ~22 model calls, roughly $1). Fresh scratch DB.
Prints a scorecard, then asserts every expected outcome and reason.
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import SecretStr

from app.core.config import DatabaseSettings, get_settings
from app.db.session import Database
from app.rules.repository import read_rule_file, sync_rules
from app.services.intake import run_intake
from tests.support.intake_expectations import PLACEMENT_FILE, load_expectations, score
from tests.support.intake_fixtures import RULES_FILE
from tests.support.scratch_db import (
    ScratchDatabases,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.live_llm


async def test_intake_matches_the_22_expected_outcomes(scratch: ScratchDatabases) -> None:
    settings = get_settings()
    if settings.llm.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY not configured")
    if settings.pii_encryption_key is None:
        pytest.skip("PII_ENCRYPTION_KEY not configured")

    name = await scratch.create("evalintake")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    db = Database(DatabaseSettings(url=SecretStr(app_sqlalchemy_url(name))))
    try:
        async with db.session() as session:
            await sync_rules(session, read_rule_file(RULES_FILE), source="eval")
            await session.commit()
        expectations = load_expectations()
        report = await run_intake(
            db,
            client_code="NPF",
            path=PLACEMENT_FILE,
            llm=settings.llm,
            pii_key=settings.pii_encryption_key.get_secret_value(),
            only_case_ids={e.case_id for e in expectations},
        )
    finally:
        await db.dispose()

    results = {r.external_case_id: (r.outcome, r.reason_codes) for r in report.results}
    problems = score(results)
    print(f"\n{'case':<10} {'expected':<8} {'actual':<8} reasons")
    for e in expectations:
        outcome, reasons = results.get(e.case_id, ("-", []))
        mark = "ok " if not any(p.startswith(e.case_id) for p in problems) else "XX "
        print(f"{mark}{e.case_id:<10} {e.outcome:<8} {outcome:<8} {', '.join(reasons) or '-'}")
    print(f"\nscore: {22 - len(problems)}/22 | usage: {report.usage}")
    assert problems == []
