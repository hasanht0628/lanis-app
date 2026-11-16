"""Seed SYNTHETIC development data.  Usage: make seed   (or: uv run python scripts/seed.py)

Everything here is fictional: example.com emails, 555-01xx phone numbers, invented names.
Deliberately NOT seeded (schema_decisions_v1_2.md #24):
  * SSNs              - the encryption design is not decided; encrypted_ssn stays NULL
  * policy_rules      - compliance rules must come from attorney-approved SOPs, never invented
  * case_deadlines    - legal deadline rules must not be invented

Idempotent: rows use fixed UUIDs; if the seed is already present the script does nothing.
Refuses to run unless APP_ENV is local or test.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from app.core.config import get_settings
from app.db.models import Account, AgentDefinition, Case, Client, Consumer, User, UserRole
from app.db.session import Database
from app.services.user_roles import validate_roles

_NAMESPACE = uuid.UUID("6f1c0a52-9d37-4c35-9a52-7f0a1d4c8e10")


def seed_id(key: str) -> uuid.UUID:
    """Stable id per seed row, so re-running the seed is a no-op."""
    return uuid.uuid5(_NAMESPACE, key)


# ---------------------------------------------------------------- clients
# Mirrors the docs' own example: an original creditor sending CSV and a debt buyer sending
# fixed-width YGC files, each with its own versioned mapping.
CLIENTS = [
    Client(
        id=seed_id("client:northwind"),
        name="Northwind Lending (Synthetic)",
        client_type="original_creditor",
        external_client_code="SYN-NWL",
        config={"synthetic": True},
        intake_config={
            "format": "csv",
            "mapping_version": "synthetic-csv-v1",
            "has_header": True,
            "delimiter": ",",
            "field_map": {
                "external_account_id": "account_number",
                "consumer_legal_name": "borrower_name",
                "opening_balance": "chargeoff_balance",
                "charge_off_date": "chargeoff_date",
            },
        },
    ),
    Client(
        id=seed_id("client:bluebird"),
        name="Bluebird Receivables (Synthetic)",
        client_type="debt_buyer",
        external_client_code="SYN-BBR",
        config={"synthetic": True},
        intake_config={
            "format": "ygc_fixed_width",
            "mapping_version": "synthetic-ygc-v1",
            "record_types": ["01", "02"],
            "field_map": {
                "external_account_id": {"record": "01", "start": 1, "length": 20},
                "original_ygc_case_id": {"record": "01", "start": 21, "length": 15},
                "consumer_legal_name": {"record": "02", "start": 1, "length": 40},
            },
        },
    ),
    # The client behind docs/case file/NPF_PLACEMENT_*.ygc (synthetic test placements).
    # intake_config holds the fixed-width layout from docs/case file/NPF_YGC_layout.csv.
    Client(
        id=seed_id("client:npf"),
        name="Northgate Portfolio Funding LLC (Synthetic)",
        client_type="debt_buyer",
        external_client_code="NPF",
        config={"synthetic": True},
        intake_config={
            "format": "ygc_fixed_width",
            "mapping_version": "npf-ygc-v1",
            "filename_date_pattern": r"_(\d{8})\.ygc$",
            "case_id_width": 9,
            "slices": {
                "common": {
                    "record_type": [0, 2],
                    "case_id": [2, 11],
                    "officer_code": [47, 53],
                    "product_code": [57, 61],
                },
                "01": {"account_date": [67, 75], "debt_amount": [94, 110], "plaintiff": [200, 260]},
                "02": {
                    "name": [67, 110],
                    "address": [110, 160],
                    "city_state": [164, 200],
                    "zip": [215, 224],
                    "phone": [228, 242],
                    "ssn": [256, 267],
                    "dob": [281, 291],
                },
                "09": {"note_date": [67, 75], "note_text": [83, None]},
            },
            "product_codes": {
                "CARD": "credit_card",
                "RETL": "retail_card",
                "LOAN": "personal_loan",
                "AUTO": "auto_deficiency",
            },
        },
    ),
]

# ---------------------------------------------------------------- users (one per role)
USERS = [
    ("firm.admin@example.com", "Synthetic Firm Admin", [UserRole.FIRM_ADMIN]),
    ("attorney@example.com", "Synthetic Attorney", [UserRole.ATTORNEY, UserRole.REVIEWER]),
    ("reviewer@example.com", "Synthetic Reviewer", [UserRole.REVIEWER]),
    ("operator@example.com", "Synthetic Operator", [UserRole.OPERATOR]),
    ("client.viewer@example.com", "Synthetic Client Viewer", [UserRole.CLIENT_VIEWER]),
]

# ---------------------------------------------------------------- consumers / accounts / cases
# (key, client, legal name, dob, product, opening balance, case status)
# lifecycle_stage stays at its documented default 'intake': the V1.2 docs define no other stages.
PLACEMENTS = [
    (
        "c01",
        "northwind",
        "Avery Sample",
        date(1980, 3, 14),
        "credit_card",
        "2450.00",
        "intake_review",
    ),
    ("c02", "northwind", "Jordan Testcase", date(1975, 7, 2), "personal_loan", "8120.55", "active"),
    (
        "c03",
        "northwind",
        "Riley Placeholder",
        date(1991, 11, 23),
        "credit_card",
        "610.10",
        "paused",
    ),
    ("c04", "bluebird", "Morgan Fakename", date(1968, 1, 30), "credit_card", "3999.99", "active"),
    (
        "c05",
        "bluebird",
        "Casey Example",
        date(1986, 9, 9),
        "auto_deficiency",
        "12750.00",
        "intake_review",
    ),
    ("c06", "bluebird", "Quinn Synthetic", date(1994, 5, 17), "credit_card", "1200.00", "closed"),
]

CASE_ASSESSMENT_PROMPT = """\
You are the Case Assessment Agent for a US debt-collection law firm. You receive the records of \
one case as JSON and produce a factual assessment that an attorney will review.

