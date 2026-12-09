# ruff: noqa: F811, E501
"""Inbound documents end to end with the FAKE agent (no API calls), on the real playbook:
ingest -> text -> extraction -> match -> proposal -> protective hold at once -> a person
verifies / corrects / rejects (docs/inbound_documents.md).

Lifecycles are started as production starts them (`lifecycle-<case id>`), so the inbound
pipeline reports to the case's own workflow; cases with no running lifecycle get the same
records directly. Uses the lifecycle suite's environment (time-skipping Temporal server).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import pytest
from temporalio.client import WorkflowHandle, WorkflowUpdateFailedError

from app.agents.models import set_model_override
from app.services import inbound
from app.workflows.case_lifecycle import CaseLifecycleWorkflow, lifecycle_workflow_id
from app.workflows.contracts.inbound import InboundDecisionInput, InboundInput, InboundProgress
from app.workflows.contracts.lifecycle import LifecycleInput
from app.workflows.inbound import InboundDocumentWorkflow, inbound_workflow_id
from tests.integration.test_lifecycle import (  # noqa: F401 - fixtures
    at_approval,
    case_id,
    decide,
    env,
    fetch,
    replay,
    temporal,
    until,
    user,
)
from tests.integration.test_litigation import days_ago, report, to_answer_period, to_service
from tests.support.fake_inbound_agent import FIXTURES, fake_inbound_model, labels

pytestmark = pytest.mark.integration
LABELS = labels()


@pytest.fixture(autouse=True)
def fake_agent() -> Iterator[None]:
    set_model_override("inbound_document", fake_inbound_model())
    yield
    set_model_override("inbound_document", None)


async def ingest(env: dict[str, Any], file: str) -> tuple[WorkflowHandle[Any, Any], UUID]:
    label = LABELS[file]
    done = await inbound.ingest(
        env["db"], env["settings"], data=(FIXTURES / file).read_bytes(),
        source=label["source"], received_on=date.fromisoformat(label["received_on"]),
    )  # fmt: skip
    handle = await env["client"].start_workflow(
        InboundDocumentWorkflow.run,
        InboundInput(item_id=done.item_id),
        id=inbound_workflow_id(done.item_id),
        task_queue=env["task_queue"],
    )
    await until_inbound(handle, lambda p: p.state == "waiting")
    return handle, done.item_id


async def until_inbound(
    handle: WorkflowHandle[Any, Any], check: Callable[[InboundProgress], bool]
) -> InboundProgress:
    import asyncio

    async with asyncio.timeout(30):
        while True:
            progress = await handle.query(InboundDocumentWorkflow.progress)
            if check(progress):
                return progress
            await asyncio.sleep(0.2)


async def decide_item(
    env: dict[str, Any], handle: WorkflowHandle[Any, Any], action: str, email: str, **extra: Any
) -> dict[str, Any]:
    return await handle.execute_update(
        InboundDocumentWorkflow.decide,
        InboundDecisionInput(action=action, user_id=await user(env, email), **extra),  # type: ignore[arg-type]
    )


async def start_lifecycle(
    env: dict[str, Any], number: str
) -> tuple[WorkflowHandle[Any, Any], UUID]:
    target = await case_id(env, number)
    handle = await env["client"].start_workflow(
        CaseLifecycleWorkflow.run, LifecycleInput(case_id=target),
        id=lifecycle_workflow_id(target), task_queue=env["task_queue"],
    )  # fmt: skip
    return handle, target


async def holds(env: dict[str, Any], target: UUID, kind: str) -> list[str]:
    rows = await fetch(env, "SELECT status FROM case_holds WHERE case_id = $1 AND hold_type = $2 "
                       "ORDER BY opened_at", target, kind)  # fmt: skip
    return [r["status"] for r in rows]


async def item_row(env: dict[str, Any], item_id: UUID) -> Any:
    [row] = await fetch(env, "SELECT * FROM ingestion_items WHERE id = $1", item_id)
    return row


async def events_named(env: dict[str, Any], target: UUID, name: str) -> list[dict[str, Any]]:
    rows = await fetch(env, "SELECT payload FROM case_events WHERE case_id = $1 AND event_type = $2 "
                       "ORDER BY recorded_at", target, name)  # fmt: skip
    return [json.loads(r["payload"]) for r in rows]


# ---------------------------------------------------------------- the dispute letter


async def test_a_dispute_letter_holds_at_once_and_only_its_verification_routes(
    env: dict[str, Any],
) -> None:
    life, target = await start_lifecycle(env, "SYN-00002")
    progress = await until(life, at_approval("attorney_pre_demand_review"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    await until(life, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")

    handle, item_id = await ingest(env, "consumer/dispute_01.pdf")
    row = await item_row(env, item_id)
    assert (row["classification"], row["match_status"], row["matched_case_id"]) == (
        "dispute_or_validation_request", "matched", target,
    )  # fmt: skip
    assert row["sha256"] and row["raw_storage_key"].startswith("inbound/")
    assert await holds(env, target, "dispute_pending") == ["active"]  # at once (D40)
    [unverified] = await events_named(env, target, "dispute_received")
    assert unverified["verified"] is False and unverified["source"] == "agent"
    assert unverified["occurred_on"] == "2026-11-18"  # the day we received it (D76)
    # D44 / D75: unverified - the case is not routed
    still = await life.query(CaseLifecycleWorkflow.progress)
    assert (still.state, still.step) == ("waiting", "wait_suit_eligibility")

    with pytest.raises(WorkflowUpdateFailedError):  # a client viewer may not report it
        await decide_item(env, handle, "confirm", "client.viewer@example.com")
    record = await decide_item(env, handle, "confirm", "operator@example.com")
    assert record["action"] == "confirm" and record["changes"] == []
    await until(life, lambda p: p.stage == "dispute_response")
    assert await holds(env, target, "dispute_pending") == ["active"]  # reused, not a second one
    verified = (await events_named(env, target, "dispute_received"))[-1]
    assert verified["verified"] is True and verified["confirms_event_id"]
    assert verified["details"] == {"channel": "mail", "disputes": ["whole_debt"]}
    assert (await handle.result()).decision == "confirm"
    row = await item_row(env, item_id)
    assert row["status"] == "verified"
    decision = json.loads(row["metadata"])["decision"]
    assert decision["by"] == str(await user(env, "operator@example.com")) and decision["at"]
    assert decision["proposed"]["events"][0]["event_type"] == "dispute_received"
    [paper] = await fetch(env, "SELECT document_type, status FROM documents WHERE case_id = $1 "
                          "AND source_type = $2", target, f"ingestion:{item_id}")  # fmt: skip
    assert (paper["document_type"], paper["status"]) == ("inbound_correspondence", "final")
    [task] = await fetch(env, "SELECT status, assigned_user_id FROM agent_tasks WHERE "
                         "ingestion_item_id = $1 AND title LIKE 'Verify%'", item_id)  # fmt: skip
    assert task["status"] == "completed"
    await replay(env["client"], handle.id)
    await life.terminate("test done")


# ---------------------------------------------------------------- court documents


async def test_an_answer_in_the_answer_period_holds_then_goes_to_contested_review(
    env: dict[str, Any],
) -> None:
    life, target = await to_answer_period(env, real_id=True)
    await until(life, lambda p: p.state == "waiting" and p.step == "await_answer")
    handle, item_id = await ingest(env, "court/answer_denial.pdf")
    assert (await item_row(env, item_id))["matched_case_id"] == target  # by court case number
    assert await holds(env, target, "answer_reported") == ["active"]
    still = await life.query(CaseLifecycleWorkflow.progress)
    assert still.step == "await_answer"  # unverified: nothing moves
    # The paper is dated 2026-11-19, before this case was served (the e-file is today).
    # A verified answer only ends the period when it falls in that window, so the reviewer
    # dates it today.
    await decide_item(env, handle, "correct", "reviewer@example.com", occurred_on=days_ago(0))
    await until(life, at_approval("attorney_contested_review"))
    [suit] = await fetch(env, "SELECT status FROM lawsuits WHERE case_id = $1", target)
    assert suit["status"] == "answered"
    [paper] = await fetch(env, "SELECT document_type FROM documents WHERE source_type = $1",
                          f"ingestion:{item_id}")  # fmt: skip
    assert paper["document_type"] == "court_notice"
    await life.terminate("test done")


async def test_an_unverified_answer_never_lets_a_default_judgment_through(
    env: dict[str, Any],
) -> None:
    life, target = await to_service(env, real_id=True)
    await ingest(env, "court/answer_denial.pdf")  # proposed, never verified
    # Served today: a service dated before the e-file is outside the window. The answer
    # period is 28 days, so the test server skips past it. The unverified answer still blocks.
    await report(env, life, "service_perfected", method="certified_mail")
    await until(life, lambda p: p.state == "waiting" and p.step == "await_answer")
    await env["temporal"].sleep(timedelta(days=35))
    progress = await until(life, at_approval("scra_reviewed"))  # the answer period ran out
    await decide(env, progress.pending_approval_id, "reviewer@example.com", "approve")
    blocked = await until(life, lambda p: p.state == "blocked")
    assert blocked.step == "default_notice_check"
    assert any(b.startswith("answer_reported") for b in blocked.blocked_by)
    docs = await fetch(env, "SELECT 1 FROM documents WHERE case_id = $1 AND document_type IN "
                       "('C04', 'C05', 'C06')", target)  # fmt: skip
    assert docs == []
    await life.terminate("test done")


# ---------------------------------------------------------------- bankruptcy


async def test_a_bankruptcy_notice_holds_at_once_and_routes_only_when_verified(
    env: dict[str, Any],
) -> None:
    life, target = await start_lifecycle(env, "SYN-00005")  # flagged at intake: intake review
    waiting = await until(life, lambda p: p.state == "awaiting_approval")
    handle, _ = await ingest(env, "consumer/bankruptcy_01.pdf")
    assert await holds(env, target, "bankruptcy") == ["active"]
    still = await life.query(CaseLifecycleWorkflow.progress)
    assert still.step == waiting.step == "intake_review"  # D75: not routed while unverified
    await decide_item(env, handle, "confirm", "operator@example.com")
    await until(life, at_approval("attorney_closing_review"))
    assert await holds(env, target, "bankruptcy") == ["active"]  # one hold, reused
    verified = (await events_named(env, target, "bankruptcy_notice"))[-1]
    assert verified["verified"] and verified["occurred_on"] == "2026-11-18"
    await life.terminate("test done")


# ---------------------------------------------------------------- reject


async def test_rejecting_releases_only_the_proposals_own_hold(env: dict[str, Any]) -> None:
    target = await case_id(env, "SYN-00004")  # no running lifecycle: the direct path
    from uuid import uuid4

    from app.services import events as event_service
    from app.services import lifecycle as lifecycle_service
    from app.workflows.contracts.lifecycle import OpenHoldInput, RecordEventInput

    reporter = await user(env, "operator@example.com")
    first = await event_service.record_event(env["db"], RecordEventInput(
        case_id=target, request_id=uuid4(), event_type="hardship_reported", title="Hardship",
        reported_by_roles=["operator"], needs_verification=False, dated=False,
        reported_by_user_id=reporter))  # fmt: skip
    await lifecycle_service.open_hold(env["db"], OpenHoldInput(
        case_id=target, request_id=uuid4(), hold_type="hardship", title="Hardship",
        restricts=["contact_consumer"], source="event", event_type="hardship_reported",
        reported_by_user_id=reporter, reported_event_id=first.event_id))  # fmt: skip
    handle, item_id = await ingest(env, "consumer/hardship_01.pdf")
    assert await holds(env, target, "hardship") == ["active", "active"]
    with pytest.raises(WorkflowUpdateFailedError):  # reject needs no case, but confirm does not
        await decide_item(env, handle, "confirm", "client.viewer@example.com")
    record = await decide_item(env, handle, "reject", "reviewer@example.com",
                               reason="the consumer's earlier letter, already handled")  # fmt: skip
    assert len(record["holds_released"]) == 1 and record["holds_pending_release"] == []
    assert await holds(env, target, "hardship") == ["active", "resolved"]  # only its own
    assert (await item_row(env, item_id))["status"] == "rejected"
    assert not [e for e in await events_named(env, target, "hardship_reported") if e["verified"]
                and e.get("source_reference")]  # fmt: skip


async def test_rejecting_follows_the_holds_release_roles(env: dict[str, Any]) -> None:
    target = await case_id(env, "SYN-00005")
    handle, _ = await ingest(env, "consumer/bankruptcy_02.pdf")  # SYN-00002 in the fixture
    record = await decide_item(env, handle, "reject", "operator@example.com", reason="test")
    assert record["holds_released"] == [] and len(record["holds_pending_release"]) == 1  # D80
    jordan = await case_id(env, "SYN-00002")
    assert await holds(env, jordan, "bankruptcy") == ["active"]  # an attorney must release it
    tasks = await fetch(env, "SELECT title FROM agent_tasks WHERE case_id = $1 AND title LIKE "
                        "'Release a hold%'", jordan)  # fmt: skip
    assert len(tasks) == 1
    assert await holds(env, target, "bankruptcy") == []


# ---------------------------------------------------------------- matching to a person


async def test_no_match_goes_to_the_top_of_the_queue_and_escalates_the_same_day(
    env: dict[str, Any],
) -> None:
    handle, item_id = await ingest(env, "edge/no_match.pdf")
    row = await item_row(env, item_id)
    assert (row["match_status"], row["matched_case_id"]) == ("unmatched", None)
    queue = await inbound.inbox(env["db"])
    assert queue[0]["item_id"] == item_id and queue[0]["priority"] == 100
    with pytest.raises(WorkflowUpdateFailedError):  # no case to confirm on
        await decide_item(env, handle, "confirm", "operator@example.com")
    await env["temporal"].sleep(timedelta(days=1))  # past the same-day wait (D79)
    await until_inbound(handle, lambda p: p.escalated)
    tasks = await fetch(env, "SELECT title FROM agent_tasks WHERE ingestion_item_id = $1 "
                        "AND title LIKE 'Needs attention%'", item_id)  # fmt: skip
    assert len(tasks) == 1
    target = await case_id(env, "SYN-00001")
    record = await decide_item(
        env, handle, "correct", "operator@example.com", case_number="SYN-00001"
    )
    assert record["confirmed"]["case_id"] == str(target)
    [verified] = await events_named(env, target, "dispute_received")
    assert verified["verified"] is True
    assert await holds(env, target, "dispute_pending") == ["active"]  # no lifecycle: direct


async def test_several_candidates_hold_every_case_until_a_person_picks_one(
    env: dict[str, Any],
) -> None:
    from tests.support.inbound_cases import add_inbound_cases

    await add_inbound_cases(env["db"])
    handle, item_id = await ingest(env, "edge/two_cases.pdf")
    jordan, second = await case_id(env, "SYN-00002"), await case_id(env, "SYN-00007")
    assert (await item_row(env, item_id))["match_status"] == "ambiguous"
    assert await holds(env, jordan, "cease_and_desist") == ["active"]  # D78: on every candidate
    assert await holds(env, second, "cease_and_desist") == ["active"]
    record = await decide_item(
        env, handle, "correct", "attorney@example.com", case_number="SYN-00007"
    )
    assert await holds(env, second, "cease_and_desist") == ["active"]
    # the other candidate's hold: cease_and_desist never clears (release_roles []) -> a task
    assert record["holds_released"] == [] and len(record["holds_pending_release"]) == 1


async def test_account_media_is_filed_by_a_person(env: dict[str, Any]) -> None:
    from tests.support.inbound_cases import add_inbound_cases

    await add_inbound_cases(env["db"])
    handle, item_id = await ingest(env, "media/CL-55014_bill_of_sale_agreement.pdf")
    target = await case_id(env, "SYN-M01")
    row = await item_row(env, item_id)
    assert (row["classification"], row["matched_case_id"]) == ("bill_of_sale_agreement", target)
    with pytest.raises(WorkflowUpdateFailedError):  # an operator may not attach media (D47)
        await decide_item(env, handle, "media", "operator@example.com")
    record = await decide_item(env, handle, "media", "reviewer@example.com")
    assert record["confirmed"]["kind"] == "bill_of_sale"
    [doc] = await fetch(env, "SELECT source_type, status FROM documents WHERE case_id = $1 "
                        "AND document_type = 'account_media'", target)  # fmt: skip
    assert (doc["source_type"], doc["status"]) == ("upload:bill_of_sale", "final")


async def test_a_blank_page_does_not_hide_the_letter(env: dict[str, Any]) -> None:
    import io

    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO((FIXTURES / "consumer/dispute_01.pdf").read_bytes()))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.add_blank_page()
    out = io.BytesIO()
    writer.write(out)
    done = await inbound.ingest(
        env["db"], env["settings"], data=out.getvalue(), source="mail", received_on=date.today()
    )
    handle = await env["client"].start_workflow(
        InboundDocumentWorkflow.run, InboundInput(item_id=done.item_id),
        id=inbound_workflow_id(done.item_id), task_queue=env["task_queue"],
    )  # fmt: skip
    await until_inbound(handle, lambda p: p.state == "waiting")
    row = await item_row(env, done.item_id)
    assert row["classification"] == "dispute_or_validation_request"
    assert row["status"] == "proposed"
    await handle.terminate("test done")


async def test_a_refused_protective_report_still_reaches_a_person(env: dict[str, Any]) -> None:
    data = (FIXTURES / "consumer/dispute_01.pdf").read_bytes() + b"\n% a later copy"
    done = await inbound.ingest(
        env["db"], env["settings"], data=data, source="mail",
        received_on=date.today() + timedelta(days=30),
    )  # fmt: skip
    handle = await env["client"].start_workflow(
        InboundDocumentWorkflow.run, InboundInput(item_id=done.item_id),
        id=inbound_workflow_id(done.item_id), task_queue=env["task_queue"],
    )  # fmt: skip
    await until_inbound(handle, lambda p: p.state == "waiting")
    row = await item_row(env, done.item_id)
    reports = json.loads(row["metadata"])["reports"]
    assert reports and "future" in reports[0]["error"]
    assert reports[0]["hold_id"] is None
    assert row["status"] == "proposed"
    await handle.terminate("test done")


async def test_an_unreadable_scan_is_never_sent_to_the_model(env: dict[str, Any]) -> None:
    handle, item_id = await ingest(env, "edge/unreadable_scan.pdf")
    row = await item_row(env, item_id)
    assert row["classification"] == "other_or_unreadable"
    assert (
        await fetch(env, "SELECT 1 FROM agent_executions WHERE ingestion_item_id = $1", item_id)
        == []
    )
    await handle.terminate("test done")


async def test_a_verified_returned_mail_flags_the_address(env: dict[str, Any]) -> None:
    target = await case_id(env, "SYN-00002")
    handle, _ = await ingest(env, "consumer/returned_mail_01.pdf")
    await decide_item(env, handle, "confirm", "operator@example.com")
    [consumer] = await fetch(env, "SELECT c.contact_data FROM consumers c JOIN accounts a ON "
                             "a.consumer_id = c.id JOIN cases k ON k.account_id = a.id "
                             "WHERE k.id = $1", target)  # fmt: skip
    address = json.loads(consumer["contact_data"])["addresses"][0]
    assert address["returned_mail"]["on"] == "2026-11-19"
