"""The `await` step on Temporal's time-skipping test server, with the TEST-ONLY playbook
(tests/support/await_playbook.py): wait for answer_filed / counterclaim_filed or 28 days.

Fresh migrated + seeded database per test. SYN-00002 (an Ohio consumer: the case time zone is
America/New_York) gets a `service_completed` case event two days ago - the counting start.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from pydantic import SecretStr
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.client import WorkflowExecutionStatus, WorkflowHandle, WorkflowUpdateFailedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from app.core.config import DatabaseSettings, Settings
from app.db.session import Database
from app.orchestration.registry import WORKFLOWS, bound_activities
from app.orchestration.worker import build_worker
from app.services.approvals import submit_decision
from app.services.deadlines import open_deadlines
from app.workflows.case_lifecycle import CaseLifecycleWorkflow
from app.workflows.contracts.lifecycle import LifecycleInput, LifecycleProgress, ReportEventInput
from tests.support.await_playbook import DEADLINE_DAYS, WORKFLOW_KEY, install
from tests.support.firm_config import load_firm_config
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)
from tests.unit.test_rules_and_pii import key as new_pii_key

pytestmark = pytest.mark.integration
NY = ZoneInfo("America/New_York")


@pytest.fixture
async def env(scratch: ScratchDatabases, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    temporal = await WorkflowEnvironment.start_time_skipping(plugins=[PydanticAIPlugin()])
    name = await scratch.create("await")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    url = app_sqlalchemy_url(name)
    db = Database(DatabaseSettings(url=SecretStr(url)))
    await load_firm_config(db)
    await install(db)
    settings = Settings(
        database=DatabaseSettings(url=SecretStr(url)),
        pii_encryption_key=SecretStr(new_pii_key()),
        storage_dir=tmp_path / "objects",
    )
    task_queue = f"await-{uuid4().hex[:8]}"
    worker = build_worker(
        temporal.client, task_queue=task_queue, activities=bound_activities(db, settings)
    )
    try:
        async with worker:
            yield {"name": name, "db": db, "temporal": temporal, "task_queue": task_queue}
    finally:
        await db.dispose()
        await temporal.shutdown()


async def fetch(env: dict[str, Any], sql: str, *args: Any) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(app_dsn(env["name"]))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def user(env: dict[str, Any], email: str) -> UUID:
    return (await fetch(env, "SELECT id FROM users WHERE email = $1", email))[0]["id"]


async def until(
    handle: WorkflowHandle[Any, Any], check: Callable[[LifecycleProgress], bool]
) -> LifecycleProgress:
    async with asyncio.timeout(30):
        while True:
            progress = await handle.query(CaseLifecycleWorkflow.progress)
            if check(progress):
                return progress
            await asyncio.sleep(0.2)


async def start(
    env: dict[str, Any],
    *,
    served: datetime | None = None,
    service_verified: bool = True,
    record_service: bool = True,
) -> tuple[WorkflowHandle[Any, Any], UUID, datetime]:
    """SYN-00002 served two days ago, then the test playbook, stopped at its first approval.

    `served` overrides that service timestamp. `service_verified` false is a vendor return
    nobody has confirmed. `record_service` false reuses the service already on the case.
    """
    target = (await fetch(env, "SELECT id FROM cases WHERE case_number = 'SYN-00002'"))[0]["id"]
    served = datetime.now(UTC) - timedelta(days=2) if served is None else served
    if record_service:
        await fetch(
            env,
            "INSERT INTO case_events (case_id, event_type, actor_type, payload, occurred_at) "
            "VALUES ($1, 'service_completed', 'system', $2::jsonb, $3)",
            target,
            json.dumps({"verified": service_verified}),
            served,
        )
    handle = await env["temporal"].client.start_workflow(
        CaseLifecycleWorkflow.run,
        LifecycleInput(case_id=target, workflow_key=WORKFLOW_KEY),
        id=f"await-test-{uuid4().hex}",
        task_queue=env["task_queue"],
    )
    await until(handle, lambda p: p.state == "awaiting_approval" and p.step == "ready")
    return handle, target, served


async def approve(env: dict[str, Any], handle: WorkflowHandle[Any, Any]) -> None:
    progress = await handle.query(CaseLifecycleWorkflow.progress)
    await submit_decision(
        env["temporal"].client, env["db"], approval_id=progress.pending_approval_id,
        reviewer_user_id=await user(env, "reviewer@example.com"), decision="approve", notes=None,
    )  # fmt: skip


async def report(
    env: dict[str, Any], handle: WorkflowHandle[Any, Any], event: str, **fields: Any
) -> Any:
    fields.setdefault("reported_by_user_id", await user(env, "operator@example.com"))
    if event in ("answer_filed", "counterclaim_filed", "held_filing"):
        fields.setdefault("occurred_on", datetime.now(NY).date())
    return await handle.execute_update(
        CaseLifecycleWorkflow.report_event, ReportEventInput(event_type=event, **fields)
    )


async def deadline(env: dict[str, Any], target: UUID) -> asyncpg.Record:
    [row] = await fetch(env, "SELECT * FROM case_deadlines WHERE case_id = $1", target)
    return row


async def events(env: dict[str, Any], target: UUID, kind: str) -> list[dict[str, Any]]:
    rows = await fetch(
        env, "SELECT payload FROM case_events WHERE case_id = $1 AND event_type = $2 "
        "ORDER BY recorded_at", target, kind,
    )  # fmt: skip
    return [json.loads(r["payload"]) for r in rows]


async def waiting(handle: WorkflowHandle[Any, Any]) -> LifecycleProgress:
    return await until(handle, lambda p: p.state == "waiting" and p.step == "await_answer")


async def replay(env: dict[str, Any], workflow_id: str) -> None:
    replayer = Replayer(workflows=WORKFLOWS, plugins=[PydanticAIPlugin()])
    history = await env["temporal"].client.get_workflow_handle(workflow_id).fetch_history()
    await replayer.replay_workflow(history)


# ---------------------------------------------------------------- tests


async def test_the_event_first_ends_the_wait_and_cancels_the_deadline(env: dict[str, Any]) -> None:
    handle, target, served = await start(env)
    await approve(env, handle)
    progress = await waiting(handle)
    row = await deadline(env, target)
    assert row["status"] == "open" and row["jurisdiction_timezone"] == "America/New_York"
    due = served.astimezone(NY).date() + timedelta(days=DEADLINE_DAYS)
    inputs = json.loads(row["calculation_inputs"])
    assert inputs["due_date"] == due.isoformat()
    assert inputs["rule"] == "test.answer_period@v1" and inputs["events"] == [
        "answer_filed", "counterclaim_filed", "held_filing",
    ]  # fmt: skip
    assert row["due_at"] == datetime.combine(due + timedelta(days=1), datetime.min.time(), NY)
    assert progress.waiting_until == row["due_at"]
    [shown] = await open_deadlines(env["db"], target)  # what `make case-status` prints
    assert (shown["due_date"], shown["rule"]) == (due.isoformat(), "test.answer_period@v1")
    assert any("runs out at the end of" in line for line in shown["explanation"])

    reported = await report(env, handle, "answer_filed", note="Answer received from the court.")
    assert reported.verified and reported.hold is None  # no hold: it only ends the await
    result = await handle.result()
    assert result.ending == "answered"
    assert (await deadline(env, target))["status"] == "cancelled"
    [cancelled] = await events(env, target, "deadline.cancelled")
    assert cancelled["reason"] == "event" and cancelled["event"] == "answer_filed"
    [answer] = await events(env, target, "answer_filed")
    assert (
        answer["verified"] is True and answer["occurred_on"] == datetime.now(NY).date().isoformat()
    )
    await replay(env, handle.id)


async def test_the_deadline_first_is_elapsed_and_completes_the_deadline(
    env: dict[str, Any],
) -> None:
    handle, target, _ = await start(env)
    await approve(env, handle)
    await waiting(handle)
    await env["temporal"].sleep(timedelta(days=DEADLINE_DAYS + 2))  # time-skipping server
    await until(handle, lambda p: p.state == "awaiting_approval" and p.step == "no_answer_review")
    row = await deadline(env, target)
    assert row["status"] == "completed" and row["completed_at"] is not None
    assert len(await events(env, target, "deadline.elapsed")) == 1
    explanation = json.loads(row["calculation_inputs"])["explanation"]
    assert any("count 28 calendar days" in line for line in explanation)
    await handle.terminate("test done")


async def test_an_event_reported_before_the_step_counts_at_once(env: dict[str, Any]) -> None:
    handle, target, _ = await start(env)
    await report(env, handle, "counterclaim_filed",
                 reported_by_user_id=await user(env, "attorney@example.com"))  # fmt: skip
    await approve(env, handle)
    result = await handle.result()  # no wait at all
    assert result.ending == "counterclaimed"
    assert (await deadline(env, target))["status"] == "cancelled"
    await replay(env, handle.id)


async def test_a_same_day_answer_reported_before_the_step_counts(env: dict[str, Any]) -> None:
    """Service at 10:00 and an answer dated that same day, reported during the earlier approval.

    The answer is stored at local midnight, before the service instant. The await must still
    take it. Comparing the two instants misses it, and the case then waits out the period.
    """
    served = datetime(2026, 11, 20, 10, 0, tzinfo=NY)
    handle, target, _ = await start(env, served=served)
    await report(env, handle, "answer_filed", occurred_on=date(2026, 11, 20))
    [answer] = await fetch(
        env,
        "SELECT occurred_at FROM case_events WHERE case_id = $1 AND event_type = 'answer_filed'",
        target,
    )
    assert answer["occurred_at"] < served  # midnight that day, the case this test exists for
    await approve(env, handle)
    async with asyncio.timeout(30):
        result = await handle.result()
    assert result.ending == "answered"
    assert (await deadline(env, target))["status"] == "cancelled"
    [cancelled] = await events(env, target, "deadline.cancelled")
    assert cancelled["reason"] == "event" and cancelled["event"] == "answer_filed"
    assert await events(env, target, "deadline.elapsed") == []
    await replay(env, handle.id)


async def test_an_answer_reported_during_the_wait_must_fall_in_the_window(
    env: dict[str, Any],
) -> None:
    """A report that arrives while the step is waiting uses the same dates as the lookback."""
    served = datetime(2026, 11, 20, 10, 0, tzinfo=NY)
    handle, target, _ = await start(env, served=served)
    await approve(env, handle)
    await waiting(handle)
    await report(env, handle, "answer_filed", occurred_on=date(2026, 11, 19))
    assert (await handle.query(CaseLifecycleWorkflow.progress)).state == "waiting"
    assert (await deadline(env, target))["status"] == "open"
    await report(env, handle, "answer_filed", occurred_on=date(2026, 11, 20))
    async with asyncio.timeout(30):
        result = await handle.result()
    assert result.ending == "answered"
    [cancelled] = await events(env, target, "deadline.cancelled")
    assert cancelled["reason"] == "event" and cancelled["event"] == "answer_filed"


async def test_an_answer_dated_after_the_due_date_does_not_count(env: dict[str, Any]) -> None:
    """October 1 plus 28 days, start day excluded, is October 29. October 30 is the next day."""
    handle, target, _ = await start(env, served=datetime(2026, 10, 1, 10, 0, tzinfo=NY))
    await report(env, handle, "answer_filed", occurred_on=date(2026, 10, 30))
    await approve(env, handle)
    await until(handle, lambda p: p.state == "awaiting_approval" and p.step == "no_answer_review")
    assert (await deadline(env, target))["status"] == "completed"
    assert await events(env, target, "deadline.cancelled") == []
    await handle.terminate("test done")


async def test_an_unverified_service_does_not_start_the_clock(env: dict[str, Any]) -> None:
    handle, target, _ = await start(env, service_verified=False)
    await approve(env, handle)
    progress = await until(handle, lambda p: p.state == "escalated")
    assert "No verified service_completed" in (progress.escalation_reason or "")
    assert await fetch(env, "SELECT id FROM case_deadlines WHERE case_id = $1", target) == []
    await handle.terminate("test done")


async def test_a_later_unverified_service_does_not_replace_a_verified_one(
    env: dict[str, Any],
) -> None:
    served = datetime(2026, 11, 20, 10, 0, tzinfo=NY)
    handle, target, _ = await start(env, served=served)
    [verified] = await fetch(
        env,
        "SELECT id FROM case_events WHERE case_id = $1 AND event_type = 'service_completed'",
        target,
    )
    await fetch(
        env,
        "INSERT INTO case_events (case_id, event_type, actor_type, payload, occurred_at) "
        "VALUES ($1, 'service_completed', 'vendor', $2::jsonb, $3)",
        target,
        json.dumps({"verified": False, "source": "vendor"}),
        datetime(2026, 11, 21, 15, 0, tzinfo=NY),
    )
    await report(env, handle, "answer_filed", occurred_on=date(2026, 11, 20))
    await approve(env, handle)
    async with asyncio.timeout(30):
        result = await handle.result()
    assert result.ending == "answered"
    assert (await deadline(env, target))["source_event_id"] == verified["id"]


async def test_a_routing_hold_interrupts_the_wait_and_cancels_the_deadline(
    env: dict[str, Any],
) -> None:
    handle, target, _ = await start(env)
    await approve(env, handle)
    await waiting(handle)
    reported = await report(env, handle, "bankruptcy_notice")
    assert reported.hold is not None and reported.hold.hold_type == "bankruptcy"
    result = await handle.result()
    assert result.ending == "routed"
    [cancelled] = await events(env, target, "deadline.cancelled")
    assert cancelled["reason"] == "interrupted"
    assert (await deadline(env, target))["status"] == "cancelled"


async def test_a_vendor_report_is_verified_when_verification_is_not_required(
    env: dict[str, Any],
) -> None:
    """D74: a vendor feed is verified when the event does not need verification, and it counts."""
    handle, target, _ = await start(env, service_verified=False)
    recorded = await report(
        env, handle, "service_completed", source="vendor", reported_by_user_id=None,
        source_reference="process-server return 4",
    )  # fmt: skip
    assert recorded.verified is True
    payloads = await events(env, target, "service_completed")
    vendor = next(payload for payload in payloads if payload.get("source") == "vendor")
    assert vendor["verified"] is True and vendor["needs_verification"] is False
    await approve(env, handle)
    await waiting(handle)  # the verified vendor return starts the clock
    await handle.terminate("test done")


async def test_an_agent_report_that_needs_verification_does_not_resolve(
    env: dict[str, Any],
) -> None:
    handle, target, _ = await start(env)
    await approve(env, handle)
    await waiting(handle)
    unverified = await report(
        env, handle, "answer_filed", source="agent", reported_by_user_id=None,
        source_reference="mail-sorting run 1",
    )  # fmt: skip
    assert unverified.verified is False
    await asyncio.sleep(1)
    assert (await handle.query(CaseLifecycleWorkflow.progress)).state == "waiting"  # still waiting
    [recorded] = await events(env, target, "answer_filed")
    assert recorded["verified"] is False and recorded["source"] == "agent"
    # A person with an allowed role, then: it counts.
    await report(env, handle, "counterclaim_filed",
                 reported_by_user_id=await user(env, "attorney@example.com"))  # fmt: skip
    assert (await handle.result()).ending == "counterclaimed"


async def test_an_unverified_report_still_opens_its_protective_hold(env: dict[str, Any]) -> None:
    """D40 / D75: an unverified report can make a case safer (its hold opens at once), but
    never move it: it resolves no await and routes nothing - only a verified report routes."""
    handle, target, _ = await start(env)
    await approve(env, handle)
    await waiting(handle)
    reported = await report(
        env, handle, "bankruptcy_notice", source="vendor", reported_by_user_id=None,
        source_reference="docket feed item 7",
    )  # fmt: skip
    assert reported.verified is False
    assert reported.hold is not None and reported.hold.hold_type == "bankruptcy"
    [hold] = await fetch(env, "SELECT * FROM case_holds WHERE case_id = $1", target)
    assert hold["status"] == "active" and hold["hold_type"] == "bankruptcy"
    [notice] = await events(env, target, "bankruptcy_notice")
    assert notice["verified"] is False and notice["source"] == "vendor"
    await waiting(handle)  # D75: not routed - still waiting at the await
    assert await events(env, target, "deadline.cancelled") == []  # nor interrupted
    # a person's (verified) report routes it
    await report(env, handle, "bankruptcy_notice")
    assert (await handle.result()).ending == "routed"


async def test_who_may_report_and_dated_events_are_checked(env: dict[str, Any]) -> None:
    handle, _, _ = await start(env)
    with pytest.raises(WorkflowUpdateFailedError):  # counterclaim_filed: attorneys only
        await report(env, handle, "counterclaim_filed")
    with pytest.raises(WorkflowUpdateFailedError):  # dated: occurred_on is required
        await handle.execute_update(
            CaseLifecycleWorkflow.report_event,
            ReportEventInput(event_type="answer_filed",
                             reported_by_user_id=await user(env, "operator@example.com")),
        )  # fmt: skip
    with pytest.raises(WorkflowUpdateFailedError):  # not in the future
        await report(env, handle, "answer_filed", occurred_on=date.today() + timedelta(days=9))
    await handle.terminate("test done")


async def test_an_answer_reported_after_the_deadline_but_dated_before_escalates(
    env: dict[str, Any],
) -> None:
    handle, target, _ = await start(env)
    await approve(env, handle)
    await waiting(handle)
    await env["temporal"].sleep(timedelta(days=DEADLINE_DAYS + 2))
    await until(handle, lambda p: p.step == "no_answer_review")
    # Filed (by its real date) today - well before the deadline - but reported only now (D33).
    await report(env, handle, "answer_filed")
    progress = await until(handle, lambda p: p.state == "escalated")
    assert "reported after it ran out" in (progress.escalation_reason or "")
    assert len(await events(env, target, "event.reported_late")) == 1
    await handle.terminate("test done")


async def test_an_answer_that_already_resolved_an_await_does_not_resolve_the_next_one(
    env: dict[str, Any],
) -> None:
    handle, target, _ = await start(env)
    await approve(env, handle)
    await waiting(handle)
    await report(env, handle, "answer_filed")
    assert (await handle.result()).ending == "answered"
    await replay(env, handle.id)

    again, _, _ = await start(env, record_service=False)
    await approve(env, again)
    # The time-skipping server may run the new deadline out. Either way the old answer
    # must not resolve it: only the first run's deadline was cancelled by that event.
    async with asyncio.timeout(15):
        while True:
            opened = await fetch(env, "SELECT id FROM case_deadlines WHERE case_id = $1", target)
            status = (await again.describe()).status
            if len(opened) >= 2 or status != WorkflowExecutionStatus.RUNNING:
                break
            await asyncio.sleep(0.2)
    cancelled = await events(env, target, "deadline.cancelled")
    assert [row["reason"] for row in cancelled] == ["event"]
    if status == WorkflowExecutionStatus.RUNNING:
        await again.terminate("test done")
    else:
        result = await again.result()
        raise AssertionError(f"second await ended as {result.ending}")


async def test_an_answer_dated_before_service_is_not_a_late_report(env: dict[str, Any]) -> None:
    served = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)  # 10:00 in Ohio
    handle, target, _ = await start(env, served=served)
    await approve(env, handle)
    await waiting(handle)
    await env["temporal"].sleep(timedelta(days=DEADLINE_DAYS + 2))
    await until(handle, lambda p: p.step == "no_answer_review")
    await report(env, handle, "answer_filed", occurred_on=date(2026, 10, 1))
    progress = await handle.query(CaseLifecycleWorkflow.progress)
    assert progress.state == "awaiting_approval"
    assert await events(env, target, "event.reported_late") == []
    await handle.terminate("test done")


async def test_a_late_report_that_also_opens_a_hold_still_escalates(env: dict[str, Any]) -> None:
    handle, target, _ = await start(env)
    await approve(env, handle)
    await waiting(handle)
    await env["temporal"].sleep(timedelta(days=DEADLINE_DAYS + 2))
    await until(handle, lambda p: p.step == "no_answer_review")
    await report(env, handle, "held_filing")
    progress = await until(handle, lambda p: p.state == "escalated")
    assert "reported after it ran out" in (progress.escalation_reason or "")
    assert "bankruptcy hold opened" in (progress.escalation_reason or "")
    holds = await fetch(env, "SELECT hold_type FROM case_holds WHERE case_id = $1", target)
    assert [row["hold_type"] for row in holds] == ["bankruptcy"]
    await handle.terminate("test done")


async def test_a_reporter_the_event_allows_can_open_its_hold(env: dict[str, Any]) -> None:
    handle, _, _ = await start(env)
    await approve(env, handle)
    await waiting(handle)
    viewer = await user(env, "client.viewer@example.com")
    reported = await report(env, handle, "viewer_notice", reported_by_user_id=viewer)
    assert reported.hold is not None and reported.hold.hold_type == "dispute"
    progress = await handle.query(CaseLifecycleWorkflow.progress)
    assert progress.state == "waiting"
    await handle.terminate("test done")
