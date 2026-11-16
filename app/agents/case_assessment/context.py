"""Read-only loaders behind the Case Assessment Agent's tools (one per record type).

Data minimisation happens HERE, deterministically: the SSN column is never selected (only its
presence), and account numbers and contact details are reduced to flags / counts.
Every loader is scoped to one case id - there is no way to read another case through them.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.case_assessment.contracts import (
    AccountRecord,
    CaseRecord,
    ClientRecord,
    ComplianceCheckRecord,
    ConsumerRecord,
    DocumentRecord,
    EventRecord,
    HoldRecord,
)
from app.core.errors import NotFoundError
from app.db.models import (
    Account,
    Case,
    CaseEvent,
    CaseHold,
    Client,
    ComplianceCheck,
    Consumer,
    Document,
)


def _count(contact_data: dict[str, Any], key: str) -> int:
    value = contact_data.get(key)
    return len(value) if isinstance(value, list) else 0


def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


async def _case(session: AsyncSession, case_id: UUID) -> Case:
    case = await session.get(Case, case_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} not found")
    return case


async def load_case(session: AsyncSession, case_id: UUID) -> CaseRecord:
    case = await _case(session, case_id)
    return CaseRecord(
        id=case.id,
        case_number=case.case_number,
        lifecycle_stage=case.lifecycle_stage,
        status=case.status,
        opened_at=case.opened_at,
        closed_at=case.closed_at,
        closure_reason=case.closure_reason,
    )


async def load_client(session: AsyncSession, case_id: UUID) -> ClientRecord:
    case = await _case(session, case_id)
    client = await session.get(Client, case.client_id)
    assert client is not None  # FK
    return ClientRecord(id=client.id, name=client.name, client_type=client.client_type)


async def load_account(session: AsyncSession, case_id: UUID) -> AccountRecord:
    case = await _case(session, case_id)
    account = await session.get(Account, case.account_id)
    assert account is not None  # FK
    return AccountRecord(
        id=account.id,
        external_account_id_on_file=account.external_account_id is not None,
        original_ygc_case_id_on_file=account.original_ygc_case_id is not None,
        product_code=account.product_code,
        creditor_name=account.creditor_name,
        charge_off_date=account.charge_off_date,
        opening_balance=_money(account.opening_balance),
        current_balance=_money(account.current_balance),
        currency=account.currency,
        balance_verified_at=account.balance_verified_at,
        data_quality_status=account.data_quality_status,
    )


async def load_consumer(session: AsyncSession, case_id: UUID) -> ConsumerRecord:
    case = await _case(session, case_id)
    # Explicit columns: encrypted_ssn is checked for presence, never loaded.
    row = (
        await session.execute(
            select(
                Consumer.id,
                Consumer.legal_name,
                Consumer.dob,
                Consumer.encrypted_ssn.is_not(None).label("ssn_on_file"),
                Consumer.contact_data,
                Consumer.identity_review_status,
            )
            .join(Account, Account.consumer_id == Consumer.id)
            .where(Account.id == case.account_id)
        )
    ).one()
    return ConsumerRecord(
        id=row.id,
        legal_name=row.legal_name,
        date_of_birth=row.dob,
        ssn_on_file=row.ssn_on_file,
        email_count=_count(row.contact_data, "emails"),
        phone_count=_count(row.contact_data, "phones"),
        address_count=_count(row.contact_data, "addresses"),
        address_states=sorted(
            {
                str(a["state"])
                for a in (row.contact_data or {}).get("addresses") or []
                if isinstance(a, dict) and a.get("state")
            }
        ),
        identity_review_status=row.identity_review_status,
    )


async def load_holds(session: AsyncSession, case_id: UUID) -> list[HoldRecord]:
    holds = await session.scalars(
        select(CaseHold).where(CaseHold.case_id == case_id).order_by(CaseHold.opened_at)
    )
    return [
        HoldRecord(
            id=h.id,
            hold_type=h.hold_type,
            status=h.status,
            reason=h.reason,
            restricted_capabilities=list(h.restricted_capabilities),
        )
        for h in holds
    ]


async def load_documents(session: AsyncSession, case_id: UUID) -> list[DocumentRecord]:
    documents = await session.scalars(
        select(Document).where(Document.case_id == case_id).order_by(Document.created_at)
    )
    return [
        DocumentRecord(
            id=d.id,
            document_type=d.document_type,
            title=d.title,
            version=d.version,
            status=d.status,
        )
        for d in documents
    ]


async def load_compliance_checks(
    session: AsyncSession, case_id: UUID
) -> list[ComplianceCheckRecord]:
    checks = await session.scalars(
        select(ComplianceCheck)
        .where(ComplianceCheck.case_id == case_id)
        .order_by(ComplianceCheck.requested_at)
    )
    return [
        ComplianceCheckRecord(
            id=c.id,
            check_type=c.check_type,
            status=c.status,
            result=c.result,
            completed_at=c.completed_at,
        )
        for c in checks
    ]


async def load_events(session: AsyncSession, case_id: UUID, limit: int) -> list[EventRecord]:
    """Most recent events first (type and time only - payloads are not exposed)."""
    events = await session.scalars(
        select(CaseEvent)
        .where(CaseEvent.case_id == case_id)
        .order_by(CaseEvent.occurred_at.desc())
        .limit(limit)
    )
    return [
        EventRecord(
            id=e.id, event_type=e.event_type, actor_type=e.actor_type, occurred_at=e.occurred_at
        )
        for e in events
    ]
