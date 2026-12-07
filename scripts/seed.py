"""Seed SYNTHETIC development data.  Usage: make seed   (or: uv run python scripts/seed.py)

Everything here is fictional: example.com emails, 555-01xx phone numbers, invented names.
Also syncs agent definitions from agents/definitions.yaml (configuration, not synthetic data).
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
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from app.agents.definitions import read_agent_file, sync_agent_definitions
from app.core.config import get_settings
from app.db.models import Account, Case, Client, Consumer, User, UserRole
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
        config={
            "synthetic": True,
            # The plaintiff's address and records custodian on court documents (G11, G15).
            "address": "PO Box 5000, Columbus, OH 43215",
            "affiant": {
                "name": "Pat Records",
                "employer": "Northwind Lending (Synthetic)",
                "title": "Records Custodian",
                "state": "Ohio",
                "county": "Franklin",
            },
        },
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
        config={
            "synthetic": True,
            "address": "PO Box 6000, Dayton, OH 45402",
            "affiant": {
                "name": "Lee Ledger",
                "employer": "Bluebird Receivables (Synthetic)",
                "title": "Authorized Representative",
                "state": "Ohio",
                "county": "Montgomery",
            },
        },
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


# Synthetic Reg F itemization figures as a full placement file would report them (charge-off
# balance, then interest / fees / payments since charge-off, through `as_of`) - the source the
# validation notice's itemization uses (docs/case_data_decisions.md D2). SYN-00002 has a payment.
PAYMENTS_SINCE_CHARGE_OFF = {"c02": Decimal("150.00")}
# Debt-buyer accounts: the original creditor, as the client's file would report it (D6, O1).
ORIGINAL_CREDITOR = {
    "name": "Example Synthetic Bank, N.A.",
    "address": "PO Box 1000, Wilmington, DE 19850",
}


def charge_off(n: int) -> date:
    return date(2025, (n % 12) + 1, 15)


def account_extra(key: str, client_key: str, n: int, balance: Decimal) -> dict[str, object]:
    paid = PAYMENTS_SINCE_CHARGE_OFF.get(key, Decimal("0.00"))
    extra: dict[str, object] = {
        # The complaint states it; the limitations check counts from it (G6, synthetic).
        "last_payment_date": (charge_off(n) - timedelta(days=90)).isoformat(),
        "itemization": {
            "amount": str(balance + paid),
            "interest": "0.00",
            "fees": "0.00",
            "payments": str(paid),
            "as_of": "2026-11-01",
            "source": "synthetic seed",
        },
    }
    if client_key == "bluebird":
        extra["original_creditor"] = {**ORIGINAL_CREDITOR, "account_last_digits": f"{4400 + n}"}
        # Debt buyer: the sale to the client (G1, synthetic), after the charge-off.
        extra["chain_of_title"] = [
            {"name": "Bluebird Receivables (Synthetic)", "date": "2025-10-01"}
        ]
    return extra


def build_rows() -> list[list[object]]:
    """Rows in insertion stages: parents before the rows that reference them."""
    parents: list[object] = [*CLIENTS]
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
                    # Synthetic mailing address (needed by the validation-notice step).
                    "addresses": [
                        {
                            "line1": f"{100 + n} Example Street",
                            "city": "Columbus",
                            "state": "OH",
                            "zip": "43004",
                        }
                    ],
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
                charge_off_date=charge_off(n),
                opening_balance=Decimal(balance),
                current_balance=Decimal(balance),
                data_quality_status="pending",
                extra_data=account_extra(key, client_key, n, Decimal(balance)),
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
            # Agent definitions are configuration (agents/definitions.yaml), synced every time.
            agents = await sync_agent_definitions(session, read_agent_file())
            await session.commit()
        for line in agents.created:
            print(f"Agent definition created: {line}")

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
