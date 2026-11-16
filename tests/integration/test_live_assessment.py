"""LIVE test: one real Claude call on a synthetic case. Costs money.

Runs only with `make test-live` (marker `live_llm`), and only if ANTHROPIC_API_KEY is configured.
Uses a fresh scratch database (migrated + seeded), never the dev database.
"""

from __future__ import annotations

import asyncio
import json

import asyncpg
import pytest
from pydantic import SecretStr

from app.agents.case_assessment.contracts import RECOMMENDED_ACTIONS
from app.core.config import DatabaseSettings, get_settings
from app.db.session import Database
from app.rules.repository import read_rule_file, sync_rules
from app.services.case_assessment import assess_case
from tests.support.intake_fixtures import RULES_FILE
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.live_llm


async def test_real_model_produces_a_valid_saved_assessment(scratch: ScratchDatabases) -> None:
    llm = get_settings().llm
    if llm.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY not configured")

    name = await scratch.create("live")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr

    conn = await asyncpg.connect(app_dsn(name))
    db = Database(DatabaseSettings(url=SecretStr(app_sqlalchemy_url(name))))
    try:
        async with db.session() as session:
            await sync_rules(session, read_rule_file(RULES_FILE), source="live")
            await session.commit()
        target = await conn.fetchval("SELECT id FROM cases WHERE case_number = 'SYN-00002'")
        result = await assess_case(db, target, llm=llm)

        # The citation guard guarantees this; assert it anyway on real output.
        assert result.assessment.key_facts, "expected at least one cited fact"
        assert result.assessment.summary
        assert result.assessment.recommended_action in RECOMMENDED_ACTIONS
        assert result.usage["requests"] >= 2, "expected tool calls before the answer"
        assert result.proposal is not None
        print(
            f"\nrecommended: {result.assessment.recommended_action} "
            f"(approval {result.proposal.approval_id})"
        )
        payload = json.loads(
            await conn.fetchval(
                "SELECT payload FROM case_events WHERE id = $1", result.case_event_id
            )
        )
        assert payload["requires_attorney_review"] is True
        assert payload["model"]["model"] == llm.model
        print(f"\nlive usage: {result.usage} model: {result.model}")
    finally:
        await conn.close()
        await db.dispose()
