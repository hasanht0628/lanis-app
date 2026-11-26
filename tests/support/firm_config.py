"""Load the firm's configuration into a test database: rules, workflow definitions, templates.

Same order as `make setup`: workflow definitions are validated against the rules in force, and
intake needs the definitions (what an intake hold blocks is defined there). Templates are loaded
approved by the seeded synthetic attorney (the database requires an attorney approver).
"""

from __future__ import annotations

from app.db.session import Database
from app.documents.library import read_library
from app.documents.repository import require_attorney, sync_document_templates
from app.lifecycle.repository import read_definition_files, sync_workflow_definitions
from app.rules.repository import read_rule_file, sync_rules
from tests.support.intake_fixtures import RULES_FILE

SEEDED_ATTORNEY = "attorney@example.com"


async def load_firm_config(db: Database, *, source: str = "test") -> None:
    async with db.session() as session:
        await sync_rules(session, read_rule_file(RULES_FILE), source=source)
        await session.commit()
    async with db.session() as session:
        await sync_workflow_definitions(session, read_definition_files())
        await session.commit()
    async with db.session() as session:
        attorney = await require_attorney(session, SEEDED_ATTORNEY)
        await sync_document_templates(session, read_library(), approved_by_user_id=attorney)
        await session.commit()
