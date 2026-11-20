"""The Alembic-built schema must be IDENTICAL to the canonical V1.2 SQL.

Compares, via PostgreSQL's catalogs: tables (+owner), column order, column types, nullability,
defaults, generated columns, all constraints (PK/FK/unique/check) with names, indexes, triggers,
trigger functions, extensions and any other schema objects. Fresh databases on every run.
"""

from __future__ import annotations

import pytest

from tests.support.schema_snapshot import diff_snapshots, take_snapshot
from tests.support.scratch_db import app_dsn

pytestmark = pytest.mark.integration


async def test_migrated_schema_matches_canonical_sql(canonical_db: str, migrated_db: str) -> None:
    canonical = await take_snapshot(app_dsn(canonical_db))
    migrated = await take_snapshot(app_dsn(migrated_db))

    # Guard against a vacuous comparison (e.g. both databases empty).
    assert len(canonical["tables"]) == 38  # 35 V1.2 + workflow_definitions + 2 template tables
    assert len(canonical["triggers"]) == 17
    assert len(canonical["functions"]) == 7

    problems = diff_snapshots(canonical, migrated)
    assert not problems, f"{len(problems)} schema difference(s):\n" + "\n".join(problems)


async def test_snapshot_detects_a_difference(canonical_db: str) -> None:
    """The comparison itself must be able to fail (protects against a broken snapshot)."""
    canonical = await take_snapshot(app_dsn(canonical_db))
    tampered = {category: dict(items) for category, items in canonical.items()}
    key = ("users", "users_roles_valid_check")
    tampered["constraints"][key] = {**tampered["constraints"][key], "definition": "CHECK (true)"}
    assert diff_snapshots(canonical, tampered)
