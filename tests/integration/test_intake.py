"""Full intake of the NPF file on a fresh DB, with the offline extractor (no API cost)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
from pydantic import SecretStr

from app.core.config import DatabaseSettings, LlmSettings
from app.core.pii import PiiCipher
from app.db.session import Database
from app.services.intake import IntakeReport, run_intake
from tests.support.fake_extractor import fake_extractor_model
from tests.support.firm_config import load_firm_config
from tests.support.intake_expectations import PLACEMENT_FILE, score
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.integration

PII_KEY = base64.b64encode(os.urandom(32)).decode()
LLM = LlmSettings(_env_file=None)  # type: ignore[call-arg]
SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


@pytest.fixture(scope="module")
async def intake_run(scratch: ScratchDatabases) -> AsyncIterator[dict[str, Any]]:
    name = await scratch.create("intake")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    db = Database(DatabaseSettings(url=SecretStr(app_sqlalchemy_url(name))))
    await load_firm_config(db)
    report = await run_intake(
        db, client_code="NPF", path=PLACEMENT_FILE, llm=LLM, pii_key=PII_KEY,
        model=fake_extractor_model(),
    )  # fmt: skip
    yield {"db": db, "name": name, "report": report}
    await db.dispose()


async def fetch(name: str, sql: str, *args: Any) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(app_dsn(name))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def test_all_22_expected_outcomes_end_to_end(intake_run: dict[str, Any]) -> None:
    report: IntakeReport = intake_run["report"]
    assert len(report.results) == 159
    results = {r.external_case_id: (r.outcome, r.reason_codes) for r in report.results}
    assert score(results) == []
    assert report.outcome_counts == {"ACCEPT": 139, "FLAG": 12, "REJECT": 4, "ROUTE": 1, "HOLD": 3}


async def test_rejected_placements_create_no_case(intake_run: dict[str, Any]) -> None:
    name, report = intake_run["name"], intake_run["report"]
    rejected = {r.external_case_id for r in report.results if r.outcome == "REJECT"}
    assert all(r.case_id is None for r in report.results if r.outcome == "REJECT")
    rows = await fetch(
        name,
        "SELECT DISTINCT normalized_external_case_id, status, matched_case_id FROM intake_records "
        "WHERE status = 'rejected'",
    )
    assert {r["normalized_external_case_id"] for r in rows} == rejected
    assert all(r["matched_case_id"] is None for r in rows)
    assert (await fetch(name, "SELECT count(*) FROM cases WHERE case_number LIKE 'NPF-%'"))[0][
        0
    ] == 155


async def test_holds_and_decision_events(intake_run: dict[str, Any]) -> None:
    name = intake_run["name"]
    holds = await fetch(
        name,
        "SELECT c.case_number, h.hold_type, h.restricted_capabilities, c.status "
        "FROM case_holds h JOIN cases c ON c.id = h.case_id ORDER BY c.case_number",
    )
    by_case = {
        r["case_number"]: (r["hold_type"], list(r["restricted_capabilities"]), r["status"])
        for r in holds
    }
    # Intake opens the lifecycle map's hold types; what they block comes from the workflow
    # definition (set to the test file's expectations).
    assert by_case["NPF-003848386"] == (
        "cease_and_desist",
        ["call", "text", "email"],
        "intake_review",
    )
    assert by_case["NPF-004228115"] == ("active_duty", ["default_judgment"], "paused")
    assert by_case["NPF-003375429"][0] == "deceased"
    assert by_case["NPF-000508218"][:2] == ("dispute", ["file_lawsuit", "default_judgment"])
    assert by_case["NPF-002714842"][:2] == ("media_missing", ["file_lawsuit"])
    assert by_case["NPF-001697483"][:2] == (
        "represented_by_attorney",
        ["contact_consumer", "send_dispute_response"],
    )

    event = await fetch(
        name,
        "SELECT e.payload FROM case_events e JOIN cases c ON c.id = e.case_id "
        "WHERE c.case_number = 'NPF-000508218' AND e.event_type = 'intake.decision'",
    )
    payload = json.loads(event[0]["payload"])
    assert payload["outcome"] == "HOLD"
    assert payload["findings"][0]["source"] == "rule:intake.dispute_unverified@v1"
    assert payload["facts"]["disputes"][0]["status"] == "open"


async def test_ssns_are_encrypted_and_never_stored_in_clear(intake_run: dict[str, Any]) -> None:
    name = intake_run["name"]
    rows = await fetch(
        name,
        "SELECT c.encrypted_ssn FROM consumers c JOIN accounts a ON a.consumer_id = c.id "
        "WHERE a.original_ygc_case_id = '004550699'",
    )
    assert PiiCipher(PII_KEY).decrypt(rows[0]["encrypted_ssn"]).startswith("9")
    # No SSN-shaped string anywhere in the JSON/text we store.
    for table, column in [
        ("intake_records", "parsed_data::text"),
        ("intake_records", "validation_issues::text"),
        ("case_events", "payload::text"),
        ("consumers", "contact_data::text"),
        ("intake_batches", "totals::text"),
    ]:
        values = await fetch(name, f"SELECT {column} AS v FROM {table}")
        leaks = [v["v"] for v in values if v["v"] and SSN.search(v["v"])]
        assert leaks == [], f"SSN-shaped value stored in {table}"
    missing = await fetch(
        name,
        "SELECT c.encrypted_ssn FROM consumers c JOIN accounts a ON a.consumer_id = c.id "
        "WHERE a.original_ygc_case_id = '003870460'",
    )
    assert missing[0]["encrypted_ssn"] is None  # the identity-missing test case


async def test_every_extraction_is_recorded(intake_run: dict[str, Any]) -> None:
    rows = await fetch(
        intake_run["name"],
        "SELECT status, count(*) FROM agent_executions WHERE intake_record_id IS NOT NULL "
        "GROUP BY status",
    )
    assert {r["status"]: r["count"] for r in rows} == {"completed": 159}


async def test_rerunning_the_file_never_duplicates_cases(intake_run: dict[str, Any]) -> None:
    db, name = intake_run["db"], intake_run["name"]
    second = await run_intake(
        db, client_code="NPF", path=PLACEMENT_FILE, llm=LLM, pii_key=PII_KEY,
        model=fake_extractor_model(), only_case_ids={"004550699"},
    )  # fmt: skip
    assert second.results[0].case_id is not None
    count = await fetch(name, "SELECT count(*) FROM cases WHERE case_number = 'NPF-004550699'")
    assert count[0][0] == 1
    issues = await fetch(
        name,
        "SELECT validation_issues::text AS v FROM intake_records WHERE batch_id = $1 "
        "AND record_type = '01' AND normalized_external_case_id = '004550699'",
        second.batch_id,
    )
    assert "already_on_file" in issues[0]["v"]
