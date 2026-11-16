"""Durable intake + assessment on the real local Temporal server, fresh DB, fake models (no cost).

The worker runs in-process with DB-bound activities pointing at a scratch database; the durable
agents' models are replaced via `set_model_override` (agents are imported passed-through the
workflow sandbox, so workflow and activities see the same override).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from pydantic_ai.exceptions import ContentFilterError, ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.worker import Replayer

from app.agents.case_assessment.tools import set_tool_database
from app.agents.models import set_model_override
from app.core.config import DatabaseSettings, Settings, get_settings
from app.core.errors import PermanentBusinessError
from app.db.session import Database
from app.orchestration.client import build_data_converter, connect_temporal
from app.orchestration.registry import WORKFLOWS, bound_activities
from app.orchestration.worker import build_worker
from app.rules.repository import read_rule_file, sync_rules
from app.services.approvals import submit_decision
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
    set_tool_database(db)
    yield {"name": name, "db": db, "settings": settings, "client": client}
    set_tool_database(None)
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
    replayer = Replayer(
        workflows=WORKFLOWS,
        plugins=[PydanticAIPlugin()],
        data_converter=build_data_converter(get_settings().temporal),
    )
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

    # Everything Temporal stored for a placement (inputs, activity results, Claude prompts and
    # responses) is ciphertext: no readable payload anywhere in its history.
    history = await env["client"].get_workflow_handle(f"{workflow_id}-000263641").fetch_history()
    raw = history.to_json()
    assert "binary/encrypted" in raw or "YmluYXJ5L2VuY3J5cHRlZA" in raw
    # (Workflow ids are readable metadata by design - they must never contain consumer data.)
    for needle in ("BANKRUPTCY", "OKAFOR", "PETITION", "json/plain"):
        assert needle not in raw, f"readable payload in Temporal history: {needle}"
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
    query = (
        "SELECT c.case_number, c.id FROM approvals a JOIN cases c ON c.id = a.case_id "
        "WHERE a.status = 'pending' AND c.case_number = ANY($1::text[])"
    )
    numbers = ["NPF-004550699", "NPF-000505617", "NPF-002087480"]
    async with worker(env, task_queue):
        result = await env["client"].execute_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code="NPF", file_path=str(path), assess=True),
            id=f"intake-test-{uuid4().hex}",
            task_queue=task_queue,
        )
        assert result.outcomes == {"ACCEPT": 1, "FLAG": 1, "REJECT": 1}
        # Each created case got an assessment that now waits for a reviewer (detached child).
        async with asyncio.timeout(60):
            while len(rows := await fetch(env, query, numbers)) < 2:  # noqa: ASYNC110
                await asyncio.sleep(0.3)
        for row in rows:
            await env["client"].get_workflow_handle(f"assess-{row['id']}").terminate("test done")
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


# ---------------------------------------------------------------- assessment + approval


async def start_and_await_approval(
    env: dict[str, Any], task_queue: str, case_number: str
) -> tuple[Any, UUID, UUID]:
    """Start a CaseAssessmentWorkflow; wait until it is parked on an approval."""
    case_id = (await fetch(env, "SELECT id FROM cases WHERE case_number = $1", case_number))[0][
        "id"
    ]
    handle = await env["client"].start_workflow(
        CaseAssessmentWorkflow.run,
        AssessCaseInput(case_id=case_id),
        id=f"assess-test-{uuid4().hex}",
        task_queue=task_queue,
    )
    async with asyncio.timeout(30):
        while (progress := await handle.query(CaseAssessmentWorkflow.progress)).stage != (  # noqa: ASYNC110
            "awaiting_approval"
        ):
            await asyncio.sleep(0.2)
    assert progress.pending_approval_id is not None
    return handle, progress.pending_approval_id, case_id


async def reviewer(env: dict[str, Any], email: str) -> UUID:
    return (await fetch(env, "SELECT id FROM users WHERE email = $1", email))[0]["id"]


async def decide(env: dict[str, Any], approval_id: UUID, email: str, decision: str, notes=None):  # type: ignore[no-untyped-def]
    return await submit_decision(
        env["client"],
        env["db"],
        approval_id=approval_id,
        reviewer_user_id=await reviewer(env, email),
        decision=decision,  # type: ignore[arg-type]
        notes=notes,
    )


async def test_approval_executes_the_action_after_rechecks(env: dict[str, Any]) -> None:
    set_model_override("case_assessment", fake_model(action="place_on_hold")[0])
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        handle, approval_id, case_id = await start_and_await_approval(env, task_queue, "SYN-00002")
        # Waiting: nothing executed yet.
        assert await fetch(env, "SELECT 1 FROM case_holds WHERE case_id = $1", case_id) == []
        recorded = await decide(env, approval_id, "attorney@example.com", "approve", "Agreed.")
        assert recorded.status == "approved"
        result = await handle.result()
        await replay_all(env["client"], handle.id)

    assert result.outcome == "executed"
    hold = (await fetch(env, "SELECT * FROM case_holds WHERE case_id = $1", case_id))[0]
    assert hold["hold_type"] == "agent_proposed_hold"
    assert list(hold["restricted_capabilities"]) == [
        "file_lawsuit", "contact_consumer", "default_judgment"
    ]  # fmt: skip
    approval = (await fetch(env, "SELECT * FROM approvals WHERE id = $1", approval_id))[0]
    assert approval["status"] == "approved" and approval["decided_at"] is not None
    assert approval["reviewer_user_id"] == await reviewer(env, "attorney@example.com")
    task = (await fetch(env, "SELECT status FROM agent_tasks WHERE id = $1", result.task_id))[0]
    assert task["status"] == "completed"


async def test_rejection_never_executes(env: dict[str, Any]) -> None:
    set_model_override("case_assessment", fake_model(action="place_on_hold")[0])
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        handle, approval_id, case_id = await start_and_await_approval(env, task_queue, "SYN-00003")
        await decide(env, approval_id, "reviewer@example.com", "reject", "Not warranted.")
        result = await handle.result()
    assert result.outcome == "rejected"
    assert await fetch(env, "SELECT 1 FROM case_holds WHERE case_id = $1", case_id) == []
    task = (await fetch(env, "SELECT status FROM agent_tasks WHERE id = $1", result.task_id))[0]
    assert task["status"] == "cancelled"


async def test_request_changes_reruns_the_agent_with_feedback(env: dict[str, Any]) -> None:
    seen_feedback: list[bool] = []
    base, _ = fake_model(action="request_compliance_review")

    def respond(messages, info):  # type: ignore[no-untyped-def]
        seen_feedback.append(any("Check the balance" in str(m) for m in messages))
        return base.function(messages, info)  # type: ignore[misc]

    set_model_override("case_assessment", FunctionModel(respond, model_name="fake-feedback"))
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        handle, first_approval, case_id = await start_and_await_approval(
            env, task_queue, "SYN-00004"
        )
        await decide(
            env, first_approval, "attorney@example.com", "request_changes", "Check the balance"
        )
        async with asyncio.timeout(30):
            while (p := await handle.query(CaseAssessmentWorkflow.progress)).round < 2 or (  # noqa: ASYNC110
                p.stage != "awaiting_approval"
            ):
                await asyncio.sleep(0.2)
        assert p.pending_approval_id != first_approval
        await decide(env, p.pending_approval_id, "attorney@example.com", "approve")
        result = await handle.result()

    assert result.outcome == "executed" and result.rounds == 2
    assert seen_feedback[-1] is True  # the second run saw the reviewer's feedback
    tasks = await fetch(
        env, "SELECT status, input_refs::text AS refs FROM agent_tasks WHERE case_id = $1 "
        "ORDER BY created_at", case_id,
    )  # fmt: skip
    assert [t["status"] for t in tasks] == ["cancelled", "completed"]
    assert "revision_of_task_id" in tasks[1]["refs"]
    checks = await fetch(
        env, "SELECT check_type FROM compliance_checks WHERE case_id = $1", case_id
    )
    assert [c["check_type"] for c in checks] == ["agent_requested_review"]


async def test_invalid_and_duplicate_decisions_are_refused(env: dict[str, Any]) -> None:
    set_model_override("case_assessment", fake_model(action="place_on_hold")[0])
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        handle, approval_id, _ = await start_and_await_approval(env, task_queue, "SYN-00005")
        # An operator may not decide (role), and the workflow keeps waiting.
        with pytest.raises(PermanentBusinessError, match="lacks a role"):
            await decide(env, approval_id, "operator@example.com", "approve")
        progress = await handle.query(CaseAssessmentWorkflow.progress)
        assert progress.stage == "awaiting_approval"
        status = (await fetch(env, "SELECT status FROM approvals WHERE id = $1", approval_id))[0]
        assert status["status"] == "pending"

        await decide(env, approval_id, "attorney@example.com", "approve")
        await handle.result()
        # A second decision after the first: refused, nothing changes.
        with pytest.raises(PermanentBusinessError, match="no longer awaiting"):
            await decide(env, approval_id, "reviewer@example.com", "reject")
    approval = (await fetch(env, "SELECT status FROM approvals WHERE id = $1", approval_id))[0]
    assert approval["status"] == "approved"


async def test_active_hold_blocks_an_approved_action(env: dict[str, Any]) -> None:
    set_model_override("case_assessment", fake_model(action="request_compliance_review")[0])
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        handle, approval_id, case_id = await start_and_await_approval(env, task_queue, "SYN-00006")
        # A hold restricting this capability appears while the approval is pending.
        conn = await asyncpg.connect(app_dsn(env["name"]))
        try:
            await conn.execute(
                "INSERT INTO case_holds (case_id, hold_type, restricted_capabilities) "
                "VALUES ($1, 'manual_hold', ARRAY['request_compliance_review'])",
                case_id,
            )
        finally:
            await conn.close()
        await decide(env, approval_id, "attorney@example.com", "approve")
        result = await handle.result()
    assert result.outcome == "blocked" and "manual_hold" in result.detail
    assert await fetch(env, "SELECT 1 FROM compliance_checks WHERE case_id = $1", case_id) == []
    task = (await fetch(env, "SELECT status FROM agent_tasks WHERE id = $1", result.task_id))[0]
    assert task["status"] == "blocked"


async def test_pending_approval_survives_worker_restart(env: dict[str, Any]) -> None:
    set_model_override("case_assessment", fake_model(action="place_on_hold")[0])
    task_queue = f"durable-{uuid4().hex[:8]}"
    async with worker(env, task_queue):
        handle, approval_id, case_id = await start_and_await_approval(env, task_queue, "SYN-00001")
    # No worker at all while the approval is pending: the workflow just waits in Temporal.
    assert (await handle.describe()).status == WorkflowExecutionStatus.RUNNING
    async with worker(env, task_queue):  # a new worker
        await decide(env, approval_id, "attorney@example.com", "approve")
        result = await asyncio.wait_for(handle.result(), timeout=60)
    assert result.outcome == "executed"
    holds = await fetch(env, "SELECT count(*) FROM case_holds WHERE case_id = $1", case_id)
    assert holds[0][0] == 1  # executed exactly once
