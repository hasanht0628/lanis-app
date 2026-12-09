"""Inbound documents (pieces 4 and 5, docs/inbound_documents.md): ingest -> text -> the agent's
extraction -> case matching -> a proposal -> protective holds -> a person's decision.

Each function runs as one Temporal activity (app/activities/inbound.py) or from the CLI, and is
idempotent. The agent extracts; code proposes; a person verifies (D74): an agent's report is
recorded unverified and can only open a hold (D40); nothing moves a case until a person confirms
it through the lifecycle's own `report_event` path (as a person, so it is verified).

Where things are kept (no new columns, docs/inbound_documents.md e):
* `ingestion_items`: the file (encrypted, sha256), `metadata.received_on` (the day we received it,
  set at ingest, D76), `metadata.text`, `metadata.extraction`, `classification`, the match
  (`matched_case_id`, `match_status`, `candidate_matches`), `metadata.proposal`,
  `metadata.reports` (the unverified events and holds), `metadata.decision`, `status`.
* `agent_executions` / `agent_tasks` scoped to the item: the agent run; the person's task.
* `case_events` on each candidate case: `inbound.proposed`, the event itself, the decision.
Messages and logs name ids, types and rule refs only - never what the document says.
"""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import structlog
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client, WorkflowUpdateFailedError
from temporalio.service import RPCError, RPCStatusCode

from app.agents.models import build_model_settings, describe_model
from app.core.config import LlmSettings, Settings
from app.core.errors import (
    ConfigurationError,
    ConflictError,
    NotFoundError,
    PermanentBusinessError,
    PermissionDeniedError,
)
from app.db.models import (
    Account,
    AgentDefinition,
    AgentExecution,
    AgentPlan,
    AgentTask,
    Case,
    CaseEvent,
    CaseHold,
    Communication,
    Consumer,
    Document,
    IngestionItem,
    IngestionSource,
    Lawsuit,
    User,
    WorkflowDefinition,
)
from app.db.models import (
    Client as ClientRow,
)
from app.db.session import Database
from app.inbound.contracts import InboundExtraction
from app.inbound.extraction import UNREADABLE, CheckedExtraction, check_extraction, text_pages
from app.inbound.matching import CaseKey, compact, match_case, reference_keys
from app.inbound.proposal import Proposal, build_proposal
from app.inbound.types import DOCUMENT_TYPES, SOURCES, events_for
from app.lifecycle.calendar import Calendar, CountingRule, due_date
from app.lifecycle.definition import WorkflowSpec
from app.lifecycle.repository import (
    DEFAULT_WORKFLOW_KEY,
    definition_by_id,
    definition_in_force,
    workflow_key_for,
)
from app.rules.repository import RuleSet, load_rule_set
from app.services import events as event_service
from app.services import lifecycle as lifecycle_service
from app.services.approvals import innermost_message
from app.services.documents import MEDIA_KINDS, attach_account_document
from app.services.lifecycle import _event
from app.storage import object_store
from app.workflows.contracts.lifecycle import (
    EventReported,
    HoldReleased,
    OpenHoldInput,
    RecordEventInput,
    ReleaseHoldInput,
    ReleaseHoldRequest,
    ReportEventInput,
)

log = structlog.get_logger(__name__)

AGENT = "inbound_document"
PROTECTIVE_RULE = "inbound.protective"
MATCHING_RULE = "inbound.matching"
WAIT_RULE = "inbound.verification_wait"
MEDIA_RULE = "litigation.readiness.media"
TASK_TITLE = "Verify inbound document"
URGENT = " (URGENT: protective, no case found)"
DECIDED = ("verified", "corrected", "rejected", "filed_as_media")
# A proposal with nothing to report (unreadable, no event) is decided by these roles.
MEDIA_ROLES = {"reviewer", "attorney", "firm_admin"}
UPDATE_TIMEOUT = timedelta(seconds=60)  # a lifecycle with no worker: fail and retry, not hang
DOCUMENT_TYPE_FOR_GROUP = {"consumer": "inbound_correspondence", "court": "court_notice"}


def workflow_id(item_id: UUID) -> str:
    return f"inbound-{item_id}"


# ---------------------------------------------------------------- ingest


@dataclass(frozen=True)
class Ingested:
    item_id: UUID
    created: bool
    status: str


async def ingest(
    db: Database, settings: Settings, *, data: bytes, source: str, received_on: date
) -> Ingested:
    """Store the file (encrypted, sha256) as an ingestion_items row. The same file from the same
    source is the same item. `received_on`: the day we received it (D76), never later."""
    if source not in SOURCES:
        raise ConfigurationError(f"source must be one of {sorted(SOURCES)}")
    if not data.startswith(b"%PDF"):
        raise ConfigurationError("Only PDF files can be ingested")
    source_type, channel = SOURCES[source]
    sha256 = hashlib.sha256(data).hexdigest()
    async with db.session() as session:
        row = await session.scalar(
            select(IngestionSource).where(
                IngestionSource.source_type == source_type,
                IngestionSource.config["source"].astext == source,
            )
        )
        if row is None:
            row = IngestionSource(
                source_type=source_type,
                display_name=f"{source} (make ingest)",
                config={"source": source, "channel": channel},
            )
            session.add(row)
            await session.flush()
        existing = await session.scalar(
            select(IngestionItem).where(
                IngestionItem.source_id == row.id, IngestionItem.external_id == sha256
            )
        )
        if existing is not None:
            return Ingested(existing.id, False, existing.status)
        storage_key, stored_sha = await object_store(settings).put_bytes("inbound", data)
        assert stored_sha == sha256
        item = IngestionItem(
            source_id=row.id,
            external_id=sha256,
            content_type="application/pdf",
            raw_storage_key=storage_key,
            sha256=sha256,
            physical_received_at=datetime.combine(received_on, time(12), UTC),
            status="received",
            metadata_={
                "source": source,
                "channel": channel,
                "received_on": received_on.isoformat(),
            },
        )
        session.add(item)
        await session.commit()
    log.info("inbound.ingested", item_id=str(item.id), source=source)
    return Ingested(item.id, True, item.status)


