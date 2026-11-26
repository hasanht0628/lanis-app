"""Case data builder against a real database: seed cases and the accepted NPF test cases -> L01.

Fresh migrated + seeded scratch database with the firm's rules, workflow definitions and
template package; Gotenberg for the PDFs (`make up`). Intake runs in-process with the fake
notes extractor (no API cost).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from app.agents.models import LlmSettings
from app.core.config import DatabaseSettings, Settings
from app.db.models import Document
from app.db.session import Database
from app.documents.case_data import CaseDataError, build_case_data
from app.documents.pdf import html_to_pdf
from app.documents.render import render_html, schema_errors
from app.services.document_approvals import (
    DocumentNotReleasableError,
    export_for_review,
    require_releasable,
)
from app.services.documents import generate_case_document
from app.services.intake import run_intake
from app.services.lifecycle_steps import _letter_date_passed
from app.storage import object_store
from tests.support.fake_extractor import fake_extractor_model
from tests.support.firm_config import load_firm_config
from tests.support.intake_expectations import PLACEMENT_FILE
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)
from tests.unit.test_rules_and_pii import key as new_pii_key

pytestmark = pytest.mark.integration

AS_OF = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)
SEED_CASES = [f"SYN-{n:05d}" for n in range(1, 7)]
NPF_ACCEPTED = {"004550699": "OH", "003480779": "NY"}
NPF_TRUNCATED = "003945353"  # NY, and the name fills the 43-character field (D12)


@pytest.fixture(scope="module")
async def env(scratch: ScratchDatabases, tmp_path_factory: Any) -> AsyncIterator[dict[str, Any]]:
    name = await scratch.create("casedata")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    url = app_sqlalchemy_url(name)
    db = Database(DatabaseSettings(url=SecretStr(url)))
    await load_firm_config(db)
    # The tests build "as of" a fixed moment (AS_OF); the rules were just loaded, so date them
    # back to make them in force then (the builder uses the rules in force at as_of).
    conn = await asyncpg.connect(app_dsn(name))
    try:
        await conn.execute("UPDATE policy_rules SET effective_from = '2026-01-01T00:00:00Z'")
    finally:
        await conn.close()
    report = await run_intake(
        db, client_code="NPF", path=PLACEMENT_FILE, llm=LlmSettings(_env_file=None),  # type: ignore[call-arg]
        pii_key=base64.b64encode(os.urandom(32)).decode(), model=fake_extractor_model(),
        only_case_ids={*NPF_ACCEPTED, NPF_TRUNCATED},
    )  # fmt: skip
    settings = Settings(
        database=DatabaseSettings(url=SecretStr(url)),
        pii_encryption_key=SecretStr(new_pii_key()),
        storage_dir=Path(tmp_path_factory.mktemp("objects")),
    )
    yield {"name": name, "db": db, "settings": settings, "intake": report}
    await db.dispose()


async def fetch(env: dict[str, Any], sql: str, *args: Any) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(app_dsn(env["name"]))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def case_id(env: dict[str, Any], number: str) -> UUID:
    return (await fetch(env, "SELECT id FROM cases WHERE case_number = $1", number))[0]["id"]


async def problems(env: dict[str, Any], number: str) -> list[str]:
    with pytest.raises(CaseDataError) as caught:
        await build_case_data(env["db"], await case_id(env, number), "L01", as_of=AS_OF)
    return caught.value.problems


async def test_every_seed_case_builds_l01_that_matches_the_schema(env: dict[str, Any]) -> None:
    for number in SEED_CASES:
        built = await build_case_data(env["db"], await case_id(env, number), "L01", as_of=AS_OF)
        assert schema_errors(built.parts.schema, built.data) == [], number
        assert built.data["letter"]["date"] == "November 25, 2026"
        assert built.data["validation"]["end_date"] == "January 2, 2027"
        assert built.data["letter"]["attorney_reviewed"] is False  # no lifecycle has run
        assert built.parts.template.label == "L01@v1"
        render_html(built.parts, built.data)  # strict render: nothing undefined
    debt_buyer = await build_case_data(
        env["db"], await case_id(env, "SYN-00004"), "L01", as_of=AS_OF
    )
    assert debt_buyer.data["account"]["ownership"] == "debt_buyer"
    assert debt_buyer.data["account"]["creditor_original"] == "Example Synthetic Bank, N.A."
    paid = await build_case_data(env["db"], await case_id(env, "SYN-00002"), "L01", as_of=AS_OF)
    assert paid.data["itemization"]["payments"] == "$150.00"
    assert paid.data["balance"]["current"] == "$8,120.55"


async def test_same_case_same_state_same_pdf_bytes(env: dict[str, Any]) -> None:
    target = await case_id(env, "SYN-00002")
    pdfs = []
    for _ in range(2):
        built = await build_case_data(env["db"], target, "L01", as_of=AS_OF)
        html = render_html(built.parts, built.data)
        pdfs.append(await html_to_pdf(env["settings"], html, created_at=AS_OF))
    assert pdfs[0].startswith(b"%PDF") and pdfs[0] == pdfs[1]


async def test_generated_document_records_versions_and_starts_as_draft(env: dict[str, Any]) -> None:
    target = await case_id(env, "SYN-00001")
    built = await build_case_data(env["db"], target, "L01", as_of=AS_OF)
    generated = await generate_case_document(
        env["db"], env["settings"], case_id=target, template_key="L01", data=built.data,
        parts=built.parts, event_details={"letter_date": "2026-11-01"}, as_of=AS_OF,
    )  # fmt: skip
    [row] = await fetch(env, "SELECT * FROM documents WHERE id = $1", generated.document_id)
    assert (row["status"], row["mime_type"], row["source_type"]) == (
        "draft", "application/pdf", "template:L01@v1",
    )  # fmt: skip
    assert len(generated.versions) == 5
    with pytest.raises(Exception, match="must name the approval"):
        await generate_case_document(
            env["db"], env["settings"], case_id=target, template_key="L01", data=built.data,
            status="approved",
        )  # fmt: skip

    with pytest.raises(Exception, match="may not set"):  # core event fields are reserved
        await generate_case_document(
            env["db"], env["settings"], case_id=target, template_key="L01", data=built.data,
            event_details={"sha256": "x"},
        )  # fmt: skip

    # One document per actor: a second (retried / overlapping) call returns the first one.
    actor = uuid4()
    made = [
        await generate_case_document(
            env["db"],
            env["settings"],
            case_id=target,
            template_key="L01",
            data=built.data,
            parts=built.parts,
            actor_id=actor,
            as_of=AS_OF,
        )
        for _ in range(2)
    ]
    first, second = made
    assert first.created and not second.created and second.document_id == first.document_id
    rows = await fetch(env, "SELECT 1 FROM documents WHERE created_by_actor_id = $1", actor)
    assert len(rows) == 1

    async with env["db"].session() as session:  # D4: never mail after the letter date
        document = await session.get(Document, generated.document_id)
        assert document is not None
        stale = await _letter_date_passed(session, target, document)
    assert stale is not None and "2026-11-01" in stale  # today is later than the letter date


async def test_accepted_npf_cases(env: dict[str, Any]) -> None:
    outcomes = {r.external_case_id: r.outcome for r in env["intake"].results}
    assert outcomes == {"004550699": "ACCEPT", "003480779": "ACCEPT", NPF_TRUNCATED: "FLAG"}

    # NY consumers are refused: the package is Ohio only (D7).
    assert any("mailing state NY is not covered" in p for p in await problems(env, "NPF-003480779"))
    truncated = await problems(env, f"NPF-{NPF_TRUNCATED}")
    assert any(p.startswith("consumer.name: the name fills") for p in truncated)

    # The Ohio case: the sample file has no account number, original creditor or itemization
    # figures (D6). The build names exactly those fields.
    ohio = await problems(env, "NPF-004550699")
    assert {p.split(":", 1)[0] for p in ohio} == {
        "account.creditor_at_itemization", "account.creditor_original", "account.last4",
        "itemization.amount", "itemization.date", "itemization.fees", "itemization.interest",
        "itemization.payments",
    }  # fmt: skip

    # What a full YGC file carries (values from this synthetic case's own notes), stored where
    # intake will put it (decision O1): now the notice builds and renders to a PDF.
    target = await case_id(env, "NPF-004550699")
    facts = {
        "original_creditor": {"name": "QUICKFERN FINANCIAL LLC", "account_last_digits": "0345"},
        "itemization": {"amount": "1921.53", "interest": "0.00", "fees": "0.00",
                        "payments": "0.00", "as_of": "2026-11-02", "source": "test"},
    }  # fmt: skip
    await fetch(
        env,
        "UPDATE accounts SET extra_data = extra_data || $1::jsonb "
        "WHERE id = (SELECT account_id FROM cases WHERE id = $2)",
        json.dumps(facts),
        target,
    )
    built = await build_case_data(env["db"], target, "L01", as_of=AS_OF)
    account = built.data["account"]
    assert (account["last4"], account["ownership"]) == ("0345", "debt_buyer")
    assert account["creditor_current"] == "NORTHGATE PORTFOLIO FUNDING LLC"  # as stored
    assert built.data["itemization"]["date"] == "December 18, 2025"
    assert built.data["balance"]["current"] == "$1,921.53"
    assert built.data["recipient"]["name"] == "CARLOS E PETROV"  # no title-casing (D12)
    assert schema_errors(built.parts.schema, built.data) == []
    pdf = await html_to_pdf(env["settings"], render_html(built.parts, built.data))
    assert pdf.startswith(b"%PDF")


async def test_the_release_guard_refuses_what_is_not_approved_as_it_is(
    env: dict[str, Any],
) -> None:
    """D28: mail / file steps call require_releasable before any vendor call."""
    target = await case_id(env, "SYN-00003")
    built = await build_case_data(env["db"], target, "L01", as_of=AS_OF)

    async def make(**kwargs: Any) -> Document:
        made = await generate_case_document(
            env["db"], env["settings"], case_id=target, template_key="L01", data=built.data,
            parts=built.parts, as_of=AS_OF, **kwargs,
        )  # fmt: skip
        async with env["db"].session() as session:
            found = await session.get(Document, made.document_id)
            assert found is not None
            return found

    async def refused(document: Document, reason: str) -> None:
        async with env["db"].session() as session:
            fresh = await session.get(Document, document.id)
            assert fresh is not None
            with pytest.raises(DocumentNotReleasableError, match=reason):
                await require_releasable(session, env["settings"], fresh, None)

    draft = await make()
    await refused(draft, "is draft, not approved")

    # approved_once (L01) needs its covering pre-demand approval; a random id is not one.
    uncovered = await make(status="approved", approval_id=uuid4())
    await refused(uncovered, "no approved lifecycle.approval.pre_demand covers it")

    # The stored file no longer hashes to the document's sha256.
    other_key, _ = await object_store(env["settings"]).put_bytes("documents", b"%PDF-other")
    await fetch(env, "UPDATE documents SET storage_key = $1 WHERE id = $2", other_key, uncovered.id)
    await refused(uncovered, "stored file does not match its sha256")

    # A rebuilt draft supersedes the old one: the old version can never be sent.
    rebuilt = await make(supersedes=draft.id)
    assert (rebuilt.version, rebuilt.document_family_id) == (2, draft.id)
    await refused(draft, "superseded by version 2")
    rows = await fetch(env, "SELECT status FROM documents WHERE id = $1", draft.id)
    assert rows[0]["status"] == "archived"


async def test_doc_show_writes_the_exact_pdf_and_records_the_viewer(
    env: dict[str, Any], tmp_path: Path
) -> None:
    target = await case_id(env, "SYN-00006")
    built = await build_case_data(env["db"], target, "L01", as_of=AS_OF)
    made = await generate_case_document(
        env["db"], env["settings"], case_id=target, template_key="L01", data=built.data,
        parts=built.parts, as_of=AS_OF,
    )  # fmt: skip
    viewer = (await fetch(env, "SELECT id FROM users WHERE email = 'attorney@example.com'"))[0]
    path, document = await export_for_review(
        env["db"], env["settings"], made.document_id, tmp_path, viewer_user_id=viewer["id"]
    )
    assert path.name == "SYN-00006-L01-v1.pdf"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == document.sha256 == made.sha256
    [viewed] = await fetch(
        env, "SELECT actor_type, actor_id, payload FROM case_events WHERE case_id = $1 "
        "AND event_type = 'document.viewed'", target,
    )  # fmt: skip
    assert (viewed["actor_type"], viewed["actor_id"]) == ("human", viewer["id"])
    assert json.loads(viewed["payload"])["sha256"] == made.sha256
