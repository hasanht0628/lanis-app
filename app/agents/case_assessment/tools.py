"""Read-only tools of the Case Assessment Agent.

Access boundary: no tool takes a case id. Every tool reads ONLY `ctx.deps.case_id`, the case the
agent was assigned - the model cannot ask for another case, run SQL, or write anything.
In a Temporal workflow each tool call runs as an activity (PydanticAI TemporalDurability), so it
uses the worker process's database (`set_tool_database`, called at worker / script start).
Toolset ids are part of Temporal activity names: never rename one once deployed. Agents that read a
case the same way get their own toolset (same functions, own id) via `case_read_toolset`.
"""

from __future__ import annotations

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from app.agents.case_assessment import context
from app.agents.case_assessment.contracts import (
    AccountRecord,
    AssessmentDeps,
    CaseRecord,
    ClientRecord,
    ComplianceCheckRecord,
    ConsumerRecord,
    DocumentRecord,
    EventRecord,
    HoldRecord,
)
from app.core.errors import ConfigurationError
from app.db.session import Database

_database: Database | None = None


def set_tool_database(db: Database | None) -> None:
    global _database
    _database = db


def _db() -> Database:
    if _database is None:
        raise ConfigurationError("Agent tools have no database (call set_tool_database)")
    return _database


async def get_case(ctx: RunContext[AssessmentDeps]) -> CaseRecord:
    """The case: number, lifecycle stage, status, opened/closed dates."""
    async with _db().session() as session:
        return await context.load_case(session, ctx.deps.case_id)


async def get_client(ctx: RunContext[AssessmentDeps]) -> ClientRecord:
    """The placing client (creditor / debt buyer) of the case."""
    async with _db().session() as session:
        return await context.load_client(session, ctx.deps.case_id)


async def get_account(ctx: RunContext[AssessmentDeps]) -> AccountRecord:
    """The account: product, creditor, charge-off date, balances, data-quality status."""
    async with _db().session() as session:
        return await context.load_account(session, ctx.deps.case_id)


async def get_consumer(ctx: RunContext[AssessmentDeps]) -> ConsumerRecord:
    """The consumer: name, date of birth, whether an SSN is on file, contact-detail counts."""
    async with _db().session() as session:
        return await context.load_consumer(session, ctx.deps.case_id)


async def get_case_holds(ctx: RunContext[AssessmentDeps]) -> list[HoldRecord]:
    """Holds on the case (active or resolved) and the capabilities they restrict."""
    async with _db().session() as session:
        return await context.load_holds(session, ctx.deps.case_id)


async def get_documents(ctx: RunContext[AssessmentDeps]) -> list[DocumentRecord]:
    """Documents on file for the case."""
    async with _db().session() as session:
        return await context.load_documents(session, ctx.deps.case_id)


async def get_compliance_checks(ctx: RunContext[AssessmentDeps]) -> list[ComplianceCheckRecord]:
    """Compliance checks requested or completed for the case."""
    async with _db().session() as session:
        return await context.load_compliance_checks(session, ctx.deps.case_id)


async def get_case_events(ctx: RunContext[AssessmentDeps], limit: int = 20) -> list[EventRecord]:
    """The case's history, most recent first (event type and time). `limit` max 50."""
    async with _db().session() as session:
        return await context.load_events(session, ctx.deps.case_id, max(1, min(limit, 50)))


READ_TOOLS = (
    get_case,
    get_client,
    get_account,
    get_consumer,
    get_case_holds,
    get_documents,
    get_compliance_checks,
    get_case_events,
)


def case_read_toolset(toolset_id: str) -> FunctionToolset[AssessmentDeps]:
    """The read-only case tools under their own toolset id (one per agent)."""
    return FunctionToolset(list(READ_TOOLS), id=toolset_id)


case_read_tools = case_read_toolset("case_read_tools")
