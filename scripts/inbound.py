"""Inbound documents (docs/inbound_documents.md): ingest, the verification queue, decisions.

  make ingest file=<pdf> source=mail|email|court|vendor [received=YYYY-MM-DD]
  make inbox [all=1]                              waiting items, most urgent first
  make inbox-show item=<id>                       the proposal with its citations; writes the PDF
  make inbox-decide item=<id> by=<email> action=confirm|correct|reject|media
       [type=<document type>] [case=<case number>] [fields='{"answer_type": "denial"}']
       [events=answer_filed,counterclaim_filed] [occurred_on=YYYY-MM-DD] [kind=<media kind>]
       [reason="..."]

The agent's proposal never moves a case: only a decision here reports a verified event (D74).
`inbox-show` writes the PDF to .data/review/ (synthetic data only: NOT encrypted). Local/test only.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from datetime import date
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from temporalio.client import WorkflowUpdateFailedError

from app.core.config import PROJECT_ROOT, get_settings
from app.core.errors import ConflictError, LanisError
from app.db.models import Case, IngestionItem
from app.db.session import Database
from app.orchestration.client import connect_temporal
from app.orchestration.starters import start_inbound
from app.services import inbound
from app.services.approvals import innermost_message, user_id_for_email
from app.storage import object_store
from app.workflows.contracts.inbound import InboundDecisionInput
from app.workflows.inbound import InboundDocumentWorkflow, inbound_workflow_id

REVIEW_DIR = PROJECT_ROOT / ".data" / "review"


def read_file(name: str) -> bytes:
    return Path(name).expanduser().read_bytes()


async def show(db: Database, item_id: UUID) -> int:
    settings = get_settings()
    async with db.session() as session:
        item = await session.get(IngestionItem, item_id)
        if item is None:
            print("No such item", file=sys.stderr)
            return 1
        numbers = {c.id: c.case_number for c in (await session.scalars(select(Case))).all()}
    meta = item.metadata_ or {}
    out = REVIEW_DIR / f"inbound-{item.id}.pdf"
    pdf = await object_store(settings).get_bytes(item.raw_storage_key)
    await asyncio.to_thread(REVIEW_DIR.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(out.write_bytes, pdf)
    proposal, extraction = meta.get("proposal") or {}, meta.get("extraction") or {}
    print(f"item {item.id}  source {meta.get('source')}  received {meta.get('received_on')}  "
          f"status {item.status}\nPDF: {out}")  # fmt: skip
    print(f"type: {item.classification}  confidence: {proposal.get('confidence')}  "
          f"{extraction.get('unsure_reason') or ''}")  # fmt: skip
    print(f"match: {item.match_status} (rule {meta.get('match_rule')})")
    for c in item.candidate_matches or []:
        print(f"  candidate {c['case_number']}  via {', '.join(c['rules'])}")
    for e in proposal.get("events") or []:
        tag = "PROTECTIVE" if e["protective"] else ""
        print(f"event: {e['event_type']} {tag} ({e['origin']}) occurred_on {e['occurred_on']}")
        print(f"  details: {json.dumps(e['details'])}")
    if proposal.get("media_kind"):
        print(f"account media, kind {proposal['media_kind']}")
    cites = extraction.get("citations") or {}
    for name, value in (extraction.get("fields") or {}).items():
        c = cites.get(name) or {}
        print(f'field {name} = {value!r}   [p{c.get("page")}: "{c.get("quote")}"]')
    for name, reason in (extraction.get("missing") or {}).items():
        print(f"field {name}: MISSING ({reason})")
    for s in extraction.get("signals") or []:
        print(f'signal {s["kind"]}   [p{s["citation"]["page"]}: "{s["citation"]["quote"]}"]')
    for i in extraction.get("identifiers") or []:
        print(f"identifier {i['kind']} = {i['value']!r}   [p{i['citation']['page']}]")
    for r in meta.get("reports") or []:
        case = numbers.get(UUID(r["case_id"]), r["case_id"])
        if r.get("error"):
            print(f"unverified {r['event_type']} on {case}: not reported ({r['error']})")
        else:
            print(f"unverified {r['event_type']} on {case}: hold {r.get('hold_id')}")
    for p in (proposal.get("problems") or []) + (extraction.get("problems") or []):
        print(f"problem: {p}")
    if meta.get("decision"):
        print(f"decision: {json.dumps(meta['decision'], default=str)[:2000]}")
    return 0


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        if args.command == "ingest":
            data = await asyncio.to_thread(read_file, args.file)
            received = date.fromisoformat(args.received) if args.received else date.today()
            done = await inbound.ingest(
                db, settings, data=data, source=args.source, received_on=received
            )
            print(f"item {done.item_id} ({'new' if done.created else 'already ingested'})")
            # Still `received`: the workflow never started (Temporal was down) or has not
            # moved the item yet. A workflow that is already running is success.
            if done.status == "received":
                client = await connect_temporal(settings.temporal)
                with contextlib.suppress(ConflictError):
                    await start_inbound(client, settings.temporal, done.item_id)
                print(f"processing: workflow {inbound_workflow_id(done.item_id)}")
            return 0
        if args.command == "inbox":
            rows = await inbound.inbox(db, include_decided=args.all)
            for r in rows:
                due = r["due_at"].isoformat(timespec="minutes") if r["due_at"] else "-"
                print(f"{r['item_id']}  {r['received_on']}  {r['source']:<6} {r['status']:<14} "
                      f"{r['type'] or '-':<32} case {r['case'] or r['match_status']:<12} "
                      f"holds {r['protective_holds']}  due {due}"
                      f"{'  OVERDUE' if r['overdue'] else ''}")  # fmt: skip
            print(f"{len(rows)} item(s)")
            return 0
        if args.command == "show":
            return await show(db, UUID(args.item))
        by = await user_id_for_email(db, args.by)
        decision = InboundDecisionInput(
            action=args.action,
            user_id=by,
            document_type=args.type,
            case_number=args.case,
            fields=json.loads(args.fields) if args.fields else None,
            events=args.events.split(",") if args.events else None,
            occurred_on=date.fromisoformat(args.occurred_on) if args.occurred_on else None,
            kind=args.kind,
            reason=args.reason,
        )
        client = await connect_temporal(settings.temporal)
        handle = client.get_workflow_handle(inbound_workflow_id(args.item))
        try:
            result = await handle.execute_update(InboundDocumentWorkflow.decide, decision)
        except WorkflowUpdateFailedError as exc:
            print(f"Refused: {innermost_message(exc)}", file=sys.stderr)
            return 1
        print(f"{result['action']}: confirmed {json.dumps(result['confirmed'], default=str)}; "
              f"holds released {len(result['holds_released'])}, "
              f"waiting for a release role {len(result['holds_pending_release'])}")  # fmt: skip
        return 0
    except LanisError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    finally:
        await db.dispose()


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    i = sub.add_parser("ingest")
    i.add_argument("--file", required=True)
    i.add_argument("--source", required=True, choices=["mail", "email", "court", "vendor"])
    i.add_argument("--received")
    b = sub.add_parser("inbox")
    b.add_argument("--all", action="store_true")
    s = sub.add_parser("show")
    s.add_argument("--item", required=True)
    d = sub.add_parser("decide")
    d.add_argument("--item", required=True)
    d.add_argument("--by", required=True)
    d.add_argument("--action", required=True, choices=["confirm", "correct", "reject", "media"])
    for name in ("type", "case", "fields", "events", "occurred_on", "kind", "reason"):
        d.add_argument(f"--{name}")
    return p


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parser().parse_args())))
