# ruff: noqa: F811
"""The dispute_response side stage on the REAL playbook (time-skipping server): a dispute is
reported -> dispute_pending -> classify -> attorney picks the letter and enclosures -> build ->
document approval -> deliver (mail) -> holds released -> back where the case was.

Uses the lifecycle suite's environment (fresh database, fake vendors, fake checklist) and the
synthetic account documents in tests/fixtures/account_media/ as enclosures.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from temporalio.client import WorkflowHandle, WorkflowUpdateFailedError

from app.lifecycle.repository import read_definition_files, sync_workflow_definitions
from app.services.approvals import innermost_message, submit_decision
from app.services.documents import attach_account_document
from app.services.lifecycle import can_act
from app.workflows.case_lifecycle import CaseLifecycleWorkflow
from app.workflows.contracts.lifecycle import GateInput, ReportEventInput, ResumeInput

# The lifecycle suite's fixtures; tests take `env` as a parameter (hence F811 off in this file).
from tests.integration.test_lifecycle import (  # noqa: F401
    at_approval,
    case_id,
    decide,
    env,
    fetch,
    replay,
    start,
    temporal,
    until,
    user,
)

pytestmark = pytest.mark.integration
OHIO = ZoneInfo("America/New_York")
FIXTURES = Path(__file__).parents[1] / "fixtures" / "account_media"


async def attach(env: dict[str, Any], target: UUID) -> list[str]:
    ids = []
    for name, kind, title in (
        ("CL-55014_consumer_loan_agreement.pdf", "agreement", "Consumer loan agreement"),
        ("CL-55014_bill_of_sale_agreement.pdf", "bill_of_sale", "Bill of sale"),
    ):
        made = await attach_account_document(
            env["db"], env["settings"], case_id=target, data=(FIXTURES / name).read_bytes(),
            kind=kind, title=title, attached_by=await user(env, "reviewer@example.com"),
        )  # fmt: skip
        ids.append(str(made.document_id))
    return ids


async def report_dispute(
    env: dict[str, Any], handle: WorkflowHandle[Any, Any], channel: str = "mail", **extra: Any
) -> Any:
    fields: dict[str, Any] = {
        "event_type": "dispute_received",
        "reported_by_user_id": await user(env, "operator@example.com"),
        "occurred_on": datetime.now(OHIO).date(),
        "details": {"channel": channel, "disputes": ["amount"]},
    }
    fields.update(extra)
    return await handle.execute_update(
        CaseLifecycleWorkflow.report_event, ReportEventInput(**fields)
    )


async def choose(
    env: dict[str, Any], handle: WorkflowHandle[Any, Any], choices: dict[str, Any]
) -> None:
    progress = await until(handle, at_approval("attorney_dispute_review"))
    await submit_decision(
        env["client"], env["db"], approval_id=progress.pending_approval_id,
        reviewer_user_id=await user(env, "attorney@example.com"), decision="approve",
        notes=None, choices=choices,
    )  # fmt: skip


async def approve_letter(env: dict[str, Any], handle: WorkflowHandle[Any, Any]) -> None:
    progress = await until(handle, at_approval("approve_dispute_response"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")


async def to_pre_suit_wait(env: dict[str, Any]) -> tuple[WorkflowHandle[Any, Any], UUID]:
    handle, target = await start(env, "SYN-00002")
    progress = await until(handle, at_approval("attorney_pre_demand_review"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    await until(handle, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    return handle, target


async def mailed(env: dict[str, Any], target: UUID) -> list[Any]:
    return await fetch(
        env, "SELECT c.attachment_document_ids, d.document_type FROM communications c "
        "JOIN documents d ON d.id = c.attachment_document_ids[1] WHERE c.case_id = $1 "
        "ORDER BY c.created_at", target,
    )  # fmt: skip


async def holds(env: dict[str, Any], target: UUID, kind: str) -> list[str]:
    rows = await fetch(
        env, "SELECT status FROM case_holds WHERE case_id = $1 AND hold_type = $2", target, kind
    )
    return [r["status"] for r in rows]


# ---------------------------------------------------------------- tests


async def test_a_dispute_during_the_pre_suit_wait_is_answered_and_the_clock_restarts(
    env: dict[str, Any],
) -> None:
    handle, target = await to_pre_suit_wait(env)
    enclosures = await attach(env, target)
    reported = await report_dispute(env, handle)
    assert reported.verified and reported.hold.hold_type == "dispute_pending"

    await choose(env, handle, {"response": "L02", "enclosures": enclosures,
                               "answer": "The amount is the charge-off balance."})  # fmt: skip
    await approve_letter(env, handle)
    back = await until(handle, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    assert back.stage == "pre_suit_collection"  # back where it was

    letters = await mailed(env, target)
    assert [r["document_type"] for r in letters] == ["L01", "L02"]
    assert [
        str(x) for x in letters[1]["attachment_document_ids"][1:]
    ] == enclosures  # what was sent
    assert await holds(env, target, "dispute_pending") == ["resolved"]
    [generated] = await fetch(
        env, "SELECT payload FROM case_events WHERE case_id = $1 AND event_type = "
        "'document.generated' AND payload->>'answers_event_id' IS NOT NULL", target,
    )  # fmt: skip
    built = json.loads(generated["payload"])
    assert [e["document_id"] for e in built["enclosures"]] == enclosures
    assert all(e["sha256"] and e["attached_by"] and e["attached_at"] for e in built["enclosures"])
    # D43: the pre-suit clock restarted from the dispute response mailing.
    rows = await fetch(
        env, "SELECT d.status, e.event_type FROM case_deadlines d JOIN case_events e "
        "ON e.id = d.source_event_id WHERE d.case_id = $1 ORDER BY d.created_at", target,
    )  # fmt: skip
    assert [(r["status"], r["event_type"]) for r in rows] == [
        ("cancelled", "validation_notice.mailed"), ("open", "dispute_response.mailed"),
    ]  # fmt: skip
    [classified] = await fetch(
        env, "SELECT payload FROM case_events WHERE case_id = $1 "
        "AND event_type = 'dispute.classified'", target,
    )  # fmt: skip
    assert json.loads(classified["payload"])["timely"] is True

    # A second dispute, already answered with a full verification: the attorney confirms
    # "nothing new" -> L18.
    await report_dispute(env, handle)
    await choose(env, handle, {"response": "L18"})
    await approve_letter(env, handle)
    await until(handle, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    assert [r["document_type"] for r in await mailed(env, target)] == ["L01", "L02", "L18"]
    await replay(env["client"], handle.id)
    await handle.terminate("test done")


async def test_a_dispute_during_the_pre_demand_review_comes_back_to_it(
    env: dict[str, Any],
) -> None:
    handle, target = await start(env, "SYN-00004")  # debt buyer: L02 needs the original creditor
    first = await until(handle, at_approval("attorney_pre_demand_review"))
    enclosures = await attach(env, target)
    await report_dispute(env, handle, channel="email")  # no notice mailed yet: timely (D48)
    await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    await approve_letter(env, handle)
    again = await until(handle, at_approval("attorney_pre_demand_review"))
    assert again.pending_approval_id != first.pending_approval_id  # the step ran again
    # D43 re-runs the interrupted step without charging it another visit.
    visits = await fetch(
        env, "SELECT input_refs->>'visit' AS visit FROM agent_tasks WHERE case_id = $1 "
        "AND input_refs->>'step' = 'attorney_pre_demand_review' ORDER BY created_at", target,
    )  # fmt: skip
    assert [r["visit"] for r in visits] == ["1", "1"]
    [withdrawn] = await fetch(env, "SELECT status FROM approvals WHERE id = $1",
                              first.pending_approval_id)  # fmt: skip
    assert withdrawn["status"] == "withdrawn"
    await decide(env, again.pending_approval_id, "attorney@example.com", "approve")
    await until(handle, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    assert [r["document_type"] for r in await mailed(env, target)] == ["L02", "L01"]
    await handle.terminate("test done")


async def test_a_dispute_before_the_notice_during_intake_review(env: dict[str, Any]) -> None:
    handle, target = await start(env, "SYN-00001")  # flagged at intake: intake review first
    await until(handle, at_approval("intake_review"))
    enclosures = await attach(env, target)
    await report_dispute(env, handle, channel="phone")  # oral: late/oral -> the narrower hold
    await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    await approve_letter(env, handle)
    await until(handle, at_approval("intake_review"))  # back to the review it interrupted
    assert await holds(env, target, "dispute_pending") == ["resolved"]
    assert await holds(env, target, "dispute") == ["resolved"]  # released after the mailing
    [classified] = await fetch(
        env, "SELECT payload FROM case_events WHERE case_id = $1 "
        "AND event_type = 'dispute.classified'", target,
    )  # fmt: skip
    found = json.loads(classified["payload"])
    assert (found["written"], found["timely"], found["hold"]) == (False, False, "dispute")
    await handle.terminate("test done")


async def test_a_cease_account_gets_l04(env: dict[str, Any]) -> None:
    handle, target = await to_pre_suit_wait(env)
    await handle.execute_update(
        CaseLifecycleWorkflow.report_event,
        ReportEventInput(event_type="cease_and_desist_received",
                         reported_by_user_id=await user(env, "operator@example.com")),
    )  # fmt: skip
    enclosures = await attach(env, target)
    await report_dispute(env, handle)
    with pytest.raises(Exception) as refused:  # only L04 is allowed
        await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    assert "response must be one of ['L04']" in innermost_message(refused.value)
    await choose(env, handle, {"response": "L04", "enclosures": enclosures})
    await approve_letter(env, handle)
    await until(handle, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    assert [r["document_type"] for r in await mailed(env, target)] == ["L01", "L04"]
    await handle.terminate("test done")


async def test_a_rejected_response_escalates(env: dict[str, Any]) -> None:
    handle, target = await to_pre_suit_wait(env)
    enclosures = await attach(env, target)
    await report_dispute(env, handle)
    await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    progress = await until(handle, at_approval("approve_dispute_response"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "reject")
    progress = await until(handle, lambda p: p.state == "escalated")
    assert "approve_dispute_response: rejected" in (progress.escalation_reason or "")
    assert [r["document_type"] for r in await mailed(env, target)] == ["L01"]
    assert await holds(env, target, "dispute_pending") == ["active"]  # still stopped
    await handle.terminate("test done")


async def test_an_unverified_agent_report_holds_but_sends_nothing(env: dict[str, Any]) -> None:
    handle, target = await to_pre_suit_wait(env)
    reported = await report_dispute(env, handle, source="agent", reported_by_user_id=None,
                                    source_reference="mail sorting run 3")  # fmt: skip
    assert reported.verified is False
    assert reported.hold is not None and reported.hold.hold_type == "dispute_pending"  # safer
    progress = await handle.query(CaseLifecycleWorkflow.progress)
    assert (progress.state, progress.step) == ("waiting", "wait_suit_eligibility")  # not routed
    assert [r["document_type"] for r in await mailed(env, target)] == ["L01"]
    await handle.terminate("test done")


async def test_dispute_details_are_checked(env: dict[str, Any]) -> None:
    handle, _ = await to_pre_suit_wait(env)
    for details, problem in (
        ({"disputes": ["amount"]}, "channel is required"),
        ({"channel": "mail", "disputes": ["vibes"]}, "disputes must be a list of"),
        ({"channel": "telegram", "disputes": ["amount"]}, "channel must be one of"),
    ):
        with pytest.raises(WorkflowUpdateFailedError) as refused:
            await report_dispute(env, handle, details=details)
        assert problem in innermost_message(refused.value)
    await handle.terminate("test done")


async def test_a_hold_opened_before_a_restriction_still_blocks_it(env: dict[str, Any]) -> None:
    target = await case_id(env, "SYN-00002")
    await fetch(
        env,
        "INSERT INTO case_holds (case_id, hold_type, status, reason, restricted_capabilities) "
        "VALUES ($1, 'hardship', 'active', 'opened before this change', "
        "ARRAY['contact_consumer', 'file_lawsuit'])",
        target,
    )
    await fetch(
        env,
        "INSERT INTO case_holds (case_id, hold_type, status, reason, restricted_capabilities, "
        "resolved_at) VALUES ($1, 'hardship', 'resolved', 'already closed', "
        "ARRAY['contact_consumer'], now())",
        target,
    )
    async with env["db"].session() as session:
        await sync_workflow_definitions(session, read_definition_files())
        await session.commit()
    rows = await fetch(
        env, "SELECT status, restricted_capabilities FROM case_holds "
        "WHERE case_id = $1 AND hold_type = 'hardship' ORDER BY status", target,
    )  # fmt: skip
    by_status = {r["status"]: list(r["restricted_capabilities"]) for r in rows}
    assert by_status["active"] == ["contact_consumer", "file_lawsuit", "send_dispute_response"]
    assert by_status["resolved"] == ["contact_consumer"]  # closed holds are left as they were
    gate = await can_act(
        env["db"],
        GateInput(case_id=target, plan_id=uuid4(), capabilities=["send_dispute_response"]),
    )
    assert gate.allowed is False
    assert [h.hold_type for h in gate.blocking_holds] == ["hardship"]
    async with env["db"].session() as session:  # a second load does not append it again
        await sync_workflow_definitions(session, read_definition_files())
        await session.commit()
    [active] = await fetch(
        env, "SELECT restricted_capabilities FROM case_holds WHERE case_id = $1 "
        "AND hold_type = 'hardship' AND status = 'active'", target,
    )  # fmt: skip
    assert list(active["restricted_capabilities"]) == by_status["active"]


async def test_a_bad_enclosure_id_is_refused(env: dict[str, Any]) -> None:
    handle, _ = await to_pre_suit_wait(env)
    await report_dispute(env, handle)
    with pytest.raises(Exception) as malformed:
        await choose(env, handle, {"response": "L02", "enclosures": ["not-a-uuid"]})
    assert "Enclosure not-a-uuid is not a document id" in innermost_message(malformed.value)
    missing = str(uuid4())
    with pytest.raises(Exception) as unknown:
        await choose(env, handle, {"response": "L02", "enclosures": [missing]})
    assert f"Enclosure {missing} is not an account document" in innermost_message(unknown.value)
    await handle.terminate("test done")


async def test_a_resumed_dispute_review_still_accepts_the_chosen_letter(
    env: dict[str, Any],
) -> None:
    handle, target = await to_pre_suit_wait(env)
    enclosures = await attach(env, target)
    await report_dispute(env, handle)
    progress = await until(handle, at_approval("attorney_dispute_review"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "reject")
    await until(handle, lambda p: p.state == "escalated")
    await handle.execute_update(
        CaseLifecycleWorkflow.resume,
        ResumeInput(target="step:attorney_dispute_review",
                    user_id=await user(env, "attorney@example.com")),
    )  # fmt: skip
    await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    await approve_letter(env, handle)
    await until(handle, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    assert [r["document_type"] for r in await mailed(env, target)] == ["L01", "L02"]
    await handle.terminate("test done")


async def test_four_open_disputes_are_all_answered(env: dict[str, Any]) -> None:
    handle, target = await to_pre_suit_wait(env)
    enclosures = await attach(env, target)
    await report_dispute(env, handle)
    await until(handle, at_approval("attorney_dispute_review"))
    for _ in range(3):  # more open disputes while the first answer is still pending
        await report_dispute(env, handle)
    await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    await approve_letter(env, handle)
    for _ in range(3):
        await choose(env, handle, {"response": "L18"})
        await approve_letter(env, handle)
    await until(handle, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    assert [r["document_type"] for r in await mailed(env, target)] == [
        "L01", "L02", "L18", "L18", "L18",
    ]  # fmt: skip
    await report_dispute(env, handle)  # a later entry starts its visit count over
    await until(handle, at_approval("attorney_dispute_review"))
    visits = await fetch(
        env, "SELECT input_refs->>'visit' AS visit FROM agent_tasks WHERE case_id = $1 "
        "AND input_refs->>'step' = 'apply_dispute_hold' ORDER BY created_at", target,
    )  # fmt: skip
    assert visits[-1]["visit"] == "1"
    await handle.terminate("test done")


async def test_resuming_the_dispute_stage_still_returns_to_the_interrupted_step(
    env: dict[str, Any],
) -> None:
    handle, target = await start(env, "SYN-00004")
    await until(handle, at_approval("attorney_pre_demand_review"))
    enclosures = await attach(env, target)
    await report_dispute(env, handle, channel="email")
    progress = await until(handle, at_approval("attorney_dispute_review"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "reject")
    await until(handle, lambda p: p.state == "escalated")
    await handle.execute_update(
        CaseLifecycleWorkflow.resume,
        ResumeInput(target="stage:dispute_response",
                    user_id=await user(env, "attorney@example.com")),
    )  # fmt: skip
    await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    await approve_letter(env, handle)
    await until(handle, at_approval("attorney_pre_demand_review"))
    pre_demand = await fetch(
        env, "SELECT count(*) AS n FROM agent_tasks WHERE case_id = $1 "
        "AND input_refs->>'step' = 'attorney_pre_demand_review'", target,
    )  # fmt: skip
    assert pre_demand[0]["n"] == 2  # the interrupted review, then the re-run
    await handle.terminate("test done")


async def test_a_dispute_while_escalated_does_not_revive_a_stale_return_point(
    env: dict[str, Any],
) -> None:
    handle, target = await start(env, "SYN-00004")
    await until(handle, at_approval("attorney_pre_demand_review"))
    enclosures = await attach(env, target)
    await report_dispute(env, handle, channel="email")
    progress = await until(handle, at_approval("attorney_dispute_review"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "reject")
    await until(handle, lambda p: p.state == "escalated")
    await handle.execute_update(
        CaseLifecycleWorkflow.resume,
        ResumeInput(target="stage:closing_review",
                    user_id=await user(env, "attorney@example.com")),
    )  # fmt: skip
    progress = await until(handle, at_approval("attorney_closing_review"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "reject")
    await until(handle, lambda p: p.state == "escalated")
    await report_dispute(env, handle, channel="email")  # arrives while escalated, not on a step
    # The rejected review never mailed, so both disputes are still open.
    await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    await approve_letter(env, handle)
    await choose(env, handle, {"response": "L18"})
    await approve_letter(env, handle)
    progress = await until(handle, lambda p: p.state == "escalated")
    assert "no point to return to" in (progress.escalation_reason or "")
    pre_demand = await fetch(
        env, "SELECT count(*) AS n FROM agent_tasks WHERE case_id = $1 "
        "AND input_refs->>'step' = 'attorney_pre_demand_review'", target,
    )  # fmt: skip
    assert pre_demand[0]["n"] == 1
    await handle.terminate("test done")
