"""Case assessment service on a fresh migrated + seeded database, with fake models (no API cost)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import date
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr
from pydantic_ai.exceptions import ContentFilterError, ModelHTTPError

from app.agents.case_assessment.agent import build_user_prompt
from app.agents.case_assessment.context import load_case_context
from app.core.config import DatabaseSettings, LlmSettings
from app.core.errors import ConfigurationError, NotFoundError
from app.db.session import Database
from app.services.case_assessment import (
    AssessmentFailedError,
    AssessmentUnavailableError,
    assess_case,
)
from tests.support.fake_llm import assessment_json, fake_model, raising_model
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.integration

LLM = LlmSettings(_env_file=None)  # type: ignore[call-arg]


@pytest.fixture(scope="session")
async def seeded_db(scratch: ScratchDatabases) -> str:
    name = await scratch.create("assess")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    result = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert result.returncode == 0, result.stderr
    return name


@pytest.fixture
async def database(seeded_db: str) -> AsyncIterator[Database]:
    db = Database(DatabaseSettings(url=SecretStr(app_sqlalchemy_url(seeded_db))))
    yield db
    await db.dispose()


@pytest.fixture
async def conn(seeded_db: str) -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(app_dsn(seeded_db))
    yield connection
    await connection.close()


async def case_id(conn: asyncpg.Connection, number: str) -> UUID:
    return await conn.fetchval("SELECT id FROM cases WHERE case_number = $1", number)


async def test_successful_assessment_is_saved_on_the_case(
    database: Database, conn: asyncpg.Connection
) -> None:
    target = await case_id(conn, "SYN-00002")
    model, _ = fake_model()
    result = await assess_case(database, target, llm=LLM, model=model)

    event = await conn.fetchrow("SELECT * FROM case_events WHERE id = $1", result.case_event_id)
    assert event["case_id"] == target
    assert event["event_type"] == "case_assessment.completed"
    assert event["actor_type"] == "agent"
    assert event["actor_id"] == result.execution_id
    payload = json.loads(event["payload"])
    assert payload["requires_attorney_review"] is True
    assert payload["agent"]["stable_name"] == "case_assessment"
    assert payload["agent"]["version"] == 1
    assert payload["model"] == {
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "effort": "medium",
    }
    assert payload["assessment"]["confidence"] == "medium"
    assert payload["usage"]["requests"] == 1

    execution = await conn.fetchrow(
        "SELECT * FROM agent_executions WHERE id = $1", result.execution_id
    )
    assert execution["status"] == "completed"
    assert execution["case_id"] == target
    assert execution["started_at"] is not None and execution["finished_at"] is not None


async def test_rerunning_adds_a_new_assessment(
    database: Database, conn: asyncpg.Connection
) -> None:
    target = await case_id(conn, "SYN-00004")
    first = await assess_case(database, target, llm=LLM, model=fake_model()[0])
    second = await assess_case(database, target, llm=LLM, model=fake_model()[0])
    assert first.case_event_id != second.case_event_id
    count = await conn.fetchval(
        "SELECT count(*) FROM case_events WHERE case_id = $1 AND event_type = $2",
        target,
        "case_assessment.completed",
    )
    assert count == 2  # history is kept, nothing overwritten


async def assert_recorded_failure(conn: asyncpg.Connection, target: UUID, error_code: str) -> None:
    execution = await conn.fetchrow(
        "SELECT id, status, finished_at FROM agent_executions WHERE case_id = $1 "
        "ORDER BY created_at DESC LIMIT 1",
        target,
    )
    assert execution["status"] == "failed" and execution["finished_at"] is not None
    events = await conn.fetch(
        "SELECT event_type, payload FROM case_events WHERE correlation_id = $1", execution["id"]
    )
    assert [e["event_type"] for e in events] == ["case_assessment.failed"]
    assert json.loads(events[0]["payload"]) == {"error_code": error_code}


async def test_invalid_citations_fail_and_save_no_assessment(
    database: Database, conn: asyncpg.Connection
) -> None:
    target = await case_id(conn, "SYN-00001")
    model, calls = fake_model(lambda _n, records: assessment_json(records, cite_unknown=True))
    with pytest.raises(AssessmentFailedError) as info:
        await assess_case(database, target, llm=LLM, model=model)
    assert info.value.error_code == "invalid_output"
    assert calls["n"] == 2
    await assert_recorded_failure(conn, target, "invalid_output")


async def test_model_refusal_is_recorded(database: Database, conn: asyncpg.Connection) -> None:
    target = await case_id(conn, "SYN-00003")
    with pytest.raises(AssessmentFailedError) as info:
        await assess_case(
            database, target, llm=LLM, model=raising_model(ContentFilterError("declined"))
        )
    assert info.value.error_code == "model_refusal"
    await assert_recorded_failure(conn, target, "model_refusal")


async def test_provider_outage_is_transient(database: Database, conn: asyncpg.Connection) -> None:
    target = await case_id(conn, "SYN-00005")
    with pytest.raises(AssessmentUnavailableError) as info:
        await assess_case(
            database, target, llm=LLM, model=raising_model(ModelHTTPError(529, "claude"))
        )
    assert info.value.error_code == "provider_http_529"
    await assert_recorded_failure(conn, target, "provider_http_529")


async def test_unknown_case_creates_nothing(database: Database, conn: asyncpg.Connection) -> None:
    before = await conn.fetchval("SELECT count(*) FROM agent_executions")
    with pytest.raises(NotFoundError):
        await assess_case(database, uuid4(), llm=LLM, model=fake_model()[0])
    assert await conn.fetchval("SELECT count(*) FROM agent_executions") == before


async def test_missing_api_key_fails_before_any_write(
    database: Database, conn: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    before = await conn.fetchval("SELECT count(*) FROM agent_executions")
    with pytest.raises(ConfigurationError):
        await assess_case(
            database,
            await case_id(conn, "SYN-00006"),
            llm=LlmSettings(_env_file=None),  # type: ignore[call-arg]
        )
    assert await conn.fetchval("SELECT count(*) FROM agent_executions") == before


async def test_context_includes_dob_but_never_the_ssn(
    database: Database, conn: asyncpg.Connection
) -> None:
    target = await case_id(conn, "SYN-00001")  # seeded consumer born 1980-03-14
    async with database.session() as session:
        context = await load_case_context(session, target)
    assert context.consumer.date_of_birth == date(1980, 3, 14)
    prompt = build_user_prompt(context)
    assert '"date_of_birth": "1980-03-14"' in prompt
    assert "ssn" not in prompt.replace("ssn_on_file", "")
