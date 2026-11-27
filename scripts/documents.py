"""Dev tool: documents waiting for approval, and viewing the exact PDF (Phase 5: an authed API).

  make doc-approvals                                   pending document approvals
  make doc-show document=<id> [by=<email>]             write the PDF to .data/review/ to open it
  make doc-attach case=<case> file=<pdf> kind=<kind> title="..." by=<email>   attach an account doc
  make doc-list case=<case>                            a case's documents (letters + account docs)
  make decide approval=<id> decision=approve|reject|request_changes reviewer=<email> notes="..."

`doc-show` decrypts the stored PDF, checks it against the document's sha256 and writes it to
.data/review/ (synthetic data only: the file on disk is NOT encrypted). With `by=`, it records
who viewed which exact file (`document.viewed`). Local/test only.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.core.config import PROJECT_ROOT, get_settings
from app.core.errors import LanisError
from app.db.models import Case
from app.db.session import Database
from app.services.approvals import list_pending, user_id_for_email
from app.services.document_approvals import export_for_review
from app.services.documents import attach_account_document, case_documents

REVIEW_DIR = PROJECT_ROOT / ".data" / "review"


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        if args.command == "list":
            pending = await list_pending(db, documents_only=True)
            if not pending:
                print("No documents waiting for approval.")
            for p in pending:
                print(
                    f"{p.approval_id}  {p.case_number}  {p.approval_type}  "
                    f"document {p.document_id}  sha256 {(p.sha256 or '')[:12]}  "
                    f"({p.requested_at:%Y-%m-%d %H:%M})"
                )
                print(f"    {p.summary}")
            return 0
        if args.command in ("attach", "cases"):
            async with db.session() as session:
                case_id = await session.scalar(select(Case.id).where(Case.case_number == args.case))
            if case_id is None:
                print(f"No case {args.case}", file=sys.stderr)
                return 1
            if args.command == "attach":
                data = await asyncio.to_thread(Path(args.file).read_bytes)
                made = await attach_account_document(
                    db, settings, case_id=case_id, data=data, kind=args.kind, title=args.title,
                    attached_by=await user_id_for_email(db, args.by),
                )  # fmt: skip
                print(f"attached {made.document_id}  sha256 {made.sha256}")
                return 0
            for d in await case_documents(db, case_id):
                print(
                    f"{d.id}  {d.document_type:<14} v{d.version}  {d.status:<8} "
                    f"sha256 {d.sha256[:12]}  {d.title}"
                )
            return 0
        viewer = await user_id_for_email(db, args.by) if args.by else None
        path, document = await export_for_review(
            db, settings, UUID(args.document), REVIEW_DIR, viewer_user_id=viewer
        )
        print(f"{path}")
        print(f"  {document.document_type} v{document.version}  status {document.status}")
        print(f"  sha256 {document.sha256} (checked against the stored file)")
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
    show = sub.add_parser("show")
    show.add_argument("--document", required=True)
    show.add_argument("--by", help="reviewer email: records who viewed the file")
    attach = sub.add_parser("attach")
    attach.add_argument("--case", required=True)
    attach.add_argument("--file", required=True)
    attach.add_argument("--kind", required=True)
    attach.add_argument("--title", required=True)
    attach.add_argument("--by", required=True, help="email of the person attaching it")
    sub.add_parser("cases").add_argument("--case", required=True)
    sys.exit(asyncio.run(main(parser.parse_args())))