- Base every statement only on the records provided. Cite each fact and each data-quality issue \
with the record(s) it comes from, using the record's `table` and `id` exactly as given.
- Where information is missing or inconsistent, say so and explain why it matters for working \
the case, instead of filling the gap with assumptions.
- Suggested next steps are proposals for an attorney to review; they never authorize any action.
- Do not give legal advice, do not decide whether anything is compliant, and do not calculate or \
state legal deadlines: attorneys and the firm's own rules decide those. If one of these seems \
relevant, add it to open questions.
- Refer to the consumer as "the consumer" rather than repeating personal details.
- Set confidence to reflect how complete and consistent the records are."""

AGENT = AgentDefinition(
    id=seed_id("agent:case_assessment:v1"),
    stable_name="case_assessment",
    version=1,
    role_description="Reviews a single case and produces a structured, cited assessment.",
    system_prompt=CASE_ASSESSMENT_PROMPT,
    # Defaults this version was written for. The model that actually ran is recorded on every
    # assessment event (LLM_PROVIDER / LLM_MODEL / LLM_EFFORT may override these).
    model_config={
        "default_provider": "anthropic",
        "default_model": "claude-opus-5-5",
        "default_effort": "medium",
        "output_schema": "CaseAssessment v1",
    },
    # Descriptive only - the agent has no tools; backend code controls all access.
    allowed_capabilities=["read_case_context"],
    active=True,
)


NOTES_EXTRACTION_PROMPT = """\
You extract facts from the account notes of one debt-collection placement. The notes are JSON \
lines, each with a line number, an optional date and the text. Return every fact you find as an \
item in `facts`, with its `kind` and the note line number(s) it comes from.

- Report only what the notes state. Never infer, estimate or calculate a value; if something is \
not in the notes, do not return a fact for it. Unused fields are null.
- Dates are YYYY-MM-DD; amounts are plain decimals without "$" or commas (e.g. 1566.17).
- Per kind:
  - first_delinquency: on = first delinquency date.
  - charge_off: on = charge-off date, amount = charged-off amount.
  - last_payment: on + amount of the last payment as stated in the account summary note, even \
if other notes disagree (inconsistencies are checked separately).
  - payment_after_charge_off: one fact per individual payment received after the charge-off \
