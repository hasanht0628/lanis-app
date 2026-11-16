"""Placement intake service: one client file -> intake records, decisions, cases.

1. Parse the file with the client's layout; store every line as an `intake_records` row
   (SSNs are never stored in JSON - only encrypted on the consumer).
2. For each case, the Notes Extraction Agent turns the notes into cited facts (concurrently,
   each run recorded in `agent_executions`, scoped to the case's intake record).
3. Deterministic checks + firm rules (`policy_rules`) decide: ACCEPT / FLAG / HOLD / ROUTE / REJECT.
4. Non-rejected placements become consumer + account + case, with case holds for restrictions and
   an `intake.decision` case event holding the reasons, the rule versions and the facts.
   Rejected placements create no case; their reasons stay on the intake records.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import structlog
from pydantic_ai.models import Model
from sqlalchemy import func, select, update

from app.agents.errors import agent_error_code
from app.agents.models import build_model, build_model_settings, describe_model
from app.agents.notes_extraction.agent import (
    STABLE_NAME as EXTRACTION_AGENT,
)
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
from app.intake.ygc import Layout, ParsedFile, Placement, parse_ygc
from app.rules.repository import load_rule_set

log = structlog.get_logger(__name__)

RECORD_STATUS = {
    "ACCEPT": "accepted",
    "FLAG": "flagged",
    "HOLD": "held",
    "ROUTE": "routed",
    "REJECT": "rejected",
}
CASE_STATUS = {"ACCEPT": "active", "FLAG": "intake_review", "HOLD": "paused", "ROUTE": "paused"}
DECISION_EVENT = "intake.decision"


@dataclass(frozen=True)
class Extraction:
    facts: NotesFacts | None
    error_code: str | None
    usage: dict[str, int]
    execution_id: UUID | None


@dataclass(frozen=True)
class CaseResult:
    external_case_id: str
    outcome: str
    reason_codes: list[str]
    case_id: UUID | None


@dataclass
class IntakeReport:
    batch_id: UUID
    placement_date: date
    results: list[CaseResult] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)

    @property
    def outcome_counts(self) -> dict[str, int]:
        return dict(Counter(r.outcome for r in self.results))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
    model = model or build_model(llm)
    data = await asyncio.to_thread(path.read_bytes)

    async with db.session() as session:
        client = await session.scalar(
            select(Client).where(Client.external_client_code == client_code)
        )
        if client is None:
            raise NotFoundError(f"No client with code {client_code!r}")
        rules = await load_rule_set(session)
    layout = Layout.from_intake_config(client.intake_config)
    parsed = parse_ygc(data.decode("utf-8"), layout, filename=path.name)
    if only_case_ids is not None:
        parsed.placements = {k: v for k, v in parsed.placements.items() if k in only_case_ids}
        parsed.lines = [line for line in parsed.lines if line.case_id in only_case_ids]
    placement_date = parsed.placement_date or datetime.now(UTC).date()
    cipher = PiiCipher(pii_key) if pii_key else None
    if cipher is None and any(c.ssn for p in parsed.placements.values() for c in p.consumers):
        raise ConfigurationError("PII_ENCRYPTION_KEY is not set - needed to store SSNs")
    definition = await _active_definition(db, EXTRACTION_AGENT)

    batch_id, record_ids = await _store_batch(db, client, path, data, layout, parsed)
    report = IntakeReport(batch_id=batch_id, placement_date=placement_date)
    bound = log.bind(batch_id=str(batch_id), client=client_code)
    bound.info("intake.started", placements=len(parsed.placements), lines=len(parsed.lines))

    semaphore = asyncio.Semaphore(concurrency)

    async def extract(placement: Placement) -> Extraction:
        async with semaphore:
            anchor = record_ids[_anchor_line(placement)]
            return await _extract(db, placement, anchor, definition, model, llm)

    extractions = await asyncio.gather(*(extract(p) for p in parsed.placements.values()))

    existing = await _existing_case_numbers(db, client, parsed)
    for placement, extraction in zip(parsed.placements.values(), extractions, strict=True):
        findings = check_placement(placement, layout)
        decision = decide(
            placement,
            findings,
            extraction.facts,
            rules,
            placement_date=placement_date,
            extraction_error=extraction.error_code,
        )
        case_number = f"{client.external_client_code}-{placement.case_id}"
        case_id = await _persist(
            db,
            client=client,
            layout=layout,
            placement=placement,
            decision=decision,
            extraction=extraction,
            record_ids=record_ids,
            batch_id=batch_id,
            case_number=case_number,
            already_on_file=existing.get(case_number),
            cipher=cipher,
            llm=llm,
        )
        report.results.append(
            CaseResult(placement.case_id, decision.outcome, decision.reason_codes, case_id)
        )
        for key, value in extraction.usage.items():
            report.usage[key] = report.usage.get(key, 0) + value

    async with db.session() as session:
        await session.execute(
            update(IntakeBatch)
            .where(IntakeBatch.id == batch_id)
            .values(
                status="completed",
                completed_at=func.now(),
                totals={
                    "placements": len(report.results),
                    "lines": len(parsed.lines),
                    "unparsed_lines": parsed.unparsed_lines,
                    "outcomes": report.outcome_counts,
                    "usage": report.usage,
                },
            )
        )
        await session.commit()
    bound.info("intake.completed", **report.outcome_counts, **report.usage)
    return report


def _anchor_line(placement: Placement) -> int:
    """The intake record that represents the whole placement (its 01 line if present)."""
    if placement.account is not None:
        return placement.account.line
    if placement.consumer is not None:
        return placement.consumer.line
    return placement.notes[0].line


async def _store_batch(
    db: Database, client: Client, path: Path, data: bytes, layout: Layout, parsed: ParsedFile
) -> tuple[UUID, dict[int, UUID]]:
    batch_id = uuid4()
    record_ids: dict[int, UUID] = {}
    async with db.session() as session:
        session.add(
            IntakeBatch(
                id=batch_id,
                client_id=client.id,
                original_filename=path.name,
                storage_key=f"local:{path}",
                sha256=_sha256(data),
                layout_version=layout.mapping_version,
                mapping_snapshot=client.intake_config,
                mapping_sha256=_sha256(json.dumps(client.intake_config, sort_keys=True).encode()),
                status="processing",
            )
        )
        await session.flush()
        records = []
        for line in parsed.lines:
            record_ids[line.number] = uuid4()
            records.append(
                IntakeRecord(
                    id=record_ids[line.number],
                    batch_id=batch_id,
                    line_number=line.number,
                    record_type=line.record_type,
                    external_case_id_raw=line.raw_case_id,
                    normalized_external_case_id=line.case_id,
                    parsed_data=line.parsed,
                )
            )
        session.add_all(records)
        await session.commit()
    return batch_id, record_ids


async def _extract(
    db: Database,
    placement: Placement,
    anchor_record_id: UUID,
    definition: AgentDefinition,
    model: Model,
    llm: LlmSettings,
) -> Extraction:
    if not placement.notes:
        return Extraction(None, "no_notes", {}, None)
    async with db.session() as session:
        execution = AgentExecution(
            intake_record_id=anchor_record_id,
            agent_definition_id=definition.id,
            status="running",
            started_at=func.now(),
        )
        session.add(execution)
        await session.commit()
    started = time.monotonic()
    status, facts, error_code, usage = "completed", None, None, {}
    try:
        run = await notes_extraction_agent.run(
            build_notes_prompt(placement.notes),
            deps=ExtractionDeps(note_lines=frozenset(n.line for n in placement.notes)),
            model=model,
            instructions=definition.system_prompt,
            model_settings=build_model_settings(llm),
        )
        facts = to_notes_facts(run.output)
        usage = {
            "input_tokens": run.usage.input_tokens,
            "output_tokens": run.usage.output_tokens,
            "requests": run.usage.requests,
        }
    except Exception as exc:
        status = "failed"
        error_code, _ = agent_error_code(exc)
        log.warning(
            "intake.extraction_failed",
            case=placement.case_id,
            error_code=error_code,
            error_type=type(exc).__name__,
        )
    async with db.session() as session:
        await session.execute(
            update(AgentExecution)
            .where(AgentExecution.id == execution.id)
            .values(status=status, finished_at=func.now())
        )
        await session.commit()
    log.info(
        "intake.extracted",
        case=placement.case_id,
        status=status,
        duration_ms=round((time.monotonic() - started) * 1000),
        **usage,
    )
    return Extraction(facts, error_code, usage, execution.id)


async def _existing_case_numbers(
    db: Database, client: Client, parsed: ParsedFile
) -> dict[str, UUID]:
    numbers = [f"{client.external_client_code}-{cid}" for cid in parsed.placements]
    async with db.session() as session:
        rows = await session.execute(
            select(Case.case_number, Case.id).where(Case.case_number.in_(numbers))
        )
    return {number: case_id for number, case_id in rows.all()}


def _finding_json(f: Finding) -> dict[str, Any]:
    return {
        "code": f.code,
        "outcome": f.outcome,
        "detail": f.detail,
        "source": f.source,
        "lines": list(f.lines),
        "restricts": list(f.restricts),
    }


async def _persist(
    db: Database,
    *,
    client: Client,
    layout: Layout,
    placement: Placement,
    decision: Decision,
    extraction: Extraction,
    record_ids: dict[int, UUID],
    batch_id: UUID,
    case_number: str,
    already_on_file: UUID | None,
    cipher: PiiCipher | None,
    llm: LlmSettings,
) -> UUID | None:
    outcome = decision.outcome
    findings = [_finding_json(f) for f in decision.findings]
    case_id: UUID | None = None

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
                    "restricts": [],
                }
            )
        elif outcome != "REJECT" and placement.account and placement.consumer:
            case_id = await _create_case(
                session, client, layout, placement, decision, case_number, cipher
            )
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
                        "facts": extraction.facts.model_dump(mode="json")
                        if extraction.facts
                        else None,
                        "extraction": {
                            "execution_id": str(extraction.execution_id)
                            if extraction.execution_id
                            else None,
                            "error_code": extraction.error_code,
                            "model": describe_model(llm),
                            "usage": extraction.usage,
                        },
                    },
                )
            )

        anchor = _anchor_line(placement)
        all_lines = [
            *(a.line for a in placement.accounts),
            *(c.line for c in placement.consumers),
            *(n.line for n in placement.notes),
        ]
        for line in all_lines:
            issues = findings if line == anchor else [f for f in findings if line in f["lines"]]
            await session.execute(
                update(IntakeRecord)
                .where(IntakeRecord.id == record_ids[line])
                .values(
                    status=RECORD_STATUS[outcome],
                    validation_issues=issues,
                    matched_case_id=case_id,
                )
            )
        await session.commit()
    return case_id


async def _create_case(
    session: Any,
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
    for finding in decision.restrictions:
        session.add(
            CaseHold(
                case_id=case.id,
                hold_type=finding.code,
                reason=finding.detail,
                restricted_capabilities=list(finding.restricts),
            )
        )
    return case.id