async def _item(session: AsyncSession, item_id: UUID, *, lock: bool = False) -> IngestionItem:
    query = select(IngestionItem).where(IngestionItem.id == item_id)
    item = await session.scalar(query.with_for_update() if lock else query)
    if item is None:
        raise NotFoundError(f"Inbound item {item_id} not found")
    return item


async def _set(session: AsyncSession, item: IngestionItem, **values: Any) -> None:
    metadata = values.pop("metadata", None)
    if metadata is not None:
        values["metadata_"] = {**(item.metadata_ or {}), **metadata}
    await session.execute(update(IngestionItem).where(IngestionItem.id == item.id).values(**values))


# ---------------------------------------------------------------- text


def pdf_pages(data: bytes) -> list[str]:
    """Deterministic text per page (pypdf). Scanned images have no text: out of scope."""
    try:
        reader = PdfReader(io.BytesIO(data))
        return [(page.extract_text() or "").strip() for page in reader.pages]
    except PdfReadError:
        return []


async def extract_text(db: Database, settings: Settings, item_id: UUID) -> bool:
    """Store the page texts (encrypted); False when the document has no usable text layer."""
    async with db.session() as session:
        item = await _item(session, item_id)
        if (item.metadata_ or {}).get("text"):
            return bool(item.metadata_["text"]["readable"])
        pages = pdf_pages(await object_store(settings).get_bytes(item.raw_storage_key))
        # One blank page does not hide the rest: readable when any page has a text layer.
        readable = bool(text_pages(pages))
        key, text_sha = await object_store(settings).put_text("inbound-text", json.dumps(pages))
        text = {
            "key": key,
            "sha256": text_sha,
            "pages": len(pages),
            "chars": [len(p) for p in pages],
            "readable": readable,
        }
        values: dict[str, Any] = {"metadata": {"text": text}}
        if not readable:
            values |= {"status": "needs_review", "classification": UNREADABLE}
        await _set(session, item, **values)
        await session.commit()
    return readable


async def pages_of(settings: Settings, item: IngestionItem) -> list[str]:
    text = (item.metadata_ or {}).get("text") or {}
    if not text.get("key"):
        raise PermanentBusinessError(f"Inbound item {item.id} has no extracted text")
    return list(json.loads(await object_store(settings).get_text(text["key"])))


# ---------------------------------------------------------------- the agent run


@dataclass(frozen=True)
class PreparedRun:
    execution_id: UUID
    system_prompt: str
    model: dict[str, Any]
    model_settings: dict[str, Any]
    pages: list[str]


