#!/usr/bin/env bash
# Reset local data.
#   scripts/reset_db.sh          drop + recreate the APP database (lanis) and re-run migrations.
#                                Temporal's data is untouched.
#   scripts/reset_db.sh --all    delete the whole Postgres volume (app AND Temporal data),
#                                then start everything fresh.
# Add --yes to skip the confirmation prompt.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source scripts/lib.sh

ALL=false; YES=false
for arg in "$@"; do
  case "$arg" in
    --all) ALL=true ;;
    --yes) YES=true ;;
    *) die "unknown option: $arg" ;;
  esac
done

if [[ "$(env_value APP_ENV local)" != "local" ]]; then
  die "Refusing to reset: APP_ENV is not 'local'"
fi

if $ALL; then what="ALL local data (app database AND Temporal workflows)"; else what="the local app database 'lanis'"; fi
if ! $YES; then
  read -r -p "This permanently deletes $what. Type 'reset' to continue: " answer
  [[ "$answer" == "reset" ]] || die "Aborted"
fi

if $ALL; then
  step "Removing containers and the Postgres volume"
  docker compose down -v
  scripts/services.sh up
else
  step "Recreating database 'lanis'"
  ensure_docker
  docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d postgres \
    -c "DROP DATABASE IF EXISTS lanis WITH (FORCE);" \
    -c "CREATE DATABASE lanis OWNER lanis;"
  docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d lanis \
    -c "CREATE EXTENSION IF NOT EXISTS vector;"
  ok "Database recreated"
fi

step "Applying migrations"
uv run alembic upgrade head
step "Seeding synthetic data"
uv run python scripts/seed.py
step "Loading firm rules"
uv run python scripts/load_rules.py
step "Loading workflow definitions"
uv run python scripts/load_workflows.py
step "Loading document templates (approved by the synthetic seed attorney)"
uv run python scripts/load_templates.py --by attorney@example.com
ok "Done"
