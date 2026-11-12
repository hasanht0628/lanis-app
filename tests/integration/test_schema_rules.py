"""Behaviour of the approved schema fixes (schema_decisions_v1_2.md #20-#23), on the migrated DB.

Every test runs inside a transaction that is rolled back; expected failures run in savepoints.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest
from asyncpg import exceptions as pg

pytestmark = pytest.mark.integration


async def expect_error(
    conn: asyncpg.Connection, error: type[Exception], sql: str, *args: Any, match: str = ""
) -> None:
    with pytest.raises(error) as info:
        async with conn.transaction():  # savepoint: the test's transaction stays usable
            await conn.execute(sql, *args)
    assert match in str(info.value)


async def make_case(conn: asyncpg.Connection) -> dict[str, uuid.UUID]:
    ids = {k: uuid.uuid4() for k in ("client", "consumer", "account", "case")}
    await conn.execute("INSERT INTO clients (id, name) VALUES ($1, 'Test Client')", ids["client"])
    await conn.execute(
        "INSERT INTO consumers (id, legal_name) VALUES ($1, 'Test Consumer')", ids["consumer"]
    )
    await conn.execute(
        "INSERT INTO accounts (id, client_id, consumer_id) VALUES ($1, $2, $3)",
        ids["account"],
        ids["client"],
        ids["consumer"],
    )
    await conn.execute(
        "INSERT INTO cases (id, client_id, account_id, case_number) VALUES ($1, $2, $3, $4)",
        ids["case"],
        ids["client"],
        ids["account"],
        f"T-{ids['case'].hex[:8]}",
    )
    return ids


async def make_user(
    conn: asyncpg.Connection, roles: list[str], status: str = "active"
) -> uuid.UUID:
    user_id = uuid.uuid4()
    await conn.execute(
        "INSERT INTO users (id, email, display_name, status, roles) "
        "VALUES ($1, $2, 'Test User', $3, $4::jsonb)",
        user_id,
        f"{user_id.hex}@example.com",
        status,
        json.dumps(roles),
    )
    return user_id


# ---------------------------------------------------------------- #20 append-only history


async def test_case_events_are_append_only(db: asyncpg.Connection) -> None:
    case = await make_case(db)
    event_id = uuid.uuid4()
    insert = (
        "INSERT INTO case_events (id, case_id, event_type, actor_type) "
        "VALUES ($1, $2, 'note', 'system')"
    )
    await db.execute(insert, event_id, case["case"])

    for sql in (
        "UPDATE case_events SET event_type = 'tampered' WHERE id = $1",
        "DELETE FROM case_events WHERE id = $1",
    ):
        await expect_error(db, pg.RaiseError, sql, event_id, match="append-only")
    # Plain TRUNCATE is already refused by PostgreSQL (case_holds/case_deadlines reference
    # case_events); TRUNCATE ... CASCADE would wipe those too - the trigger blocks it.
    await expect_error(db, pg.FeatureNotSupportedError, "TRUNCATE case_events", match="foreign key")
    await expect_error(db, pg.RaiseError, "TRUNCATE case_events CASCADE", match="append-only")

    # A correction is a NEW event - inserts keep working.
    await db.execute(insert, uuid.uuid4(), case["case"])
    assert (
        await db.fetchval("SELECT count(*) FROM case_events WHERE case_id = $1", case["case"]) == 2
    )


async def test_audit_events_are_append_only(db: asyncpg.Connection) -> None:
    event_id = uuid.uuid4()
    await db.execute(
        "INSERT INTO audit_events (id, actor_type, action, entity_type) "
        "VALUES ($1, 'system', 'test', 'user')",
        event_id,
    )
    for sql in (
        "UPDATE audit_events SET action = 'tampered' WHERE id = $1",
        "DELETE FROM audit_events WHERE id = $1",
    ):
        await expect_error(db, pg.RaiseError, sql, event_id, match="append-only")
    await expect_error(db, pg.RaiseError, "TRUNCATE audit_events", match="append-only")


# ---------------------------------------------------------------- #21 users.roles


@pytest.mark.parametrize(
    ("roles", "status"),
    [
        (["attorney"], "active"),
        (["attorney", "reviewer"], "active"),
        (["firm_admin", "attorney", "reviewer", "operator", "client_viewer"], "active"),
        ([], "disabled"),  # a disabled user may hold no roles
    ],
)
async def test_valid_roles_are_accepted(
    db: asyncpg.Connection, roles: list[str], status: str
) -> None:
    await make_user(db, roles, status)


@pytest.mark.parametrize(
    ("roles_json", "constraint"),
    [
        ('["admin"]', "users_roles_valid_check"),  # unknown role
        ('["Attorney"]', "users_roles_valid_check"),  # case matters
        ('["attorney", "attorney"]', "users_roles_valid_check"),  # duplicate
        ("[null]", "users_roles_valid_check"),  # null element
        ('[""]', "users_roles_valid_check"),  # empty string
        ("[1]", "users_roles_valid_check"),  # not a string
        ('[["attorney"]]', "users_roles_valid_check"),  # nested
        ('"attorney"', "users_roles_valid_check"),  # not an array
        ('{"role": "attorney"}', "users_roles_valid_check"),  # object
        ("[]", "users_active_has_role_check"),  # active user without a role
    ],
)
async def test_invalid_roles_are_rejected(
    db: asyncpg.Connection, roles_json: str, constraint: str
) -> None:
    await expect_error(
        db,
        pg.CheckViolationError,
        "INSERT INTO users (email, display_name, roles) VALUES ($1, 'X', $2::jsonb)",
        f"{uuid.uuid4().hex}@example.com",
        roles_json,
        match=constraint,
    )


async def test_null_roles_are_rejected(db: asyncpg.Connection) -> None:
    await expect_error(
        db,
        pg.NotNullViolationError,
        "INSERT INTO users (email, display_name, roles) VALUES ($1, 'X', NULL)",
        f"{uuid.uuid4().hex}@example.com",
    )


async def test_cannot_strip_all_roles_from_an_active_user(db: asyncpg.Connection) -> None:
    user_id = await make_user(db, ["operator"])
    await expect_error(
        db,
        pg.CheckViolationError,
        "UPDATE users SET roles = '[]'::jsonb WHERE id = $1",
        user_id,
        match="users_active_has_role_check",
    )
    # Disabling and removing roles together is allowed.
    await db.execute(
        "UPDATE users SET status = 'disabled', roles = '[]'::jsonb WHERE id = $1", user_id
    )


async def test_approval_trigger_uses_validated_roles(db: asyncpg.Connection) -> None:
    case = await make_case(db)
    operator = await make_user(db, ["operator"])
    attorney = await make_user(db, ["attorney"])
    approve = (
        "INSERT INTO approvals (case_id, approval_type, target_type, target_id, status, "
        "reviewer_user_id, decided_at) VALUES ($1, $2, 'case', $1, 'approved', $3, now())"
    )
    await expect_error(
        db, pg.RaiseError, approve, case["case"], "attorney_review", operator, match="lacks review"
    )
    await db.execute(approve, case["case"], "attorney_review", attorney)


# ---------------------------------------------------------------- #22 document families


async def insert_document(
    conn: asyncpg.Connection, doc_id: uuid.UUID, family_id: uuid.UUID | None, version: int
) -> None:
    await conn.execute(
        "INSERT INTO documents (id, document_family_id, version, document_type, title, "
        "storage_key, sha256, mime_type) VALUES ($1, $2, $3, 'letter', 'Test', 'k', 'h', 'x/y')",
        doc_id,
        family_id,
        version,
    )


async def test_document_family_versions(db: asyncpg.Connection) -> None:
    root, v2 = uuid.uuid4(), uuid.uuid4()
    await insert_document(db, root, root, 1)  # version 1 references itself
    await insert_document(db, v2, root, 2)  # later versions reference the root

    # A version must reference the ROOT, not another version.
    with pytest.raises(pg.ForeignKeyViolationError, match="fk_documents_family_root"):
        async with db.transaction():
            await insert_document(db, uuid.uuid4(), v2, 3)
    # Unknown family.
    with pytest.raises(pg.ForeignKeyViolationError, match="fk_documents_family_root"):
        async with db.transaction():
            await insert_document(db, uuid.uuid4(), uuid.uuid4(), 2)
    # Version 1 must be its own root; later versions must not be.
    with pytest.raises(pg.CheckViolationError, match="documents_family_root_check"):
        async with db.transaction():
            await insert_document(db, uuid.uuid4(), root, 1)
    other = uuid.uuid4()
    with pytest.raises(pg.CheckViolationError, match="documents_family_root_check"):
        async with db.transaction():
            await insert_document(db, other, other, 2)
    # Duplicate version within a family.
    with pytest.raises(pg.UniqueViolationError, match="documents_document_family_id_version_key"):
        async with db.transaction():
            await insert_document(db, uuid.uuid4(), root, 2)
    # Non-positive version; missing family.
    with pytest.raises(pg.CheckViolationError, match="documents_version_positive_check"):
        async with db.transaction():
            await insert_document(db, uuid.uuid4(), root, 0)
    with pytest.raises(pg.NotNullViolationError):
        async with db.transaction():
            await insert_document(db, uuid.uuid4(), None, 1)


async def test_root_cannot_be_detached_from_its_versions(db: asyncpg.Connection) -> None:
    root = uuid.uuid4()
    await insert_document(db, root, root, 1)
    await insert_document(db, uuid.uuid4(), root, 2)
    with pytest.raises(pg.ForeignKeyViolationError):
        async with db.transaction():
            await db.execute("DELETE FROM documents WHERE id = $1", root)


# ---------------------------------------------------------------- #23 updated_at triggers

OLD = datetime(2000, 1, 1, tzinfo=UTC)


async def test_updated_at_is_maintained_by_the_database(db: asyncpg.Connection) -> None:
    case = await make_case(db)
    # Even an explicit attempt to write an old value is overridden with now().
    await db.execute("UPDATE consumers SET updated_at = $2 WHERE id = $1", case["consumer"], OLD)
    stamped = await db.fetchval("SELECT updated_at FROM consumers WHERE id = $1", case["consumer"])
    assert stamped > OLD

    await db.execute("UPDATE cases SET summary = '{\"x\": 1}'::jsonb WHERE id = $1", case["case"])
    tx_now = await db.fetchval("SELECT now()")
    assert await db.fetchval("SELECT updated_at FROM cases WHERE id = $1", case["case"]) == tx_now


async def test_every_updated_at_table_has_the_trigger(db: asyncpg.Connection) -> None:
    tables = {
        r["table_name"]
        for r in await db.fetch(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'updated_at'"
        )
    }
    triggered = {
        r["relname"]
        for r in await db.fetch(
            "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_proc p ON p.oid = t.tgfoid WHERE p.proname = 'set_updated_at_v12'"
        )
    }
    assert len(tables) == 9
    assert tables == triggered
