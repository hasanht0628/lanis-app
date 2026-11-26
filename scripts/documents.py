"""Dev tool: documents waiting for approval, and viewing the exact PDF (Phase 5: an authed API).

  make doc-approvals                                   pending document approvals
  make doc-show document=<id> [by=<email>]             write the PDF to .data/review/ to open it
  make decide approval=<id> decision=approve|reject|request_changes reviewer=<email> notes="..."

`doc-show` decrypts the stored PDF, checks it against the document's sha256 and writes it to
.data/review/ (synthetic data only: the file on disk is NOT encrypted). With `by=`, it records
who viewed which exact file (`document.viewed`). Local/test only.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

from app.core.config import PROJECT_ROOT, get_settings
from app.core.errors import LanisError
from app.db.session import Database
from app.services.approvals import list_pending, user_id_for_email
from app.services.document_approvals import export_for_review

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
    sys.exit(asyncio.run(main(parser.parse_args())))
