"""What lifecycle steps DO: deterministic checks, vendor calls, documents, actions, deadlines.

Each function runs as one Temporal activity and is idempotent: work is keyed by the step's task id
(integration_operations.idempotency_key, documents.created_by_actor_id, deadlines by source event),
so a retried activity returns the first result instead of repeating it.
Timings come from firm rules (`lifecycle.*` in policy_rules), never from code.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConfigurationError, NotFoundError, PermanentBusinessError
from app.db.models import (
    Account,
    AgentTask,
    Approval,
    Case,
    CaseDeadline,
    CaseEvent,
    CaseHold,
    Communication,
    CommunicationDelivery,
    ComplianceCheck,
    Consumer,
    Document,
    Integration,
    IntegrationOperation,
)
from app.db.session import Database
from app.documents.case_data import build_case_data, case_timezone, local_date
from app.integrations import adapter_for
from app.lifecycle.catalog import CHECKS, DOCUMENT_RELEASE_OPERATIONS, INTEGRATIONS, TEMPLATES
from app.rules.repository import load_rule_set
from app.services.document_approvals import (
    APPROVED_ONCE,
    approval_class,
    covering_rule,
    document_from_step,
    mark_released,
    require_releasable,
)
from app.services.documents import generate_case_document
from app.services.lifecycle import _event
from app.storage import object_store
from app.workflows.contracts.lifecycle import DeadlineInfo, DeadlineInput, StepInput, StepResult

log = structlog.get_logger(__name__)

SCRUB_CHECK_TYPE = {"lexisnexis": "scrub.lexisnexis", "dmdc": "scrub.scra"}


async def _case_parts(session: AsyncSession, case_id: UUID) -> tuple[Case, Account, Consumer]:
    case = await session.get(Case, case_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} not found")
    account = await session.get(Account, case.account_id)
    assert account is not None
    consumer = await session.get(Consumer, account.consumer_id)
    assert consumer is not None
    return case, account, consumer


def _address(consumer: Consumer) -> dict[str, Any]:
    addresses = (consumer.contact_data or {}).get("addresses") or []
    return addresses[0] if addresses and isinstance(addresses[0], dict) else {}


async def _latest_scrub(
    session: AsyncSession, case_id: UUID, check_type: str
) -> ComplianceCheck | None:
    return await session.scalar(
        select(ComplianceCheck)
        .where(
            ComplianceCheck.case_id == case_id,
            ComplianceCheck.check_type == check_type,
            ComplianceCheck.status == "completed",
        )
        .order_by(ComplianceCheck.completed_at.desc())
        .limit(1)
    )


# ---------------------------------------------------------------- checks


async def run_check(db: Database, params: StepInput) -> StepResult:
    if params.name not in CHECKS:
        raise ConfigurationError(f"Unknown check {params.name!r}")
    async with db.session() as session:
        if params.name == "intake_outcome":
            result = await _intake_outcome(session, params)
        elif params.name == "scrub_freshness":
            result = await _scrub_freshness(session, params)
        else:
            result = await _pre_print(session, params)
    assert result.outcome in CHECKS[params.name].outcomes
    return result


async def _intake_outcome(session: AsyncSession, params: StepInput) -> StepResult:
    case = await session.get(Case, params.case_id)
    if case is None:
        raise NotFoundError(f"Case {params.case_id} not found")
    outcome = {
        "active": "accepted",
        "intake_review": "needs_review",
        "paused": "on_hold",
        "closed": "closed",
    }[case.status]
    return StepResult(outcome=outcome, detail=f"case status {case.status}")


async def _scrub_freshness(session: AsyncSession, params: StepInput) -> StepResult:
    check_type = params.params["check_type"]
    rule = (await load_rule_set(session)).get(params.params["max_age_rule"])
    if rule is None:
        raise ConfigurationError(f"No rule {params.params['max_age_rule']!r} in force")
    latest = await _latest_scrub(session, params.case_id, check_type)
    if latest is None or latest.completed_at is None:
        return StepResult(outcome="missing", detail=f"no completed {check_type}")
    now = await session.scalar(select(func.now()))
    age = now - latest.completed_at
    max_age = timedelta(days=int(rule.parameters["max_age_days"]))
    outcome = "fresh" if age <= max_age else "stale"
    return StepResult(
        outcome=outcome,
        detail=f"{check_type} is {age.days} day(s) old (max {max_age.days}, {rule.ref})",
        refs={"compliance_check_id": str(latest.id), "rule": rule.ref},
    )


async def _pre_print(session: AsyncSession, params: StepInput) -> StepResult:
    case, account, consumer = await _case_parts(session, params.case_id)
    address = _address(consumer)
    problems = [f"missing {f}" for f in ("line1", "city", "state", "zip") if not address.get(f)]
    if not consumer.legal_name:
        problems.append("missing consumer name")
    if account.current_balance is None or account.current_balance <= Decimal("0"):
        problems.append("balance is not above 0")
    if not account.creditor_name:
        problems.append("missing creditor")
    for check_type in params.params.get("required_scrubs", []):
        latest = await _latest_scrub(session, case.id, check_type)
        if latest is None or latest.result != "clear":
            problems.append(f"{check_type} not clear")
    if problems:
        return StepResult(outcome="fail", detail="; ".join(problems))
    return StepResult(outcome="pass", detail="all pre-print checks passed")


# ---------------------------------------------------------------- integrations


async def _integration(session: AsyncSession, provider: str, settings: Settings) -> Integration:
    adapter = adapter_for(provider, settings)
    row = await session.scalar(
        select(Integration).where(
            Integration.provider_name == provider, Integration.client_id.is_(None)
        )
    )
    if row is None:
        row = Integration(
            integration_type=adapter.integration_type,
            provider_name=provider,
            display_name=adapter.display_name,
            config={"mode": "fake"} if settings.is_local else {},
        )
        session.add(row)
        await session.flush()
    if not row.enabled:
        raise ConfigurationError(f"Integration {provider!r} is disabled")
    return row


async def call_integration(db: Database, settings: Settings, params: StepInput) -> StepResult:
    """Call a vendor once per step (idempotency key = task id) and record what it returned."""
    assert params.provider is not None
    key = (params.provider, params.name)
    if key not in INTEGRATIONS:
        raise ConfigurationError(f"Unknown integration {key}")
    idempotency_key = str(params.task_id)
    store = object_store(settings)
    async with db.session() as session:
        integration = await _integration(session, params.provider, settings)
        done = await session.scalar(
            select(IntegrationOperation).where(
                IntegrationOperation.integration_id == integration.id,
                IntegrationOperation.idempotency_key == idempotency_key,
                IntegrationOperation.status == "succeeded",
            )
        )
        if done is not None and done.response_storage_key:  # repeated activity
            stored = json.loads(await store.get_text(done.response_storage_key))
            return StepResult.model_validate(stored["step_result"])

        case, account, _ = await _case_parts(session, params.case_id)
        request: dict[str, Any] = {
            "case_id": str(case.id),
            # Dev-only steering of the fake vendors (synthetic data).
            "fake_outcome": ((account.extra_data or {}).get("fake_vendor") or {}).get(
                params.provider
            ),
        }
        document: Document | None = None
        if params.name in DOCUMENT_RELEASE_OPERATIONS:
            document = await _document_from_step(session, params, params.params["document_step"])
            # D28: whatever the playbook says, only the latest approved version, unchanged, with
            # its approval pinned to this sha256 (or covered, for approved_once) leaves the firm.
            await require_releasable(session, settings, document, params.plan_id)
        if params.name == "mail_letter":
            assert document is not None
            stale = await _letter_date_passed(session, case.id, document, now=params.as_of)
            if stale is not None:  # nothing mailed; the workflow regenerates the letter
                return StepResult(outcome="letter_date_passed", detail=stale)
            request["document_id"] = str(document.id)
        adapter = adapter_for(params.provider, settings)
        vendor = await adapter.call(params.name, request, idempotency_key=idempotency_key)

        operation = IntegrationOperation(
            integration_id=integration.id,
            case_id=case.id,
            operation_type=params.name,
            idempotency_key=idempotency_key,
            status="succeeded",
            external_operation_id=vendor.external_id,
            attempts=1,
            completed_at=func.now(),
        )
        session.add(operation)
        await session.flush()
        refs: dict[str, str] = {"integration_operation_id": str(operation.id)}

        if params.name in ("consumer_scrub", "scra_check"):
            check = ComplianceCheck(
                case_id=case.id,
                check_type=SCRUB_CHECK_TYPE[params.provider],
                status="completed",
                result=vendor.outcome,
                vendor_name=params.provider,
                integration_operation_id=operation.id,
                completed_at=func.now(),
                metadata_={"task_id": str(params.task_id), "external_id": vendor.external_id},
            )
            session.add(check)
            await session.flush()
            refs["compliance_check_id"] = str(check.id)
            detail = f"{params.provider}: {vendor.outcome}"
        elif params.name == "file_document":  # stub: no real e-filing adapter yet
            assert document is not None
            await mark_released(session, document)
            session.add(
                _event(
                    case.id,
                    "document.filed",
                    {"document_id": str(document.id), "provider_job_id": vendor.external_id},
                    actor_type="vendor",
                    correlation=params.task_id,
                )
            )
            refs["document_id"] = str(document.id)
            detail = f"filed via {params.provider} ({vendor.external_id})"
        else:  # mail_letter
            assert document is not None
            refs |= await _record_mailing(session, params, case, document, operation, vendor)
            detail = f"mailed via {params.provider} ({vendor.external_id})"

        result = StepResult(outcome=vendor.outcome, detail=detail, refs=refs)
        response_key, _ = await store.put_text(
            "vendor-responses",
            json.dumps({"response": vendor.response, "step_result": result.model_dump()}),
        )
        operation.response_storage_key = response_key
        integration.last_success_at = func.now()  # type: ignore[assignment]
        await session.commit()
    log.info(
        "integration.called",
        case_id=str(params.case_id),
        provider=params.provider,
        operation=params.name,
        outcome=vendor.outcome,
    )
    return result


async def _document_from_step(session: AsyncSession, params: StepInput, step: str) -> Document:
    """The document generated by `step` earlier in this plan (latest run of that step)."""
    task = await session.scalar(
        select(AgentTask)
        .where(
            AgentTask.plan_id == params.plan_id,
            AgentTask.input_refs["step"].astext == step,
            AgentTask.status == "completed",
        )
        .order_by(AgentTask.completed_at.desc())
        .limit(1)
    )
    document_id = (task.result_refs or {}).get("document_id") if task else None
    if not document_id:
        raise PermanentBusinessError(f"No document generated by step {step!r} in this plan")
    document = await session.get(Document, UUID(document_id))
    if document is None:
        raise NotFoundError(f"Document {document_id} not found")
    return document


async def _record_mailing(
    session: AsyncSession,
    params: StepInput,
    case: Case,
    document: Document,
    operation: IntegrationOperation,
    vendor: Any,
) -> dict[str, str]:
    recipient = {"role": "consumer", "channel": "mail", "address": "address on file"}
    communication = Communication(
        case_id=case.id,
        channel="mail",
        direction="outbound",
        subject=document.title,
        content_storage_key=document.storage_key,
        recipients_snapshot=[recipient],
        attachment_document_ids=[document.id],
        status="sent",
        occurred_at=func.now(),
    )
    session.add(communication)
    await session.flush()
    session.add(
        CommunicationDelivery(
            communication_id=communication.id,
            recipient_snapshot=recipient,
            integration_operation_id=operation.id,
            provider=params.provider,
            provider_job_id=vendor.external_id,
            idempotency_key=str(params.task_id),
            status="submitted",
            submitted_at=func.now(),
        )
    )
    await mark_released(session, document)
    event_type = params.params.get("event_type") or "letter.mailed"
    session.add(
        _event(
            case.id,
            event_type,
            {
                "communication_id": str(communication.id),
                "document_id": str(document.id),
                "provider_job_id": vendor.external_id,
            },
            actor_type="vendor",
            correlation=params.task_id,
        )
    )
    return {"communication_id": str(communication.id), "document_id": str(document.id)}


# ---------------------------------------------------------------- documents


# Template name in a workflow definition -> template key. `validation_notice` is the name older
# definition versions (still pinned by running plans) use for the validation notice.
LEGACY_TEMPLATE_NAMES = {"validation_notice": "L01"}
# approved_once templates the builder can link to their covering approval today.
PRE_DEMAND_APPROVAL_RULE = "lifecycle.approval.pre_demand"


async def generate_document(db: Database, settings: Settings, params: StepInput) -> StepResult:
    """Build the case data (deterministic, from the database) and generate the document from
    the firm's newest approved template: PDF, encrypted store, sha256, template versions.

    Status from the template's approval class (rules `documents.approval.*`): approved_once ->
    `approved`, linked to the covering case approval; any other class -> `draft` (a
    document_approval step asks a person). A rebuild of this step's earlier, not-final document
    becomes its next version and archives it (D17)."""
    template_key = LEGACY_TEMPLATE_NAMES.get(params.name, params.name)
    if template_key not in TEMPLATES:
        raise ConfigurationError(f"Unknown template {params.name!r}")
    async with db.session() as session:
        existing = await session.scalar(
            select(Document).where(
                Document.created_by_actor_type == "system",
                Document.created_by_actor_id == params.task_id,
            )
        )
        if existing is not None:  # repeated activity: same document, same refs
            generated = await _generated_event(session, existing)
            return StepResult(
                outcome="generated",
                detail=f"{existing.source_type}",
                refs=_document_refs(existing.id, generated),
            )
        task = await session.get(AgentTask, params.task_id)
        if task is None:
            raise NotFoundError(f"Task {params.task_id} not found")
        as_of = params.as_of or task.created_at  # D9: when the gate passed (older histories:
        # the task's start); a retried activity gets the same value
        rules = await load_rule_set(session)
        approved = approval_class(rules, template_key) == APPROVED_ONCE
        if approved and covering_rule(rules, template_key) != PRE_DEMAND_APPROVAL_RULE:
            raise ConfigurationError(f"{template_key}: only pre-demand coverage is supported")
        step = (task.input_refs or {}).get("step")
        earlier = (
            await document_from_step(session, params.plan_id, step, exclude_task=task.id)
            if step
            else None
        )
    built = await build_case_data(
        db, params.case_id, template_key, as_of=as_of, plan_id=params.plan_id
    )
    if approved and built.approval_id is None:
        raise PermanentBusinessError(
            f"{template_key}: no approved attorney pre-demand review in this plan"
        )
    details: dict[str, Any] = {"rules": built.rules_used}
    if built.letter_date is not None:
        details["letter_date"] = built.letter_date.isoformat()
    document = await generate_case_document(
        db,
        settings,
        case_id=params.case_id,
        template_key=template_key,
        data=built.data,
        parts=built.parts,
        actor_type="system",
        actor_id=params.task_id,
        status="approved" if approved else "draft",
        approval_id=built.approval_id if approved else None,
        correlation=params.task_id,
        event_details=details,
        as_of=as_of,
        supersedes=earlier.id if earlier is not None and earlier.status != "final" else None,
    )
    payload = {**details, **({"approval_id": str(built.approval_id)} if approved else {})}
    if not document.created:  # an overlapping attempt made it first: report that one
        async with db.session() as session:
            first = await session.get(Document, document.document_id)
            assert first is not None
            payload = await _generated_event(session, first)
    return StepResult(
        outcome="generated",
        detail=f"{document.template} ({', '.join(built.rules_used) or 'no rules'})",
        refs=_document_refs(document.document_id, payload),
    )


async def _generated_event(session: AsyncSession, document: Document) -> dict[str, Any]:
    event = await session.scalar(
        select(CaseEvent).where(
            CaseEvent.case_id == document.case_id,
            CaseEvent.event_type == "document.generated",
            CaseEvent.payload["document_id"].astext == str(document.id),
        )
    )
    return dict(event.payload) if event else {}


def _document_refs(document_id: UUID, generated: dict[str, Any]) -> dict[str, str]:
    refs = {"document_id": str(document_id)}
    for key in ("letter_date", "approval_id"):
        if generated.get(key):
            refs[key] = str(generated[key])
    return refs


async def _letter_date_passed(
    session: AsyncSession, case_id: UUID, document: Document, *, now: datetime | None = None
) -> str | None:
    """D4: a letter is mailed on its letter date. A reason if today (case time zone) is later.
    `now`: the workflow's time (the same clock the letter date came from); else the database's."""
    letter_date = (await _generated_event(session, document)).get("letter_date")
    if not letter_date:
        return None  # documents made before letter dates were recorded
    zone = await case_timezone(session, case_id)
    today = local_date(now or await session.scalar(select(func.now())), zone)
    if today > date.fromisoformat(letter_date):
        return f"letter dated {letter_date} not mailed by that date (today {today.isoformat()})"
    return None


# ---------------------------------------------------------------- actions


async def run_action(db: Database, params: StepInput) -> StepResult:
    if params.name != "release_hold":
        raise ConfigurationError(f"Unknown action {params.name!r}")
    hold_type = params.params["hold_type"]
    async with db.session() as session:
        if params.actor_user_id is None:
            raise PermanentBusinessError("release_hold needs the deciding person (actor_user_id)")
        # The decision behind it must be an approved approval in this plan.
        decided = await session.scalar(
            select(Approval.id)
            .join(AgentTask, AgentTask.id == Approval.target_id)
            .where(
                AgentTask.plan_id == params.plan_id,
                Approval.status == "approved",
                Approval.reviewer_user_id == params.actor_user_id,
            )
            .limit(1)
        )
        if decided is None:
            raise PermanentBusinessError("release_hold needs an approved decision in this plan")
        holds = (
            await session.scalars(
                select(CaseHold).where(
                    CaseHold.case_id == params.case_id,
                    CaseHold.hold_type == hold_type,
                    CaseHold.status == "active",
                )
            )
        ).all()
        for hold in holds:
            await session.execute(
                update(CaseHold)
                .where(CaseHold.id == hold.id)
                .values(
                    status="resolved",
                    resolved_at=func.now(),
                    resolved_by_user_id=params.actor_user_id,
                )
            )
            session.add(
                _event(
                    params.case_id,
                    "hold.released",
                    {"hold_id": str(hold.id), "hold_type": hold_type, "approval_id": str(decided)},
                    actor_type="human",
                    actor_id=params.actor_user_id,
                    correlation=hold.id,
                )
            )
        await session.commit()
    return StepResult(outcome="released", detail=f"{len(holds)} {hold_type} hold(s) released")


# ---------------------------------------------------------------- deadlines


async def open_deadline(db: Database, params: DeadlineInput) -> DeadlineInfo:
    """A deadline from a firm rule: `days` after the latest `from_event` of the case."""
    async with db.session() as session:
        rule = (await load_rule_set(session)).get(params.rule_key)
        if rule is None or rule.enforcement_type != "deadline_check":
            raise ConfigurationError(f"No deadline rule {params.rule_key!r} in force")
        from_event = rule.parameters["from_event"]
        deadline_type = rule.parameters.get("deadline_type") or params.rule_key
        source = await session.scalar(
            select(CaseEvent)
            .where(CaseEvent.case_id == params.case_id, CaseEvent.event_type == from_event)
            .order_by(CaseEvent.occurred_at.desc())
            .limit(1)
        )
        if source is None:
            raise PermanentBusinessError(f"No {from_event} event to count {rule.ref} from")
        existing = await session.scalar(
            select(CaseDeadline).where(
                CaseDeadline.case_id == params.case_id,
                CaseDeadline.source_event_id == source.id,
                CaseDeadline.deadline_type == deadline_type,
            )
        )
        if existing is None:
            due = source.occurred_at + timedelta(days=int(rule.parameters["days"]))
            result = await session.execute(
                insert(CaseDeadline)
                .values(
                    case_id=params.case_id,
                    deadline_type=deadline_type,
                    due_at=due,
                    # Calendar-day count in UTC; court/business-day calendars are not modelled yet.
                    jurisdiction_timezone="UTC",
                    source_event_id=source.id,
                    approved_rule_ref=rule.ref,
                    calculation_inputs={
                        "from_event": from_event,
                        "from_at": source.occurred_at.isoformat(),
                        "days": rule.parameters["days"],
                        "task_id": str(params.task_id),
                    },
                )
                .returning(CaseDeadline.id, CaseDeadline.due_at)
            )
            deadline_id, due_at = result.one()
            await session.commit()
        else:
            deadline_id, due_at = existing.id, existing.due_at
    return DeadlineInfo(deadline_id=deadline_id, due_at=due_at, rule_ref=rule.ref)


async def complete_deadline(db: Database, deadline_id: UUID) -> None:
    async with db.session() as session:
        await session.execute(
            update(CaseDeadline)
            .where(CaseDeadline.id == deadline_id, CaseDeadline.status == "open")
            .values(status="completed", completed_at=func.now())
        )
        await session.commit()
