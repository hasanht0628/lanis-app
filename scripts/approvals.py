"""Dev tool: list pending approvals and decide them (Phase 5 replaces this with an authed API).

  make approvals                                              list pending approvals
  make decide approval=<id> decision=approve reviewer=attorney@example.com notes="..."
      decision: approve | reject | request_changes

Local/test only. The decision is delivered to the waiting workflow (needs `make worker`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from uuid import UUID

from app.core.config import get_settings
from app.core.errors import LanisError
from app.db.session import Database
from app.orchestration.client import connect_temporal
from app.services.approvals import list_pending, submit_decision, user_id_for_email


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        if args.command == "list":
            pending = await list_pending(db)
            if not pending:
                print("No pending approvals.")
            for p in pending:
                when = f"{p.requested_at:%Y-%m-%d %H:%M}"
                print(f"{p.approval_id}  {p.case_number}  {p.action}  ({when})")
                print(f"    {p.summary}")
            return 0
        client = await connect_temporal(settings.temporal)
        recorded = await submit_decision(
            client,
            db,
            approval_id=UUID(args.approval),
            reviewer_user_id=await user_id_for_email(db, args.reviewer),
            decision=args.decision,
            notes=args.notes or None,
            choices=json.loads(args.choices) if args.choices else None,
        )
        print(f"Recorded: approval {recorded.approval_id} -> {recorded.status}")
        return 0
    except LanisError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    finally:
        await db.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    decide = sub.add_parser("decide")
    decide.add_argument("--approval", required=True)
    decide.add_argument(
        "--decision", required=True, choices=["approve", "reject", "request_changes"]
    )
    decide.add_argument("--reviewer", required=True, help="reviewer email")
    decide.add_argument("--notes", default="")
    decide.add_argument(
        "--choices", default="", help='JSON, e.g. {"response": "L02", "enclosures": ["<doc id>"]}'
    )
    sys.exit(asyncio.run(main(parser.parse_args())))