async def prepare_agent(
    db: Database, settings: Settings, item_id: UUID, execution_id: UUID, *, llm: LlmSettings,
    temporal_workflow_id: str | None,
) -> PreparedRun:  # fmt: skip
    async with db.session() as session:
        definition = await session.scalar(
            select(AgentDefinition)
            .where(AgentDefinition.stable_name == AGENT, AgentDefinition.active.is_(True))
            .order_by(AgentDefinition.version.desc())
            .limit(1)
        )
        if definition is None:
            raise ConfigurationError(f"No active agent definition {AGENT!r} - `make load-agents`")
        await session.execute(
            insert(AgentExecution)
            .values(
                id=execution_id,
                ingestion_item_id=item_id,
                agent_definition_id=definition.id,
                status="running",
                temporal_workflow_id=temporal_workflow_id,
                started_at=func.now(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        item = await _item(session, item_id)
        await session.commit()
    return PreparedRun(
        execution_id=execution_id,
        system_prompt=definition.system_prompt,
        model=describe_model(llm),
        model_settings=dict(build_model_settings(llm, durable=True)),
        pages=await pages_of(settings, item),
    )


# ---------------------------------------------------------------- matching (reads)


async def case_keys(session: AsyncSession, identifiers: list[dict[str, Any]]) -> list[CaseKey]:
    """Candidate cases for the identifiers: every case sharing a court case number, our
    reference, account digits, or a last name with them (the rules then decide, pure)."""
    from app.inbound.matching import digits, name_parts

    numbers = [i["value"] for i in identifiers if i["kind"] in ("account_number", "our_reference")]
    tails = {digits(n)[-4:] for n in numbers if len(digits(n)) >= 4}
    lasts = {p[1] for i in identifiers if i["kind"] == "name" and (p := name_parts(i["value"]))}
    refs = reference_keys(identifiers)
    rows = (
        await session.execute(
            select(Case, Account, Consumer)
            .join(Account, Account.id == Case.account_id)
            .join(Consumer, Consumer.id == Account.consumer_id)
        )
    ).all()
    lawsuits: dict[UUID, list[str]] = {}
    for case_id, number in (
        await session.execute(select(Lawsuit.case_id, Lawsuit.court_case_number))
    ).all():
        if number:
            lawsuits.setdefault(case_id, []).append(number)
    keys = []
    for case, account, consumer in rows:
        original = ((account.extra_data or {}).get("original_creditor") or {}).get(
            "account_last_digits"
        )
        accounts = tuple(a for a in (account.external_account_id, original) if a)
        name = name_parts(consumer.legal_name)
        relevant = (
            compact(case.case_number) in refs
            or case.id in lawsuits
            or any(digits(a)[-4:] in tails for a in accounts)
            or (name is not None and name[1] in lasts)
        )
        if not relevant:
            continue
        addresses = tuple(
            f"{a.get('line1', '')}, {a.get('city', '')}, {a.get('state', '')} {a.get('zip', '')}"
            for a in (consumer.contact_data or {}).get("addresses") or []
            if isinstance(a, dict)
        )
        keys.append(
            CaseKey(
                case_id=case.id,
                case_number=case.case_number,
                status=case.status,
                court_case_numbers=tuple(lawsuits.get(case.id, [])),
                account_numbers=accounts,
                consumer_name=consumer.legal_name,
                addresses=addresses,
            )
        )
    return keys


def _rule_params(rules: RuleSet, key: str) -> dict[str, Any]:
    rule = rules.get(key)
    if rule is None:
        raise ConfigurationError(f"No firm rule {key} in force")
    return dict(rule.parameters)


def wait_due(rules: RuleSet, wait: str, captured_at: datetime) -> datetime:
    """When a proposal must have been decided (`inbound.verification_wait`, D79)."""
    params = _rule_params(rules, WAIT_RULE)
    spec = params.get(wait) or params["other"]
    calendar_key = params.get("calendar")
    found = rules.get(calendar_key) if calendar_key else None
    calendar = (
        Calendar.from_parameters(found.rule_key, found.ref, found.parameters) if found else None
    )
    counting = CountingRule.from_parameters(
        WAIT_RULE,
        {
            "count": [spec],
            "start_day": "excluded",
            "roll_forward": "none",
            "takes_effect": "end_of_day",
            "calendar": calendar_key,
        },
    )
    zone = str(params.get("timezone") or "America/New_York")
    return due_date(captured_at, counting, zone, calendar, rule_ref=WAIT_RULE).due_at


# ---------------------------------------------------------------- the proposal


@dataclass(frozen=True)
class Processed:
    item_id: UUID
    proposal: dict[str, Any]
    due_at: datetime
    task_id: UUID


async def process_extraction(
    db: Database,
    settings: Settings,
    item_id: UUID,
    execution_id: UUID | None,
    output: dict[str, Any] | None,
    error_code: str | None,
    usage: dict[str, int],
) -> Processed:
    """Check the extraction, match the case, build the proposal, open the verification task.
    (Protective reports are the next activity, `report_protective`.)"""
    async with db.session() as session:
        item = await _item(session, item_id, lock=True)
        done = (item.metadata_ or {}).get("proposal")
        if done is not None:  # repeated activity
            task = await _task(session, item_id)
            assert task is not None and task.due_at is not None
            return Processed(item_id, done, task.due_at, task.id)
        rules = await load_rule_set(session)
        received_on = date.fromisoformat(item.metadata_["received_on"])
        channel = (item.metadata_ or {}).get("channel")
        if output is not None:
            pages = await pages_of(settings, item)
            checked = check_extraction(InboundExtraction.model_validate(output), pages)
        else:
            reason = error_code or ("no text layer" if item.status == "needs_review" else "none")
            checked = CheckedExtraction(UNREADABLE, "low", f"not read by the agent: {reason}")
        match = match_case(
            checked.identifiers,
            await case_keys(session, checked.identifiers),
            _rule_params(rules, MATCHING_RULE),
        )
        proposal = build_proposal(
            checked,
            match,
            protective=_rule_params(rules, PROTECTIVE_RULE),
            channel=channel,
            received_on=received_on,
        )
        due_at = wait_due(rules, proposal.wait, item.captured_at)
        if execution_id is not None:
            await session.execute(
                update(AgentExecution)
                .where(AgentExecution.id == execution_id)
                .values(status="failed" if output is None else "completed", finished_at=func.now())
            )
        await _set(
            session,
            item,
            classification=checked.document_type,
            matched_case_id=match.case_id,
            match_status=match.status,
            candidate_matches=match.candidates,
            status="proposed",
            metadata={
                "extraction": {
                    **checked.as_dict(),
                    "execution_id": str(execution_id) if execution_id else None,
                    "error_code": error_code,
                    "usage": usage,
                },
                "match_rule": match.rule,
                "proposal": proposal.as_dict(),
            },
        )
        task = AgentTask(
            ingestion_item_id=item_id,
            title=TASK_TITLE + (URGENT if proposal.wait == "unmatched_protective" else ""),
            status="waiting",
            priority=_priority(proposal),
            due_at=due_at,
            input_refs={"item_id": str(item_id), "document_type": checked.document_type},
        )  # fmt: skip
        session.add(task)
        for case_id in proposal.candidate_case_ids:
            session.add(
                _event(
                    UUID(case_id),
                    "inbound.proposed",
                    {
                        "item_id": str(item_id),
                        "document_type": checked.document_type,
                        "events": [e.event_type for e in proposal.events],
                        "protective": proposal.protective,
                        "match_status": match.status,
                    },
                    actor_type="agent",
                    actor_id=execution_id,
                    correlation=item_id,
                )
            )
        await session.commit()
    log.info(
        "inbound.proposed",
        item_id=str(item_id),
        document_type=checked.document_type,
        match_status=match.status,
        protective=proposal.protective,
    )
    return Processed(item_id, proposal.as_dict(), due_at, task.id)


def _priority(proposal: Proposal) -> int:
    return {"unmatched_protective": 100, "protective": 50, "court": 20}.get(proposal.wait, 0)


async def _task(session: AsyncSession, item_id: UUID) -> AgentTask | None:
    return await session.scalar(
        select(AgentTask)
        .where(AgentTask.ingestion_item_id == item_id, AgentTask.title.startswith(TASK_TITLE))
        .order_by(AgentTask.created_at)
        .limit(1)
    )


# ---------------------------------------------------------------- talking to a case's lifecycle


async def running_lifecycle(db: Database, case_id: UUID) -> str | None:
    """The workflow running this case, as this database records it (the case's ACTIVE plan) -
    never guessed from the case id: another environment may run a workflow with that id."""
    async with db.session() as session:
        plan = await session.scalar(
            select(AgentPlan)
            .where(AgentPlan.case_id == case_id, AgentPlan.status == "active")
            .order_by(AgentPlan.created_at.desc())
            .limit(1)
        )
    workflow_id = ((plan.plan or {}) if plan else {}).get("temporal_workflow_id")
    return str(workflow_id) if workflow_id else None


async def _lifecycle_update(
    db: Database, client: Client, case_id: UUID, name: str, payload: Any
) -> Any | None:
    """A case lifecycle Update; None when the case has no running lifecycle."""
    workflow_id = await running_lifecycle(db, case_id)
    if workflow_id is None:
        return None
    handle = client.get_workflow_handle(workflow_id)
    result_type = {"report_event": EventReported, "release_hold": HoldReleased}[name]
    try:
        return await handle.execute_update(
            name, payload, result_type=result_type, rpc_timeout=UPDATE_TIMEOUT
        )
    except WorkflowUpdateFailedError as exc:
        message = innermost_message(exc)
        if "lifecycle has ended" in message or "still starting" in message:
            return None
        raise PermanentBusinessError(f"Not accepted: {message}") from None
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            return None
        raise


async def case_spec(session: AsyncSession, case_id: UUID) -> WorkflowSpec:
    """The playbook this case runs on (its active plan's pinned version), or the one in force."""
    plan = await session.scalar(
        select(AgentPlan)
        .where(AgentPlan.case_id == case_id)
        .order_by(AgentPlan.created_at.desc())
        .limit(1)
    )
    definition_id = ((plan.plan or {}) if plan else {}).get("workflow_definition_id")
    if definition_id:
        row = await definition_by_id(session, UUID(definition_id))
    else:
        case = await session.get(Case, case_id)
        client = await session.get(ClientRow, case.client_id) if case else None
        if case is None or client is None:
            raise NotFoundError(f"Case {case_id} not found")
        row = await definition_in_force(session, workflow_key_for(client, None), case.client_id)
    return WorkflowSpec.model_validate(row.definition)


async def _spec_for_decision(
    session: AsyncSession, case_id: UUID | None, proposal: dict[str, Any]
) -> WorkflowSpec:
    """The playbook whose `reported_by` roles gate this decision. A matched case uses its own;
    otherwise a candidate's; an unmatched item with no candidate uses the definition in force."""
    if case_id is not None:
        return await case_spec(session, case_id)
    for raw in proposal.get("candidate_case_ids") or []:
        return await case_spec(session, UUID(raw))
    row = await session.scalar(
        select(WorkflowDefinition)
        .where(
            WorkflowDefinition.workflow_key == DEFAULT_WORKFLOW_KEY,
            WorkflowDefinition.status == "approved",
        )
        .order_by(WorkflowDefinition.version.desc())
        .limit(1)
    )
    if row is None:
        raise ConfigurationError(f"No workflow definition {DEFAULT_WORKFLOW_KEY!r} in force")
    return WorkflowSpec.model_validate(row.definition)


def _require_event_roles(
    roles: set[str], spec: WorkflowSpec, events: list[dict[str, Any]], *, verb: str
) -> None:
    """The person must hold a role that could report each event. With no event (an unreadable
    document), the review roles decide."""
    if not events:
        if not roles & MEDIA_ROLES:
            raise PermissionDeniedError(
                f"A proposal with nothing to report may be {verb} by {sorted(MEDIA_ROLES)}"
            )
        return
    for event in events:
        allowed = set(spec.events[event["event_type"]].reported_by)
        if not roles & allowed:
            raise PermissionDeniedError(f"{event['event_type']} may be {verb} by {sorted(allowed)}")


async def _report(
    db: Database,
    client: Client,
    case_id: UUID,
    report: ReportEventInput,
) -> dict[str, Any]:
    """Report through the lifecycle (it checks roles, opens holds, routes); a case with no
    running lifecycle gets the same records directly (no routing: a person picks it up)."""
    reported = await _lifecycle_update(db, client, case_id, "report_event", report)
    if reported is not None:
        return {
            "event_id": str(reported.event_id) if reported.event_id else None,
            "hold_id": str(reported.hold.id) if reported.hold else None,
            "verified": reported.verified,
            "via": "lifecycle",
        }
    async with db.session() as session:
        spec = await case_spec(session, case_id)
    definition = spec.events[report.event_type]
    recorded = await event_service.record_event(
        db,
        RecordEventInput(
            case_id=case_id,
            request_id=uuid4(),
            event_type=report.event_type,
            title=definition.title,
            reported_by_roles=list(definition.reported_by),
            needs_verification=definition.needs_verification,
            dated=definition.dated,
            source=report.source,
            reported_by_user_id=report.reported_by_user_id,
            source_reference=report.source_reference,
            occurred_on=report.occurred_on,
            note=report.note,
            details=report.details,
            court=definition.court,
            confirms_event_id=report.confirms_event_id,
        ),
    )
    hold_id = None
    if definition.hold is not None:
        hold_spec = spec.holds[definition.hold]
        hold = await lifecycle_service.open_hold(
            db,
            OpenHoldInput(
                case_id=case_id,
                request_id=uuid4(),
                hold_type=definition.hold,
                title=hold_spec.title,
                restricts=list(hold_spec.restricts),
                source="event",
                event_type=report.event_type,
                reported_by_user_id=report.reported_by_user_id,
                note=None if recorded.verified else f"(unverified {report.source} report)",
                reported_event_id=recorded.event_id,
                reuse_for_event_id=report.confirms_event_id,
            ),
        )
        hold_id = str(hold.id)
    return {
        "event_id": str(recorded.event_id),
        "hold_id": hold_id,
        "verified": recorded.verified,
        "via": "direct",
    }


async def report_protective(db: Database, client: Client, item_id: UUID) -> list[dict[str, Any]]:
    """D40 / D78: every protective event of the proposal, reported UNVERIFIED (source agent) on
    the matched case - or on every candidate case - so its hold opens now. Nothing else."""
    async with db.session() as session:
        item = await _item(session, item_id)
        proposal = (item.metadata_ or {}).get("proposal") or {}
        reports = list((item.metadata_ or {}).get("reports") or [])
        received_on = date.fromisoformat(item.metadata_["received_on"])
        case_ids = (
            [proposal["case_id"]] if proposal.get("case_id") else proposal["candidate_case_ids"]
        )
    done = {(r["case_id"], r["event_type"]) for r in reports}
    for case_id in case_ids if proposal.get("protective") else []:
        for event in proposal["events"]:
            if not event["protective"] or (case_id, event["event_type"]) in done:
                continue
            async with db.session() as session:  # already recorded by a retried attempt?
                already = await session.scalar(
                    select(CaseEvent.id).where(
                        CaseEvent.case_id == UUID(case_id),
                        CaseEvent.event_type == event["event_type"],
                        CaseEvent.payload["source_reference"].astext == f"inbound:{item_id}",
                    )
                )
            try:
                if already is not None:
                    hold = await _hold_of(db, UUID(case_id), already)
                    # The event committed and the hold did not (the worker died between them).
                    if hold is None:
                        hold = await _open_event_hold(
                            db, UUID(case_id), already, event["event_type"]
                        )
                    result = {"event_id": str(already), "hold_id": hold, "via": "recovered"}
                else:
                    result = await _report(
                        db,
                        client,
                        UUID(case_id),
                        ReportEventInput(
                            event_type=event["event_type"],
                            source="agent",
                            source_reference=f"inbound:{item_id}",
                            occurred_on=date.fromisoformat(event["occurred_on"])
                            if event["occurred_on"]
                            else received_on,
                            details=event["details"],
                            note=f"proposed from inbound document {item_id}",
                        ),
                    )
            except PermanentBusinessError as exc:
                # One refused report (no lawsuit, a future date) must not fail the document.
                # Record it and keep going, so the item still reaches a person.
                result = {"event_id": None, "hold_id": None, "error": str(exc)}
            reports.append({"case_id": case_id, "event_type": event["event_type"], **result})
            done.add((case_id, event["event_type"]))
            async with db.session() as session:
                await _set(session, await _item(session, item_id), metadata={"reports": reports})
                await session.commit()
    if reports:
        log.info("inbound.protective_holds", item_id=str(item_id), holds=len(reports))
    return reports


async def _hold_of(db: Database, case_id: UUID, event_id: UUID) -> str | None:
    async with db.session() as session:
        hold = await lifecycle_service.proposal_hold(session, case_id, event_id)
        return str(hold.id) if hold else None


async def _open_event_hold(
    db: Database, case_id: UUID, event_id: UUID, event_type: str
) -> str | None:
    """The protective event is already recorded and its hold is not. Open that hold now."""
    async with db.session() as session:
        spec = await case_spec(session, case_id)
    definition = spec.events[event_type]
    if definition.hold is None:
        return None
    hold_spec = spec.holds[definition.hold]
    hold = await lifecycle_service.open_hold(
        db,
        OpenHoldInput(
            case_id=case_id,
            request_id=uuid4(),
            hold_type=definition.hold,
            title=hold_spec.title,
            restricts=list(hold_spec.restricts),
            source="event",
            event_type=event_type,
            note="(unverified agent report)",
            reported_event_id=event_id,
        ),
    )
    return str(hold.id)


async def _person_event(
    db: Database, case_id: UUID, event_type: str, item_id: UUID
) -> tuple[UUID, dict[str, Any]] | None:
    """A person already reported this event for this document (a retried confirm)."""
    async with db.session() as session:
        row = await session.scalar(
            select(CaseEvent)
            .where(
                CaseEvent.case_id == case_id,
                CaseEvent.event_type == event_type,
                CaseEvent.payload["source"].astext == "person",
                CaseEvent.payload["source_reference"].astext == f"inbound:{item_id}",
            )
            .limit(1)
        )
        if row is None:
            return None
        return row.id, dict(row.payload or {})


# ---------------------------------------------------------------- escalation


async def escalate_overdue(db: Database, item_id: UUID) -> None:
    """D79: waited longer than the rule allows - a Needs attention task; the hold stays."""
    async with db.session() as session:
        item = await _item(session, item_id, lock=True)
        if item.status in DECIDED or (item.metadata_ or {}).get("escalated"):
            return
        proposal = (item.metadata_ or {}).get("proposal") or {}
        session.add(
            AgentTask(
                ingestion_item_id=item_id,
                title="Needs attention: an inbound document waited past its verification time",
                status="waiting",
                priority=200,
                input_refs={"item_id": str(item_id), "reason": "verification overdue"},
            )
        )
        for case_id in proposal.get("candidate_case_ids") or []:
            session.add(
                _event(
                    UUID(case_id),
                    "inbound.verification_overdue",
                    {"item_id": str(item_id), "document_type": proposal.get("document_type")},
                    correlation=item_id,
                )
            )
        await _set(session, item, metadata={"escalated": True})
        await session.commit()
    log.warning("inbound.verification_overdue", item_id=str(item_id))


# ---------------------------------------------------------------- the person's decision


@dataclass
class Decision:
    action: str  # confirm | correct | reject | media
    user_id: UUID
    document_type: str | None = None
    case_number: str | None = None
    fields: dict[str, Any] | None = None
    events: list[str] | None = None  # keep only these proposed events
    occurred_on: date | None = None
    kind: str | None = None  # media
    reason: str | None = None


async def decide(db: Database, settings: Settings, client: Client, item_id: UUID,
                 decision: Decision) -> dict[str, Any]:  # fmt: skip
    """Confirm / correct (report the event(s) as the person: verified), reject (no event; the
    proposal's own holds are released as their release_roles allow, D80), or file as media."""
    if decision.action not in ("confirm", "correct", "reject", "media"):
        raise ConfigurationError("action must be confirm, correct, reject or media")
    async with db.session() as session:
        item = await _item(session, item_id)
        if item.status in DECIDED:
            return dict((item.metadata_ or {}).get("decision") or {})
        if item.status not in ("proposed", "needs_review"):
            raise ConflictError(f"Inbound item {item_id} is not waiting for a decision")
        person = await session.get(User, decision.user_id)
        if person is None or person.status != "active":
            raise PermissionDeniedError("The person deciding must be an active user")
        proposal = dict((item.metadata_ or {}).get("proposal") or {})
        reports = list((item.metadata_ or {}).get("reports") or [])
        extraction = dict((item.metadata_ or {}).get("extraction") or {})
        case_id = await _decided_case(session, proposal, decision)
        now = await session.scalar(select(func.now()))
    changes: list[dict[str, Any]] = []
    confirmed: dict[str, Any] = {}
    reported: list[dict[str, Any]] = []
    keep: set[tuple[str, str]] = set()  # (case, event) whose proposal hold the decision keeps
    if decision.action in ("confirm", "correct"):
        if case_id is None:
            raise ConflictError("No case: give case=<case number> to confirm")
        final, changes = _final_events(item, proposal, extraction, decision)
        if not final:
            raise ConflictError("Nothing to confirm: this proposal reports no event")
        if decision.action == "confirm" and changes:
            raise ConflictError("confirm takes no changes; use action=correct")
        roles = set(person.roles)
        async with db.session() as session:
            spec = await case_spec(session, case_id)
        _require_event_roles(roles, spec, final, verb="confirmed")
        for event in final:
            proposed = next(
                (r for r in reports
                 if r["case_id"] == str(case_id) and r["event_type"] == event["event_type"]),
                None,
            )  # fmt: skip
            # A retried confirm already recorded this event. Report it again and the case
            # is routed twice. A later attempt with different details does not overwrite it.
            existing = await _person_event(db, case_id, event["event_type"], item_id)
            if existing is not None:
                event_id, payload = existing
                hold = await _hold_of(db, case_id, event_id)
                confirms = payload.get("confirms_event_id")
                if hold is None and confirms:
                    hold = await _hold_of(db, case_id, UUID(str(confirms)))
                result = {
                    "event_id": str(event_id),
                    "hold_id": hold,
                    "verified": payload.get("verified"),
                    "via": "recovered",
                }
            else:
                result = await _report(
                    db,
                    client,
                    case_id,
                    ReportEventInput(
                        event_type=event["event_type"],
                        source="person",
                        reported_by_user_id=decision.user_id,
                        source_reference=f"inbound:{item_id}",
                        occurred_on=date.fromisoformat(event["occurred_on"])
                        if event["occurred_on"]
                        else None,
                        details=event["details"],
                        note=f"confirmed from inbound document {item_id}",
                        confirms_event_id=UUID(proposed["event_id"])
                        if proposed and proposed.get("event_id")
                        else None,
                    ),
                )
            reported.append({"case_id": str(case_id), **event, **result})
            keep.add((str(case_id), event["event_type"]))
        confirmed = {"case_id": str(case_id), "events": final}
        await _file_paper(db, settings, item_id, case_id, proposal, decision.user_id)
    elif decision.action == "media":
        if case_id is None:
            raise ConflictError("No case: give case=<case number> to file it as account media")
        if not set(person.roles) & MEDIA_ROLES:
            raise PermissionDeniedError(f"Filing account media needs one of {sorted(MEDIA_ROLES)}")
        if proposal.get("protective"):
            # Filing it as media also releases the protective holds, so it takes the same
            # roles as rejecting the proposal.
            async with db.session() as session:
                spec = await _spec_for_decision(session, case_id, proposal)
            _require_event_roles(
                set(person.roles), spec, list(proposal.get("events") or []), verb="rejected"
            )
        kind = decision.kind or proposal.get("media_kind") or "other"
        if kind not in MEDIA_KINDS:
            raise ConflictError(f"kind must be one of {list(MEDIA_KINDS)}")
        async with db.session() as session:
            item = await _item(session, item_id)
        data = await object_store(settings).get_bytes(item.raw_storage_key)
        title = DOCUMENT_TYPES[proposal.get("document_type") or UNREADABLE].description
        made = await attach_account_document(
            db, settings, case_id=case_id, data=data, kind=kind,
            title=title.removeprefix("Account document: ").rstrip(".").capitalize(),
            attached_by=decision.user_id,
        )  # fmt: skip
        confirmed = {"case_id": str(case_id), "document_id": str(made.document_id), "kind": kind}
        confirmed["media_missing_released"] = await _release_media_missing(
            db, client, case_id, decision.user_id, item_id
        )
    elif decision.action == "reject":
        async with db.session() as session:
            spec = await _spec_for_decision(session, case_id, proposal)
        _require_event_roles(
            set(person.roles), spec, list(proposal.get("events") or []), verb="rejected"
        )
    # Holds this proposal opened that the decision does not keep: released as roles allow.
    released, pending = [], []
    for report in reports:
        if (report["case_id"], report["event_type"]) in keep or not report.get("hold_id"):
            continue
        outcome = await _release(db, client, UUID(report["case_id"]), UUID(report["hold_id"]),
                                 decision.user_id, item_id)  # fmt: skip
        (released if outcome == "released" else pending).append(report["hold_id"])
    status = {"confirm": "verified", "correct": "corrected", "reject": "rejected",
              "media": "filed_as_media"}[decision.action]  # fmt: skip
    record = {
        "action": decision.action,
        "by": str(decision.user_id),
        "at": now.isoformat(),
        "proposed": proposal,
        "confirmed": confirmed,
        "changes": changes,
        "reason": decision.reason,
        "reported": reported,
        "holds_released": released,
        "holds_pending_release": pending,
    }
    async with db.session() as session:
        item = await _item(session, item_id, lock=True)
        await _set(session, item, status=status, matched_case_id=case_id or item.matched_case_id,
                   metadata={"decision": record})  # fmt: skip
        task = await _task(session, item_id)
        if task is not None:
            await session.execute(
                update(AgentTask)
                .where(AgentTask.id == task.id)
                .values(
                    status="completed",
                    assigned_user_id=decision.user_id,
                    completed_at=func.now(),
                    result_refs={"decision": record},
                )
            )
        for target in {
            *(proposal.get("candidate_case_ids") or []),
            *([str(case_id)] if case_id else []),
        }:
            session.add(
                _event(
                    UUID(target),
                    f"inbound.{status}",
                    {"item_id": str(item_id), "action": decision.action, "changes": changes,
                     "chosen_case": str(case_id) if case_id else None},
                    actor_type="human",
                    actor_id=decision.user_id,
                    correlation=item_id,
                )
            )  # fmt: skip
        await session.commit()
    log.info("inbound.decided", item_id=str(item_id), action=decision.action)
    return record


async def _decided_case(
    session: AsyncSession, proposal: dict[str, Any], decision: Decision
) -> UUID | None:
    if decision.case_number:
        found = await session.scalar(
            select(Case.id).where(Case.case_number == decision.case_number)
        )
        if found is None:
            raise NotFoundError("No case with that case number")
        return found
    return UUID(proposal["case_id"]) if proposal.get("case_id") else None


def _final_events(
    item: IngestionItem, proposal: dict[str, Any], extraction: dict[str, Any], decision: Decision
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The events the person confirms: the proposal, or recomputed from their corrections."""
    from app.inbound.proposal import _details

    changes: list[dict[str, Any]] = []
    doc_type = proposal["document_type"]
    if decision.document_type and decision.document_type != doc_type:
        if decision.document_type not in DOCUMENT_TYPES:
            raise ConflictError(f"Unknown document type {decision.document_type!r}")
        changes.append({"field": "document_type", "from": doc_type, "to": decision.document_type})
        doc_type = decision.document_type
    fields = dict(extraction.get("fields") or {})
    for name, value in (decision.fields or {}).items():
        changes.append({"field": name, "from": fields.get(name), "to": value})
        fields[name] = value
    values = {
        **fields,
        **({"channel": item.metadata_["channel"]} if item.metadata_.get("channel") else {}),
    }
    # The court case number is an identifier, not a field. A correction must not drop it.
    for ident in extraction.get("identifiers") or []:
        if ident.get("kind") == "court_case_number" and ident.get("value"):
            values.setdefault("court_case_number", ident["value"])
            break
    by_type = {e["event_type"]: e for e in proposal.get("events") or []}
    planned = list(events_for(doc_type, fields).events)
    signals = [e for e in proposal.get("events") or [] if e["origin"] == "signal"]
    names = planned + [e["event_type"] for e in signals if e["event_type"] not in planned]
    if decision.events is not None:
        unknown = set(decision.events) - set(names)
        if unknown:
            raise ConflictError(f"Not proposed for this document: {sorted(unknown)}")
        if set(decision.events) != set(names):
            changes.append({"field": "events", "from": names, "to": list(decision.events)})
        names = [n for n in names if n in decision.events]
    received_on = item.metadata_["received_on"]
    final = []
    for name in names:
        before = by_type.get(name, {})
        occurred = before.get("occurred_on") or (
            received_on if DOCUMENT_TYPES[doc_type].group != "court" else None
        )
        if decision.occurred_on is not None:
            if decision.occurred_on.isoformat() != occurred:
                changes.append({"field": "occurred_on", "from": occurred,
                                "to": decision.occurred_on.isoformat()})  # fmt: skip
            occurred = decision.occurred_on.isoformat()
        details = _details(name, values)
        if before and before.get("details") != details and not decision.fields:
            details = before.get("details") or details
        final.append({"event_type": name, "occurred_on": occurred, "details": details})
    return final, changes


async def _release(
    db: Database, client: Client, case_id: UUID, hold_id: UUID, user_id: UUID, item_id: UUID
) -> str:
    """D80: release a hold this proposal opened, as its release_roles allow; otherwise leave it
    and give an attorney a task to release it."""
    payload = ReleaseHoldInput(
        hold_id=hold_id, user_id=user_id, notes=f"inbound proposal {item_id} not confirmed here"
    )
    try:
        done = await _lifecycle_update(db, client, case_id, "release_hold", payload)
        if done is None:  # no running lifecycle: the same service, roles from the playbook
            async with db.session() as session:
                spec = await case_spec(session, case_id)
            await lifecycle_service.release_hold(
                db,
                ReleaseHoldRequest(
                    case_id=case_id,
                    hold_id=hold_id,
                    user_id=user_id,
                    notes=payload.notes,
                    release_roles={k: list(h.release_roles) for k, h in spec.holds.items()},
                    default_release_roles=list(spec.default_release_roles),
                ),
            )
        return "released"
    except (PermanentBusinessError, PermissionDeniedError, ConflictError):
        async with db.session() as session:
            hold = await session.get(CaseHold, hold_id)
            if hold is not None and hold.status != "active":
                return "released"
            session.add(
                AgentTask(
                    case_id=case_id,
                    title="Release a hold opened by an inbound proposal that was not confirmed",
                    status="waiting",
                    priority=60,
                    input_refs={
                        "hold_id": str(hold_id),
                        "item_id": str(item_id),
                        "needs": "a person with the hold's release role",
                    },
                )
            )
            await session.commit()
        return "pending"


async def _release_media_missing(
    db: Database, client: Client, case_id: UUID, user_id: UUID, item_id: UUID
) -> int:
    """Release media_missing once the case's account documents meet the media rule."""
    async with db.session() as session:
        rule = (await load_rule_set(session)).get(MEDIA_RULE)
        case = await session.get(Case, case_id)
        client_row = await session.get(ClientRow, case.client_id) if case else None
        kinds = {
            (s or "").removeprefix("upload:")
            for s in (
                await session.scalars(
                    select(Document.source_type).where(
                        Document.case_id == case_id,
                        Document.document_type == "account_media",
                        Document.status == "final",
                    )
                )
            ).all()
        }
        holds = (
            await session.scalars(
                select(CaseHold.id).where(
                    CaseHold.case_id == case_id,
                    CaseHold.hold_type == "media_missing",
                    CaseHold.status == "active",
                )
            )
        ).all()
    if rule is None or not holds:
        return 0
    params = rule.parameters
    enough = bool(kinds & set(params.get("any_of") or []))
    if client_row is not None and client_row.client_type == "debt_buyer":
        enough = enough and all(k in kinds for k in params.get("debt_buyer_also") or [])
    if not enough:
        return 0
    released = 0
    for hold_id in holds:
        released += await _release(db, client, case_id, hold_id, user_id, item_id) == "released"
    return released


async def _file_paper(
    db: Database, settings: Settings, item_id: UUID, case_id: UUID, proposal: dict[str, Any],
    user_id: UUID,
) -> None:  # fmt: skip
    """The confirmed paper on the case: a documents row (and an inbound communication for mail)."""
    async with db.session() as session:
        item = await _item(session, item_id)
        exists = await session.scalar(
            select(Document.id).where(
                Document.case_id == case_id, Document.source_type == f"ingestion:{item_id}"
            )
        )
        if exists is not None:
            return
        group = DOCUMENT_TYPES[proposal["document_type"]].group
        document = Document.new_root(
            case_id=case_id,
            document_type=DOCUMENT_TYPE_FOR_GROUP.get(group, "inbound_correspondence"),
            title=DOCUMENT_TYPES[proposal["document_type"]].description[:200],
            source_type=f"ingestion:{item_id}",
            storage_key=item.raw_storage_key,
            sha256=item.sha256,
            mime_type="application/pdf",
            status="final",
            created_by_actor_type="human",
            created_by_actor_id=user_id,
        )
        session.add(document)
        await session.flush()
        if group == "consumer":
            session.add(
                Communication(
                    case_id=case_id,
                    ingestion_item_id=item_id,
                    channel=(item.metadata_ or {}).get("channel") or "mail",
                    direction="inbound",
                    subject=document.title,
                    content_storage_key=item.raw_storage_key,
                    attachment_document_ids=[document.id],
                    status="received",
                    occurred_at=item.physical_received_at,
                )
            )
        await session.commit()


# ---------------------------------------------------------------- the queue (CLI)


async def inbox(db: Database, *, include_decided: bool = False) -> list[dict[str, Any]]:
    async with db.session() as session:
        query = select(IngestionItem, AgentTask).outerjoin(
            AgentTask,
            (AgentTask.ingestion_item_id == IngestionItem.id)
            & AgentTask.title.startswith(TASK_TITLE),
        )
        if not include_decided:
            query = query.where(IngestionItem.status.not_in(DECIDED))
        rows = (await session.execute(query)).all()
        numbers = dict((await session.execute(select(Case.id, Case.case_number))).all())
    out = []
    for item, task in rows:
        proposal = (item.metadata_ or {}).get("proposal") or {}
        out.append(
            {
                "item_id": item.id,
                "received_on": (item.metadata_ or {}).get("received_on"),
                "source": (item.metadata_ or {}).get("source"),
                "status": item.status,
                "type": item.classification,
                "confidence": proposal.get("confidence"),
                "case": numbers.get(item.matched_case_id) if item.matched_case_id else None,
                "match_status": item.match_status,
                "events": [e["event_type"] for e in proposal.get("events") or []],
                "protective_holds": len((item.metadata_ or {}).get("reports") or []),
                "due_at": task.due_at if task else None,
                "priority": task.priority if task else 0,
                "overdue": bool((item.metadata_ or {}).get("escalated")),
            }
        )
    far = datetime.max.replace(tzinfo=UTC)
    return sorted(out, key=lambda r: (-r["priority"], r["due_at"] or far))
