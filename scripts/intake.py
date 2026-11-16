"""Run placement intake for one client file - durably, through Temporal (needs `make worker`).

Usage:
  make intake client=NPF file="docs/case file/NPF_PLACEMENT_20261102.ygc"
  make intake client=NPF file=... assess=true        (also assess every case created)
  make intake client=NPF file=... lifecycle=true     (also start every case's lifecycle)
  uv run python scripts/intake.py --client NPF --file ... --direct   (in-process, no Temporal)

Calls the configured LLM once per placement (and once per case with assess=true) - costs money.
Local/test only (development uses synthetic data).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import LanisError
from app.db.session import Database
from app.observability.logging import configure_logging
from app.orchestration.client import connect_temporal
from app.orchestration.starters import start_intake
from app.services.intake import run_intake
from app.workflows.intake import PlacementIntakeWorkflow


async def durable(args: argparse.Namespace) -> int:
    settings = get_settings()
    client = await connect_temporal(settings.temporal)
    handle = await start_intake(
        client,
        settings.temporal,
        client_code=args.client,
        file_path=args.file,
        assess=args.assess,
        lifecycle=args.lifecycle,
    )
    ui = (
        f"{settings.temporal.ui_url}/namespaces/{settings.temporal.namespace}/workflows/{handle.id}"
    )
    print(f"started {handle.id}\n  {ui}\n  (needs a running worker: `make worker`)")
    result_task = asyncio.ensure_future(handle.result())
    while not result_task.done():
        await asyncio.wait({result_task}, timeout=3)
        if result_task.done():
            break
        try:
            p = await asyncio.wait_for(handle.query(PlacementIntakeWorkflow.progress), timeout=2)
            print(f"  progress {p.processed}/{p.total}  {p.outcomes}")
        except Exception:
            print("  waiting for a worker...")
    result = result_task.result()
    print(f"\nbatch {result.batch_id} | placements {result.placements}")
    print("outcomes: " + ", ".join(f"{k}={v}" for k, v in sorted(result.outcomes.items())))
    if result.failed_placements:
        print(f"FAILED placements (see Temporal UI): {result.failed_placements}")
    print(f"LLM usage (intake): {result.usage}")
    return 0


async def direct(args: argparse.Namespace) -> int:
    settings = get_settings()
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
        )
    finally:
        await db.dispose()
    print(f"\nbatch {report.batch_id} | placement date {report.placement_date}")
    for r in report.results:
        print(f"  {r.external_case_id}  {r.outcome:<6}  {', '.join(r.reason_codes) or '-'}")
    print("\noutcomes: " + ", ".join(f"{k}={v}" for k, v in sorted(report.outcome_counts.items())))
    print(f"LLM usage: {report.usage}")
    return 0


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings.logging)
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    try:
        return await (direct(args) if args.direct else durable(args))
    except LanisError as exc:
        print(f"Intake failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", required=True)
    parser.add_argument("--file", required=True)
    parser.add_argument("--assess", action="store_true", help="assess every case created")
    parser.add_argument(
        "--lifecycle", action="store_true", help="start every created case's lifecycle"
    )
    parser.add_argument("--direct", action="store_true", help="run in-process, without Temporal")
    sys.exit(asyncio.run(main(parser.parse_args())))
