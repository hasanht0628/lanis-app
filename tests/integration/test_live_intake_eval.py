"""LIVE eval of the PRODUCTION path: durable intake (Temporal) with real Claude, 22 NPF test cases.

Run with `make eval-intake` (marker live_llm, ~22 model calls, roughly $0.50). Needs `make up`;
the worker runs in-process against a fresh scratch database. Prints a scorecard, then asserts
every expected outcome and reason.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.agents.models import warm_up
from app.core.config import DatabaseSettings, get_settings
from app.db.session import Database
from app.orchestration.client import connect_temporal
from app.orchestration.registry import bound_activities
from app.orchestration.worker import build_worker
from app.rules.repository import read_rule_file, sync_rules
from app.workflows.contracts.intake import IntakeInput
from app.workflows.intake import PlacementIntakeWorkflow
from tests.support.durable import outcomes_by_case, subset_file
from tests.support.intake_expectations import load_expectations, score
from tests.support.intake_fixtures import RULES_FILE
from tests.support.scratch_db import (
    ScratchDatabases,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.live_llm


async def test_durable_intake_matches_the_22_expected_outcomes(
    scratch: ScratchDatabases, tmp_path: Path
) -> None:
    settings = get_settings()
    if settings.llm.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY not configured")
    if settings.pii_encryption_key is None:
        pytest.skip("PII_ENCRYPTION_KEY not configured")

    name = await scratch.create("evalintake")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    url = SecretStr(app_sqlalchemy_url(name))
    db = Database(DatabaseSettings(url=url))
    worker_settings = settings.model_copy(update={"database": DatabaseSettings(url=url)})
    expectations = load_expectations()
    path = subset_file(tmp_path, {e.case_id for e in expectations})
    try:
        async with db.session() as session:
            await sync_rules(session, read_rule_file(RULES_FILE), source="eval")
            await session.commit()
        warm_up(settings.llm)
        client = await connect_temporal(settings.temporal)
        task_queue = f"eval-{uuid4().hex[:8]}"
        async with build_worker(
            client, task_queue=task_queue, activities=bound_activities(db, worker_settings)
        ):
            result = await client.execute_workflow(
                PlacementIntakeWorkflow.run,
                IntakeInput(client_code="NPF", file_path=str(path)),
                id=f"eval-intake-{uuid4().hex}",
                task_queue=task_queue,
            )
        results = await outcomes_by_case(name, result.batch_id)
    finally:
        await db.dispose()

    problems = score(results)
    print(f"\n{'case':<10} {'expected':<8} {'actual':<8} reasons")
    for e in expectations:
        outcome, reasons = results.get(e.case_id, ("-", []))
        mark = "ok " if not any(p.startswith(e.case_id) for p in problems) else "XX "
        print(f"{mark}{e.case_id:<10} {e.outcome:<8} {outcome:<8} {', '.join(reasons) or '-'}")
    print(f"\nscore: {22 - len(problems)}/22 | failed: {result.failed_placements}")
    print(f"usage: {result.usage}")
    assert result.failed_placements == []
    assert problems == []
