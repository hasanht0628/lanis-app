"""Helpers for durable (Temporal) intake tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg

from tests.support.intake_expectations import PLACEMENT_FILE
from tests.support.scratch_db import app_dsn


def subset_file(tmp_path: Path, case_ids: set[str]) -> Path:
    """A copy of the NPF file with only these placements (same name -> same placement date)."""
    folder = tmp_path / uuid4().hex
    folder.mkdir()
    lines = [
        line
        for line in PLACEMENT_FILE.read_text().splitlines()
        if line[2:11].strip().zfill(9) in case_ids
    ]
    path = folder / PLACEMENT_FILE.name
    path.write_text("\n".join(lines) + "\n")
    return path


async def outcomes_by_case(database: str, batch_id: Any) -> dict[str, tuple[str, list[str]]]:
    conn = await asyncpg.connect(app_dsn(database))
    try:
        rows = await conn.fetch(
            "SELECT DISTINCT ON (normalized_external_case_id) normalized_external_case_id AS c, "
            "status, validation_issues::text AS issues FROM intake_records WHERE batch_id = $1 "
            "ORDER BY normalized_external_case_id, (record_type = '01') DESC, line_number",
            batch_id,
        )
    finally:
        await conn.close()
    status = {"accepted": "ACCEPT", "flagged": "FLAG", "held": "HOLD", "routed": "ROUTE",
              "rejected": "REJECT"}  # fmt: skip
    return {
        r["c"]: (status.get(r["status"], r["status"]), [f["code"] for f in json.loads(r["issues"])])
        for r in rows
    }
