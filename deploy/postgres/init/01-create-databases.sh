#!/bin/bash
# Runs ONCE, the first time the Postgres data volume is created (official image behaviour).
# To re-run it, wipe the volume: `make reset-all`.
#
# Creates least-privilege roles and separate databases:
#   lanis / lanis_test              owned by role `lanis`     (application)
#   temporal / temporal_visibility  owned by role `temporal`  (Temporal server)
#
# On AWS RDS the equivalent is deploy/postgres/rds-bootstrap.sql (added at deploy time),
# run once by the RDS master user.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v lanis_pw="$LANIS_DB_PASSWORD" \
  -v temporal_pw="$TEMPORAL_DB_PASSWORD" <<'EOSQL'
CREATE ROLE lanis LOGIN PASSWORD :'lanis_pw';
CREATE DATABASE lanis OWNER lanis;
CREATE DATABASE lanis_test OWNER lanis;

CREATE ROLE temporal LOGIN PASSWORD :'temporal_pw';
CREATE DATABASE temporal OWNER temporal;
CREATE DATABASE temporal_visibility OWNER temporal;
EOSQL

# pgvector must be created by a superuser; the app role then just uses it.
for db in lanis lanis_test; do
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$db" \
    -c "CREATE EXTENSION IF NOT EXISTS vector;"
done

# Temporal's visibility schema uses GIN indexes; pre-create the extension it may need.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname temporal_visibility \
  -c "CREATE EXTENSION IF NOT EXISTS btree_gin;"

echo "lanis: databases and roles created"
