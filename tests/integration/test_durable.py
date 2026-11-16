"""Durable intake + assessment on the real local Temporal server, fresh DB, fake models (no cost).

The worker runs in-process with DB-bound activities pointing at a scratch database; the durable
agents' models are replaced via `set_model_override` (agents are imported passed-through the
workflow sandbox, so workflow and activities see the same override).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from pydantic import SecretStr
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from pydantic_ai.exceptions import ContentFilterError, ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.worker import Replayer

from app.agents.models import set_model_override
from app.core.config import DatabaseSettings, Settings, get_settings
from app.db.session import Database
from app.orchestration.client import connect_temporal
from app.orchestration.registry import WORKFLOWS, bound_activities
from app.orchestration.worker import build_worker
from app.rules.repository import read_rule_file, sync_rules
from app.workflows.case_assessment import CaseAssessmentWorkflow
from app.workflows.contracts.assessment import AssessCaseInput
from app.workflows.contracts.intake import IntakeInput
from app.workflows.intake import PlacementIntakeWorkflow
from tests.support.durable import outcomes_by_case, subset_file
from tests.support.fake_extractor import fake_extractor_model
from tests.support.fake_llm import fake_model
from tests.support.intake_expectations import PLACEMENT_FILE, score
from tests.support.intake_fixtures import RULES_FILE
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)
from tests.unit.test_rules_and_pii import key as new_pii_key

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------- fixtures


@pytest.fixture
async def env(scratch: ScratchDatabases) -> AsyncIterator[dict[str, Any]]:
    name = await scratch.create("durable")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    url = app_sqlalchemy_url(name)
    db = Database(DatabaseSettings(url=SecretStr(url)))
    async with db.session() as session:
        await sync_rules(session, read_rule_file(RULES_FILE), source="test")
        await session.commit()
    settings = Settings(
        database=DatabaseSettings(url=SecretStr(url)),
        pii_encryption_key=SecretStr(new_pii_key()),
    )
    client = await connect_temporal(get_settings().temporal)
    yield {"name": name, "db": db, "settings": settings, "client": client}
    await db.dispose()


@pytest.fixture(autouse=True)
def fake_models() -> Iterator[None]:
    set_model_override("notes_extraction", fake_extractor_model())
    set_model_override("case_assessment", fake_model()[0])
    yield
    set_model_override("notes_extraction", None)
    set_model_override("case_assessment", None)


def worker(env: dict[str, Any], task_queue: str):  # type: ignore[no-untyped-def]
    return build_worker(
        env["client"],
        task_queue=task_queue,
        activities=bound_activities(env["db"], env["settings"]),
    )


async def fetch(env: dict[str, Any], sql: str, *args: Any) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(app_dsn(env["name"]))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def replay_all(client: Client, workflow_id: str) -> None:
    replayer = Replayer(workflows=WORKFLOWS, plugins=[PydanticAIPlugin()])
    history = await client.get_workflow_handle(workflow_id).fetch_history()
    await replayer.replay_workflow(history)


# ---------------------------------------------------------------- tests


async def test_durable_intake_of_the_whole_file(env: dict[str, Any]) -> None:
    task_queue, workflow_id = f"durable-{uuid4().hex[:8]}", f"intake-test-{uuid4().hex}"
    async with worker(env, task_queue):
        result = await env["client"].execute_workflow(
            PlacementIntakeWorkflow.run,
            # page_size 60 -> 3 workflow runs chained by continue-as-new
            IntakeInput(client_code="NPF", file_path=str(PLACEMENT_FILE), page_size=60),
            id=workflow_id,
            task_queue=task_queue,
        )
        assert result.placements == 159 and result.failed_placements == []
        assert result.outcomes == {"ACCEPT": 140, "FLAG": 11, "REJECT": 4, "ROUTE": 1, "HOLD": 3}
        assert score(await outcomes_by_case(env["name"], result.batch_id)) == []

        # Deterministic: the final run of the parent and a child both replay cleanly.
        await replay_all(env["client"], workflow_id)
        await replay_all(env["client"], f"{workflow_id}-000263641")

    description = await env["client"].get_workflow_handle(workflow_id).describe()
    assert description.status == WorkflowExecutionStatus.COMPLETED
    runs = await fetch(
        env,
        "SELECT count(*) FROM agent_executions e "
        "JOIN intake_records r ON r.id = e.intake_record_id WHERE r.batch_id = $1",
        result.batch_id,
    )
    assert runs[0][0] == 159  # exactly one extraction run per placement


async def test_assess_true_assesses_every_case_created(env: dict[str, Any], tmp_path: Path) -> None:
    path = subset_file(tmp_path, {"004550699", "000505617", "002087480"})  # accept, flag, reject
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        result = await env["client"].execute_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code="NPF", file_path=str(path), assess=True),
            id=f"intake-test-{uuid4().hex}",
            task_queue=task_queue,
        )
    assert result.outcomes == {"ACCEPT": 1, "FLAG": 1, "REJECT": 1}
    rows = await fetch(
        env,
        "SELECT c.case_number FROM case_events e JOIN cases c ON c.id = e.case_id "
        "WHERE e.event_type = 'case_assessment.completed' AND c.case_number = ANY($1::text[])",
        ["NPF-004550699", "NPF-000505617", "NPF-002087480"],
    )
    assert sorted(r["case_number"] for r in rows) == ["NPF-000505617", "NPF-004550699"]


def flaky(first_error: Exception) -> tuple[FunctionModel, dict[str, int]]:
    """Fails the first model call with `first_error`, then behaves like the fake extractor."""
    calls = {"n": 0}
    good = fake_extractor_model()

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            raise first_error
        return good.function(messages, info)  # type: ignore[misc]

    return FunctionModel(respond, model_name="flaky"), calls


async def test_provider_outage_is_retried_by_temporal(env: dict[str, Any], tmp_path: Path) -> None:
    model, calls = flaky(ModelHTTPError(529, "claude"))
    set_model_override("notes_extraction", model)
    path = subset_file(tmp_path, {"000263641"})
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        result = await env["client"].execute_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code="NPF", file_path=str(path)),
            id=f"intake-test-{uuid4().hex}",
            task_queue=task_queue,
        )
    assert calls["n"] == 2  # first attempt failed (529), Temporal retried the model activity
    assert result.outcomes == {"REJECT": 1}  # and the bankruptcy was still found


async def test_refusal_is_flagged_and_not_retried(env: dict[str, Any], tmp_path: Path) -> None:
    model, calls = flaky(ContentFilterError("declined"))
    set_model_override("notes_extraction", model)
    path = subset_file(tmp_path, {"004550699"})
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        result = await env["client"].execute_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code="NPF", file_path=str(path)),
            id=f"intake-test-{uuid4().hex}",
            task_queue=task_queue,
        )
    assert calls["n"] == 1
    assert result.outcomes == {"FLAG": 1}  # never silently accepted
    decided = await outcomes_by_case(env["name"], result.batch_id)
    assert decided["004550699"] == ("FLAG", ["extraction_failed"])


async def test_worker_crash_mid_file_resumes_without_duplicates(env: dict[str, Any]) -> None:
    task_queue, workflow_id = f"durable-{uuid4().hex[:8]}", f"intake-test-{uuid4().hex}"
    async with worker(env, task_queue):
        handle = await env["client"].start_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code="NPF", file_path=str(PLACEMENT_FILE), page_size=200),
            id=workflow_id,
            task_queue=task_queue,
        )
        async with asyncio.timeout(60):
            while (await handle.query(PlacementIntakeWorkflow.progress)).processed < 40:  # noqa: ASYNC110
                await asyncio.sleep(0.2)
    # Worker A is gone mid-file. The workflow waits in Temporal.
    assert (await handle.describe()).status == WorkflowExecutionStatus.RUNNING

    async with worker(env, task_queue):  # worker B picks it up
        result = await asyncio.wait_for(handle.result(), timeout=120)

    assert result.placements == 159 and result.failed_placements == []
    assert sum(result.outcomes.values()) == 159
    counts = await fetch(
        env,
        "SELECT (SELECT count(*) FROM agent_executions e JOIN intake_records r "
        "        ON r.id = e.intake_record_id WHERE r.batch_id = $1) AS runs, "
        "       (SELECT count(*) FROM case_events WHERE correlation_id = $1) AS decisions",
        result.batch_id,
    )
    assert counts[0]["runs"] == 159  # no placement extracted twice
    assert counts[0]["decisions"] == 155  # one decision event per case created (4 rejected)
    duplicates = await fetch(
        env,
        "SELECT case_id FROM case_events WHERE event_type = 'intake.decision' "
        "GROUP BY case_id HAVING count(*) > 1",
    )
    assert duplicates == []


async def test_assessment_workflow_success_and_refusal(env: dict[str, Any]) -> None:
    case_id = (await fetch(env, "SELECT id FROM cases WHERE case_number = 'SYN-00002'"))[0]["id"]
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        ok = await env["client"].execute_workflow(
            CaseAssessmentWorkflow.run,
            AssessCaseInput(case_id=case_id),
            id=f"assess-{case_id}",
            task_queue=task_queue,
        )
        assert ok.status == "completed" and ok.case_event_id is not None
        await replay_all(env["client"], f"assess-{case_id}")

        model, _ = flaky(ContentFilterError("declined"))
        set_model_override("case_assessment", model)
        failed = await env["client"].execute_workflow(
            CaseAssessmentWorkflow.run,
            AssessCaseInput(case_id=case_id),
            id=f"assess-{case_id}-again",
            task_queue=task_queue,
        )
    assert failed.status == "failed" and failed.error_code == "model_refusal"
    events = await fetch(
        env,
        "SELECT event_type, payload::text AS p FROM case_events WHERE correlation_id = $1",
        failed.execution_id,
    )
    assert [(e["event_type"], json.loads(e["p"])) for e in events] == [
        ("case_assessment.failed", {"error_code": "model_refusal"})
    ]
