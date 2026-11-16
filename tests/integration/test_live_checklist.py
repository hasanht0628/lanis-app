"""LIVE test: the Pre-demand Checklist Agent on a synthetic case with one real Claude run.

Runs only with `make test-live` (marker `live_llm`), and only if ANTHROPIC_API_KEY is configured.
Uses a fresh scratch database (migrated + seeded), never the dev database. Costs money.
"""

from __future__ import annotations

import asyncio

import asyncpg
import pytest
from pydantic import SecretStr

from app.agents.case_tools.tools import set_tool_database
from app.agents.models import build_model, build_model_settings
from app.agents.pre_demand.agent import (
    build_checklist_prompt,
    build_instructions,
    pre_demand_checklist_agent,
)
from app.agents.pre_demand.contracts import ChecklistDeps
from app.core.config import DatabaseSettings, get_settings
from app.db.session import Database
from app.lifecycle.repository import read_definition_files
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.live_llm


async def test_real_model_fills_every_checklist_item_with_valid_citations(
    scratch: ScratchDatabases,
) -> None:
    llm = get_settings().llm
    if llm.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY not configured")

    name = await scratch.create("live")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr

    [(_, spec)] = read_definition_files()
    items = spec.step("pre_demand_review", "pre_demand_checklist").params["checklist"]
    conn = await asyncpg.connect(app_dsn(name))
    db = Database(DatabaseSettings(url=SecretStr(app_sqlalchemy_url(name))))
    set_tool_database(db)
    try:
        target = await conn.fetchval("SELECT id FROM cases WHERE case_number = 'SYN-00002'")
        prompt = await conn.fetchval(
            "SELECT system_prompt FROM agent_definitions "
            "WHERE stable_name = 'pre_demand_checklist' AND active"
        )
        run = await pre_demand_checklist_agent.run(
            build_checklist_prompt(target, items),
            deps=ChecklistDeps(case_id=target, item_keys=tuple(i["key"] for i in items)),
            model=build_model(llm),
            instructions=build_instructions(prompt, None),
            model_settings=build_model_settings(llm),
        )
    finally:
        set_tool_database(None)
        await conn.close()
        await db.dispose()

    result = run.output  # the output validator already checked keys + citations
    assert sorted(i.key for i in result.items) == sorted(i["key"] for i in items)
    assert result.outcome() in ("all_supported", "issues_found")
    # No documents exist for synthetic cases: the agent must not claim they are on file.
    required = next(i for i in result.items if i.key == "required_documents")
    assert required.status != "supported"
