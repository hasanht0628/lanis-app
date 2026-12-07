"""Run and drive a case through its lifecycle workflow (dev tool; the staff API / web UI too).

  make lifecycle case=SYN-00002 [fake=lexisnexis=bankruptcy]   start (needs `make worker`)
  make case-status case=SYN-00002                                where is it, what happened
  make case-event case=SYN-00002 event=dispute_received by=operator@example.com \
      occurred_on=YYYY-MM-DD details='{"channel":"mail","disputes":["amount"]}'
      (dated events need occurred_on; a dispute also needs channel and disputes)
  make release-hold case=SYN-00002 hold=<hold id> by=attorney@example.com
  make resume case=SYN-00002 to=stage:pre_demand_review by=attorney@example.com
Approvals: `make approvals` / `make decide ...` (same as for agent proposals).

`fake=<provider>=<outcome>` steers the FAKE vendors for this case (local only), e.g.
lexisnexis=bankruptcy|deceased|litigious, dmdc=active_duty.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable
from datetime import date
from uuid import UUID

from sqlalchemy import select, update
from temporalio.service import RPCError

from app.core.config import get_settings
from app.core.errors import LanisError
from app.db.models import Account, AgentPlan, AgentTask, Approval, Case, CaseHold
from app.db.session import Database
from app.observability.logging import configure_logging
from app.orchestration.client import connect_temporal
from app.orchestration.starters import start_lifecycle
from app.services import case_actions
from app.services.approvals import user_id_for_email
from app.services.deadlines import open_deadlines
from app.workflows.case_lifecycle import CaseLifecycleWorkflow, lifecycle_workflow_id


async def resolve_case(db: Database, ref: str) -> Case:
    async with db.session() as session:
        try:
            case = await session.get(Case, UUID(ref))
        except ValueError:
            case = await session.scalar(select(Case).where(Case.case_number == ref))
    if case is None:
        raise SystemExit(f"No case {ref!r}")
    return case


async def set_fake_vendors(db: Database, case: Case, pairs: list[str]) -> None:
    fake = dict(pair.split("=", 1) for pair in pairs)
    async with db.session() as session:
        account = await session.get(Account, case.account_id)
        assert account is not None
        extra = dict(account.extra_data or {})
        extra["fake_vendor"] = {**extra.get("fake_vendor", {}), **fake}
        await session.execute(
            update(Account).where(Account.id == account.id).values(extra_data=extra)
        )
        await session.commit()
    print(f"fake vendors for {case.case_number}: {fake}")


async def show_status(db: Database, case: Case) -> None:
    settings = get_settings()
    client = await connect_temporal(settings.temporal)
    handle = client.get_workflow_handle(lifecycle_workflow_id(case.id))
    try:
        described = await handle.describe()
    except RPCError:
        described = None
        print(f"{case.case_number}: no lifecycle workflow ({handle.id})")
    try:
        if described is None:
            raise LookupError
        # Queries are answered by a worker: without one, only the Temporal status is known.
        progress = await asyncio.wait_for(handle.query(CaseLifecycleWorkflow.progress), 5)
        print(
            f"{case.case_number}: {progress.state} | stage {progress.stage} | step {progress.step}"
            f" | {progress.workflow_key}@v{progress.version}"
        )
        if progress.pending_approval_id:
            print(f"  awaiting approval {progress.pending_approval_id}")
            print(
                f"    make decide approval={progress.pending_approval_id} "
                "decision=approve|reject|request_changes reviewer=attorney@example.com"
            )
        if progress.waiting_until:
            print(f"  waiting until {progress.waiting_until.isoformat()}")
        if progress.blocked_by:
            print(f"  blocked by: {', '.join(progress.blocked_by)}")
        if progress.escalation_reason:
            print(f"  NEEDS ATTENTION: {progress.escalation_reason}")
            print(f"    make resume case={case.case_number} to=stage:<key>|end:<ending> by=<email>")
        if progress.ending:
            print(f"  ended: {progress.ending}")
    except LookupError:
        pass
    except (RPCError, TimeoutError):
        assert described is not None and described.status is not None
        print(
            f"{case.case_number}: {described.status.name} in Temporal ({handle.id}); "
            "no worker answered the progress query - is `make worker` running?"
        )

    async with db.session() as session:
        plan = await session.scalar(
            select(AgentPlan)
            .where(AgentPlan.case_id == case.id)
            .order_by(AgentPlan.created_at.desc())
            .limit(1)
        )
        holds = (
            await session.scalars(
                select(CaseHold).where(CaseHold.case_id == case.id, CaseHold.status == "active")
            )
        ).all()
        tasks = []
        if plan is not None:
            tasks = (
                await session.scalars(
                    select(AgentTask)
                    .where(AgentTask.plan_id == plan.id)
                    .order_by(AgentTask.created_at)
                )
            ).all()
        approvals = {
            a.target_id: a
            for a in (
                await session.scalars(select(Approval).where(Approval.case_id == case.id))
            ).all()
        }
    deadlines = await open_deadlines(db, case.id)
    if deadlines:
        print("\nOPEN DEADLINES")
        for d in deadlines:
            print(f"  {d['id']}  {d['type']}  due {d['due_date']} ({d['timezone']})  {d['rule']}")
            for line in d["explanation"]:
                print(f"      {line}")
    if holds:
        print("\nACTIVE HOLDS")
        for hold in holds:
            print(f"  {hold.id}  {hold.hold_type}  blocks {hold.restricted_capabilities}")
    if tasks:
        print("\nSTEPS")
        for task in tasks:
            refs = task.result_refs or {}
            outcome = refs.get("outcome", "")
            line = f"  {task.status:<9} {task.title}"
            if outcome:
                line += f"  -> {outcome}"
            if refs.get("summary"):
                line += f"  [{refs['summary']}]"
            if task.id in approvals:
                line += f"  (approval {approvals[task.id].status})"
            print(line)


async def send_update(action: Awaitable[object]) -> int:
    try:
        result = await action
    except LanisError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 1
    print(f"ok: {result}")
    return 0


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings.logging)
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        case = await resolve_case(db, args.case)
        if args.command == "start":
            if args.fake:
                await set_fake_vendors(db, case, args.fake)
            client = await connect_temporal(settings.temporal)
            handle = await start_lifecycle(
                client, settings.temporal, case_id=case.id, workflow_key=args.workflow
            )
            print(f"started {handle.id} (needs a running worker: `make worker`)")
            await asyncio.sleep(3)
            await show_status(db, case)
            return 0
        if args.command == "status":
            await show_status(db, case)
            return 0
        by = await user_id_for_email(db, args.by)
        client = await connect_temporal(settings.temporal)
        if args.command == "event":
            return await send_update(
                case_actions.report_event(
                    client,
                    case.id,
                    event_type=args.event,
                    user_id=by,
                    note=args.note,
                    occurred_on=date.fromisoformat(args.occurred_on) if args.occurred_on else None,
                    details=json.loads(args.details) if args.details else {},
                )
            )
        if args.command == "release":
            return await send_update(
                case_actions.release_hold(
                    client, case.id, hold_id=UUID(args.hold), user_id=by, notes=args.note
                )
            )
        return await send_update(
            case_actions.resume(client, case.id, target=args.to, user_id=by, notes=args.note)
        )
    except LanisError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    finally:
        await db.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("case")
    start.add_argument("--workflow", default=None)
    start.add_argument("--fake", action="append", default=[], help="provider=outcome")
    sub.add_parser("status").add_argument("case")
    event = sub.add_parser("event")
    event.add_argument("case")
    event.add_argument("event")
    event.add_argument("--occurred-on", default=None, help="YYYY-MM-DD it happened (dated events)")
    event.add_argument(
        "--details", default=None, help='JSON, e.g. {"channel": "mail", "disputes": ["amount"]}'
    )
    release = sub.add_parser("release")
    release.add_argument("case")
    release.add_argument("hold")
    resume = sub.add_parser("resume")
    resume.add_argument("case")
    resume.add_argument("to")
    for p in (event, release, resume):
        p.add_argument("--by", required=True, help="email of the person doing it")
        p.add_argument("--note", default=None)
    sys.exit(asyncio.run(main(parser.parse_args())))
