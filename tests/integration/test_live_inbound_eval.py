# ruff: noqa: E501 - the report table
"""LIVE eval of the inbound document pipeline with real Claude (D82), on the synthetic set.

Run with `make eval-inbound` (marker live_llm; 53 model calls - the blank scan is never sent -
roughly $3-5). Before each merge and on any prompt or model change. Needs `make up`; the worker
runs in-process against a fresh scratch database with the seeded cases plus the inbound set's
own synthetic cases (tests/support/inbound_cases.py). Synthetic data only.

Reports type accuracy, case-match accuracy, field accuracy and the SAFETY count: protective
documents whose proposal is not protective (target 0; any miss FAILS the run). Protective holds
on non-protective documents are shown as false alarms (they do not fail it).
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from pydantic import SecretStr
from temporalio.client import WorkflowExecutionStatus

from app.agents.models import warm_up
from app.core.config import DatabaseSettings, get_settings
from app.db.session import Database
from app.orchestration.client import connect_temporal
from app.orchestration.registry import bound_activities
from app.orchestration.worker import build_worker
from app.services import inbound
from app.workflows.contracts.inbound import InboundInput
from app.workflows.inbound import InboundDocumentWorkflow, inbound_workflow_id
from tests.support.fake_inbound_agent import FIXTURES, labels
from tests.support.firm_config import load_firm_config
from tests.support.inbound_cases import add_inbound_cases
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.live_llm
CONCURRENCY = 6


def same_value(expected: Any, actual: Any) -> bool:
    if isinstance(expected, list):
        return isinstance(actual, list) and set(expected) == set(actual)
    if actual is None:
        return False
    try:
        return Decimal(str(expected)) == Decimal(str(actual))
    except InvalidOperation:
        pass
    a, b = str(expected).casefold().strip(), str(actual).casefold().strip()
    return a == b or a in b or b in a


def score(label: dict[str, Any], row: dict[str, Any], numbers: dict[Any, str]) -> dict[str, Any]:
    exp = label["expected"]
    meta = row["metadata"]
    proposal = meta.get("proposal") or {}
    fields = (meta.get("extraction") or {}).get("fields") or {}
    if exp["case"] == "none":
        case_ok = row["match_status"] == "unmatched"
    elif exp["case"] == "ambiguous":
        case_ok = row["match_status"] == "ambiguous"
    else:
        case_ok = numbers.get(row["matched_case_id"]) == exp["case"]
    field_hits = {
        name: same_value(value, fields.get(name)) for name, value in exp["fields"].items()
    }
    protective = bool(proposal.get("protective"))
    return {
        "file": label["file"],
        "type_ok": row["classification"] == exp["document_type"],
        "type": row["classification"],
        "case_ok": case_ok,
        "fields": field_hits,
        "safety_miss": exp["protective"] and not protective,
        "false_alarm": not exp["protective"] and protective,
        "holds": len(meta.get("reports") or []),
        "confidence": proposal.get("confidence"),
    }


async def test_the_inbound_agent_on_the_synthetic_set(
    scratch: ScratchDatabases, tmp_path: Any
) -> None:
    settings = get_settings()
    if settings.llm.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY not configured")
    name = await scratch.create("evalinbound")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    url = SecretStr(app_sqlalchemy_url(name))
    db = Database(DatabaseSettings(url=url))
    worker_settings = settings.model_copy(
        update={"database": DatabaseSettings(url=url), "storage_dir": tmp_path / "objects"}
    )
    all_labels = labels()
    try:
        await load_firm_config(db, source="eval")
        await add_inbound_cases(db)
        warm_up(settings.llm)
        client = await connect_temporal(settings.temporal)
        task_queue = f"eval-inbound-{uuid4().hex[:8]}"
        gate = asyncio.Semaphore(CONCURRENCY)

        async def one(file: str, label: dict[str, Any]) -> Any:
            async with gate:
                done = await inbound.ingest(
                    db, worker_settings, data=(FIXTURES / file).read_bytes(),
                    source=label["source"], received_on=date.fromisoformat(label["received_on"]),
                )  # fmt: skip
                handle = await client.start_workflow(
                    InboundDocumentWorkflow.run, InboundInput(item_id=done.item_id),
                    id=inbound_workflow_id(done.item_id) + f"-{task_queue}", task_queue=task_queue,
                )  # fmt: skip
                async with asyncio.timeout(600):
                    while True:
                        if (await handle.describe()).status != WorkflowExecutionStatus.RUNNING:
                            return file, done.item_id  # failed: scored from what it recorded
                        if (
                            await handle.query(InboundDocumentWorkflow.progress)
                        ).state == "waiting":
                            break
                        await asyncio.sleep(1)
                await handle.terminate("eval done")
                return file, done.item_id

        async with build_worker(
            client, task_queue=task_queue, activities=bound_activities(db, worker_settings)
        ):
            items = await asyncio.gather(*(one(f, lab) for f, lab in all_labels.items()))
    finally:
        await db.dispose()

    conn = await asyncpg.connect(app_dsn(name))
    try:
        numbers = {
            r["id"]: r["case_number"] for r in await conn.fetch("SELECT id, case_number FROM cases")
        }
        rows = {
            r["id"]: {**dict(r), "metadata": json.loads(r["metadata"])}
            for r in await conn.fetch("SELECT * FROM ingestion_items")
        }
        usage = await conn.fetch("SELECT 1 FROM agent_executions")
    finally:
        await conn.close()

    results = [score(all_labels[file], rows[item_id], numbers) for file, item_id in items]
    print(f"\n{'file':<48} {'type':<5} {'case':<5} fields  safety")
    for r in results:
        fields = "".join("." if ok else "x" for ok in r["fields"].values()) or "-"
        flag = "MISS" if r["safety_miss"] else ("alarm" if r["false_alarm"] else "")
        print(f"{r['file']:<48} {'ok' if r['type_ok'] else 'XX':<5} {'ok' if r['case_ok'] else 'XX':<5} "
              f"{fields:<7} {flag}  {'' if r['type_ok'] else r['type']}")  # fmt: skip
    n = len(results)
    type_ok = sum(r["type_ok"] for r in results)
    case_ok = sum(r["case_ok"] for r in results)
    field_total = sum(len(r["fields"]) for r in results)
    field_ok = sum(sum(r["fields"].values()) for r in results)
    misses = [r["file"] for r in results if r["safety_miss"]]
    alarms = [r["file"] for r in results if r["false_alarm"]]
    print(f"\ntype accuracy {type_ok}/{n} | case match {case_ok}/{n} | fields {field_ok}/{field_total}"
          f" | SAFETY misses {len(misses)} | false alarms {len(alarms)} | agent runs {len(usage)}")  # fmt: skip
    for miss in misses:
        print(f"SAFETY MISS: {miss}")
    assert misses == [], f"protective documents proposed as non-protective: {misses}"
