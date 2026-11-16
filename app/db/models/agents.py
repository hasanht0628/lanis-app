"""Module 2 - Agents, SOPs, policy rules, workflow definitions and the outbox (10 tables).

Mirrors docs/ai_law_firm_v1_2_complete_schema.sql. Detailed traces live in Temporal/Langfuse,
not here: agent_executions is a lightweight business index of runs.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import CheckConstraint, Computed, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models._columns import (
    CreatedAt,
    JsonArray,
    JsonObject,
    TextArray,
    TimestampNow,
    UpdatedAt,
    UuidArray,
    UuidPk,
    default,
    fk,
    one_of,
)

# Must match the embedding model. Changing it needs a migration AND re-embedding every chunk
# (schema_decisions_v1_2.md #4).
EMBEDDING_DIMENSIONS = 1536

# Scope rule shared by tasks and executions: exactly one of case / intake record / inbound item.
_EXACTLY_ONE_SCOPE = "num_nonnulls(case_id, intake_record_id, ingestion_item_id) = 1"


class AgentDefinition(Base):
    __tablename__ = "agent_definitions"
    __table_args__ = (
        CheckConstraint("version > 0", name="agent_definitions_version_check"),
        UniqueConstraint("stable_name", "version"),
    )

    id: Mapped[UuidPk]
    stable_name: Mapped[str]
    version: Mapped[int]
    role_description: Mapped[str | None]
    system_prompt: Mapped[str]
    model_config: Mapped[JsonObject]
    allowed_capabilities: Mapped[TextArray]
    active: Mapped[bool] = mapped_column(server_default=default(False))
    created_at: Mapped[CreatedAt]


class AgentPlan(Base):
    __tablename__ = "agent_plans"

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID] = mapped_column(fk("cases.id", "fk_agent_plans_case_id"))
    goal: Mapped[str]
    plan: Mapped[JsonObject]
    version: Mapped[int] = mapped_column(server_default=default(1))
    status: Mapped[str] = mapped_column(server_default=default("draft"))
    # use_alter: agent_plans -> agent_executions -> agent_tasks -> agent_plans is a cycle.
    created_by_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_executions.id", "fk_agent_plans_created_by_execution_id", use_alter=True)
    )
    rationale_summary: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class AgentTask(Base):
    __tablename__ = "agent_tasks"
    __table_args__ = (
        one_of(
            "status",
            ("pending", "running", "waiting", "blocked", "completed", "failed", "cancelled"),
            name="agent_tasks_status_check",
        ),
        CheckConstraint(_EXACTLY_ONE_SCOPE, name="agent_tasks_check"),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID | None] = mapped_column(fk("cases.id", "fk_agent_tasks_case_id"))
    intake_record_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("intake_records.id", "fk_agent_tasks_intake_record_id")
    )
    ingestion_item_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("ingestion_items.id", "fk_agent_tasks_ingestion_item_id")
    )
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_plans.id", "fk_agent_tasks_plan_id")
    )
    parent_task_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_tasks.id", "fk_agent_tasks_parent_task_id")
    )
    title: Mapped[str]
    instructions: Mapped[str | None]
    assigned_agent_definition_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_definitions.id", "fk_agent_tasks_assigned_agent_definition")
    )
    assigned_user_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("users.id", "fk_agent_tasks_assigned_user")
    )
    status: Mapped[str] = mapped_column(server_default=default("pending"))
    priority: Mapped[int] = mapped_column(server_default=default(0))
    input_refs: Mapped[JsonObject]
    result_refs: Mapped[JsonObject]
    # Not FK-enforceable (array); validated in the service layer (decision #10).
    dependency_ids: Mapped[UuidArray]
    due_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    completed_at: Mapped[datetime | None]


class AgentMemory(Base):
    __tablename__ = "agent_memories"

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID | None] = mapped_column(fk("cases.id", "fk_agent_memories_case_id"))
    created_by_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_executions.id", "fk_agent_memories_created_by_execution_id")
    )
    memory_type: Mapped[str]
    content: Mapped[str]
    structured_data: Mapped[JsonObject]
    evidence_refs: Mapped[JsonArray]
    verification_status: Mapped[str] = mapped_column(server_default=default("unverified"))
    active: Mapped[bool] = mapped_column(server_default=default(True))
    expires_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]


class AgentExecution(Base):
    __tablename__ = "agent_executions"
    __table_args__ = (
        one_of(
            "status",
            ("queued", "running", "waiting", "completed", "failed", "cancelled"),
            name="agent_executions_status_check",
        ),
        CheckConstraint(_EXACTLY_ONE_SCOPE, name="agent_executions_check"),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID | None] = mapped_column(fk("cases.id", "fk_agent_executions_case_id"))
    intake_record_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("intake_records.id", "fk_agent_executions_intake_record_id")
    )
    ingestion_item_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("ingestion_items.id", "fk_agent_executions_ingestion_item_id")
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_tasks.id", "fk_agent_executions_task_id")
    )
    agent_definition_id: Mapped[uuid.UUID] = mapped_column(
        fk("agent_definitions.id", "fk_agent_executions_agent_definition")
    )
    parent_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("agent_executions.id", "fk_agent_executions_parent_execution_id")
    )
    status: Mapped[str] = mapped_column(server_default=default("queued"))
    temporal_workflow_id: Mapped[str | None]
    temporal_run_id: Mapped[str | None]
    langfuse_trace_id: Mapped[str | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]


# ---------------------------------------------------------------- SOP / RAG


class SopDocument(Base):
    __tablename__ = "sop_documents"
    __table_args__ = (
        CheckConstraint("version > 0", name="sop_documents_version_check"),
        one_of("status", ("draft", "approved", "retired"), name="sop_documents_status_check"),
        UniqueConstraint("logical_document_key", "version"),
        CheckConstraint(
            "effective_until IS NULL OR effective_from IS NULL OR effective_until > effective_from",
            name="sop_documents_check",
        ),
    )

    id: Mapped[UuidPk]
    logical_document_key: Mapped[str]
    version: Mapped[int]
    title: Mapped[str]
    source_system: Mapped[str] = mapped_column(server_default=default("google_drive"))
    source_file_id: Mapped[str | None]
    file_sha256: Mapped[str]
    storage_key: Mapped[str]
    category: Mapped[str | None]
    applicability: Mapped[JsonObject]
    status: Mapped[str] = mapped_column(server_default=default("draft"))
    effective_from: Mapped[datetime | None]
    effective_until: Mapped[datetime | None]
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("users.id", "fk_sop_documents_approved_by")
    )
    indexed_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]


class SopChunk(Base):
    __tablename__ = "sop_chunks"
    __table_args__ = (UniqueConstraint("sop_document_id", "chunk_index"),)

    id: Mapped[UuidPk]
    sop_document_id: Mapped[uuid.UUID] = mapped_column(
        fk("sop_documents.id", "fk_sop_chunks_sop_document_id")
    )
    chunk_index: Mapped[int]
    page_start: Mapped[int | None]
    page_end: Mapped[int | None]
    section_title: Mapped[str | None]
    content: Mapped[str]
    embedding: Mapped[list[float] | None] = mapped_column(VECTOR(EMBEDDING_DIMENSIONS))
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', content)", persisted=True)
    )
    metadata_: Mapped[JsonObject] = mapped_column("metadata")


class PolicyRule(Base):
    """Deterministic, versioned rules. Never invented: seeded empty, filled from approved SOPs."""

    __tablename__ = "policy_rules"
    __table_args__ = (
        CheckConstraint("version > 0", name="policy_rules_version_check"),
        one_of(
            "enforcement_type",
            ("deny", "require_approval", "require_evidence", "deadline_check"),
            name="policy_rules_enforcement_type_check",
        ),
        one_of(
            "conflict_resolution",
            ("escalate", "deny"),
            name="policy_rules_conflict_resolution_check",
        ),
        one_of("status", ("draft", "approved", "retired"), name="policy_rules_status_check"),
        UniqueConstraint("rule_key", "version"),
    )

    id: Mapped[UuidPk]
    rule_key: Mapped[str]
    version: Mapped[int]
    description: Mapped[str]
    capability: Mapped[str]
    enforcement_type: Mapped[str]
    parameters: Mapped[JsonObject]
    jurisdiction: Mapped[str | None]
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("clients.id", "fk_policy_rules_client_id")
    )
    scope_priority: Mapped[int] = mapped_column(server_default=default(0))
    conflict_resolution: Mapped[str] = mapped_column(server_default=default("escalate"))
    source_sop_document_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("sop_documents.id", "fk_policy_rules_source_sop_document_id")
    )
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("users.id", "fk_policy_rules_approved_by")
    )
    status: Mapped[str] = mapped_column(server_default=default("draft"))
    effective_from: Mapped[datetime | None]
    effective_until: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]


class WorkflowDefinition(Base):
    """Versioned case-lifecycle definition (revision 6, decision #38). Authored in
    workflow_definitions/*.yaml and loaded with `make load-workflows`; never edited in place."""

    __tablename__ = "workflow_definitions"
    __table_args__ = (
        CheckConstraint("version > 0", name="workflow_definitions_version_check"),
        one_of(
            "status", ("draft", "approved", "retired"), name="workflow_definitions_status_check"
        ),
        UniqueConstraint("workflow_key", "version"),
        CheckConstraint(
            "effective_until IS NULL OR effective_from IS NULL OR effective_until > effective_from",
            name="workflow_definitions_check",
        ),
    )

    id: Mapped[UuidPk]
    workflow_key: Mapped[str]
    version: Mapped[int]
    title: Mapped[str]
    description: Mapped[str | None]
    definition: Mapped[JsonObject]
    definition_sha256: Mapped[str]
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("clients.id", "fk_workflow_definitions_client_id")
    )
    status: Mapped[str] = mapped_column(server_default=default("draft"))
    effective_from: Mapped[datetime | None]
    effective_until: Mapped[datetime | None]
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("users.id", "fk_workflow_definitions_approved_by")
    )
    created_at: Mapped[CreatedAt]


# ---------------------------------------------------------------- transactional outbox


class EventOutbox(Base):
    """Written in the same transaction as the business change; a worker dispatches it."""

    __tablename__ = "event_outbox"
    __table_args__ = (
        one_of(
            "status",
            ("pending", "processing", "delivered", "dead_letter"),
            name="event_outbox_status_check",
        ),
        CheckConstraint(
            "num_nonnulls(case_id, intake_record_id, ingestion_item_id) <= 1",
            name="event_outbox_check",
        ),
    )

    id: Mapped[UuidPk]
    case_id: Mapped[uuid.UUID | None] = mapped_column(fk("cases.id", "fk_event_outbox_case_id"))
    intake_record_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("intake_records.id", "fk_event_outbox_intake_record_id")
    )
    ingestion_item_id: Mapped[uuid.UUID | None] = mapped_column(
        fk("ingestion_items.id", "fk_event_outbox_ingestion_item_id")
    )
    event_type: Mapped[str]
    event_payload: Mapped[JsonObject]
    dedupe_key: Mapped[str] = mapped_column(unique=True)
    correlation_id: Mapped[uuid.UUID | None]  # plain UUID, no target (decision #5)
    status: Mapped[str] = mapped_column(server_default=default("pending"))
    next_attempt_at: Mapped[TimestampNow]
    attempt_count: Mapped[int] = mapped_column(server_default=default(0))
    locked_at: Mapped[datetime | None]
    last_error: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    delivered_at: Mapped[datetime | None]


# ---------------------------------------------------------------- indexes (canonical names)

Index(
    "idx_tasks_ready",
    AgentTask.status,
    AgentTask.priority.desc(),
    AgentTask.created_at,
    postgresql_where=text("status IN ('pending','waiting')"),
)
Index("idx_exec_status", AgentExecution.status, AgentExecution.created_at)
Index(
    "idx_workflow_definitions_in_force",
    WorkflowDefinition.workflow_key,
    postgresql_where=text("status = 'approved'"),
)
Index("idx_sop_fts", SopChunk.search_vector, postgresql_using="gin")
Index(
    "idx_sop_vector",
    SopChunk.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)
Index(
    "idx_outbox_ready",
    EventOutbox.status,
    EventOutbox.next_attempt_at,
    postgresql_where=text("status IN ('pending','processing')"),
)
