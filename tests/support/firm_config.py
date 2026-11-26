"""Load the firm's configuration into a test database: rules, then workflow definitions.

Same order as `make setup`: workflow definitions are validated against the rules in force, and
intake needs the definitions (what an intake hold blocks is defined there).
"""

from __future__ import annotations

from app.db.session import Database
from app.lifecycle.repository import read_definition_files, sync_workflow_definitions
from app.rules.repository import read_rule_file, sync_rules
from tests.support.intake_fixtures import RULES_FILE


async def load_firm_config(db: Database, *, source: str = "test") -> None:
    async with db.session() as session:
        await sync_rules(session, read_rule_file(RULES_FILE), source=source)
        await session.commit()
    async with db.session() as session:
        await sync_workflow_definitions(session, read_definition_files())
        await session.commit()
