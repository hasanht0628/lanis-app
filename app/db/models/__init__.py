"""All ORM models - the 35 business tables of the V1.2 single-firm schema.

Source of truth: docs/ai_law_firm_v1_2_complete_schema.sql (+ docs/schema_decisions_v1_2.md).
Importing this package registers every table on Base.metadata (Alembic relies on that).
"""

from app.db.models.agents import (
    AgentDefinition,
    AgentExecution,
    AgentMemory,
    AgentPlan,
    AgentTask,
    EventOutbox,
    PolicyRule,
    SopChunk,
    SopDocument,
)
from app.db.models.communications import (
    Communication,
    CommunicationDelivery,
    Document,
    IngestionItem,
    IngestionSource,
)
from app.db.models.core import (
    Account,
    Approval,
    Case,
    CaseDeadline,
    CaseEvent,
    CaseHold,
    Client,
    ComplianceCheck,
    Consumer,
    IntakeBatch,
    IntakeRecord,
    User,
    UserRole,
)
from app.db.models.litigation import (
    AccountTransaction,
    AuditEvent,
    CourtActivity,
    Integration,
    IntegrationOperation,
    Judgment,
    Lawsuit,
    PaymentPlan,
    PaymentRecord,
)

__all__ = [
    "Account",
    "AccountTransaction",
    "AgentDefinition",
    "AgentExecution",
    "AgentMemory",
    "AgentPlan",
    "AgentTask",
    "Approval",
    "AuditEvent",
    "Case",
    "CaseDeadline",
    "CaseEvent",
    "CaseHold",
    "Client",
    "Communication",
    "CommunicationDelivery",
    "ComplianceCheck",
    "Consumer",
    "CourtActivity",
    "Document",
    "EventOutbox",
    "IngestionItem",
    "IngestionSource",
    "IntakeBatch",
    "IntakeRecord",
    "Integration",
    "IntegrationOperation",
    "Judgment",
    "Lawsuit",
    "PaymentPlan",
    "PaymentRecord",
    "PolicyRule",
    "SopChunk",
    "SopDocument",
    "User",
    "UserRole",
]
