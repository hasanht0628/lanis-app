"""Set up an approvals demo on the SYNTHETIC seed cases.   Usage: make demo   (local only)

Needs `make api`, `make web` and a worker running the CURRENT code (`make worker`; restart it
after pulling or changing code). The pre-demand checklist is the real agent: a few cents of
Claude per case.

1. Gives the seeded accounts the reported itemization figures the validation notice needs
   (the same synthetic values `make seed` writes today; databases seeded earlier lack them).
2. Starts the collections lifecycle for:
     SYN-00001, SYN-00005  flagged at intake -> waits for a reviewer (intake review)
     SYN-00002, SYN-00004  clean -> scrubs -> checklist agent -> waits for an attorney
3. Waits until those approvals are in the inbox and prints what to do next.

Safe to re-run: a case whose lifecycle already exists is left as it is.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
from decimal import Decimal
from types import ModuleType

from sqlalchemy import select, update

from app.core.config import PROJECT_ROOT, get_settings
from app.core.errors import ConflictError
from app.db.models import Account, Approval, Case
from app.db.session import Database
from app.orchestration.client import connect_temporal
from app.orchestration.starters import start_lifecycle

DEMO_CASES = {
    "SYN-00001": "intake review (reviewer)",
    "SYN-00005": "intake review (reviewer)",
    "SYN-00002": "attorney pre-demand review (attorney)",
    "SYN-00004": "attorney pre-demand review (attorney)",
}
WAIT_SECONDS = 180


def _seed() -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed", PROJECT_ROOT / "scripts" / "seed.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def add_itemization(db: Database) -> int:
    """Seed accounts without reported itemization figures get the synthetic ones."""
    seed = _seed()
    added = 0
    async with db.session() as session:
        for n, (key, client_key, _name, _dob, _product, balance, _status) in enumerate(
            seed.PLACEMENTS, 1
        ):
            account = await session.get(Account, seed.seed_id(f"account:{key}"))
            if account is None or "itemization" in (account.extra_data or {}):
                continue
            extra = seed.account_extra(key, client_key, n, Decimal(balance))
            await session.execute(
                update(Account)
                .where(Account.id == account.id)
                .values(extra_data={**(account.extra_data or {}), **extra})
            )
            added += 1
        await session.commit()
    return added


async def main() -> int:
    settings = get_settings()
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        async with db.session() as session:
            cases = {
                c.case_number: c
                for c in await session.scalars(
                    select(Case).where(Case.case_number.in_(list(DEMO_CASES)))
                )
            }
        if len(cases) != len(DEMO_CASES):
            print("The synthetic seed cases are missing - run `make seed`.", file=sys.stderr)
            return 1
        print(f"Itemization figures added to {await add_itemization(db)} seeded account(s).")

        client = await connect_temporal(settings.temporal)
        for number, waits_for in DEMO_CASES.items():
            try:
                await start_lifecycle(client, settings.temporal, case_id=cases[number].id)
                print(f"  started   {number}: will wait for {waits_for}")
            except ConflictError:
                print(f"  exists    {number}: its lifecycle already ran or is running")

        print(f"Waiting up to {WAIT_SECONDS}s for the approvals (needs `make worker`)...")
        deadline = time.monotonic() + WAIT_SECONDS
        pending: list[str] = []
        while time.monotonic() < deadline:
            async with db.session() as session:
                pending = list(
                    await session.scalars(
                        select(Case.case_number)
                        .join(Approval, Approval.case_id == Case.id)
                        .where(Approval.status == "pending", Case.case_number.in_(list(DEMO_CASES)))
                        .order_by(Case.case_number)
                    )
                )
            if len(pending) == len(DEMO_CASES):
                break
            await asyncio.sleep(3)
    finally:
        await db.dispose()

    print(f"\nPending approvals: {', '.join(pending) or 'none yet'}")
    if len(pending) < len(DEMO_CASES):
        print("Not all are there yet. Is the worker running the current code (`make worker`)?")
        print("Check a case with `make case-status case=SYN-00002`.")
    print("""
Demo, in the web app (make web -> http://localhost:5173):
  1. Sign in as Synthetic Reviewer -> Inbox: the two intake reviews ("You can decide").
     Approve SYN-00001. The case moves on to the scrubs and the checklist agent.
  2. Sign out, sign in as Synthetic Attorney -> Inbox: the pre-demand reviews, each with the
     checklist agent's findings and citations. The operator and the reviewer cannot decide them.
     - Approve SYN-00002: the validation notice (L01 PDF) is generated and mailed (fake vendor);
       open the case -> Documents to see it.
     - Request changes on SYN-00004 (notes required): the agent re-runs with your notes and a
       new approval appears.
  3. Agent stats: runs, approval rate per step, interventions, review time.
""")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
