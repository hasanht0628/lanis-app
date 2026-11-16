"""Run placement intake for one client file.

Usage:
  make intake client=NPF file="docs/case file/NPF_PLACEMENT_20261102.ygc"
  make intake client=NPF file=... cases=004273887,000263641     (only these case ids)

Calls the configured LLM once per placement to read its notes - this costs money.
Local/test only (development uses synthetic data).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import LanisError
from app.db.session import Database
from app.observability.logging import configure_logging
from app.services.intake import run_intake


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings.logging)
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    only = {c.strip() for c in args.cases.split(",")} if args.cases else None
    db = Database(settings.database)
    try:
        report = await run_intake(
            db,
            client_code=args.client,
            path=Path(args.file),
            llm=settings.llm,
            pii_key=settings.pii_encryption_key.get_secret_value()
            if settings.pii_encryption_key
            else None,
            only_case_ids=only,
            concurrency=args.concurrency,
        )
    except LanisError as exc:
        print(f"Intake failed: {exc}", file=sys.stderr)
        return 1
    finally:
        await db.dispose()

    print(f"\nbatch {report.batch_id} | placement date {report.placement_date}")
    for r in report.results:
        print(f"  {r.external_case_id}  {r.outcome:<6}  {', '.join(r.reason_codes) or '-'}")
    counts = Counter(r.outcome for r in report.results)
    print("\noutcomes: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print(f"LLM usage: {report.usage}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", required=True)
    parser.add_argument("--file", required=True)
    parser.add_argument("--cases", default="")
    parser.add_argument("--concurrency", type=int, default=4)
    sys.exit(asyncio.run(main(parser.parse_args())))
