#!/usr/bin/env bash
# Start/stop the local Docker services (Postgres + Temporal + Temporal UI + Gotenberg).
#   scripts/services.sh up      start (and start Colima if needed), wait until healthy
#   scripts/services.sh down    stop and remove containers; data volume is KEPT
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source scripts/lib.sh

[[ -f .env ]] || die ".env not found - run scripts/setup.sh first"

case "${1:-}" in
  up)
    ensure_docker
    docker compose pull --quiet
    check_bind_mounts
    docker compose up -d
    wait_for postgres healthy
    wait_for temporal-schema completed
    wait_for temporal healthy
    wait_for temporal-namespace completed
    wait_for temporal-ui running
    wait_for gotenberg healthy
    echo
    ok "Postgres:     localhost:$(env_value POSTGRES_PORT 5433)  (db: lanis)"
    ok "Temporal:     $(env_value TEMPORAL_ADDRESS localhost:7233)"
    ok "Temporal UI:  $(env_value TEMPORAL_UI_URL http://localhost:8233)"
    ok "Gotenberg:    $(env_value GOTENBERG_URL http://localhost:3000)  (HTML -> PDF)"
    ;;
  down)
    docker compose down
    ok "Services stopped (data kept). 'colima stop' frees the VM's memory."
    ;;
  *)
    echo "usage: $0 up|down" >&2
    exit 2
    ;;
esac
