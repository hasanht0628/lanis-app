"""Load the firm's configuration into a test database: rules, workflow definitions, templates.

Same order as `make setup`: workflow definitions are validated against the rules in force, and
intake needs the definitions (what an intake hold blocks is defined there). The lifecycle's
document steps need the template package (approved by the seeded synthetic attorney).
"""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import User
from app.db.session import Database
from app.documents.library import read_library
from app.documents.repository import sync_document_templates
from app.lifecycle.repository import read_definition_files, sync_workflow_definitions
from app.rules.repository import read_rule_files, sync_rules
from tests.support.intake_fixtures import RULES_DIR

ATTORNEY_EMAIL = "attorney@example.com"


async def load_firm_config(db: Database, *, source: str = "test", templates: bool = True) -> None:
    async with db.session() as session:
        await sync_rules(session, read_rule_files(RULES_DIR), source=source, retire_missing=True)
        await session.commit()
    async with db.session() as session:
        await sync_workflow_definitions(session, read_definition_files())
        await session.commit()
    if templates:
        async with db.session() as session:
            attorney = await session.scalar(select(User.id).where(User.email == ATTORNEY_EMAIL))
            assert attorney is not None, "seed first: the templates are approved by the attorney"
            await sync_document_templates(session, read_library(), approved_by_user_id=attorney)
            await session.commit()
