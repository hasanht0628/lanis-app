"""Module 4 - Litigation, financial operations, integrations and audit (9 tables).

Mirrors docs/ai_law_firm_v1_2_complete_schema.sql.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, Index, Numeric, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models._columns import (
    CreatedAt,
    Currency,
    JsonObject,
    Money,
    TimestampNow,
    UpdatedAt,
    UuidPk,
    default,
    fk,
    one_of,
)

# ---------------------------------------------------------------- court operations


class Lawsuit(Base):
    __tablename__ = "lawsuits"

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_lawsuits_case_id"))
    court_name: Mapped[str | None]
    court_identifier: Mapped[str | None]
    jurisdiction: Mapped[str]
    court_case_number: Mapped[str | None]
    filed_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(server_default=default("preparing"))
    plaintiff_snapshot: Mapped[str | None]
    defendant_snapshot: Mapped[str | None]
    # FK to users; the attorney role itself is enforced in the service layer (decision #8).
    assigned_attorney_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("users.id", "fk_lawsuits_assigned_attorney")
    )
    metadata_: Mapped[JsonObject] = mapped_column("metadata")
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class CourtActivity(Base):
    __tablename__ = "court_activities"
    __table_args__ = (
        CheckConstraint(
            "event_schema_version > 0", name="court_activities_event_schema_version_check"
        ),
    )

    id: Mapped[UuidPk]
    lawsuit_id: Mapped[uuid.UUID] = mapped_column(
        fk("lawsuits.id", "fk_court_activities_lawsuit_id")
    )
    activity_type: Mapped[str]
    description: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default=default("reported"))
    event_at: Mapped[datetime | None]
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("documents.id", "fk_court_activities_document_id")
    )
    external_reference: Mapped[str | None]
    event_schema_version: Mapped[int] = mapped_column(server_default=default(1))
    verification_status: Mapped[str] = mapped_column(server_default=default("unverified"))
    metadata_: Mapped[JsonObject] = mapped_column("metadata")
    actor_type: Mapped[str | None]
    actor_id: Mapped[uuid.UUID | None]
    created_at: Mapped[CreatedAt]


class Judgment(Base):
    __tablename__ = "judgments"

    id: Mapped[UuidPk]
    lawsuit_id: Mapped[uuid.UUID] = mapped_column(fk("lawsuits.id", "fk_judgments_lawsuit_id"))
    judgment_date: Mapped[date]
    amount: Mapped[Money]
    remaining_balance: Mapped[Decimal | None]
    interest_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    status: Mapped[str] = mapped_column(server_default=default("active"))
    expiration_date: Mapped[date | None]
    last_renewal_date: Mapped[date | None]
    evidence_document_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("documents.id", "fk_judgments_evidence_document_id")
    )
    metadata_: Mapped[JsonObject] = mapped_column("metadata")
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


# ---------------------------------------------------------------- financial operations


class AccountTransaction(Base):
    __tablename__ = "account_transactions"

    id: Mapped[UuidPk]
    account_id: Mapped[uuid.UUID] = mapped_column(
        fk("accounts.id", "fk_account_transactions_account_id")
    )
    transaction_type: Mapped[str]
    amount: Mapped[Money]
    currency: Mapped[Currency]
    effective_date: Mapped[date]
    description: Mapped[str | None]
    source: Mapped[str | None]
    source_reference: Mapped[str | None]
    reversal_of_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("account_transactions.id", "fk_account_transactions_reversal_of_transaction_id")
    )
    evidence_storage_key: Mapped[str | None]
    metadata_: Mapped[JsonObject] = mapped_column("metadata")
    posted_at: Mapped[TimestampNow]


class PaymentPlan(Base):
    __tablename__ = "payment_plans"

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_payment_plans_case_id"))
    plan_type: Mapped[str]
    original_balance: Mapped[Decimal | None]
    agreed_amount: Mapped[Decimal | None]
    terms_snapshot: Mapped[JsonObject]
    start_date: Mapped[date | None]
    status: Mapped[str] = mapped_column(server_default=default("proposed"))
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("approvals.id", "fk_payment_plans_approval_id")
    )
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class PaymentRecord(Base):
    __tablename__ = "payment_records"
    __table_args__ = (
        CheckConstraint("amount > 0", name="payment_records_amount_check"),
        one_of(
            "status",
            ("scheduled", "submitted", "processing", "settled", "failed", "returned", "cancelled"),
            name="payment_records_status_check",
        ),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_payment_records_case_id"))
    payment_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("payment_plans.id", "fk_payment_records_payment_plan_id")
    )
    amount: Mapped[Money]
    method: Mapped[str | None]
    provider: Mapped[str | None]
    provider_payment_id: Mapped[str | None]
    scheduled_date: Mapped[date | None]
    status: Mapped[str] = mapped_column(server_default=default("scheduled"))
    settled_at: Mapped[datetime | None]
    account_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("account_transactions.id", "fk_payment_records_account_transaction_id")
    )
    metadata_: Mapped[JsonObject] = mapped_column("metadata")
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


# ---------------------------------------------------------------- integrations & audit


class Integration(Base):
    __tablename__ = "integrations"

    id: Mapped[UuidPk]
    # New in V1.2: NULL = firm-wide integration, otherwise client-specific (decision #6).
    client_id: Mapped[uuid.UUID | None] = mapped_column(fk("clients.id", "fk_integrations_client"))
    integration_type: Mapped[str]
    provider_name: Mapped[str]
    display_name: Mapped[str]
    config: Mapped[JsonObject]
    # A reference to a secret manager entry - never the secret itself.
    credential_secret_ref: Mapped[str | None]
    enabled: Mapped[bool] = mapped_column(server_default=default(True))
    last_success_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class IntegrationOperation(Base):
    __tablename__ = "integration_operations"
    __table_args__ = (
        one_of(
            "status",
            ("pending", "running", "succeeded", "failed", "reconciliation_required"),
            name="integration_operations_status_check",
        ),
        UniqueConstraint("integration_id", "idempotency_key"),
    )

    id: Mapped[UuidPk]
    integration_id: Mapped[uuid.UUID] = mapped_column(
        fk("integrations.id", "fk_integration_operations_integration_id")
    )
    case_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("cases.id", "fk_integration_operations_case_id")
    )
    agent_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_executions.id", "fk_integration_operations_agent_execution_id")
    )
    operation_type: Mapped[str]
    idempotency_key: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=default("pending"))
    request_storage_key: Mapped[str | None]
    response_storage_key: Mapped[str | None]
    external_operation_id: Mapped[str | None]
    attempts: Mapped[int] = mapped_column(server_default=default(0))
    error_code: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    completed_at: Mapped[datetime | None]


class AuditEvent(Base):
    """Append-only (UPDATE/DELETE/TRUNCATE rejected by trigger). Never store raw PII snapshots."""

    __tablename__ = "audit_events"

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID | None] = mapped_column(fk("cases.id", "fk_audit_events_case_id"))
    actor_type: Mapped[str]
    actor_id: Mapped[uuid.UUID | None]
    action: Mapped[str]
    entity_type: Mapped[str]
    entity_id: Mapped[uuid.UUID | None]
    before_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    correlation_id: Mapped[uuid.UUID | None]
    metadata_: Mapped[JsonObject] = mapped_column("metadata")
    occurred_at: Mapped[TimestampNow]


# ---------------------------------------------------------------- indexes (canonical names)

Index("idx_court_by_lawsuit", CourtActivity.lawsuit_id, CourtActivity.event_at.desc())
Index(
    "idx_account_tx_date", AccountTransaction.account_id, AccountTransaction.effective_date.desc()
)
Index(
    "uq_payment_provider_ref",
    PaymentRecord.provider,
    PaymentRecord.provider_payment_id,
    unique=True,
    postgresql_where=text("provider IS NOT NULL AND provider_payment_id IS NOT NULL"),
)
Index("idx_payment_provider", PaymentRecord.provider, PaymentRecord.provider_payment_id)
Index("idx_audit_case", AuditEvent.case_id, AuditEvent.occurred_at.desc())
Index(
    "idx_ops_pending",
    IntegrationOperation.status,
    IntegrationOperation.created_at,
    postgresql_where=text("status IN ('pending','reconciliation_required')"),
)
