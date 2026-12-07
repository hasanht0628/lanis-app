"""Case lifecycle end to end: definition -> generic workflow -> stages 01-04 -> pre-suit wait ->
suit readiness.

Fresh migrated + seeded database, fake vendors, fake checklist model (no API cost), and Temporal's
time-skipping test server: the 45-day pre-suit wait is skipped (`past_pre_suit_wait`). The seeded
cases have no account documents, so suit readiness then escalates naming that condition
(tests/integration/test_litigation.py runs the litigation stages). People act through the same
paths as the CLI (approvals service, workflow updates).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest
import yaml
from pydantic import SecretStr
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.client import WorkflowHandle, WorkflowUpdateFailedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from app.agents.case_tools.context import load_consumer
from app.agents.case_tools.tools import set_tool_database
from app.agents.models import set_model_override
from app.core.config import DatabaseSettings, Settings
from app.core.errors import PermanentBusinessError
from app.db.session import Database
from app.lifecycle.definition import WorkflowSpec
from app.lifecycle.repository import (
    DEFINITIONS_DIR,
    read_definition_files,
    sync_workflow_definitions,
)
from app.orchestration.registry import WORKFLOWS, bound_activities
from app.orchestration.worker import build_worker
from app.rules.repository import read_rule_files, sync_rules
from app.services.approvals import submit_decision
from app.storage import object_store
from app.workflows.case_lifecycle import CaseLifecycleWorkflow
from app.workflows.contracts.lifecycle import (
    LifecycleInput,
    LifecycleProgress,
    ReleaseHoldInput,
    ReportEventInput,
    ResumeInput,
)
from tests.support.fake_checklist import fake_checklist_model
from tests.support.firm_config import load_firm_config
from tests.support.intake_fixtures import RULES_DIR
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)
from tests.unit.test_rules_and_pii import key as new_pii_key

pytestmark = pytest.mark.integration


@pytest.fixture  # one per test: each test's skipped waits (45 days...) must not move the clock
async def temporal() -> AsyncIterator[WorkflowEnvironment]:  # of the next (letter dates use it)
    env = await WorkflowEnvironment.start_time_skipping(plugins=[PydanticAIPlugin()])
    try:
        yield env
    finally:
        await env.shutdown()


@pytest.fixture
async def env(
    scratch: ScratchDatabases, temporal: WorkflowEnvironment, tmp_path: Path
) -> AsyncIterator[dict[str, Any]]:
    name = await scratch.create("lifecycle")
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
    model, calls = fake_checklist_model()
    set_model_override("pre_demand_checklist", model)
    set_tool_database(db)
    task_queue = f"lifecycle-{uuid4().hex[:8]}"

    worker = build_worker(
        temporal.client, task_queue=task_queue, activities=bound_activities(db, settings)
    )
    async with worker:
        yield {
            "name": name,
            "db": db,
            "settings": settings,
            "client": temporal.client,
            "task_queue": task_queue,
            "checklist_calls": calls,
            "temporal": temporal,
        }
    set_model_override("pre_demand_checklist", None)
    set_tool_database(None)
    await db.dispose()


# ---------------------------------------------------------------- helpers


async def fetch(env: dict[str, Any], sql: str, *args: Any) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(app_dsn(env["name"]))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def case_id(env: dict[str, Any], number: str) -> UUID:
    return (await fetch(env, "SELECT id FROM cases WHERE case_number = $1", number))[0]["id"]


async def user(env: dict[str, Any], email: str) -> UUID:
    return (await fetch(env, "SELECT id FROM users WHERE email = $1", email))[0]["id"]


async def start(
    env: dict[str, Any], number: str, *, fake: dict[str, str] | None = None, key: str | None = None
) -> tuple[WorkflowHandle[Any, Any], UUID]:
    target = await case_id(env, number)
    if fake:
        await fetch(
            env,
            "UPDATE accounts SET extra_data = extra_data || jsonb_build_object('fake_vendor', "
            "$1::jsonb) WHERE id = (SELECT account_id FROM cases WHERE id = $2)",
            json.dumps(fake),
            target,
        )
    handle = await env["client"].start_workflow(
        CaseLifecycleWorkflow.run,
        LifecycleInput(case_id=target, workflow_key=key),
        id=f"lifecycle-test-{uuid4().hex}",
        task_queue=env["task_queue"],
    )
    return handle, target


async def until(
    handle: WorkflowHandle[Any, Any], check: Callable[[LifecycleProgress], bool]
) -> LifecycleProgress:
    async with asyncio.timeout(30):
        while True:
            progress = await handle.query(CaseLifecycleWorkflow.progress)
            if check(progress):
                return progress
            await asyncio.sleep(0.2)


async def past_pre_suit_wait(
    env: dict[str, Any], handle: WorkflowHandle[Any, Any]
) -> LifecycleProgress:
    """Skip the 45-day pre-suit wait; the case reaches suit readiness, which escalates: the
    seeded cases have no account documents (rule litigation.readiness.media)."""
    await until(handle, lambda p: p.state == "waiting" and p.step == "wait_suit_eligibility")
    await env["temporal"].sleep(timedelta(days=46))
    progress = await until(handle, lambda p: p.state == "escalated")
    reason = progress.escalation_reason or ""
    assert progress.step == "readiness_check" and "readiness_check: not_ready" in reason
    assert "media (missing: agreement or statement" in reason  # debt buyers: + bill_of_sale
    return progress


def at_approval(step: str) -> Callable[[LifecycleProgress], bool]:
    return lambda p: p.state == "awaiting_approval" and p.step == step


async def decide(
    env: dict[str, Any],
    approval_id: UUID | None,
    email: str,
    decision: str,
    notes: str | None = None,
) -> Any:
    assert approval_id is not None
    return await submit_decision(
        env["client"],
        env["db"],
        approval_id=approval_id,
        reviewer_user_id=await user(env, email),
        decision=decision,  # type: ignore[arg-type]
        notes=notes,
    )


async def steps(env: dict[str, Any], target: UUID) -> list[tuple[str, str]]:
    rows = await fetch(
        env,
        "SELECT t.input_refs->>'step' AS step, t.result_refs->>'outcome' AS outcome "
        "FROM agent_tasks t JOIN agent_plans p ON p.id = t.plan_id "
        "WHERE p.case_id = $1 AND t.input_refs ? 'step' ORDER BY t.created_at",
        target,
    )
    return [(r["step"], r["outcome"]) for r in rows]


async def replay(client: Any, workflow_id: str) -> None:
    replayer = Replayer(workflows=WORKFLOWS, plugins=[PydanticAIPlugin()])
    await replayer.replay_workflow(await client.get_workflow_handle(workflow_id).fetch_history())


# ---------------------------------------------------------------- tests


async def test_a_clean_case_runs_from_intake_to_suit_readiness(env: dict[str, Any]) -> None:
    handle, target = await start(env, "SYN-00002")
    progress = await until(handle, at_approval("attorney_pre_demand_review"))
    assert (progress.workflow_key, progress.version) == ("collections_lifecycle", 1)
    assert await steps(env, target) == [
        ("intake_outcome", "accepted"),
        ("scra_scrub", "clear"),
        ("lexisnexis_scrub", "clear"),
        ("scra_freshness", "fresh"),
        ("pre_demand_checklist", "all_supported"),
        ("attorney_pre_demand_review", None),
    ]
    approval = (
        await fetch(env, "SELECT * FROM approvals WHERE id = $1", progress.pending_approval_id)
    )[0]
    assert approval["approval_type"] == "attorney_review"
    assert "Checklist: 6/6 supported" in approval["request_summary"]

    # Only an attorney may sign off: an operator and a (non-attorney) reviewer are refused.
    for email in ("operator@example.com", "reviewer@example.com"):
        with pytest.raises(PermanentBusinessError):
            await decide(env, progress.pending_approval_id, email, "approve")
    assert (await handle.query(CaseLifecycleWorkflow.progress)).state == "awaiting_approval"
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    with pytest.raises(PermanentBusinessError):  # decided once; a second decision is refused
        await decide(env, progress.pending_approval_id, "reviewer@example.com", "reject")

    await past_pre_suit_wait(env, handle)  # skipped by the test server
    assert (await steps(env, target))[-7:] == [
        ("attorney_pre_demand_review", "approved"), ("pre_print", "pass"),
        ("generate_notice", "generated"),
        ("approve_notice", "not_required"),  # L01 is approved_once: covered by the sign-off
        ("mail_notice", "mailed"), ("wait_suit_eligibility", "elapsed"),
        ("readiness_check", "not_ready"),
    ]  # fmt: skip

    case = (await fetch(env, "SELECT * FROM cases WHERE id = $1", target))[0]
    assert (case["lifecycle_stage"], case["status"]) == ("suit_readiness", "active")
    scrubs = await fetch(
        env, "SELECT check_type, result FROM compliance_checks WHERE case_id = $1 "
        "ORDER BY check_type", target,
    )  # fmt: skip
    assert [(s["check_type"], s["result"]) for s in scrubs] == [
        ("scrub.lexisnexis", "clear"), ("scrub.scra", "clear"),
    ]  # fmt: skip
    ops = await fetch(
        env, "SELECT operation_type, status FROM integration_operations WHERE case_id = $1", target
    )
    assert sorted(o["operation_type"] for o in ops) == [
        "consumer_scrub", "mail_letter", "scra_check",
    ]  # fmt: skip
    assert {o["status"] for o in ops} == {"succeeded"}

    # The validation notice: L01 built from the case data, PDF, stored encrypted, approved via
    # the attorney pre-demand review (D14), then final once mailed.
    [document] = await fetch(env, "SELECT * FROM documents WHERE case_id = $1", target)
    assert (document["document_type"], document["status"], document["source_type"]) == (
        "L01", "final", "template:L01@v1",
    )  # fmt: skip
    assert document["mime_type"] == "application/pdf"
    pdf = await object_store(env["settings"]).get_bytes(document["storage_key"])
    assert pdf.startswith(b"%PDF")
    raw = (env["settings"].storage_dir / document["storage_key"]).read_bytes()
    assert not raw.startswith(b"%PDF")  # stored encrypted
    uses = await fetch(
        env, "SELECT count(*) FROM document_template_uses WHERE document_id = $1", document["id"]
    )
    assert uses[0][0] == 5  # template, firm, state, client, schema
    [generated] = await fetch(
        env,
        "SELECT payload FROM case_events WHERE case_id = $1 AND event_type = 'document.generated'",
        target,
    )
    payload = json.loads(generated["payload"])
    assert payload["approval_id"] == str(approval["id"])  # linked to the pre-demand sign-off
    assert payload["sha256"] == document["sha256"] and payload["letter_date"]
    assert payload["rules"] == [
        "calendar.us_federal_holidays@v1",
        "documents.jurisdiction_timezone@v1",
        "lifecycle.validation.itemization@v1",
        "lifecycle.validation.period_end@v1",
    ]

    [mail] = await fetch(env, "SELECT * FROM communications WHERE case_id = $1", target)
    assert (mail["channel"], mail["direction"], mail["status"]) == ("mail", "outbound", "sent")
    [delivery] = await fetch(
        env, "SELECT * FROM communication_deliveries WHERE communication_id = $1", mail["id"]
    )
    assert delivery["provider"] == "print_vendor" and delivery["provider_job_id"].startswith("FAKE")

    [deadline] = await fetch(env, "SELECT * FROM case_deadlines WHERE case_id = $1", target)
    mailed = (
        await fetch(
            env,
            "SELECT occurred_at FROM case_events WHERE case_id = $1 "
            "AND event_type = 'validation_notice.mailed'",
            target,
        )
    )[0]["occurred_at"]
    assert deadline["deadline_type"] == "suit_earliest_date" and deadline["status"] == "completed"
    # Same due date as before the shared deadline math (D31): the Ohio date of mailing + 45 days,
    # taking effect at the start of that day in the case's time zone.
    ohio = ZoneInfo("America/New_York")
    assert deadline["jurisdiction_timezone"] == "America/New_York"
    assert (
        deadline["due_at"].astimezone(ohio).date()
        == (mailed + timedelta(days=45)).astimezone(ohio).date()
    )
    assert deadline["due_at"].astimezone(ohio).time() == datetime.min.time()
    explanation = json.loads(deadline["calculation_inputs"])["explanation"]
    assert any("count 45 calendar days" in line for line in explanation)
    assert deadline["approved_rule_ref"] == "lifecycle.suit.earliest_after_notice@v1"

    plan = (await fetch(env, "SELECT * FROM agent_plans WHERE case_id = $1", target))[0]
    assert plan["status"] == "active"  # escalated at suit readiness, waiting for a person
    assert json.loads(plan["plan"])["workflow_version"] == 1
    await replay(env["client"], handle.id)
    await handle.terminate("test done")


async def test_bankruptcy_scrub_holds_and_routes_to_closing(env: dict[str, Any]) -> None:
    handle, target = await start(env, "SYN-00004", fake={"lexisnexis": "bankruptcy"})
    progress = await until(handle, at_approval("attorney_closing_review"))
    holds = await fetch(env, "SELECT hold_type, status FROM case_holds WHERE case_id = $1", target)
    assert [(h["hold_type"], h["status"]) for h in holds] == [("bankruptcy", "active")]
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    result = await handle.result()
    assert result.ending == "closed_returned_to_client"
    case = (await fetch(env, "SELECT * FROM cases WHERE id = $1", target))[0]
    assert (case["status"], case["closure_reason"]) == ("closed", "returned_to_client")
    assert await fetch(env, "SELECT 1 FROM documents WHERE case_id = $1", target) == []
    assert await fetch(env, "SELECT 1 FROM communications WHERE case_id = $1", target) == []


async def test_a_fraud_report_blocks_the_notice_until_an_attorney_releases_it(
    env: dict[str, Any],
) -> None:
    handle, target = await start(env, "SYN-00005")
    progress = await until(handle, at_approval("intake_review"))  # SYN-00005 was flagged
    await decide(env, progress.pending_approval_id, "reviewer@example.com", "approve")
    progress = await until(handle, at_approval("attorney_pre_demand_review"))

    # A client viewer may not report events; an operator may.
    with pytest.raises(WorkflowUpdateFailedError):
        await handle.execute_update(
            CaseLifecycleWorkflow.report_event,
            ReportEventInput(
                event_type="fraud_reported",
                reported_by_user_id=await user(env, "client.viewer@example.com"),
            ),
        )
    reported = await handle.execute_update(
        CaseLifecycleWorkflow.report_event,
        ReportEventInput(
            event_type="fraud_reported",
            reported_by_user_id=await user(env, "operator@example.com"),
            note="Consumer reports identity theft.",
        ),
    )
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    progress = await until(handle, lambda p: p.state == "blocked")
    assert progress.step == "generate_notice" and "fraud_identity_theft" in progress.blocked_by[0]
    assert await fetch(env, "SELECT 1 FROM documents WHERE case_id = $1", target) == []

    release = ReleaseHoldInput(
        hold_id=reported.hold.id, user_id=await user(env, "reviewer@example.com")
    )
    with pytest.raises(WorkflowUpdateFailedError):  # fraud holds: attorney only
        await handle.execute_update(CaseLifecycleWorkflow.release_hold, release)
    await handle.execute_update(
        CaseLifecycleWorkflow.release_hold,
        release.model_copy(update={"user_id": await user(env, "attorney@example.com")}),
    )
    await past_pre_suit_wait(env, handle)
    assert len(await fetch(env, "SELECT 1 FROM communications WHERE case_id = $1", target)) == 1
    # Built as of when the gate let it run (after the release), so it was mailed first time.
    assert len(await fetch(env, "SELECT 1 FROM documents WHERE case_id = $1", target)) == 1
    await replay(env["client"], handle.id)


async def test_a_represented_consumer_gets_no_notice_until_counsel_is_stored(
    env: dict[str, Any],
) -> None:
    """The represented hold restricts contacting the consumer; the notice itself is refused by
    the case data builder because counsel's details are not stored yet (decision O8)."""
    handle, target = await start(env, "SYN-00002")
    progress = await until(handle, at_approval("attorney_pre_demand_review"))
    await handle.execute_update(
        CaseLifecycleWorkflow.report_event,
        ReportEventInput(
            event_type="attorney_representation",
            reported_by_user_id=await user(env, "operator@example.com"),
        ),
    )
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    progress = await until(handle, lambda p: p.state == "escalated")
    reason = progress.escalation_reason or ""
    assert "generate_notice: failed" in reason and "represented by an attorney" in reason
    assert await fetch(env, "SELECT 1 FROM documents WHERE case_id = $1", target) == []
    assert await fetch(env, "SELECT 1 FROM communications WHERE case_id = $1", target) == []
    await handle.terminate("test done")


