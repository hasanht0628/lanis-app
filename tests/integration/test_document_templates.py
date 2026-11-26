"""Document templates against Postgres + Gotenberg (needs `make up`).

* loading: versions, re-load is a no-op, a change is a new version, the database refuses edits,
  deletes and non-attorney approvals;
* every preview PDF in document_templates/previews/ is reproduced from the database versions
  through Gotenberg - same text, same page count;
* a case document: PDF stored encrypted, documents row, every version used recorded, case event.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from pydantic import SecretStr
from pypdf import PdfReader

from app.core.config import DatabaseSettings, Settings
from app.db.session import Database
from app.documents.library import PACKAGE_DIR, Library, read_library, sample_data
from app.documents.pdf import html_to_pdf
from app.documents.render import TemplateNotReadyError, render_html
from app.documents.repository import current_template_set, sync_document_templates
from app.services.documents import generate_case_document
from app.storage import object_store
from tests.support.firm_config import load_firm_config
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)
from tests.unit.test_rules_and_pii import key as new_pii_key

pytestmark = pytest.mark.integration

PREVIEWS = PACKAGE_DIR / "previews"
# Previews of a client or a variant: preview name -> (template, client settings, scenarios).
# Every other preview is <template>.pdf with the default client and the plain sample case.
VARIANT_PREVIEWS: dict[str, tuple[str, str, list[str]]] = {
    "AMX01": ("AMX01", "amex", ["amex"]),
    "AMX01-amex": ("AMX01", "amex", ["amex", "amex_remediation"]),
    "AMX02": ("AMX02", "amex", ["amex"]),
    "BOA01": ("BOA01", "bank_of_america", ["boa"]),
    "BOA02": ("BOA02", "bank_of_america", ["boa"]),
    "MID01": ("MID01", "midland", ["midland"]),
    "MID02": ("MID02", "midland", ["midland"]),
    "C01-debt-buyer-two-defendants": ("C01", "default", ["debt_buyer", "two_defendants"]),
    "L01-amc": ("L01", "amc", ["invoices"]),
    "L01-bank_of_america": ("L01", "bank_of_america", ["attorney_copy", "boa"]),
    "L01-lvnv_resurgent": ("L01", "lvnv_resurgent", ["debt_buyer"]),
    "L01-midland": ("L01", "midland", ["midland"]),
}
EXTRA_SCENARIOS = {"amex_remediation": {"amex": {"response_type": "remediation"}}}


@pytest.fixture(scope="module")
def library() -> Library:
    lib = read_library()
    lib.scenarios.update(EXTRA_SCENARIOS)
    return lib


@pytest.fixture
async def env(
    scratch: ScratchDatabases, library: Library, tmp_path: Path
) -> AsyncIterator[dict[str, Any]]:
    name = await scratch.create("templates")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    url = app_sqlalchemy_url(name)
    db = Database(DatabaseSettings(url=SecretStr(url)))
    settings = Settings(
        database=DatabaseSettings(url=SecretStr(url)),
        pii_encryption_key=SecretStr(new_pii_key()),
        storage_dir=tmp_path / "objects",
    )
    attorney = (await fetch(name, "SELECT id FROM users WHERE email = 'attorney@example.com'"))[0]
    await load_firm_config(db)  # rules, workflow definitions, templates (approved by attorney)
    yield {"name": name, "db": db, "settings": settings, "attorney": attorney["id"]}
    await db.dispose()


async def fetch(name: str, sql: str, *args: Any) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(app_dsn(name))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


def pdf_text(data: bytes) -> tuple[str, int]:
    reader = PdfReader(io.BytesIO(data))
    return " ".join(" ".join(p.extract_text() for p in reader.pages).split()), len(reader.pages)


# ---------------------------------------------------------------- loading and versions


async def test_load_reload_and_a_change_makes_a_new_version(
    env: dict[str, Any], library: Library
) -> None:
    rows = await fetch(env["name"], "SELECT kind, count(*) FROM document_templates "
                                    "WHERE status = 'approved' GROUP BY kind")  # fmt: skip
    assert dict(rows) == {"template": 56, "settings": 17, "schema": 1}  # 15 clients + firm + OH

    async with env["db"].session() as session:
        again = await sync_document_templates(session, library, approved_by_user_id=env["attorney"])
        await session.commit()
    assert again.created == [] and len(again.unchanged) == 74

    l09 = library.templates["L09"]
    files = {**l09.files, l09.entry: l09.files[l09.entry].replace("Paid in Full", "PAID IN FULL")}
    edited = replace(library, templates={**library.templates, "L09": replace(l09, files=files)})
    async with env["db"].session() as session:
        report = await sync_document_templates(session, edited, approved_by_user_id=env["attorney"])
        await session.commit()
    assert report.created == ["L09@v2"] and report.retired == ["L09@v1"]
    versions = await fetch(env["name"], "SELECT version, status FROM document_templates "
                                        "WHERE template_key = 'L09' ORDER BY version")  # fmt: skip
    assert [tuple(r) for r in versions] == [(1, "retired"), (2, "approved")]
    async with env["db"].session() as session:
        parts = await current_template_set(session, "L09", "default")
    assert parts.template.label == "L09@v2"  # the newest approved version is the one used


async def test_the_database_keeps_versions_immutable_and_attorney_approved(
    env: dict[str, Any],
) -> None:
    conn = await asyncpg.connect(app_dsn(env["name"]))
    try:
        with pytest.raises(asyncpg.RaiseError, match="immutable"):
            await conn.execute(
                "UPDATE document_templates SET files = '{}' WHERE template_key='L01'"
            )
        with pytest.raises(asyncpg.RaiseError, match="cannot be deleted"):
            await conn.execute("DELETE FROM document_templates WHERE template_key = 'L01'")
        with pytest.raises(asyncpg.RaiseError, match="draft -> approved -> retired"):
            await conn.execute(
                "UPDATE document_templates SET status = 'draft' WHERE template_key = 'L01'"
            )
        reviewer = await conn.fetchval("SELECT id FROM users WHERE email = 'reviewer@example.com'")
        with pytest.raises(asyncpg.RaiseError, match="Only an active attorney"):
            await conn.execute(
                "INSERT INTO document_templates (template_key, version, kind, title, files, "
                "content_sha256, status, approved_by_user_id) "
                "VALUES ('X1', 1, 'template', 'x', '{}', 'h', 'approved', $1)",
                reviewer,
            )
        # retiring is the one allowed change
        await conn.execute(
            "UPDATE document_templates SET status = 'retired' WHERE template_key = 'L22'"
        )
    finally:
        await conn.close()


# ---------------------------------------------------------------- previews


def preview_cases() -> list[str]:
    return sorted(p.stem for p in PREVIEWS.glob("*.pdf"))


async def test_every_preview_is_reproduced_from_the_loaded_versions(
    env: dict[str, Any], library: Library
) -> None:
    names = preview_cases()
    assert len(names) == 62
    mismatches: list[str] = []
    async with env["db"].session() as session:
        for name in names:
            template, client, scenarios = VARIANT_PREVIEWS.get(name, (name, "default", []))
            parts = await current_template_set(session, template, client)
            html = render_html(parts, sample_data(library, scenarios), allow_placeholders=True)
            ours = pdf_text(await html_to_pdf(env["settings"], html))
            theirs = pdf_text((PREVIEWS / f"{name}.pdf").read_bytes())
            if ours != theirs:
                mismatches.append(f"{name}: pages {theirs[1]} -> {ours[1]}")
    assert mismatches == []


# ---------------------------------------------------------------- a case document


async def case_and_client(name: str) -> tuple[UUID, UUID]:
    row = (await fetch(name, "SELECT id, client_id FROM cases ORDER BY case_number LIMIT 1"))[0]
    return row["id"], row["client_id"]


async def test_a_case_document_records_every_version_used(
    env: dict[str, Any], library: Library
) -> None:
    case_id, client_id = await case_and_client(env["name"])
    await fetch(env["name"], "UPDATE clients SET config = config || "
                             "'{\"document_settings\": \"bank_of_america\"}' WHERE id = $1",
                client_id)  # fmt: skip
    made = await generate_case_document(
        env["db"],
        env["settings"],
        case_id=case_id,
        template_key="L01",
        data=sample_data(library, ["boa"]),
    )
    assert made.template == "L01@v1"
    assert made.versions == ["L01@v1", "firm@v1", "state:OH@v1", "client:bank_of_america@v1",
                             "schema:case@v1"]  # fmt: skip

    doc = (await fetch(env["name"], "SELECT * FROM documents WHERE id = $1", made.document_id))[0]
    assert (doc["mime_type"], doc["source_type"], doc["status"], doc["case_id"]) == (
        "application/pdf", "template:L01@v1", "draft", case_id)  # fmt: skip
    stored = await object_store(env["settings"]).get_bytes(doc["storage_key"])
    import hashlib

    assert stored.startswith(b"%PDF") and hashlib.sha256(stored).hexdigest() == doc["sha256"]
    assert "Bank of America" in pdf_text(stored)[0]

    used = await fetch(env["name"], "SELECT t.template_key FROM document_template_uses u JOIN "
                                    "document_templates t ON t.id = u.document_template_id "
                                    "WHERE u.document_id = $1", made.document_id)  # fmt: skip
    assert {r[0] for r in used} == {"L01", "firm", "state:OH", "client:bank_of_america",
                                    "schema:case"}  # fmt: skip
    event = await fetch(env["name"], "SELECT payload FROM case_events WHERE case_id = $1 AND "
                                     "event_type = 'document.generated'", case_id)  # fmt: skip
    assert len(event) == 1


async def test_unfilled_client_wording_refuses_the_document(
    env: dict[str, Any], library: Library
) -> None:
    case_id, client_id = await case_and_client(env["name"])
    await fetch(env["name"], "UPDATE clients SET config = config || "
                             "'{\"document_settings\": \"lvnv_resurgent\"}' WHERE id = $1",
                client_id)  # fmt: skip
    with pytest.raises(TemplateNotReadyError, match="privacy notice"):
        await generate_case_document(
            env["db"], env["settings"], case_id=case_id, template_key="L01",
            data=sample_data(library, ["debt_buyer"]),
        )  # fmt: skip
    assert await fetch(env["name"], "SELECT 1 FROM documents WHERE case_id = $1", case_id) == []


# ---------------------------------------------------------------- L01 case data (builder)


async def build_l01(env: dict[str, Any], number: str) -> Any:
    from datetime import date

    from app.documents.case_data import BuildRequest, build_case_data

    target = (await fetch(env["name"], "SELECT id FROM cases WHERE case_number = $1", number))[0]
    async with env["db"].session() as session:
        return await build_case_data(
            session,
            "L01",
            BuildRequest(case_id=target["id"], plan_id=None, params={},
                         firm={"name": "Example Law Group, LLC"}, today=date(2026, 11, 20)),
        )  # fmt: skip


async def test_l01_data_for_a_debt_buyer_account(env: dict[str, Any], library: Library) -> None:
    built = await build_l01(env, "SYN-00004")  # Bluebird (debt buyer), charged off 2025-05-15
    assert built.ok, built.problems
    data = built.data
    assert data["account"]["ownership"] == "debt_buyer"
    assert data["account"]["creditor_original"] == "Harbor Point Bank (Synthetic)"
    assert data["account"]["creditor_current"] == "Bluebird Receivables (Synthetic)"
    # sold 60 days AFTER the charge-off -> on the itemization date the original creditor owned it
    assert data["account"]["creditor_at_itemization"] == "Harbor Point Bank (Synthetic)"
    assert data["account"]["last4"] == "4004"
    assert data["itemization"] == {
        "date": "May 15, 2025",
        "amount": "$3,999.99",
        "interest": "$0.00",
        "fees": "$0.00",
        "payments": "$0.00",
    }
    assert data["balance"] == {"current": "$3,999.99"}
    assert data["validation"] == {"end_date": "January 1, 2027"}  # rule: +2 +5 business, +30
    assert data["letter"]["attorney_reviewed"] is False  # no plan / no attorney sign-off here
    assert data["recipient"]["city_state_zip"] == "Columbus, OH 43004"
    assert built.used["validation_end_date"] == "lifecycle.notice.validation_period@v1"

    async with env["db"].session() as session:
        parts = await current_template_set(session, "L01", "default")
    text = pdf_text(await html_to_pdf(env["settings"], render_html(parts, data)))[0]
    assert "You had an account with Harbor Point Bank (Synthetic)" in text
    assert "account number ending in 4004" in text
    assert "by January 1, 2027" in text
    assert "no attorney with this firm has personally reviewed" in text


async def test_l01_reports_problems_instead_of_guessing(env: dict[str, Any]) -> None:
    import json

    target = (await fetch(env["name"], "SELECT id FROM cases WHERE case_number = 'SYN-00002'"))[0]
    sql = "SELECT payload FROM case_events WHERE case_id = $1 AND event_type = 'intake.decision'"
    [event] = await fetch(env["name"], sql, target["id"])
    payload = json.loads(event["payload"])
    payload["facts"]["original_creditor"] = None
    payload["facts"]["payments_after_charge_off"] = [
        {"note_lines": [2], "paid_on": "2026-01-05", "amount": "100.00"}
    ]
    await fetch(env["name"], "INSERT INTO case_events (case_id, event_type, actor_type, payload) "
                             "VALUES ($1, 'intake.decision', 'system', $2)",
                target["id"], json.dumps(payload))  # fmt: skip
    built = await build_l01(env, "SYN-00002")
    assert not built.ok and built.data is None
    assert built.problems == ["the notes do not name the original creditor"]

    payload["facts"]["original_creditor"] = {"note_lines": [1], "name": "X", "account_ending": "12"}
    await fetch(env["name"], "INSERT INTO case_events (case_id, event_type, actor_type, payload, "
                             "occurred_at) VALUES ($1, 'intake.decision', 'system', $2, "
                             "now() + interval '1 second')",
                target["id"], json.dumps(payload))  # fmt: skip
    built = await build_l01(env, "SYN-00002")
    assert built.problems == ["the notes do not give the original account's last 4 digits"]
