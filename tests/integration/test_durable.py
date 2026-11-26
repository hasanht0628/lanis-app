"""Durable intake (+ starting case lifecycles) on the real local Temporal server, fresh DB, fake
models (no cost).

The worker runs in-process with DB-bound activities pointing at a scratch database; the durable
agents' models are replaced via `set_model_override` (agents are imported passed-through the
workflow sandbox, so workflow and activities see the same override).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from pydantic import SecretStr
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from pydantic_ai.exceptions import ContentFilterError, ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.worker import Replayer

from app.agents.case_tools.tools import set_tool_database
from app.agents.models import set_model_override
from app.core.config import DatabaseSettings, Settings, get_settings
from app.db.session import Database
from app.orchestration.client import build_data_converter, connect_temporal
from app.orchestration.registry import WORKFLOWS, bound_activities
from app.orchestration.worker import build_worker
from app.services.approvals import submit_decision
from app.workflows.case_lifecycle import CaseLifecycleWorkflow
from app.workflows.contracts.intake import IntakeInput
from app.workflows.contracts.lifecycle import LifecycleInput, ReportEventInput
from app.workflows.intake import PlacementIntakeWorkflow
from tests.support.await_playbook import WORKFLOW_KEY as AWAIT_WORKFLOW_KEY
from tests.support.await_playbook import install as install_await_playbook
from tests.support.durable import outcomes_by_case, subset_file
from tests.support.fake_checklist import fake_checklist_model
from tests.support.fake_extractor import fake_extractor_model
from tests.support.firm_config import load_firm_config
from tests.support.intake_expectations import PLACEMENT_FILE, score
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
async def env(scratch: ScratchDatabases, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    name = await scratch.create("durable")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    url = app_sqlalchemy_url(name)
    db = Database(DatabaseSettings(url=SecretStr(url)))
    await load_firm_config(db)
    settings = Settings(
        database=DatabaseSettings(url=SecretStr(url)),
        pii_encryption_key=SecretStr(new_pii_key()),
        storage_dir=tmp_path / "objects",
    )
    client = await connect_temporal(get_settings().temporal)
    set_tool_database(db)
    yield {"name": name, "db": db, "settings": settings, "client": client}
    set_tool_database(None)
    await db.dispose()


@pytest.fixture(autouse=True)
def fake_models() -> Iterator[None]:
    set_model_override("notes_extraction", fake_extractor_model())
    set_model_override("pre_demand_checklist", fake_checklist_model()[0])
    yield
    set_model_override("notes_extraction", None)
    set_model_override("pre_demand_checklist", None)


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
        assert result.outcomes == {"ACCEPT": 139, "FLAG": 12, "REJECT": 4, "ROUTE": 1, "HOLD": 3}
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


async def test_lifecycle_true_starts_every_created_case(
    env: dict[str, Any], tmp_path: Path
) -> None:
    path = subset_file(tmp_path, {"004550699", "000505617", "002087480"})  # accept, flag, reject
    task_queue = f"durable-{uuid4().hex[:8]}"
    query = (
        "SELECT c.case_number, c.id FROM agent_plans p JOIN cases c ON c.id = p.case_id "
        "WHERE c.case_number = ANY($1::text[])"
    )
    numbers = ["NPF-004550699", "NPF-000505617", "NPF-002087480"]
    async with worker(env, task_queue):
        result = await env["client"].execute_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code="NPF", file_path=str(path), lifecycle=True),
            id=f"intake-test-{uuid4().hex}",
            task_queue=task_queue,
        )
        assert result.outcomes == {"ACCEPT": 1, "FLAG": 1, "REJECT": 1}
        # Each created case got its own lifecycle workflow (detached child); none for the reject.
        async with asyncio.timeout(60):
            while len(rows := await fetch(env, query, numbers)) < 2:  # noqa: ASYNC110
                await asyncio.sleep(0.3)
        for row in rows:
            await env["client"].get_workflow_handle(f"lifecycle-{row['id']}").terminate("test done")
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


# ---------------------------------------------------------------- lifecycle on the real server


async def test_a_pending_lifecycle_approval_survives_a_worker_restart(env: dict[str, Any]) -> None:
    case_id = (await fetch(env, "SELECT id FROM cases WHERE case_number = 'SYN-00002'"))[0]["id"]
    attorney = (await fetch(env, "SELECT id FROM users WHERE email = 'attorney@example.com'"))[0][
        "id"
    ]
    task_queue = f"durable-{uuid4().hex[:8]}"

    async def progress_until(handle: Any, state: str) -> Any:
        async with asyncio.timeout(60):
            while (p := await handle.query(CaseLifecycleWorkflow.progress)).state != state:  # noqa: ASYNC110
                await asyncio.sleep(0.3)
        return p

    async with worker(env, task_queue):
        handle = await env["client"].start_workflow(
            CaseLifecycleWorkflow.run,
            LifecycleInput(case_id=case_id),
            id=f"lifecycle-test-{uuid4().hex}",
            task_queue=task_queue,
        )
        waiting = await progress_until(handle, "awaiting_approval")
    # No worker at all while the attorney decides: the workflow just waits in Temporal.
    assert (await handle.describe()).status == WorkflowExecutionStatus.RUNNING
    async with worker(env, task_queue):  # a new worker picks it up
        await submit_decision(
            env["client"],
            env["db"],
            approval_id=waiting.pending_approval_id,
            reviewer_user_id=attorney,
            decision="approve",
            notes=None,
        )
        done = await progress_until(handle, "waiting")  # notice mailed, pre-suit timer running
        assert done.stage == "pre_suit_collection" and done.waiting_until is not None
        await replay_all(env["client"], handle.id)
        await handle.terminate("test done")
    mails = await fetch(env, "SELECT count(*) FROM communications WHERE case_id = $1", case_id)
    assert mails[0][0] == 1  # mailed exactly once


async def test_an_await_survives_a_worker_restart(env: dict[str, Any]) -> None:
    """The TEST-ONLY "answer or 28 days" playbook on the real server: the worker goes away while
    the await waits; a new worker picks it up and the answer still ends it."""
    await install_await_playbook(env["db"])
    target = (await fetch(env, "SELECT id FROM cases WHERE case_number = 'SYN-00002'"))[0]["id"]
    await fetch(
        env,
        "INSERT INTO case_events (case_id, event_type, actor_type, payload, occurred_at) "
        "VALUES ($1, 'service_completed', 'system', '{}'::jsonb, now() - interval '2 days')",
        target,
    )
    users = {r["email"]: r["id"] for r in await fetch(env, "SELECT email, id FROM users")}
    task_queue = f"durable-{uuid4().hex[:8]}"

    async def progress_until(handle: Any, state: str) -> Any:
        async with asyncio.timeout(60):
            while (p := await handle.query(CaseLifecycleWorkflow.progress)).state != state:  # noqa: ASYNC110
                await asyncio.sleep(0.3)
        return p

    async with worker(env, task_queue):
        handle = await env["client"].start_workflow(
            CaseLifecycleWorkflow.run,
            LifecycleInput(case_id=target, workflow_key=AWAIT_WORKFLOW_KEY),
            id=f"lifecycle-test-{uuid4().hex}",
            task_queue=task_queue,
        )
        ready = await progress_until(handle, "awaiting_approval")
        await submit_decision(
            env["client"], env["db"], approval_id=ready.pending_approval_id,
            reviewer_user_id=users["reviewer@example.com"], decision="approve", notes=None,
        )  # fmt: skip
        waiting = await progress_until(handle, "waiting")
        assert waiting.step == "await_answer" and waiting.waiting_until is not None
    # No worker: the 28-day timer is held by Temporal, nothing is lost.
    assert (await handle.describe()).status == WorkflowExecutionStatus.RUNNING
    async with worker(env, task_queue):  # a new worker
        await handle.execute_update(
            CaseLifecycleWorkflow.report_event,
            ReportEventInput(
                event_type="answer_filed",
                reported_by_user_id=users["operator@example.com"],
                occurred_on=datetime.now(ZoneInfo("America/New_York")).date(),
            ),
        )
        result = await handle.result()
        assert result.ending == "answered"
        await replay_all(env["client"], handle.id)
    rows = await fetch(env, "SELECT status FROM case_deadlines WHERE case_id = $1", target)
    assert [r["status"] for r in rows] == ["cancelled"]


# ---------------------------------------------------------------- the 22 client test cases

# Where each test-file case must come to rest once intake has started its lifecycle (fake vendors
# all "clear", fake checklist). (state, step) - None: rejected at intake, no case, no lifecycle.
FIRST_STOP: dict[str, tuple[str, str | None] | None] = {
    # REJECT - no case
    "004273887": None, "000263641": None, "002087480": None, "001554433": None,
    # ACCEPT - straight to the attorney pre-demand review
    "004550699": ("awaiting_approval", "attorney_pre_demand_review"),
    "003480779": ("awaiting_approval", "attorney_pre_demand_review"),
    # HOLD - work continues (holds only block what the test file says), so also pre-demand review
    "004228115": ("awaiting_approval", "attorney_pre_demand_review"),  # SCRA: no default only
    "000508218": ("awaiting_approval", "attorney_pre_demand_review"),  # dispute: no suit yet
    "002714842": ("awaiting_approval", "attorney_pre_demand_review"),  # media: no suit yet
    # ROUTE - deceased: routed to a person (probate/estate handling is not built)
    "003375429": ("escalated", None),  # before any step runs
    # FLAG - a reviewer looks first
    **{
        case: ("awaiting_approval", "intake_review")
        for case in (
            "003848386", "001697483", "003870460", "004081987", "003643250", "000505617",
            "002561840", "000640639", "004589922", "001919532", "000160998",
            "003945353",  # name may be cut off (owner decision D12)
        )
    },
}  # fmt: skip

# After every review is approved, can the validation notice be built? Not from this SAMPLE file
# (docs/case_data_decisions.md): consumers outside Ohio are refused (D7: the package is Ohio
# only), and the Ohio case lacks the account number, original creditor and itemization figures a
# full YGC file carries (D6). Each escalates at generate_notice naming why; nothing is mailed.
# (The represented consumer is refused for its state before counsel would matter.)
NOTICE_REFUSED = {
    "004228115": "is not covered by this template package",  # NJ
    "000508218": "is not covered by this template package",  # NY
    "002714842": "is not covered by this template package",  # PA
    "003848386": "is not covered by this template package",  # PA
    "001697483": "is not covered by this template package",  # NJ, represented
    "004550699": "account.creditor_at_itemization",  # OH: original creditor not in the file
}


async def test_the_22_client_test_cases_through_intake_and_lifecycle(
    env: dict[str, Any], tmp_path: Path
) -> None:
    path = subset_file(tmp_path, set(FIRST_STOP))
    task_queue = f"durable-{uuid4().hex[:8]}"
    users = {r["email"]: r["id"] for r in await fetch(env, "SELECT email, id FROM users")}

    async def handle_of(case: str) -> Any:
        row = await fetch(env, "SELECT id FROM cases WHERE case_number = $1", f"NPF-{case}")
        return env["client"].get_workflow_handle(f"lifecycle-{row[0]['id']}")

    async def settle(handle: Any) -> Any:
        resting = ("awaiting_approval", "escalated", "blocked", "waiting", "ended")
        async with asyncio.timeout(90):
            while True:
                try:
                    p = await handle.query(CaseLifecycleWorkflow.progress)
                    if p.state in resting:
                        return p
                except Exception:  # not started yet
                    pass
                await asyncio.sleep(0.3)

    async def approve(handle: Any, step: str, email: str) -> Any:
        p = await settle(handle)
        assert (p.state, p.step) == ("awaiting_approval", step), p
        await submit_decision(
            env["client"], env["db"], approval_id=p.pending_approval_id,
            reviewer_user_id=users[email], decision="approve", notes=None,
        )  # fmt: skip
        async with asyncio.timeout(60):  # wait until the workflow has moved past this approval
            while (await handle.query(CaseLifecycleWorkflow.progress)).pending_approval_id == (  # noqa: ASYNC110
                p.pending_approval_id
            ):
                await asyncio.sleep(0.2)
        return await settle(handle)

    async with worker(env, task_queue):
        result = await env["client"].execute_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code="NPF", file_path=str(path), lifecycle=True),
            id=f"intake-test-{uuid4().hex}",
            task_queue=task_queue,
        )
        assert result.outcomes == {"ACCEPT": 2, "FLAG": 12, "REJECT": 4, "ROUTE": 1, "HOLD": 3}
        assert score(await outcomes_by_case(env["name"], result.batch_id)) == []

        handles = {}
        for case, stop in FIRST_STOP.items():
            if stop is None:
                cases = await fetch(
                    env, "SELECT 1 FROM cases WHERE case_number = $1", f"NPF-{case}"
                )
                assert cases == [], f"{case} was rejected: no case, no lifecycle"
                continue
            handles[case] = await handle_of(case)
            p = await settle(handles[case])
            assert (p.state, p.step) == stop, (case, p)
        deceased = await settle(handles["003375429"])
        assert "deceased hold opened at intake" in (deceased.escalation_reason or "")

        # Approve every review on the notice path and see where each case ends up.
        for case, reason in sorted(NOTICE_REFUSED.items()):
            p = await settle(handles[case])
            if p.step == "intake_review":
                p = await approve(handles[case], "intake_review", "reviewer@example.com")
            p = await approve(handles[case], "attorney_pre_demand_review", "attorney@example.com")
            assert p.state == "escalated", (case, p)
            assert "generate_notice: failed" in (p.escalation_reason or ""), (case, p)
            assert reason in (p.escalation_reason or ""), (case, p)
        mailed = await fetch(env, "SELECT 1 FROM communications")
        assert mailed == []

        for handle in handles.values():
            await handle.terminate("test done")
