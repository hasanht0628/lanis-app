"""Case assessment (direct path) on a fresh migrated + seeded DB with fake models (no API cost).

The agent reads the case through its read-only tools, recommends an action, and the proposal is
recorded as an agent task (+ an approval when a firm rule requires one).
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr
from pydantic_ai.exceptions import ContentFilterError

from app.agents.case_assessment.context import load_consumer
from app.core.config import DatabaseSettings, LlmSettings
from app.core.errors import ConfigurationError, NotFoundError
from app.db.session import Database
from app.rules.repository import read_rule_file, sync_rules
from app.services.case_assessment import AssessmentFailedError, assess_case
from tests.support.fake_llm import assessment_json, fake_model, raising_model
from tests.support.intake_fixtures import RULES_FILE
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.integration

LLM = LlmSettings(_env_file=None)  # type: ignore[call-arg]


@pytest.fixture
async def database(scratch: ScratchDatabases) -> AsyncIterator[tuple[Database, str]]:
    name = await scratch.create("assess")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    result = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert result.returncode == 0, result.stderr
    db = Database(DatabaseSettings(url=SecretStr(app_sqlalchemy_url(name))))
    async with db.session() as session:
        await sync_rules(session, read_rule_file(RULES_FILE), source="test")
        await session.commit()
    yield db, name
    await db.dispose()


async def fetch(name: str, sql: str, *args: object) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(app_dsn(name))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def case_id(name: str, number: str) -> UUID:
    return (await fetch(name, "SELECT id FROM cases WHERE case_number = $1", number))[0]["id"]


async def test_proposal_is_recorded_with_a_pending_approval(
    database: tuple[Database, str],
) -> None:
    db, name = database
    target = await case_id(name, "SYN-00002")
    model, calls = fake_model(action="place_on_hold")
    result = await assess_case(db, target, llm=LLM, model=model)

    assert calls["tool_rounds"] == 1 and calls["n"] == 1  # it used its tools, then answered
    proposal = result.proposal
    assert proposal is not None and proposal.action == "place_on_hold"
    assert proposal.approval_id is not None

    task = (await fetch(name, "SELECT * FROM agent_tasks WHERE id = $1", proposal.task_id))[0]
    assert task["status"] == "waiting" and task["case_id"] == target
    assert json.loads(task["result_refs"])["rule"] == "agent_action.place_on_hold@v1"
    approval = (await fetch(name, "SELECT * FROM approvals WHERE id = $1", proposal.approval_id))[0]
    assert (approval["status"], approval["target_type"], approval["target_id"]) == (
        "pending",
        "agent_task",
        proposal.task_id,
    )
    event = (
        await fetch(name, "SELECT payload FROM case_events WHERE id = $1", proposal.case_event_id)
    )[0]
    assert json.loads(event["payload"])["requires_attorney_review"] is True
    # Nothing was executed: no hold exists until a reviewer approves.
    assert await fetch(name, "SELECT 1 FROM case_holds WHERE case_id = $1", target) == []


async def test_insufficient_information_needs_no_approval(
    database: tuple[Database, str],
) -> None:
    db, name = database
    model, _ = fake_model(action="insufficient_information")
    result = await assess_case(db, await case_id(name, "SYN-00001"), llm=LLM, model=model)
    assert result.proposal is not None
    assert result.proposal.approval_id is None
    assert result.proposal.outcome_if_no_approval == "no_action"


async def test_action_without_a_rule_is_denied(database: tuple[Database, str]) -> None:
    db, name = database
    specs = [s for s in read_rule_file(RULES_FILE) if s["rule_key"] != "agent_action.place_on_hold"]
    async with db.session() as session:
        await sync_rules(session, copy.deepcopy(specs), source="test")  # rule retired
        await session.commit()
    model, _ = fake_model(action="place_on_hold")
    result = await assess_case(db, await case_id(name, "SYN-00003"), llm=LLM, model=model)
    assert result.proposal is not None
    assert result.proposal.approval_id is None
    assert result.proposal.outcome_if_no_approval == "denied"
    task = await fetch(
        name, "SELECT status FROM agent_tasks WHERE id = $1", result.proposal.task_id
    )
    assert task[0]["status"] == "cancelled"


async def test_citations_must_come_from_tool_results(database: tuple[Database, str]) -> None:
    db, name = database
    model, calls = fake_model(lambda n, records: assessment_json(records, cite_unknown=n == 1))
    result = await assess_case(db, await case_id(name, "SYN-00004"), llm=LLM, model=model)
    assert calls["n"] == 2  # first answer cited an unknown record -> one correction
    assert result.proposal is not None

    model, _ = fake_model(lambda _n, records: assessment_json(records, cite_unknown=True))
    with pytest.raises(AssessmentFailedError) as info:
        await assess_case(db, await case_id(name, "SYN-00005"), llm=LLM, model=model)
    assert info.value.error_code == "invalid_output"


async def test_tool_data_is_minimised(database: tuple[Database, str]) -> None:
    db, name = database
    async with db.session() as session:
        consumer = await load_consumer(session, await case_id(name, "SYN-00001"))
    dumped = consumer.model_dump_json()
    assert "ssn_on_file" in dumped and "encrypted_ssn" not in dumped
    assert "contact_data" not in dumped and "example.com" not in dumped


async def test_refusal_is_recorded(database: tuple[Database, str]) -> None:
    db, name = database
    target = await case_id(name, "SYN-00006")
    with pytest.raises(AssessmentFailedError) as info:
        await assess_case(db, target, llm=LLM, model=raising_model(ContentFilterError("no")))
    assert info.value.error_code == "model_refusal"
    events = await fetch(name, "SELECT event_type FROM case_events WHERE case_id = $1", target)
    assert [e["event_type"] for e in events] == ["case_assessment.failed"]


async def test_unknown_case_and_missing_key_write_nothing(
    database: tuple[Database, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, name = database
    with pytest.raises(NotFoundError):
        await assess_case(db, uuid4(), llm=LLM, model=fake_model()[0])
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigurationError):
        await assess_case(db, await case_id(name, "SYN-00002"), llm=LLM)
    assert (await fetch(name, "SELECT count(*) FROM agent_executions"))[0][0] == 0
