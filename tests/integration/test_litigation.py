# ruff: noqa: F811
"""Litigation part 1 on the REAL playbook (docs/litigation.md): suit readiness -> complaint ->
filing -> service -> answer period -> default judgment, with the fake e-filing vendor.

Setup (`to_suit_readiness`): a seeded case runs the real stages 01-04 (pre-demand review, the L01
mailed), the run is stopped while it waits out the pre-suit period, that deadline is marked as
run, and the real playbook is started again at `suit_readiness`. This keeps the workflow clock
and the database clock together (skipping 45 days on the test server would put every later
court deadline 45 days out of step with the dates the court events carry). A court event only
counts inside its deadline's window, which opens on the e-file's local day, so these reports are
dated that day. The one period that must run out (no answer) is skipped on the test server.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from temporalio.client import WorkflowHandle, WorkflowUpdateFailedError

from app.core.errors import PermanentBusinessError
from app.services.approvals import submit_decision
from app.services.documents import attach_account_document
from app.workflows.case_lifecycle import CaseLifecycleWorkflow, lifecycle_workflow_id
from app.workflows.contracts.lifecycle import (
    LifecycleInput,
    LifecycleProgress,
    ReportEventInput,
    ResumeInput,
)
from tests.integration.test_dispute_stage import approve_letter, choose, report_dispute
from tests.integration.test_lifecycle import (  # noqa: F401 - fixtures
    at_approval,
    decide,
    env,
    fetch,
    replay,
    start,
    steps,
    temporal,
    until,
    user,
)

pytestmark = pytest.mark.integration
OHIO = ZoneInfo("America/New_York")
FIXTURES = Path(__file__).parents[1] / "fixtures" / "account_media"
ATTORNEY = "attorney@example.com"
CASE_NUMBER = "2026 CVF 000123"


def days_ago(n: int) -> date:
    return datetime.now(OHIO).date() - timedelta(days=n)


async def attach_media(env: dict[str, Any], target: UUID, *, bill_of_sale: bool = False) -> None:
    files = [("CL-55014_consumer_loan_agreement.pdf", "agreement", "Consumer loan agreement")]
    if bill_of_sale:
        files.append(("CL-55014_bill_of_sale_agreement.pdf", "bill_of_sale", "Bill of sale"))
    for name, kind, title in files:
        await attach_account_document(
            env["db"], env["settings"], case_id=target, data=(FIXTURES / name).read_bytes(),
            kind=kind, title=title, attached_by=await user(env, "reviewer@example.com"),
        )  # fmt: skip


async def to_suit_readiness(
    env: dict[str, Any], number: str = "SYN-00002", *, media: bool = True, real_id: bool = False
) -> tuple[WorkflowHandle[Any, Any], UUID]:
    """The real stages 01-04, the pre-suit period run, then the real playbook at suit readiness."""
    first, target = await start(env, number)
    progress = await until(first, at_approval("attorney_pre_demand_review"))
    await decide(env, progress.pending_approval_id, ATTORNEY, "approve")
    await until(first, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    await first.terminate("restarted at suit readiness (the pre-suit period has run)")
    await fetch(
        env, "UPDATE case_deadlines SET status = 'completed', completed_at = now() "
        "WHERE case_id = $1 AND status = 'open'", target,
    )  # fmt: skip
    if media:
        await attach_media(env, target, bill_of_sale=number == "SYN-00004")
    handle = await env["client"].start_workflow(
        CaseLifecycleWorkflow.run,
        LifecycleInput(case_id=target, stage="suit_readiness", step="readiness_check"),
        # real_id: `lifecycle-<case id>`, as production starts it (inbound documents find it)
        id=lifecycle_workflow_id(target) if real_id else f"lifecycle-test-{uuid4().hex}",
        task_queue=env["task_queue"],
    )
    return handle, target


async def report(
    env: dict[str, Any],
    handle: WorkflowHandle[Any, Any],
    event_type: str,
    *,
    ago: int = 0,
    source: str = "person",
    email: str = "operator@example.com",
    **details: Any,
) -> Any:
    return await handle.execute_update(
        CaseLifecycleWorkflow.report_event,
        ReportEventInput(
            event_type=event_type,
            reported_by_user_id=await user(env, email) if source == "person" else None,
            source=source,  # type: ignore[arg-type]
            source_reference="docket-feed-item-1" if source != "person" else None,
            occurred_on=days_ago(ago),
            details=details,
        ),
    )


async def approve(
    env: dict[str, Any],
    handle: WorkflowHandle[Any, Any],
    step: str,
    email: str = ATTORNEY,
    choices: dict[str, Any] | None = None,
) -> LifecycleProgress:
    progress = await until(handle, at_approval(step))
    await submit_decision(
        env["client"], env["db"], approval_id=progress.pending_approval_id,
        reviewer_user_id=await user(env, email), decision="approve", notes=None, choices=choices,
    )  # fmt: skip
    return progress


def waiting_at(step: str) -> Any:
    return lambda p: p.state == "waiting" and p.step == step


async def to_service(
    env: dict[str, Any], number: str = "SYN-00002", *, real_id: bool = False
) -> tuple[WorkflowHandle[Any, Any], UUID]:
    """File and report the case number dated today, the day the e-file opens that window."""
    handle, target = await to_suit_readiness(env, number, real_id=real_id)
    await approve(env, handle, "attorney_suit_review")
    await approve(env, handle, "approve_complaint")  # attorney_signs: the attorney signs
    await approve(env, handle, "approve_service_instructions")
    await until(handle, waiting_at("await_case_number"))
    await report(env, handle, "complaint_filed", court_case_number=CASE_NUMBER,
                 judge="Judge Example")  # fmt: skip
    await until(handle, waiting_at("await_service"))
    return handle, target


async def to_answer_period(
    env: dict[str, Any], number: str = "SYN-00002", *, real_id: bool = False
) -> tuple[WorkflowHandle[Any, Any], UUID]:
    """Serve today, so the report falls in the window the case number opened."""
    handle, target = await to_service(env, number, real_id=real_id)
    await report(env, handle, "service_perfected", method="certified_mail")
    return handle, target


async def lawsuit_of(env: dict[str, Any], target: UUID) -> Any:
    [row] = await fetch(env, "SELECT * FROM lawsuits WHERE case_id = $1", target)
    return row


async def activities(env: dict[str, Any], lawsuit_id: UUID) -> list[tuple[str, str, str]]:
    rows = await fetch(
        env, "SELECT activity_type, status, verification_status FROM court_activities "
        "WHERE lawsuit_id = $1 ORDER BY created_at", lawsuit_id,
    )  # fmt: skip
    return [(r["activity_type"], r["status"], r["verification_status"]) for r in rows]


async def documents(env: dict[str, Any], target: UUID) -> list[tuple[str, str]]:
    rows = await fetch(
        env, "SELECT document_type, status FROM documents WHERE case_id = $1 "
        "AND document_type <> 'account_media' ORDER BY created_at", target,
    )  # fmt: skip
    return [(r["document_type"], r["status"]) for r in rows]


# ---------------------------------------------------------------- suit readiness


async def test_suit_readiness_names_every_failed_condition(env: dict[str, Any]) -> None:
    handle, target = await to_suit_readiness(env, media=False)
    progress = await until(handle, lambda p: p.state == "escalated")
    reason = progress.escalation_reason or ""
    assert "readiness_check: not_ready" in reason
    assert "media (missing: agreement or statement)" in reason
    assert "notice" not in reason and "venue" not in reason  # the other conditions passed
    # The mail came back since the notice: a second condition fails (any report counts, D40).
    await attach_media(env, target)
    await report(env, handle, "mail_returned", source="agent")
    await handle.execute_update(
        CaseLifecycleWorkflow.resume,
        ResumeInput(target="step:readiness_check", user_id=await user(env, ATTORNEY)),
    )
    progress = await until(
        handle, lambda p: p.state == "escalated" and "undeliverable" in (p.escalation_reason or "")
    )
    assert "media" not in (progress.escalation_reason or "")
    [check] = await fetch(
        env, "SELECT result_refs FROM agent_tasks t JOIN agent_plans p ON p.id = t.plan_id "
        "WHERE p.case_id = $1 AND t.input_refs->>'step' = 'readiness_check' "
        "ORDER BY t.created_at DESC LIMIT 1", target,
    )  # fmt: skip
    conditions = json.loads(json.loads(check["result_refs"])["conditions"])
    assert [c["name"] for c in conditions] == [
        "notice", "holds", "limitations", "scra", "media", "venue",
    ]  # fmt: skip
    assert all(c["rule"] for c in conditions)
    await handle.terminate("test done")


# ---------------------------------------------------------------- no answer -> default judgment


async def test_no_answer_default_judgment_then_judgment_entered(env: dict[str, Any]) -> None:
    handle, target = await to_suit_readiness(env)
    review = await until(handle, at_approval("attorney_suit_review"))
    [summary] = await fetch(env, "SELECT request_summary FROM approvals WHERE id = $1",
                            review.pending_approval_id)  # fmt: skip
    assert "Suit readiness:" in summary["request_summary"]
    assert "OK   venue: court syn_franklin_muni" in summary["request_summary"]
    with pytest.raises(PermanentBusinessError, match="interest_from is required"):
        await approve(env, handle, "attorney_suit_review", choices={"interest_rate": "3%"})
    await approve(env, handle, "attorney_suit_review", choices={"venue_basis": ""})

    progress = await until(handle, at_approval("approve_complaint"))
    suit = await lawsuit_of(env, target)
    assert (suit["status"], suit["court_identifier"], suit["jurisdiction"]) == (
        "preparing", "syn_franklin_muni", "OH",
    )  # fmt: skip
    meta = json.loads(suit["metadata"])
    assert meta["claim"] == {
        "principal": "8120.55", "interest_rate": "0%", "interest_from": "", "venue_basis": "",
    }  # fmt: skip
    assert meta["service"] == {
        "method": "certified mail",
        "reissue_method": "ordinary U.S. mail",
        "ordinary_mail_waiver": True,
    }

    # C01: only the attorney named in it may sign it (D18: signer = approver).
    other = uuid4()
    await fetch(
        env, "INSERT INTO users (id, email, display_name, status, roles) VALUES "
        "($1, 'attorney2@example.com', 'Second Synthetic Attorney', 'active', '[\"attorney\"]')",
        other,
    )  # fmt: skip
    with pytest.raises(PermanentBusinessError, match="names its signing attorney"):
        await decide(env, progress.pending_approval_id, "attorney2@example.com", "approve")
    await decide(env, progress.pending_approval_id, ATTORNEY, "approve")
    await approve(env, handle, "approve_service_instructions")
    await until(handle, waiting_at("await_case_number"))
    suit = await lawsuit_of(env, target)
    assert suit["status"] == "submitted"
    assert await documents(env, target) == [
        ("L01", "final"), ("C01", "final"), ("C02", "final"),
    ]  # fmt: skip

    # The clerk's case number, dated today (the e-file opened that window today). The answer
    # period is 28 days, so the test server skips past it; the scrub stays fresh because its age
    # is read from the database clock, which this skip does not move.
    await report(env, handle, "complaint_filed", court_case_number=CASE_NUMBER)
    await until(handle, waiting_at("await_service"))
    await report(env, handle, "service_perfected", method="certified_mail")
    await until(handle, waiting_at("await_answer"))
    await env["temporal"].sleep(timedelta(days=35))
    await approve(env, handle, "scra_reviewed", email="reviewer@example.com")
    for step in ("approve_c04", "approve_c05", "approve_c06"):
        await approve(env, handle, step)
    await until(handle, waiting_at("await_judgment"))
    assert (await lawsuit_of(env, target))["status"] == "default_requested"

    await report(env, handle, "judgment_entered", email=ATTORNEY, amount="$8,120.55",
                 interest_rate="5%", court_costs="$150.00")  # fmt: skip
    result = await handle.result()
    assert result.ending == "ready_for_post_judgment"

    ran = await steps(env, target)
    assert [s for s, _ in ran if s.startswith(("await_", "amounts", "default_", "file_"))] == [
        "file_complaint", "await_case_number", "await_service", "await_answer",
        "default_scra_scrub", "default_notice_check", "amounts_match", "default_scra_fresh",
        "file_default_motion", "await_judgment",
    ]  # fmt: skip
    assert ("await_answer", "elapsed") in ran and ("amounts_match", "match") in ran
    suit = await lawsuit_of(env, target)
    assert (suit["status"], suit["court_case_number"]) == ("judgment", CASE_NUMBER)
    assert await activities(env, suit["id"]) == [
        ("filing", "submitted", "verified"), ("filing", "submitted", "verified"),  # C01 + C02
        ("complaint_filed", "reported", "verified"),
        ("service_perfected", "reported", "verified"),
        ("filing", "submitted", "verified"), ("filing", "submitted", "verified"),  # C04 C05
        ("filing", "submitted", "verified"),  # C06
        ("judgment_entered", "reported", "verified"),
    ]  # fmt: skip
    [judgment] = await fetch(env, "SELECT * FROM judgments WHERE lawsuit_id = $1", suit["id"])
    assert str(judgment["amount"]) == "8120.55" and str(judgment["interest_rate"]) == "0.05000000"
    assert judgment["judgment_date"] == days_ago(0) and judgment["status"] == "active"
    [entry] = await fetch(env, "SELECT id FROM documents WHERE case_id = $1 AND "
                          "document_type = 'C06'", target)  # fmt: skip
    assert judgment["evidence_document_id"] == entry["id"]
    # C05 is signed by the reviewer who approved the DMDC review (D22, D56).
    [c05] = await fetch(
        env, "SELECT e.payload FROM case_events e JOIN documents d ON d.id::text = "
        "e.payload->>'document_id' WHERE e.case_id = $1 AND e.event_type = 'document.generated' "
        "AND d.document_type = 'C05'", target,
    )  # fmt: skip
    assert json.loads(c05["payload"])["claim"] == {"principal": "$8,120.55"}
    deadlines = await fetch(
        env, "SELECT deadline_type, status FROM case_deadlines WHERE case_id = $1 "
        "ORDER BY created_at", target,
    )  # fmt: skip
    assert [(d["deadline_type"], d["status"]) for d in deadlines][-4:] == [
        ("case_number_due", "cancelled"), ("service_due", "cancelled"),
        ("answer_due", "completed"), ("judgment_decision_due", "cancelled"),
    ]  # fmt: skip
    await replay(env["client"], handle.id)


# ---------------------------------------------------------------- answers and counterclaims


async def test_an_answer_goes_to_the_attorneys_contested_review(env: dict[str, Any]) -> None:
    # The Midland complaint (MID01), with the statement source the attorney chose.
    await fetch(
        env, "UPDATE clients SET config = config || '{\"document_settings\": \"midland\"}' "
        "WHERE id = (SELECT client_id FROM cases WHERE case_number = 'SYN-00002')",
    )  # fmt: skip
    handle, target = await to_suit_readiness(env)
    await approve(env, handle, "attorney_suit_review",
                  choices={"statement_source": "plaintiff_records"})  # fmt: skip
    await approve(env, handle, "approve_complaint")
    await approve(env, handle, "approve_service_instructions")
    await until(handle, waiting_at("await_case_number"))
    assert [d for d, _ in await documents(env, target)] == ["L01", "MID01", "C02"]
    suit = await lawsuit_of(env, target)
    assert suit["plaintiff_snapshot"].startswith("Midland Funding LLC")
    await report(env, handle, "complaint_filed", court_case_number=CASE_NUMBER)
    await until(handle, waiting_at("await_service"))
    await report(env, handle, "service_perfected", method="ordinary_mail")
    await until(handle, waiting_at("await_answer"))

    with pytest.raises(WorkflowUpdateFailedError):  # the answer type is required
        await report(env, handle, "answer_filed")
    reported = await report(env, handle, "answer_filed", answer_type="cant_pay")
    assert reported.verified and reported.hold.hold_type == "answer_reported"
    with pytest.raises(PermanentBusinessError, match="path must be one of"):
        await approve(env, handle, "attorney_contested_review", choices={"path": "trial"})
    await approve(env, handle, "attorney_contested_review",
                  choices={"path": "settle", "note": "Offer a payment plan."})  # fmt: skip
    result = await handle.result()
    assert result.ending == "contested_case_review"
    assert (await lawsuit_of(env, target))["status"] == "answered"
    [decided] = await fetch(
        env, "SELECT payload FROM case_events WHERE case_id = $1 AND event_type = "
        "'approval.approved' AND payload ? 'choices' ORDER BY recorded_at DESC LIMIT 1", target,
    )  # fmt: skip
    assert json.loads(decided["payload"])["choices"] == {
        "path": "settle", "note": "Offer a payment plan.",
    }  # fmt: skip
    await replay(env["client"], handle.id)


async def test_a_counterclaim_opens_a_background_reply_deadline_that_escalates(
    env: dict[str, Any],
) -> None:
    handle, target = await to_answer_period(env)
    await until(handle, waiting_at("await_answer"))
    await report(env, handle, "counterclaim_filed")
    progress = await approve(env, handle, "attorney_contested_review", choices={"path": "other"})
    assert "counterclaim_reply" in progress.background
    ended = await until(handle, lambda p: p.state == "ended")
    assert ended.ending == "contested_case_review" and list(ended.background) == [
        "counterclaim_reply"
    ]
    [clock] = await fetch(
        env, "SELECT * FROM case_deadlines WHERE case_id = $1 "
        "AND calculation_inputs->>'background' = 'counterclaim_reply'", target,
    )  # fmt: skip
    assert (clock["deadline_type"], clock["status"]) == ("counterclaim_reply_due", "open")
    assert clock["approved_rule_ref"] == "litigation.reply_to_counterclaim@v1"

    # Nobody files the reply: the deadline runs out after the ending - a task for a person.
    result = await handle.result()  # the test server skips to the due date
    assert result.ending == "contested_case_review"
    [clock] = await fetch(env, "SELECT status FROM case_deadlines WHERE id = $1", clock["id"])
    assert clock["status"] == "completed"
    assert await fetch(env, "SELECT 1 FROM case_events WHERE case_id = $1 "
                       "AND event_type = 'counterclaim_reply.elapsed'", target)  # fmt: skip
    [task] = await fetch(
        env, "SELECT title, status FROM agent_tasks WHERE case_id = $1 "
        "AND title LIKE 'Needs attention: background deadline counterclaim_reply%'", target,
    )  # fmt: skip
    assert task["status"] == "waiting"
    await replay(env["client"], handle.id)


async def test_the_counterclaim_reply_closes_its_background_deadline(env: dict[str, Any]) -> None:
    handle, target = await to_answer_period(env)
    await until(handle, waiting_at("await_answer"))
    await report(env, handle, "counterclaim_filed")
    await approve(env, handle, "attorney_contested_review", choices={"path": "discovery"})
    await until(handle, lambda p: p.state == "ended")
    with pytest.raises(WorkflowUpdateFailedError):  # after the ending only closing events
        await report(env, handle, "answer_filed", answer_type="denial")
    await report(env, handle, "counterclaim_reply_filed", email=ATTORNEY)
    assert (await handle.result()).ending == "contested_case_review"
    rows = await fetch(
        env, "SELECT status FROM case_deadlines WHERE case_id = $1 "
        "AND calculation_inputs->>'background' = 'counterclaim_reply'", target,
    )  # fmt: skip
    assert [r["status"] for r in rows] == ["cancelled"]
    assert not await fetch(env, "SELECT 1 FROM case_events WHERE case_id = $1 "
                           "AND event_type = 'counterclaim_reply.elapsed'", target)  # fmt: skip
    await replay(env["client"], handle.id)


# ---------------------------------------------------------------- service


async def test_unclaimed_certified_mail_is_re_served_by_ordinary_mail(env: dict[str, Any]) -> None:
    handle, target = await to_service(env)
    await report(env, handle, "certified_mail_unclaimed")
    await approve(env, handle, "approve_reissue")
    await until(handle, waiting_at("await_service"))  # waiting again; the old report is used
    await report(env, handle, "service_perfected", method="ordinary_mail")
    await until(handle, waiting_at("await_answer"))
    ran = [s for s, _ in await steps(env, target)]
    assert ran.count("await_service") == 2 and "file_reissue" in ran
    suit = await lawsuit_of(env, target)
    assert [a for a, _, _ in await activities(env, suit["id"])] == [
        "filing", "filing", "complaint_filed", "certified_mail_unclaimed", "filing",
        "service_perfected",
    ]  # fmt: skip
    assert suit["status"] == "served"
    assert [d for d, _ in await documents(env, target)] == ["L01", "C01", "C02", "C02"]
    await handle.terminate("test done")


async def test_refused_service_files_c03_and_failed_service_escalates(env: dict[str, Any]) -> None:
    handle, target = await to_service(env)
    await report(env, handle, "service_refused", method="certified_mail",
                 ordinary_mail_on=days_ago(0).isoformat())  # fmt: skip
    await approve(env, handle, "approve_c03")
    await until(handle, waiting_at("await_service"))
    assert [d for d, _ in await documents(env, target)][-1] == "C03"
    await report(env, handle, "service_failed")
    progress = await until(handle, lambda p: p.state == "escalated")
    assert "await_service: service_failed" in (progress.escalation_reason or "")
    await handle.terminate("test done")


# ---------------------------------------------------------------- holds during the answer period


async def test_a_dispute_during_the_answer_period_is_answered_and_comes_back(
    env: dict[str, Any],
) -> None:
    handle, target = await to_answer_period(env)
    await until(handle, waiting_at("await_answer"))
    media = await fetch(
        env, "SELECT id FROM documents WHERE case_id = $1 AND document_type = 'account_media'",
        target,
    )  # fmt: skip
    enclosures = [str(r["id"]) for r in media]
    await report_dispute(env, handle)
    await until(handle, lambda p: p.stage == "dispute_response")
    await choose(env, handle, {"response": "L02", "enclosures": enclosures})
    await approve_letter(env, handle)
    back = await until(handle, waiting_at("await_answer"))
    assert back.stage == "answer_period"  # back where it was
    assert [d for d, _ in await documents(env, target)][-1] == "L02"
    await handle.terminate("test done")


async def test_a_bankruptcy_during_the_answer_period_goes_to_closing_review(
    env: dict[str, Any],
) -> None:
    handle, target = await to_answer_period(env)
    await until(handle, waiting_at("await_answer"))
    await report(env, handle, "bankruptcy_notice")
    await until(handle, at_approval("attorney_closing_review"))
    [answer] = await fetch(
        env, "SELECT status FROM case_deadlines WHERE case_id = $1 "
        "AND deadline_type = 'answer_due'", target,
    )  # fmt: skip
    assert answer["status"] == "cancelled"  # D37: never left open
    await handle.terminate("test done")


async def test_an_unverified_agent_report_of_an_answer_moves_nothing(env: dict[str, Any]) -> None:
    handle, target = await to_answer_period(env)
    await until(handle, waiting_at("await_answer"))
    reported = await report(env, handle, "answer_filed", source="agent", answer_type="denial")
    assert not reported.verified
    assert reported.hold.hold_type == "answer_reported"  # protective: no default judgment
    progress = await handle.query(CaseLifecycleWorkflow.progress)
    assert (progress.state, progress.step) == ("waiting", "await_answer")  # nothing moved
    suit = await lawsuit_of(env, target)
    assert suit["status"] == "served"  # the lawsuit is not moved by it either
    assert (await activities(env, suit["id"]))[-1] == ("answer_filed", "reported", "unverified")
    await handle.terminate("test done")
