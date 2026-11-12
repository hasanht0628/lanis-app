"""Module 3 - Documents, communications and the universal inbox (5 tables).

`integrations` appears on the Module 3 diagram too, but is defined with Module 4
(litigation.py) where V1.2 adds its client_id. Mirrors docs/ai_law_firm_v1_2_complete_schema.sql.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models._columns import (
    CreatedAt,
    JsonArray,
    JsonObject,
    TimestampNow,
    UuidArray,
    UuidPk,
    default,
    fk,
    one_of,
)


class Document(Base):
    """One row per immutable document version.

    Family rule (decision #22): version 1 is the root and its document_family_id is its own id;
    later versions point at that root. Create a root with `Document.new_root(...)`.
    """

    __tablename__ = "documents"
    __table_args__ = (
        one_of(
            "status",
            ("draft", "review", "approved", "final", "archived"),
            name="documents_status_check",
        ),
        UniqueConstraint("document_family_id", "version"),
        CheckConstraint("version > 0", name="documents_version_positive_check"),
        CheckConstraint(
            "(version = 1) = (document_family_id = id)", name="documents_family_root_check"
        ),
        UniqueConstraint("id", "document_family_id", name="uq_documents_id_family"),
        # (family, family) -> (id, family): the referenced row must be a self-rooted version 1.
        ForeignKeyConstraint(
            ["document_family_id", "document_family_id"],
            ["documents.id", "documents.document_family_id"],
            name="fk_documents_family_root",
        ),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID | None] = mapped_column(fk("cases.id", "fk_documents_case_id"))
    document_family_id: Mapped[uuid.UUID]
    version: Mapped[int] = mapped_column(server_default=default(1))
    document_type: Mapped[str]
    title: Mapped[str]
    source_type: Mapped[str | None]
    storage_key: Mapped[str]
    sha256: Mapped[str]
    mime_type: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=default("draft"))
    created_by_actor_type: Mapped[str | None]
    created_by_actor_id: Mapped[uuid.UUID | None]
    created_at: Mapped[CreatedAt]

    @classmethod
    def new_root(cls, **fields: object) -> Document:
        """Version 1 of a new family: id and document_family_id are the same UUID."""
        root_id = uuid.uuid4()
        return cls(id=root_id, document_family_id=root_id, version=1, **fields)


class Communication(Base):
    __tablename__ = "communications"
    __table_args__ = (
        one_of("direction", ("inbound", "outbound"), name="communications_direction_check"),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID | None] = mapped_column(fk("cases.id", "fk_communications_case_id"))
    ingestion_item_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("ingestion_items.id", "fk_communications_ingestion_item_id")
    )
    channel: Mapped[str]
    direction: Mapped[str]
    subject: Mapped[str | None]
    content_storage_key: Mapped[str | None]
    body_excerpt: Mapped[str | None]
    sender_snapshot: Mapped[JsonObject]
    recipients_snapshot: Mapped[JsonArray]
    # Not FK-enforceable (array); validated in the service layer (decision #10).
    attachment_document_ids: Mapped[UuidArray]
    status: Mapped[str] = mapped_column(server_default=default("draft"))
    created_by_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_executions.id", "fk_communications_created_by_execution_id")
    )
    occurred_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]


class CommunicationDelivery(Base):
    __tablename__ = "communication_deliveries"
    __table_args__ = (
        UniqueConstraint("idempotency_key", "attempt_number"),
        CheckConstraint("attempt_number > 0", name="communication_deliveries_attempt_number_check"),
    )

    id: Mapped[UuidPk]
    communication_id: Mapped[uuid.UUID] = mapped_column(
        fk("communications.id", "fk_communication_deliveries_communication_id")
    )
    recipient_snapshot: Mapped[JsonObject]
    integration_operation_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("integration_operations.id", "fk_communication_deliveries_integration_operation_id")
    )
    provider: Mapped[str | None]
    provider_job_id: Mapped[str | None]
    idempotency_key: Mapped[str]
    attempt_number: Mapped[int] = mapped_column(server_default=default(1))
    status: Mapped[str] = mapped_column(server_default=default("queued"))
    evidence_storage_key: Mapped[str | None]
    submitted_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]


class IngestionSource(Base):
    __tablename__ = "ingestion_sources"
    __table_args__ = (
        one_of(
            "source_type",
            ("email", "scanned_mail", "court_site", "creditor_portal", "api", "other"),
            name="ingestion_sources_source_type_check",
        ),
    )

    id: Mapped[UuidPk]
    source_type: Mapped[str]
    display_name: Mapped[str]
    integration_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("integrations.id", "fk_ingestion_sources_integration_id")
    )
    config: Mapped[JsonObject]
    enabled: Mapped[bool] = mapped_column(server_default=default(True))
    cursor_ref: Mapped[str | None]
    last_synced_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]


class IngestionItem(Base):
    __tablename__ = "ingestion_items"
    __table_args__ = (UniqueConstraint("source_id", "external_id"),)

    id: Mapped[UuidPk]
    source_id: Mapped[uuid.UUID] = mapped_column(
        fk("ingestion_sources.id", "fk_ingestion_items_source_id")
    )
    external_id: Mapped[str | None]
    content_type: Mapped[str]
    raw_storage_key: Mapped[str]
    sha256: Mapped[str]
    captured_at: Mapped[TimestampNow]
    received_at: Mapped[datetime | None]
    physical_received_at: Mapped[datetime | None]
    matched_case_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("cases.id", "fk_ingestion_items_matched_case_id")
    )
    candidate_matches: Mapped[JsonArray]
    match_status: Mapped[str] = mapped_column(server_default=default("unmatched"))
    classification: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default=default("received"))
    metadata_: Mapped[JsonObject] = mapped_column("metadata")


# ---------------------------------------------------------------- indexes (canonical names)

Index(
    "uq_delivery_provider_job",
    CommunicationDelivery.provider,
    CommunicationDelivery.provider_job_id,
    unique=True,
    postgresql_where=text("provider IS NOT NULL AND provider_job_id IS NOT NULL"),
)
Index("idx_ingest_queue", IngestionItem.status, IngestionItem.captured_at)
