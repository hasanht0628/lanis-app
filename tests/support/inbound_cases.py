"""Synthetic cases the inbound set matches against (on top of the seed's SYN-00001..6).

* lawsuits with court case numbers on SYN-00002, SYN-00004, SYN-00005 (court notices);
* SYN-00007: a second account of the SYN-00002 consumer at the same address (the "two cases"
  document is ambiguous by design);
* SYN-M01..M10: one case per account of the account-media sample (the dataset's synthetic
  account ids and names).
All fictional (example values only).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid5

from sqlalchemy import select

from app.db.models import Account, Case, Client, Consumer, Lawsuit
from app.db.session import Database

NS = UUID("0b9a5f4e-7d1c-4a8e-9a55-1c2d3e4f5a6b")
COURT = "syn_franklin_muni"
COURT_NAME = "Synthetic Franklin County Municipal Court (TEST)"
LAWSUITS = {"SYN-00002": "2026 CVF 000123", "SYN-00004": "2026 CVF 000456",
            "SYN-00005": "2026 CVF 000789"}  # fmt: skip
MEDIA_ACCOUNTS = {  # case number -> (dataset account id, consumer name)
    "SYN-M01": ("CL-55014", "Marcus Li"),
    "SYN-M02": ("SL-24001", "Maya Reynolds"),
    "SYN-M03": ("SL-24002", "Noah Whitaker"),
    "SYN-M04": ("RI-73010", "Avery Johnson"),
    "SYN-M05": ("RI-73011", "Sofia Patel"),
    "SYN-M06": ("AL-88021", "Derek Morgan"),
    "SYN-M07": ("AL-88022", "Priya Nair"),
    "SYN-M08": ("PL-55013", "Elena Brooks"),
    "SYN-M09": ("PL-55015", "Marcus Hill"),
}


def _id(key: str) -> UUID:
    return uuid5(NS, key)


async def add_inbound_cases(db: Database) -> None:
    async with db.session() as session:
        if await session.get(Case, _id("case:SYN-00007")) is not None:
            return
        cases = {c.case_number: c for c in (await session.scalars(select(Case))).all()}
        northwind = await session.scalar(
            select(Client).where(Client.external_client_code == "SYN-NWL")
        )
        assert northwind is not None
        for number, court_case in LAWSUITS.items():
            case = cases[number]
            session.add(
                Lawsuit(
                    id=_id(f"lawsuit:{number}"), case_id=case.id, court_name=COURT_NAME,
                    court_identifier=COURT, jurisdiction="OH", court_case_number=court_case,
                    filed_at=datetime(2026, 10, 1, 12, tzinfo=UTC), status="filed",
                    metadata_={"synthetic": True},
                )
            )  # fmt: skip
        jordan_account = await session.get(Account, cases["SYN-00002"].account_id)
        assert jordan_account is not None
        extra = [("SYN-00007", jordan_account.consumer_id, "SYN-NORTHWIND-0007")]
        for number, (account_id, name) in MEDIA_ACCOUNTS.items():
            consumer_id = _id(f"consumer:{number}")
            session.add(
                Consumer(
                    id=consumer_id, legal_name=name, encrypted_ssn=None,
                    contact_data={"addresses": [{"line1": "1 Synthetic Way", "city": "Columbus",
                                                 "state": "OH", "zip": "43004"}]},
                    identity_review_status="unverified",
                )
            )  # fmt: skip
            extra.append((number, consumer_id, account_id))
        await session.flush()
        for number, consumer_id, external in extra:
            account_id = _id(f"account:{number}")
            session.add(
                Account(
                    id=account_id, client_id=northwind.id, consumer_id=consumer_id,
                    external_account_id=external, product_code="personal_loan",
                    creditor_name=northwind.name, charge_off_date=date(2025, 6, 15),
                    opening_balance=Decimal("1000.00"), current_balance=Decimal("1000.00"),
                    data_quality_status="pending", extra_data={"synthetic": True},
                )
            )  # fmt: skip
            await session.flush()
            session.add(
                Case(
                    id=_id(f"case:{number}"), client_id=northwind.id, account_id=account_id,
                    case_number=number, status="active", summary={"synthetic": True},
                )
            )  # fmt: skip
        await session.commit()
