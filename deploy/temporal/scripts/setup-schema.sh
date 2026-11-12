#!/bin/sh
# Creates or upgrades Temporal's schema in the `temporal` and `temporal_visibility` databases.
# The databases themselves are created by deploy/postgres/init (locally) or the RDS bootstrap.
#
# Safe to re-run: if a database already has a schema, it is only upgraded to the latest version.
# Adapted from temporalio/samples-server compose/scripts/setup-postgres.sh.
set -eu

: "${POSTGRES_SEEDS:?POSTGRES_SEEDS is required}"
: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${SQL_PASSWORD:?SQL_PASSWORD is required}"

PORT="${DB_PORT:-5432}"
SCHEMA_ROOT=/etc/temporal/schema/postgresql/v12

sql_tool() {
  temporal-sql-tool --plugin postgres12 --ep "$POSTGRES_SEEDS" -u "$POSTGRES_USER" -p "$PORT" "$@"
}

setup_db() {
  db="$1"
  versioned_dir="$2"
  # update-schema only succeeds on an already-initialised database.
  if sql_tool --db "$db" update-schema -d "$versioned_dir" >/tmp/update-"$db".log 2>&1; then
    echo "[$db] existing schema is up to date"
  else
    echo "[$db] no schema found - initialising"
    sql_tool --db "$db" setup-schema -v 0.0
    sql_tool --db "$db" update-schema -d "$versioned_dir"
    echo "[$db] schema created"
  fi
}

echo "Waiting for PostgreSQL at $POSTGRES_SEEDS:$PORT ..."
nc -z -w 10 "$POSTGRES_SEEDS" "$PORT"

setup_db temporal "$SCHEMA_ROOT/temporal/versioned"
setup_db temporal_visibility "$SCHEMA_ROOT/visibility/versioned"
echo "Temporal schema setup complete"
