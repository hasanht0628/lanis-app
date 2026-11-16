"""Placement intake: idempotent steps shared by the direct path and the Temporal workflows.

  register_batch   -> parse the file ONCE with the client's layout; store the batch and every line
                      (`intake_records`; SSNs only as ciphertext). Returns counts, not data.
  list_placements  -> one page of case ids (offset/limit - never the whole list in one payload)
  load_notes       -> the notes of one placement, from the stored lines
  start_extraction -> record the extraction run (`agent_executions`, scoped to the intake record)
  (agent run)      -> Notes Extraction Agent: in a workflow, each model call is a Temporal activity
  decide_placement -> data checks + firm rules (as in force when the batch arrived) -> outcome;
                      creates consumer/account/case/holds + `intake.decision` event
  complete_batch   -> totals, status `completed`

Every step is safe to repeat (Temporal activities run at least once): ids come from the caller
(the workflow uses deterministic ids) and a decided placement is never decided again.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import structlog
from pydantic import BaseModel, Field
from pydantic_ai.models import Model
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.errors import agent_error_code
from app.agents.models import build_model, build_model_settings, describe_model
from app.agents.notes_extraction.agent import STABLE_NAME as EXTRACTION_AGENT
from app.agents.notes_extraction.agent import (
    ExtractionDeps,
    build_notes_prompt,
    notes_extraction_agent,
)
from app.agents.notes_extraction.contracts import NotesFacts, to_notes_facts
from app.core.config import LlmSettings
from app.core.errors import ConfigurationError, NotFoundError
from app.core.pii import PiiCipher
from app.db.models import (
    Account,
    AgentDefinition,
    AgentExecution,
    Case,
    CaseEvent,
    CaseHold,
    Client,
    Consumer,
    IntakeBatch,
    IntakeRecord,
)
from app.db.session import Database
from app.intake.checks import Finding, check_placement
from app.intake.decision import Decision, decide
from app.intake.ygc import Layout, NoteLine, Placement, parse_ygc, placement_from_records
from app.lifecycle.definition import HoldType, WorkflowSpec
from app.lifecycle.repository import definition_in_force, workflow_key_for
from app.rules.repository import load_rule_set
from app.workflows.contracts.intake import (
    BatchInfo,
    BatchSummary,
    CaseResult,
    NoteRow,
    PlacementNotes,
    PreparedExtraction,
)

log = structlog.get_logger(__name__)

RECORD_STATUS = {
    "ACCEPT": "accepted",
    "FLAG": "flagged",
    "HOLD": "held",
    "ROUTE": "routed",
    "REJECT": "rejected",
}
OUTCOME_FOR_STATUS = {status: outcome for outcome, status in RECORD_STATUS.items()}
CASE_STATUS = {"ACCEPT": "active", "FLAG": "intake_review", "HOLD": "paused", "ROUTE": "paused"}
DECISION_EVENT = "intake.decision"


class IntakeReport(BaseModel):
    batch_id: UUID
    placement_date: date
    results: list[CaseResult] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)

    @property
    def outcome_counts(self) -> dict[str, int]:
        return dict(Counter(r.outcome for r in self.results))


def file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cipher(pii_key: str | None) -> PiiCipher:
    if not pii_key:
        raise ConfigurationError("PII_ENCRYPTION_KEY is not set - needed to store SSNs")
    return PiiCipher(pii_key)


# ---------------------------------------------------------------- register / list / load


async def register_batch(
    db: Database, *, client_code: str, path: Path, batch_id: UUID, pii_key: str | None
) -> BatchInfo:
    """Parse and store the file once. Repeating with the same batch_id returns the stored batch."""
    async with db.session() as session:
        existing = await session.get(IntakeBatch, batch_id)
        if existing is not None:
            return await _batch_info(session, existing, client_code)
        client = await session.scalar(
            select(Client).where(Client.external_client_code == client_code)
        )
        if client is None:
            raise NotFoundError(f"No client with code {client_code!r}")

    data = await asyncio.to_thread(path.read_bytes)
    layout = Layout.from_intake_config(client.intake_config)
    parsed = parse_ygc(data.decode("utf-8"), layout, filename=path.name)
    cipher = (
        _cipher(pii_key)
        if any(c.ssn for p in parsed.placements.values() for c in p.consumers)
        else None
    )
    ssn_by_line = {c.line: c.ssn for p in parsed.placements.values() for c in p.consumers if c.ssn}
    placement_date = parsed.placement_date or datetime.now(UTC).date()

    async with db.session() as session:
        session.add(
            IntakeBatch(
                id=batch_id,
                client_id=client.id,
                original_filename=path.name,
                storage_key=f"local:{path}",
                sha256=file_sha256(data),
                layout_version=layout.mapping_version,
                mapping_snapshot=client.intake_config,
                mapping_sha256=file_sha256(
                    json.dumps(client.intake_config, sort_keys=True).encode()
                ),
                status="processing",
                totals={"placement_date": placement_date.isoformat()},
            )
        )
        await session.flush()
        rows = []
        for line in parsed.lines:
            data_json = dict(line.parsed)
            if cipher is not None and line.number in ssn_by_line:
                data_json["ssn_ciphertext"] = base64.b64encode(
                    cipher.encrypt(ssn_by_line[line.number])  # type: ignore[arg-type]
                ).decode()
            rows.append(
                IntakeRecord(
                    batch_id=batch_id,
                    line_number=line.number,
                    record_type=line.record_type,
                    external_case_id_raw=line.raw_case_id,
                    normalized_external_case_id=line.case_id,
                    parsed_data=data_json,
                )
            )
        session.add_all(rows)
        await session.commit()
    log.info(
        "intake.registered",
        batch_id=str(batch_id),
        client=client_code,
        placements=len(parsed.placements),
        lines=len(parsed.lines),
        unparsed_lines=len(parsed.unparsed_lines),
    )
    return BatchInfo(
        batch_id=batch_id,
        client_code=client_code,
        placement_count=len(parsed.placements),
        placement_date=placement_date,
        file_sha256=file_sha256(data),
    )


async def _batch_info(session: AsyncSession, batch: IntakeBatch, client_code: str) -> BatchInfo:
    count = await session.scalar(
        select(func.count(func.distinct(IntakeRecord.normalized_external_case_id))).where(
            IntakeRecord.batch_id == batch.id
        )
    )
    return BatchInfo(
        batch_id=batch.id,
        client_code=client_code,
        placement_count=count or 0,
        placement_date=date.fromisoformat(batch.totals["placement_date"]),
        file_sha256=batch.sha256,
    )


async def list_placements(db: Database, batch_id: UUID, offset: int, limit: int) -> list[str]:
    """Case ids of one page, in file order."""
    async with db.session() as session:
        rows = await session.execute(
            select(IntakeRecord.normalized_external_case_id)
            .where(IntakeRecord.batch_id == batch_id)
            .group_by(IntakeRecord.normalized_external_case_id)
            .order_by(func.min(IntakeRecord.line_number))
            .offset(offset)
            .limit(limit)
        )
    return [r[0] for r in rows.all()]


async def _placement_records(
    session: AsyncSession, batch_id: UUID, case_id: str
) -> list[IntakeRecord]:
    records = (
        await session.scalars(
            select(IntakeRecord)
            .where(
                IntakeRecord.batch_id == batch_id,
                IntakeRecord.normalized_external_case_id == case_id,
            )
            .order_by(IntakeRecord.line_number)
        )
    ).all()
    if not records:
        raise NotFoundError(f"Placement {case_id} not in batch {batch_id}")
    return list(records)


def _anchor(records: list[IntakeRecord]) -> IntakeRecord:
    """The record that represents the placement: its 01 line if present, else its first line."""
    return next((r for r in records if r.record_type == "01"), records[0])


def _decided_result(anchor: IntakeRecord, case_id: str) -> CaseResult | None:
    if anchor.status not in OUTCOME_FOR_STATUS:
        return None
    return CaseResult(
        external_case_id=case_id,
        outcome=OUTCOME_FOR_STATUS[anchor.status],
        reason_codes=[
            f["code"] for f in anchor.validation_issues if f["code"] != "already_on_file"
        ],
        case_id=anchor.matched_case_id,
    )


async def load_notes(db: Database, batch_id: UUID, case_id: str) -> PlacementNotes:
    async with db.session() as session:
        records = await _placement_records(session, batch_id, case_id)
    anchor = _anchor(records)
    notes = [
        NoteRow(
            line=r.line_number,
            date=date.fromisoformat(r.parsed_data["note_date"])
            if r.parsed_data["note_date"]
            else None,
            text=r.parsed_data["text"],
        )
        for r in records
        if r.record_type == "09"
    ]
    return PlacementNotes(
        case_id=case_id,
        anchor_record_id=anchor.id,
        notes=notes,
        decided=_decided_result(anchor, case_id),
    )


# ---------------------------------------------------------------- extraction


async def _active_definition(db: Database, stable_name: str) -> AgentDefinition:
    async with db.session() as session:
        definition = await session.scalar(
            select(AgentDefinition)
            .where(AgentDefinition.stable_name == stable_name, AgentDefinition.active.is_(True))
            .order_by(AgentDefinition.version.desc())
            .limit(1)
        )
    if definition is None:
        raise ConfigurationError(f"No active agent definition '{stable_name}' - run `make seed`")
    return definition


async def start_extraction(
    db: Database, anchor_record_id: UUID, execution_id: UUID, *, llm: LlmSettings, durable: bool
) -> PreparedExtraction:
    definition = await _active_definition(db, EXTRACTION_AGENT)
    async with db.session() as session:
        await session.execute(
            insert(AgentExecution)
            .values(
                id=execution_id,
                intake_record_id=anchor_record_id,
                agent_definition_id=definition.id,
                status="running",
                started_at=func.now(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        await session.commit()
    return PreparedExtraction(
        execution_id=execution_id,
        system_prompt=definition.system_prompt,
        model=describe_model(llm),
        model_settings=dict(build_model_settings(llm, durable=durable)),
    )


def notes_prompt(notes: list[NoteRow]) -> str:
    return build_notes_prompt([NoteLine(n.line, n.date, n.text) for n in notes])


def extraction_deps(notes: list[NoteRow]) -> ExtractionDeps:
    return ExtractionDeps(note_lines=frozenset(n.line for n in notes))


# ---------------------------------------------------------------- decide


async def decide_placement(
    db: Database,
    *,
    batch_id: UUID,
    case_id: str,
    facts: NotesFacts | None,
    error_code: str | None,
    execution_id: UUID | None,
    usage: dict[str, int],
    llm: LlmSettings,
    pii_key: str | None,
) -> CaseResult:
    """Decide one placement and persist the outcome. Repeating returns the stored decision."""
    async with db.session() as session:
        batch = await session.get(IntakeBatch, batch_id)
        if batch is None:
            raise NotFoundError(f"Batch {batch_id} not found")
        records = await _placement_records(session, batch_id, case_id)
        anchor = _anchor(records)
        if (done := _decided_result(anchor, case_id)) is not None:
            return done
        client = await session.get(Client, batch.client_id)
        # Rules as they stood when the batch arrived: a mid-batch rule edit can't split a file.
        rules = await load_rule_set(session, at=batch.received_at)
        if execution_id is not None:
            await session.execute(
                update(AgentExecution)
                .where(AgentExecution.id == execution_id)
                .values(status="completed" if facts else "failed", finished_at=func.now())
            )
            await session.commit()
    assert client is not None

    layout = Layout.from_intake_config(batch.mapping_snapshot)  # the layout the file was read with
    cipher = PiiCipher(pii_key) if pii_key else None

    def ssn_for(parsed: dict[str, Any]) -> str | None:
        blob = parsed.get("ssn_ciphertext")
        if not blob:
            return None
        if cipher is None:
            raise ConfigurationError("PII_ENCRYPTION_KEY is not set - needed to read SSNs")
        return cipher.decrypt(base64.b64decode(blob))

    placement = placement_from_records(
        case_id,
        [
            (r.line_number, r.record_type, r.external_case_id_raw or "", r.parsed_data)
            for r in records
        ],
        ssn_for,
    )
    decision = decide(
        placement,
        check_placement(placement, layout),
        facts,
        rules,
        placement_date=date.fromisoformat(batch.totals["placement_date"]),
        extraction_error=error_code,
    )
    case_number = f"{client.external_client_code}-{case_id}"
    async with db.session() as session:
        already = await session.scalar(select(Case.id).where(Case.case_number == case_number))
    result = await _persist(
        db,
        client=client,
        layout=layout,
        placement=placement,
        decision=decision,
        records=records,
        batch_id=batch_id,
        case_number=case_number,
        already_on_file=already,
        cipher=cipher,
        extraction={
            "execution_id": str(execution_id) if execution_id else None,
            "error_code": error_code,
            "model": describe_model(llm),
            "usage": usage,
        },
        facts=facts,
    )
    result.usage = usage
    log.info(
        "intake.decided",
        batch_id=str(batch_id),
        placement=case_number,  # prefixed: a bare 9-digit case id looks like an SSN to redaction
        outcome=decision.outcome,
        reasons=decision.reason_codes,
    )
    return result


async def complete_batch(db: Database, batch_id: UUID, usage: dict[str, int]) -> BatchSummary:
    async with db.session() as session:
        rows = await session.execute(
            select(IntakeRecord.normalized_external_case_id, IntakeRecord.status)
            .where(IntakeRecord.batch_id == batch_id)
            .distinct()
        )
        statuses = rows.all()
        outcomes = dict(Counter(OUTCOME_FOR_STATUS.get(s, "UNDECIDED") for _, s in statuses))
        batch = await session.get(IntakeBatch, batch_id)
        assert batch is not None
        totals = {**batch.totals, "placements": len(statuses), "outcomes": outcomes, "usage": usage}
        await session.execute(
            update(IntakeBatch)
            .where(IntakeBatch.id == batch_id)
            .values(status="completed", completed_at=func.now(), totals=totals)
        )
        await session.commit()
    log.info("intake.completed", batch_id=str(batch_id), **outcomes)
    return BatchSummary(batch_id=batch_id, placements=len(statuses), outcomes=outcomes, usage=usage)


# ---------------------------------------------------------------- persistence


def _finding_json(f: Finding) -> dict[str, Any]:
    return {
        "code": f.code,
        "outcome": f.outcome,
        "detail": f.detail,
        "source": f.source,
        "lines": list(f.lines),
        "hold": f.hold,
    }


async def _persist(
    db: Database,
    *,
    client: Client,
    layout: Layout,
    placement: Placement,
    decision: Decision,
    records: list[IntakeRecord],
    batch_id: UUID,
    case_number: str,
    already_on_file: UUID | None,
    cipher: PiiCipher | None,
    extraction: dict[str, Any],
    facts: NotesFacts | None,
) -> CaseResult:
    outcome = decision.outcome
    findings = [_finding_json(f) for f in decision.findings]
    case_id: UUID | None = None
    created = False

    async with db.session() as session:
        if already_on_file is not None:
            # Re-placement of a case we already hold: never create a duplicate case.
            case_id = already_on_file
            findings.append(
                {
                    "code": "already_on_file",
                    "outcome": "FLAG",
                    "detail": f"{case_number} exists.",
                    "source": "check:already_on_file",
                    "lines": [],
                    "hold": None,
                }
            )
        elif outcome != "REJECT" and placement.account and placement.consumer:
            case_id = await _create_case(
                session, client, layout, placement, decision, case_number, cipher
            )
            created = True
            session.add(
                CaseEvent(
                    case_id=case_id,
                    event_type=DECISION_EVENT,
                    actor_type="system",
                    correlation_id=batch_id,
                    source_reference=f"intake_batches:{batch_id}",
                    payload={
                        "outcome": outcome,
                        "findings": findings,
                        "notes": list(decision.notes),
                        "facts": facts.model_dump(mode="json") if facts else None,
                        "extraction": extraction,
                    },
                )
            )

        anchor = _anchor(records)
        for record in records:
            if record.id == anchor.id:
                issues = findings
            else:
                issues = [f for f in findings if record.line_number in f["lines"]]
            await session.execute(
                update(IntakeRecord)
                .where(IntakeRecord.id == record.id)
                .values(
                    status=RECORD_STATUS[outcome],
                    validation_issues=issues,
                    matched_case_id=case_id,
                )
            )
        await session.commit()
    return CaseResult(
        external_case_id=placement.case_id,
        outcome=outcome,
        reason_codes=decision.reason_codes,
        case_id=case_id,
        case_created=created,
    )


async def _create_case(
    session: AsyncSession,
    client: Client,
    layout: Layout,
    placement: Placement,
    decision: Decision,
    case_number: str,
    cipher: PiiCipher | None,
) -> UUID:
    account_line, consumer_line = placement.account, placement.consumer
    assert account_line is not None and consumer_line is not None
    data_flags = [f for f in decision.findings if f.source.startswith("check:")]

    consumer = Consumer(
        legal_name=consumer_line.legal_name,
        dob=consumer_line.dob,
        encrypted_ssn=cipher.encrypt(consumer_line.ssn) if cipher and consumer_line.ssn else None,
        contact_data={
            "phones": [consumer_line.phone] if consumer_line.phone else [],
            "emails": [],
            "addresses": [
                {
                    "line1": consumer_line.address,
                    "city": consumer_line.city,
                    "state": consumer_line.state,
                    "zip": consumer_line.zip,
                }
            ]
            if consumer_line.address
            else [],
        },
    )
    session.add(consumer)
    await session.flush()
    account = Account(
        client_id=client.id,
        consumer_id=consumer.id,
        original_ygc_case_id=placement.case_id,
        product_code=layout.product_codes.get(account_line.product_code),
        creditor_name=account_line.plaintiff or None,
        charge_off_date=account_line.account_date,
        opening_balance=account_line.debt_amount,
        current_balance=account_line.debt_amount,
        data_quality_status="flagged" if data_flags else "validated",
        extra_data={
            "client_product_code": account_line.product_code,
            "officer_code": account_line.officer_code,
        },
    )
    session.add(account)
    await session.flush()
    case = Case(
        client_id=client.id,
        account_id=account.id,
        case_number=case_number,
        status=CASE_STATUS[decision.outcome],
        summary={"intake_outcome": decision.outcome, "reasons": decision.reason_codes},
    )
    session.add(case)
    await session.flush()
    if decision.holds:
        # What a hold blocks is defined once, in the client's workflow definition.
        hold_types = await _lifecycle_hold_types(session, client)
        for finding in decision.holds:
            assert finding.hold is not None
            spec = hold_types.get(finding.hold)
            if spec is None:
                raise ConfigurationError(
                    f"Hold type {finding.hold!r} (from {finding.source}) is not defined in the "
                    "client's workflow definition"
                )
            session.add(
                CaseHold(
                    case_id=case.id,
                    hold_type=finding.hold,
                    reason=f"{spec.title}: {finding.detail}"[:2000],
                    restricted_capabilities=list(spec.restricts),
                )
            )
    return case.id


async def _lifecycle_hold_types(session: AsyncSession, client: Client) -> dict[str, HoldType]:
    row = await definition_in_force(session, workflow_key_for(client, None), client.id)
    return dict(WorkflowSpec.model_validate(row.definition).holds)


# ---------------------------------------------------------------- direct (non-durable) path


async def run_intake(
    db: Database,
    *,
    client_code: str,
    path: Path,
    llm: LlmSettings,
    pii_key: str | None,
    model: Model | None = None,
    only_case_ids: set[str] | None = None,
    concurrency: int = 4,
) -> IntakeReport:
    """Run the whole intake in-process (no Temporal) - same steps as the workflows."""
    model = model or build_model(llm)
    info = await register_batch(
        db, client_code=client_code, path=path, batch_id=uuid4(), pii_key=pii_key
    )
    case_ids = await list_placements(db, info.batch_id, 0, info.placement_count)
    if only_case_ids is not None:
        case_ids = [c for c in case_ids if c in only_case_ids]
    semaphore = asyncio.Semaphore(concurrency)
    usage_total: Counter[str] = Counter()

    async def one(case_id: str) -> CaseResult:
        async with semaphore:
            notes = await load_notes(db, info.batch_id, case_id)
            if notes.decided is not None:
                return notes.decided
            facts, error_code, execution_id, usage = None, "no_notes", None, {}
            if notes.notes:
                prepared = await start_extraction(
                    db, notes.anchor_record_id, uuid4(), llm=llm, durable=False
                )
                execution_id, started = prepared.execution_id, time.monotonic()
                try:
                    run = await notes_extraction_agent.run(
                        notes_prompt(notes.notes),
                        deps=extraction_deps(notes.notes),
                        model=model,
                        instructions=prepared.system_prompt,
                        model_settings=prepared.model_settings,  # type: ignore[arg-type]
                    )
                    facts, error_code = to_notes_facts(run.output), None
                    usage = {
                        "input_tokens": run.usage.input_tokens,
                        "output_tokens": run.usage.output_tokens,
                        "requests": run.usage.requests,
                    }
                    usage_total.update(usage)
                except Exception as exc:
                    error_code, _ = agent_error_code(exc)
                    log.warning(
                        "intake.extraction_failed",
                        placement=f"{client_code}-{case_id}",
                        error_code=error_code,
                        error_type=type(exc).__name__,
                        duration_ms=round((time.monotonic() - started) * 1000),
                    )
            return await decide_placement(
                db,
                batch_id=info.batch_id,
                case_id=case_id,
                facts=facts,
                error_code=error_code,
                execution_id=execution_id,
                usage=usage,
                llm=llm,
                pii_key=pii_key,
            )

    results = await asyncio.gather(*(one(c) for c in case_ids))
    await complete_batch(db, info.batch_id, dict(usage_total))
    return IntakeReport(
        batch_id=info.batch_id,
        placement_date=info.placement_date,
        results=list(results),
        usage=dict(usage_total),
    )
