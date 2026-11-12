"""Module 1 - Core operations: clients, users, intake, cases, compliance, approvals (12 tables).

Mirrors docs/ai_law_firm_v1_2_complete_schema.sql. Do not edit one without the other: the
schema-equivalence test compares the migrated database with the canonical SQL.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models._columns import (
    CreatedAt,
    Currency,
    JsonArray,
    JsonObject,
    TextArray,
    TimestampNow,
    UpdatedAt,
    UuidPk,
    default,
    fk,
    one_of,
)


class UserRole(StrEnum):
    """The only values allowed in users.roles (enforced by valid_user_roles_v12())."""

    FIRM_ADMIN = "firm_admin"
    ATTORNEY = "attorney"
    REVIEWER = "reviewer"
    OPERATOR = "operator"
    CLIENT_VIEWER = "client_viewer"


# ---------------------------------------------------------------- organizations & access


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[UuidPk]
    name: Mapped[str]
    client_type: Mapped[str] = mapped_column(server_default=default("other"))
    external_client_code: Mapped[str | None] = mapped_column(unique=True)
    config: Mapped[JsonObject]
    intake_config: Mapped[JsonObject]
    created_at: Mapped[CreatedAt]


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        one_of("status", ("active", "disabled"), name="users_status_check"),
        CheckConstraint("valid_user_roles_v12(roles)", name="users_roles_valid_check"),
        CheckConstraint(
            "status <> 'active' OR roles <> '[]'::jsonb", name="users_active_has_role_check"
        ),
    )

    id: Mapped[UuidPk]
    email: Mapped[str] = mapped_column(unique=True)
    display_name: Mapped[str]
    identity_provider_subject: Mapped[str | None] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(server_default=default("active"))
    roles: Mapped[list[Any]] = mapped_column(server_default=text("'[\"operator\"]'::jsonb"))
    created_at: Mapped[CreatedAt]


# ---------------------------------------------------------------- intake & case core


class Consumer(Base):
    __tablename__ = "consumers"

    id: Mapped[UuidPk]
    legal_name: Mapped[str]
    dob: Mapped[date | None]
    encrypted_ssn: Mapped[bytes | None]
    contact_data: Mapped[JsonObject]
    identity_review_status: Mapped[str] = mapped_column(server_default=default("unverified"))
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint(
            "opening_balance IS NULL OR opening_balance >= 0",
            name="accounts_opening_balance_check",
        ),
        # Target of cases' (account_id, client_id) consistency key.
        UniqueConstraint("id", "client_id", name="uq_accounts_id_client"),
    )

    id: Mapped[UuidPk]
    client_id: Mapped[uuid.UUID] = mapped_column(fk("clients.id", "fk_accounts_client_id"))
    consumer_id: Mapped[uuid.UUID] = mapped_column(fk("consumers.id", "fk_accounts_consumer_id"))
    external_account_id: Mapped[str | None]
    original_ygc_case_id: Mapped[str | None]
    product_code: Mapped[str | None]
    creditor_name: Mapped[str | None]
    charge_off_date: Mapped[date | None]
    opening_balance: Mapped[Decimal | None]
    currency: Mapped[Currency]
    current_balance: Mapped[Decimal | None]
    balance_verified_at: Mapped[datetime | None]
    data_quality_status: Mapped[str] = mapped_column(server_default=default("pending"))
    extra_data: Mapped[JsonObject]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class Case(Base):
    __tablename__ = "cases"
    __table_args__ = (
        one_of(
            "status", ("intake_review", "active", "paused", "closed"), name="cases_status_check"
        ),
        CheckConstraint("(status = 'closed') = (closed_at IS NOT NULL)", name="cases_check"),
        # A case's client must be the client that owns its account.
        ForeignKeyConstraint(
            ["account_id", "client_id"],
            ["accounts.id", "accounts.client_id"],
            name="fk_cases_account_client_consistency",
        ),
    )

    id: Mapped[UuidPk]
    client_id: Mapped[uuid.UUID] = mapped_column(fk("clients.id", "fk_cases_client_id"))
    account_id: Mapped[uuid.UUID] = mapped_column(unique=True)  # V1: one case per account
    case_number: Mapped[str] = mapped_column(unique=True)
    lifecycle_stage: Mapped[str] = mapped_column(server_default=default("intake"))
    status: Mapped[str] = mapped_column(server_default=default("intake_review"))
    opened_at: Mapped[TimestampNow]
    closed_at: Mapped[datetime | None]
    closure_reason: Mapped[str | None]
    summary: Mapped[JsonObject]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class IntakeBatch(Base):
    __tablename__ = "intake_batches"

    id: Mapped[UuidPk]
    client_id: Mapped[uuid.UUID] = mapped_column(fk("clients.id", "fk_intake_batches_client_id"))
    original_filename: Mapped[str]
    storage_key: Mapped[str]
    sha256: Mapped[str]
    layout_version: Mapped[str | None]
    mapping_snapshot: Mapped[JsonObject]
    mapping_sha256: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default=default("received"))
    totals: Mapped[JsonObject]
    received_at: Mapped[TimestampNow]
    completed_at: Mapped[datetime | None]


class IntakeRecord(Base):
    __tablename__ = "intake_records"
    __table_args__ = (
        CheckConstraint("line_number > 0", name="intake_records_line_number_check"),
        UniqueConstraint("batch_id", "line_number"),
    )

    id: Mapped[UuidPk]
    batch_id: Mapped[uuid.UUID] = mapped_column(
        fk("intake_batches.id", "fk_intake_records_batch_id")
    )
    line_number: Mapped[int]
    record_type: Mapped[str]
    external_case_id_raw: Mapped[str | None]
    normalized_external_case_id: Mapped[str | None]
    parsed_data: Mapped[JsonObject]
    validation_issues: Mapped[JsonArray]
    matched_case_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("cases.id", "fk_intake_records_matched_case_id")
    )
    status: Mapped[str] = mapped_column(server_default=default("unprocessed"))
    created_at: Mapped[CreatedAt]


class CaseEvent(Base):
    """Append-only (UPDATE/DELETE/TRUNCATE rejected by trigger). Correct by adding events."""

    __tablename__ = "case_events"
    __table_args__ = (
        one_of(
            "actor_type",
            ("human", "agent", "system", "vendor"),
            name="case_events_actor_type_check",
        ),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_case_events_case_id"))
    event_type: Mapped[str]
    event_schema_version: Mapped[int] = mapped_column(server_default=default(1))
    actor_type: Mapped[str]
    actor_id: Mapped[uuid.UUID | None]
    payload: Mapped[JsonObject]
    source_reference: Mapped[str | None]
    correlation_id: Mapped[uuid.UUID | None]
    occurred_at: Mapped[TimestampNow]
    recorded_at: Mapped[TimestampNow]


# ---------------------------------------------------------------- compliance & authorization


class ComplianceCheck(Base):
    __tablename__ = "compliance_checks"
    __table_args__ = (
        one_of(
            "status",
            ("requested", "processing", "completed", "failed", "inconclusive"),
            name="compliance_checks_status_check",
        ),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_compliance_checks_case_id"))
    check_type: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=default("requested"))
    result: Mapped[str | None]
    vendor_name: Mapped[str | None]
    integration_operation_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("integration_operations.id", "fk_compliance_checks_integration_operation_id")
    )
    evidence_document_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("documents.id", "fk_compliance_checks_evidence_document_id")
    )
    raw_response_key: Mapped[str | None]
    requested_at: Mapped[TimestampNow]
    completed_at: Mapped[datetime | None]
    valid_until: Mapped[datetime | None]
    metadata_: Mapped[JsonObject] = mapped_column("metadata")


class CaseHold(Base):
    __tablename__ = "case_holds"
    __table_args__ = (
        one_of("status", ("active", "resolved"), name="case_holds_status_check"),
        CheckConstraint(
            "(status = 'resolved') = (resolved_at IS NOT NULL)", name="case_holds_check"
        ),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_case_holds_case_id"))
    hold_type: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=default("active"))
    reason: Mapped[str | None]
    restricted_capabilities: Mapped[TextArray]
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("case_events.id", "fk_case_holds_source_event_id")
    )
    opened_at: Mapped[TimestampNow]
    resolved_at: Mapped[datetime | None]
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("users.id", "fk_case_holds_resolved_by_user")
    )
    resolution_evidence_document_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("documents.id", "fk_case_holds_resolution_evidence_document_id")
    )


class Approval(Base):
    """Human authorization. Decisions are validated and locked by validate_approval_v12()."""

    __tablename__ = "approvals"
    __table_args__ = (
        one_of(
            "status",
            ("pending", "approved", "rejected", "changes_requested", "withdrawn"),
            name="approvals_status_check",
        ),
        CheckConstraint(
            "status = 'pending' OR status = 'withdrawn' OR decided_at IS NOT NULL",
            name="approvals_check",
        ),
        CheckConstraint(
            "target_type <> 'document' OR "
            "(target_document_id IS NOT NULL AND target_hash IS NOT NULL)",
            name="approvals_check1",
        ),
        CheckConstraint(
            "target_document_id IS NULL OR target_id = target_document_id",
            name="approvals_check2",
        ),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_approvals_case_id"))
    approval_type: Mapped[str]
    target_type: Mapped[str]
    target_id: Mapped[uuid.UUID]
    target_hash: Mapped[str | None]
    target_document_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("documents.id", "fk_approvals_target_document_id")
    )
    requested_by_agent_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_executions.id", "fk_approvals_requested_by_agent_execution_id")
    )
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("users.id", "fk_approvals_reviewer_user_id")
    )
    status: Mapped[str] = mapped_column(server_default=default("pending"))
    request_summary: Mapped[str | None]
    review_notes: Mapped[str | None]
    requested_at: Mapped[TimestampNow]
    decided_at: Mapped[datetime | None]


class CaseDeadline(Base):
    __tablename__ = "case_deadlines"
    __table_args__ = (
        one_of(
            "status",
            ("open", "completed", "cancelled", "superseded"),
            name="case_deadlines_status_check",
        ),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_case_deadlines_case_id"))
    deadline_type: Mapped[str]
    due_at: Mapped[datetime]
    jurisdiction_timezone: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=default("open"))
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("case_events.id", "fk_case_deadlines_source_event_id")
    )
    approved_rule_ref: Mapped[str | None]
    calculation_inputs: Mapped[JsonObject]
    responsible_user_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("users.id", "fk_case_deadlines_responsible_user")
    )
    completed_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]


# ---------------------------------------------------------------- indexes (canonical names)

Index("idx_cases_status_stage", Case.status, Case.lifecycle_stage)
Index("idx_accounts_consumer", Account.consumer_id)
Index("idx_intake_lookup", IntakeRecord.normalized_external_case_id)
Index("idx_case_events_recent", CaseEvent.case_id, CaseEvent.occurred_at.desc())
Index("idx_holds_active", CaseHold.case_id, postgresql_where=text("status = 'active'"))
Index("idx_deadlines_open", CaseDeadline.due_at, postgresql_where=text("status = 'open'"))