date (on = the note's date, amount).
  - post_charge_off_interest, current_balance: amount.
  - client_sol_calculation: state, on = START, end_date = END.
  - placement: on = date placed for legal review, text = venue county, state = venue state.
  - bankruptcy: text = chapter (e.g. "7"), on = filing date.
  - deceased: text = date of death as written.
  - active_military_duty: on = the "as of" date.
  - cease_communication: only a request that ALL communication stop (on = received date). A \
narrower request, such as no calls at work, is not a cease-communication request.
  - dispute: one fact per dispute, on = received date, status = "verified" only if a later note \
says it was verified or closed, otherwise "open" (or "withdrawn").
  - represented_by_counsel: text = attorney / firm as written.
  - returned_mail: on = date the mail was returned.
  - new_address: text = an address newly reported in the notes (for example found by skip \
trace); a note that only confirms the existing address is not a new address.
  - media: status = "on_file" or "not_received"; if both appear, report each with its own note.
- You do not decide consequences (time-barred, stay, eligibility, holds). Firm rules applied in \
code decide those from the facts you report."""

NOTES_AGENT = AgentDefinition(
    id=seed_id("agent:notes_extraction:v1"),
    stable_name="notes_extraction",
    version=1,
    role_description="Extracts cited, structured facts from a placement's free-text notes.",
    system_prompt=NOTES_EXTRACTION_PROMPT,
    model_config={
        "default_provider": "anthropic",
        "default_model": "claude-opus-5-5",
        "default_effort": "medium",
        "output_schema": "NotesFacts v1",
    },
    allowed_capabilities=["read_placement_notes"],
    active=True,
)


def build_rows() -> list[list[object]]:
    """Rows in insertion stages: parents before the rows that reference them."""
    parents: list[object] = [*CLIENTS, AGENT, NOTES_AGENT]
    consumers: list[object] = []
    accounts: list[object] = []
    cases: list[object] = []
    for email, name, roles in USERS:
        parents.append(
            User(
                id=seed_id(f"user:{email}"),
                email=email,
                display_name=name,
                status="active",
                roles=[str(role) for role in validate_roles(roles)],
            )
        )
    for n, (key, client_key, name, dob, product, balance, status) in enumerate(PLACEMENTS, 1):
        client_id = seed_id(f"client:{client_key}")
        consumer_id, account_id = seed_id(f"consumer:{key}"), seed_id(f"account:{key}")
        consumers.append(
            Consumer(
                id=consumer_id,
                legal_name=name,
                dob=dob,
                encrypted_ssn=None,
                contact_data={
                    "emails": [f"{name.lower().replace(' ', '.')}@example.com"],
                    "phones": [f"+1-202-555-01{n:02d}"],
                },
                identity_review_status="unverified",
            )
        )
        accounts.append(
            Account(
                id=account_id,
                client_id=client_id,
                consumer_id=consumer_id,
                external_account_id=f"SYN-{client_key.upper()}-{n:04d}",
                product_code=product,
                creditor_name=next(c.name for c in CLIENTS if c.id == client_id),
                charge_off_date=date(2025, (n % 12) + 1, 15),
                opening_balance=Decimal(balance),
                current_balance=Decimal(balance),
                data_quality_status="pending",
            )
        )
        closed = status == "closed"
        cases.append(
            Case(
                id=seed_id(f"case:{key}"),
                client_id=client_id,
                account_id=account_id,
                case_number=f"SYN-{n:05d}",
                status=status,
                closed_at=datetime(2026, 10, 1, tzinfo=UTC) if closed else None,
                closure_reason="synthetic_closed_example" if closed else None,
                summary={"synthetic": True},
            )
        )
    return [parents, consumers, accounts, cases]


async def seed() -> int:
    settings = get_settings()
    if not settings.is_local:
        print(f"Refusing to seed: APP_ENV={settings.app_env} (only local/test).", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        async with db.session() as session:
            if await session.get(Client, CLIENTS[0].id) is not None:
                print("Seed data already present - nothing to do.")
                return 0
            stages = build_rows()
            for stage in stages:
                session.add_all(stage)
                await session.flush()
            await session.commit()
        counts: dict[str, int] = {}
        for row in (row for stage in stages for row in stage):
            table = row.__table__.name  # type: ignore[attr-defined]
            counts[table] = counts.get(table, 0) + 1
        print("Seeded synthetic data: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
        return 0
    finally:
        await db.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(seed()))
