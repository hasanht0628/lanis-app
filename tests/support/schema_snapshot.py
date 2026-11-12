"""Catalog snapshot of a database's `public` schema, for exact schema comparison.

Everything is read back through PostgreSQL's own deparsers (format_type, pg_get_expr,
pg_get_constraintdef, pg_get_indexdef, pg_get_triggerdef, pg_get_functiondef), so two schemas
built from different source text compare equal only if PostgreSQL considers them identical.
Objects owned by extensions (pgvector's types/functions) are excluded; alembic_version is ignored.
"""

from __future__ import annotations

from typing import Any

import asyncpg

Snapshot = dict[str, dict[tuple[str, ...], Any]]

_NOT_EXTENSION_MEMBER = """
NOT EXISTS (SELECT 1 FROM pg_depend d
            WHERE d.classid = '{catalog}'::regclass AND d.objid = {oid} AND d.deptype = 'e')
"""

QUERIES: dict[str, str] = {
    "tables": """
        SELECT c.relname, pg_get_userbyid(c.relowner) AS owner, c.relkind::text
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname <> 'alembic_version'
    """,
    "column_order": """
        SELECT c.relname, string_agg(a.attname, ',' ORDER BY a.attnum) AS columns
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname <> 'alembic_version'
          AND a.attnum > 0 AND NOT a.attisdropped
        GROUP BY c.relname
    """,
    "columns": """
        SELECT c.relname, a.attname,
               format_type(a.atttypid, a.atttypmod) AS type,
               a.attnotnull AS not_null,
               pg_get_expr(d.adbin, d.adrelid) AS default_or_generated,
               a.attgenerated::text AS generated,
               a.attidentity::text AS identity
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname <> 'alembic_version'
          AND a.attnum > 0 AND NOT a.attisdropped
    """,
    "constraints": """
        SELECT c.relname, con.conname, con.contype::text AS type,
               pg_get_constraintdef(con.oid, true) AS definition,
               con.condeferrable AS deferrable
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname <> 'alembic_version'
    """,
    "indexes": """
        SELECT tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> 'alembic_version'
    """,
    "triggers": """
        SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid, true) AS definition,
               t.tgenabled::text AS enabled
        FROM pg_trigger t
        JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND NOT t.tgisinternal
    """,
    "functions": f"""
        SELECT p.oid::regprocedure::text AS signature, pg_get_functiondef(p.oid) AS definition
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
          AND {_NOT_EXTENSION_MEMBER.format(catalog="pg_proc", oid="p.oid")}
    """,
    "extensions": """
        SELECT extname, extversion FROM pg_extension WHERE extname <> 'plpgsql'
    """,
    # Anything else that could silently differ: views, sequences, enum/domain types.
    "other_objects": f"""
        SELECT c.relname, c.relkind::text
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('v', 'm', 'S', 'f')
          AND {_NOT_EXTENSION_MEMBER.format(catalog="pg_class", oid="c.oid")}
        UNION ALL
        SELECT t.typname, 'type:' || t.typtype::text
        FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE n.nspname = 'public' AND t.typtype IN ('e', 'd')
          AND {_NOT_EXTENSION_MEMBER.format(catalog="pg_type", oid="t.oid")}
    """,
}

# How many leading columns of each query form the key; the rest is the compared value.
KEY_WIDTH = {
    "tables": 1,
    "column_order": 1,
    "columns": 2,
    "constraints": 2,
    "indexes": 2,
    "triggers": 2,
    "functions": 1,
    "extensions": 1,
    "other_objects": 1,
}


async def take_snapshot(dsn: str) -> Snapshot:
    conn = await asyncpg.connect(dsn)
    try:
        snapshot: Snapshot = {}
        for category, query in QUERIES.items():
            width = KEY_WIDTH[category]
            rows = await conn.fetch(query)
            snapshot[category] = {
                tuple(row[:width]): dict(list(row.items())[width:]) for row in rows
            }
        return snapshot
    finally:
        await conn.close()


def diff_snapshots(expected: Snapshot, actual: Snapshot) -> list[str]:
    """Human-readable differences, empty when the schemas are identical."""
    problems: list[str] = []
    for category in QUERIES:
        exp, act = expected.get(category, {}), actual.get(category, {})
        for key in sorted(exp.keys() | act.keys()):
            label = ".".join(key)
            if key not in act:
                problems.append(f"[{category}] MISSING from migrated: {label} -> {exp[key]}")
            elif key not in exp:
                problems.append(f"[{category}] EXTRA in migrated: {label} -> {act[key]}")
            elif exp[key] != act[key]:
                problems.append(
                    f"[{category}] DIFFERENT {label}:\n"
                    f"    canonical: {exp[key]}\n    migrated:  {act[key]}"
                )
    return problems
