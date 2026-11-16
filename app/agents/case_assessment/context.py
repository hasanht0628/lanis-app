"""Builds the CaseContext for one case (read-only).

Data minimisation happens HERE, deterministically: the SSN column is never selected, and account
numbers and contact details are reduced to presence flags / counts. The date of birth is sent.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.case_assessment.contracts import (
    AccountRecord,
    CaseContext,
    CaseRecord,
    ClientRecord,
    ComplianceCheckRecord,
    ConsumerRecord,
    DocumentRecord,
    HoldRecord,
)
from app.core.errors import NotFoundError
from app.db.models import Account, Case, CaseHold, Client, ComplianceCheck, Consumer, Document


def _count(contact_data: dict[str, Any], key: str) -> int:
    value = contact_data.get(key)
    return len(value) if isinstance(value, list) else 0


def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


async def load_case_context(session: AsyncSession, case_id: UUID) -> CaseContext:
    case = await session.get(Case, case_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} not found")
    account = await session.get(Account, case.account_id)
    client = await session.get(Client, case.client_id)
    if account is None or client is None:  # FKs make this impossible; guard anyway
        raise NotFoundError(f"Case {case_id} is missing its account or client")

    # Select consumer columns explicitly: encrypted_ssn is checked for presence, never loaded.
    consumer_row = (
        await session.execute(
            select(
                Consumer.id,
                Consumer.legal_name,
                Consumer.dob,
                Consumer.encrypted_ssn.is_not(None).label("ssn_on_file"),
                Consumer.contact_data,
                Consumer.identity_review_status,
            ).where(Consumer.id == account.consumer_id)
        )
    ).one()

    documents = (
        await session.scalars(
            select(Document).where(Document.case_id == case_id).order_by(Document.created_at)
        )
    ).all()
    holds = (
        await session.scalars(
            select(CaseHold).where(CaseHold.case_id == case_id).order_by(CaseHold.opened_at)
        )
    ).all()
    checks = (
        await session.scalars(
            select(ComplianceCheck)
            .where(ComplianceCheck.case_id == case_id)
            .order_by(ComplianceCheck.requested_at)
        )
    ).all()

    return CaseContext(
        case=CaseRecord(
            id=case.id,
            case_number=case.case_number,
            lifecycle_stage=case.lifecycle_stage,
            status=case.status,
            opened_at=case.opened_at,
            closed_at=case.closed_at,
            closure_reason=case.closure_reason,
        ),
        client=ClientRecord(id=client.id, name=client.name, client_type=client.client_type),
        consumer=ConsumerRecord(
            id=consumer_row.id,
            legal_name=consumer_row.legal_name,
            date_of_birth=consumer_row.dob,
            ssn_on_file=consumer_row.ssn_on_file,
            email_count=_count(consumer_row.contact_data, "emails"),
            phone_count=_count(consumer_row.contact_data, "phones"),
            address_count=_count(consumer_row.contact_data, "addresses"),
            identity_review_status=consumer_row.identity_review_status,
        ),
        account=AccountRecord(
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
        ),
        documents=[
            DocumentRecord(
                id=d.id,
                document_type=d.document_type,
                title=d.title,
                version=d.version,
                status=d.status,
            )
            for d in documents
        ],
        holds=[
            HoldRecord(id=h.id, hold_type=h.hold_type, status=h.status, reason=h.reason)
            for h in holds
        ],
        compliance_checks=[
            ComplianceCheckRecord(
                id=c.id,
                check_type=c.check_type,
                status=c.status,
                result=c.result,
                completed_at=c.completed_at,
            )
            for c in checks
        ],
    )