# ---------------------------------------------------------------- document approvals (piece 6)


async def l01_needs_attorney_review(env: dict[str, Any]) -> None:
    """The test-only switch: a changed rule version makes L01 attorney_review (production
    rules: approved_once). Exactly what an edited rules file + `make load-rules` would do."""
    specs = read_rule_files(RULES_DIR)  # all files: a rule missing from the sync is retired
    for spec in specs:
        if spec["rule_key"] == "documents.approval.classes":
            spec["parameters"]["by_template"]["L01"] = "attorney_review"
    async with env["db"].session() as session:
        await sync_rules(session, specs, source="test switch", retire_missing=True)
        await session.commit()


async def at_notice_approval(env: dict[str, Any]) -> tuple[Any, UUID, LifecycleProgress]:
    await l01_needs_attorney_review(env)
    handle, target = await start(env, "SYN-00002")
    progress = await until(handle, at_approval("attorney_pre_demand_review"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    return handle, target, await until(handle, at_approval("approve_notice"))


async def documents_of(env: dict[str, Any], target: UUID) -> list[asyncpg.Record]:
    return await fetch(env, "SELECT * FROM documents WHERE case_id = $1 ORDER BY version", target)


async def test_an_attorney_review_notice_is_drafted_approved_then_mailed(
    env: dict[str, Any],
) -> None:
    handle, target, progress = await at_notice_approval(env)
    [draft] = await documents_of(env, target)
    assert (draft["status"], draft["version"]) == ("review", 1)
    [approval] = await fetch(
        env, "SELECT * FROM approvals WHERE id = $1", progress.pending_approval_id
    )
    assert (approval["target_type"], approval["approval_type"], approval["status"]) == (
        "document", "attorney_review", "pending",
    )  # fmt: skip
    assert approval["target_document_id"] == draft["id"]
    assert approval["target_hash"] == draft["sha256"]  # pinned to the exact PDF

    # A reviewer is not an attorney: refused (rule roles; the trigger agrees).
    with pytest.raises(PermanentBusinessError):
        await decide(env, progress.pending_approval_id, "reviewer@example.com", "approve")
    # A changed PDF: the approval no longer counts.
    await fetch(env, "UPDATE documents SET sha256 = repeat('0', 64) WHERE id = $1", draft["id"])
    with pytest.raises(PermanentBusinessError):
        await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    await fetch(env, "UPDATE documents SET sha256 = $1 WHERE id = $2", draft["sha256"], draft["id"])

    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    await past_pre_suit_wait(env, handle)
    [mailed] = await documents_of(env, target)
    assert mailed["status"] == "final"
    [mail] = await fetch(env, "SELECT * FROM communications WHERE case_id = $1", target)
    assert list(mail["attachment_document_ids"]) == [draft["id"]]
    [decided] = await fetch(
        env, "SELECT payload FROM case_events WHERE case_id = $1 AND event_type = "
        "'approval.approved' AND correlation_id = $2", target, approval["id"],
    )  # fmt: skip
    assert json.loads(decided["payload"])["sha256"] == draft["sha256"]
    await replay(env["client"], handle.id)


async def test_changes_requested_escalates_then_a_rebuild_is_a_new_version(
    env: dict[str, Any],
) -> None:
    handle, target, progress = await at_notice_approval(env)
    await decide(
        env, progress.pending_approval_id, "attorney@example.com", "request_changes",
        notes="Balance looks wrong.",
    )  # fmt: skip
    progress = await until(handle, lambda p: p.state == "escalated")
    assert "approve_notice: changes_requested" in (progress.escalation_reason or "")
    [first] = await documents_of(env, target)
    assert first["status"] == "draft"

    # Someone fixes the data, then resumes at the generate step (D24).
    await handle.execute_update(
        CaseLifecycleWorkflow.resume,
        ResumeInput(target="step:generate_notice", user_id=await user(env, "attorney@example.com")),
    )
    progress = await until(handle, at_approval("approve_notice"))
    old, new = await documents_of(env, target)
    assert (old["id"], old["status"]) == (first["id"], "archived")
    assert (new["version"], new["status"]) == (2, "review")
    assert new["document_family_id"] == old["id"]  # same family, next version
    [superseded] = await fetch(
        env, "SELECT payload FROM case_events WHERE case_id = $1 "
        "AND event_type = 'document.superseded'", target,
    )  # fmt: skip
    assert json.loads(superseded["payload"])["replaced_by"] == str(new["id"])
    [pending] = await fetch(
        env, "SELECT * FROM approvals WHERE id = $1", progress.pending_approval_id
    )
    assert (pending["target_document_id"], pending["target_hash"]) == (new["id"], new["sha256"])

    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve")
    await past_pre_suit_wait(env, handle)
    [mail] = await fetch(env, "SELECT * FROM communications WHERE case_id = $1", target)
    assert list(mail["attachment_document_ids"]) == [new["id"]]  # the approved version only
    await replay(env["client"], handle.id)


async def test_a_rejected_notice_escalates_and_is_archived(env: dict[str, Any]) -> None:
    handle, target, progress = await at_notice_approval(env)
    await decide(env, progress.pending_approval_id, "attorney@example.com", "reject")
    progress = await until(handle, lambda p: p.state == "escalated")
    assert "approve_notice: rejected" in (progress.escalation_reason or "")
    [document] = await documents_of(env, target)
    assert document["status"] == "archived"
    assert await fetch(env, "SELECT 1 FROM communications WHERE case_id = $1", target) == []
    await handle.terminate("test done")


async def test_changes_requested_reruns_the_checklist_then_rejection_closes(
    env: dict[str, Any],
) -> None:
    handle, target = await start(env, "SYN-00002")
    first = await until(handle, at_approval("attorney_pre_demand_review"))
    await decide(env, first.pending_approval_id, "attorney@example.com", "request_changes",
                 "Check the creditor again")  # fmt: skip
    second = await until(
        handle,
        lambda p: (
            at_approval("attorney_pre_demand_review")(p)
            and p.pending_approval_id not in (None, first.pending_approval_id)
        ),
    )
    assert env["checklist_calls"]["saw_feedback"] == [False, True]
    await decide(env, second.pending_approval_id, "attorney@example.com", "reject", "No standing")
    closing = await until(handle, at_approval("attorney_closing_review"))
    await decide(env, closing.pending_approval_id, "attorney@example.com", "approve")
    assert (await handle.result()).ending == "closed_returned_to_client"
    assert [s for s, _ in await steps(env, target)].count("pre_demand_checklist") == 2


async def test_litigious_match_is_reviewed_then_cleared(env: dict[str, Any]) -> None:
    handle, target = await start(env, "SYN-00002", fake={"lexisnexis": "litigious"})
    progress = await until(handle, at_approval("attorney_litigious_review"))
    await decide(env, progress.pending_approval_id, "attorney@example.com", "approve",
                 "Different person (DOB differs).")  # fmt: skip
    await until(handle, at_approval("attorney_pre_demand_review"))
    hold = (await fetch(env, "SELECT * FROM case_holds WHERE case_id = $1", target))[0]
    assert (hold["hold_type"], hold["status"]) == ("litigious_consumer", "resolved")
    assert hold["resolved_by_user_id"] == await user(env, "attorney@example.com")
    await handle.terminate("test done")


async def test_an_edited_definition_cannot_skip_the_attorney_sign_off(
    env: dict[str, Any], tmp_path: Path
) -> None:
    # A definition that goes straight from intake to the notice, without the attorney review.
    data = yaml.safe_load((DEFINITIONS_DIR / "collections_lifecycle.yaml").read_text())
    data["workflow_key"] = "careless_lifecycle"
    scrubs = next(s for s in data["stages"] if s["key"] == "scrubs")
    scrubs["steps"][1]["outcomes"]["clear"] = "stage:validation_notice"  # skip stage 03
    spec = WorkflowSpec.model_validate(data)
    async with env["db"].session() as session:
        await sync_workflow_definitions(session, [*read_definition_files(), ("t.yaml", spec)])
        await session.commit()

    handle, target = await start(env, "SYN-00002", key="careless_lifecycle")
    progress = await until(handle, lambda p: p.state == "escalated")
    assert progress.step == "generate_notice"
    assert "lifecycle.signoff.send_validation_notice" in (progress.escalation_reason or "")
    assert await fetch(env, "SELECT 1 FROM documents WHERE case_id = $1", target) == []

    resume = ResumeInput(target="end:closed_returned_to_client",
                         user_id=await user(env, "operator@example.com"))  # fmt: skip
    with pytest.raises(WorkflowUpdateFailedError):  # operators cannot redirect a case
        await handle.execute_update(CaseLifecycleWorkflow.resume, resume)
    await handle.execute_update(
        CaseLifecycleWorkflow.resume,
        resume.model_copy(update={"user_id": await user(env, "attorney@example.com")}),
    )
    assert (await handle.result()).ending == "closed_returned_to_client"


async def test_running_cases_keep_their_definition_version(env: dict[str, Any]) -> None:
    handle, _ = await start(env, "SYN-00002")
    await until(handle, at_approval("attorney_pre_demand_review"))

    data = yaml.safe_load((DEFINITIONS_DIR / "collections_lifecycle.yaml").read_text())
    data["title"] = "Consumer collections lifecycle (edited)"
    async with env["db"].session() as session:
        report = await sync_workflow_definitions(
            session, [("collections_lifecycle.yaml", WorkflowSpec.model_validate(data))]
        )
        await session.commit()
    assert report.created == ["collections_lifecycle@v2"]
    assert report.retired == ["collections_lifecycle@v1"]

    assert (await handle.query(CaseLifecycleWorkflow.progress)).version == 1  # pinned
    newer, _ = await start(env, "SYN-00004")
    assert (await until(newer, lambda p: p.version is not None)).version == 2
    for h in (handle, newer):
        await h.terminate("test done")


async def test_tool_data_is_minimised(env: dict[str, Any]) -> None:
    async with env["db"].session() as session:
        consumer = await load_consumer(session, await case_id(env, "SYN-00001"))
    dumped = consumer.model_dump_json()
    assert "ssn_on_file" in dumped and "encrypted_ssn" not in dumped
    assert "contact_data" not in dumped and "example.com" not in dumped
    assert "Example Street" not in dumped and consumer.address_states == ["OH"]
