#!/usr/bin/env bash
# One-command local setup for a fresh clone. Safe to re-run.
#   ./scripts/setup.sh        (or: make setup)
#
# 1. checks prerequisites   2. creates .env with random dev passwords
# 3. installs Python deps   4. starts Postgres + Temporal
# 5. runs DB migrations + seeds synthetic data     6. runs the smoke test
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source scripts/lib.sh

MIN_FREE_GB=8

# ------------------------------------------------------------------------------------------
step "1/6 Checking prerequisites"
require_cmd uv "Install: brew install uv  (Linux: curl -LsSf https://astral.sh/uv/install.sh | sh)"
require_cmd docker "macOS: brew install colima docker docker-compose   Linux: https://docs.docker.com/engine/install/"
require_cmd openssl "Install openssl with your package manager."
docker compose version >/dev/null 2>&1 || die "'docker compose' not available. On macOS/Homebrew add
    \"cliPluginsExtraDirs\": [\"/opt/homebrew/lib/docker/cli-plugins\"]
  to ~/.docker/config.json"
ok "docker compose $(docker compose version --short)"

free_gb=$(( $(df -Pk . | awk 'NR==2 {print $4}') / 1024 / 1024 ))
if (( free_gb < MIN_FREE_GB )); then
  warn "Only ${free_gb}GB free disk space (recommended: ${MIN_FREE_GB}GB+)"
else
  ok "${free_gb}GB free disk space"
fi

# Port conflicts only matter if our containers are not already the ones listening.
if command -v lsof >/dev/null 2>&1 && [[ -z "$(docker compose ps -q 2>/dev/null || true)" ]]; then
  for port in "$(env_value POSTGRES_PORT 5433)" 7233 "$(env_value TEMPORAL_UI_PORT 8233)"; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      die "Port $port is already in use by: $(lsof -nP -iTCP:"$port" -sTCP:LISTEN | awk 'NR==2 {print $1}'). Change it in .env or stop that process."
    fi
  done
  ok "Ports are free"
fi

# ------------------------------------------------------------------------------------------
step "2/6 Environment file"
if [[ -f .env ]]; then
  ok ".env already exists - leaving it untouched"
else
  cp .env.example .env
  for var in POSTGRES_SUPERUSER_PASSWORD LANIS_DB_PASSWORD TEMPORAL_DB_PASSWORD; do
    sed -i.bak "s/__${var}__/$(openssl rand -hex 16)/g" .env
  done
  sed -i.bak "s|__PII_ENCRYPTION_KEY__|$(openssl rand -base64 32)|g" .env
  sed -i.bak "s|__TEMPORAL_PAYLOAD_ENCRYPTION_KEY__|$(openssl rand -base64 32)|g" .env
  sed -i.bak "s|__AUTH_DEV_SIGNING_KEY__|$(openssl rand -base64 32)|g" .env
  rm -f .env.bak
  chmod 600 .env
  ok "Created .env with random development passwords"
fi
# Older .env files predate the encryption keys: add any missing one (never overwrite a key).
for key_var in PII_ENCRYPTION_KEY TEMPORAL_PAYLOAD_ENCRYPTION_KEY AUTH_DEV_SIGNING_KEY; do
  if ! grep -qE "^${key_var}=.+" .env; then
    grep -v "^${key_var}=" .env > .env.tmp && mv .env.tmp .env
    echo "${key_var}=$(openssl rand -base64 32)" >> .env
    chmod 600 .env
    ok "Added ${key_var} to .env"
  fi
done

# ------------------------------------------------------------------------------------------
step "3/6 Python dependencies"
uv sync
if command -v npm >/dev/null 2>&1; then
  (cd web && npm ci --no-audit --no-fund >/dev/null) && ok "Web app dependencies installed (make web)"
else
  warn "npm not found - install Node 22+ to run the staff web app (make web-install)"
fi
ok "Python environment ready (.venv)"

# ------------------------------------------------------------------------------------------
step "4/6 Starting Postgres + Temporal + Gotenberg"
scripts/services.sh up

# ------------------------------------------------------------------------------------------
step "5/6 Database migrations + synthetic seed data"
uv run alembic upgrade head
ok "Migrations applied"
uv run python scripts/seed.py
uv run python scripts/load_rules.py
uv run python scripts/load_workflows.py
uv run python scripts/load_templates.py --by attorney@example.com

# ------------------------------------------------------------------------------------------
step "6/6 Smoke test"
uv run python scripts/smoke_test.py

echo
echo "${_BOLD}Setup complete.${_RESET} In separate terminals run:"
echo "  make worker    # Temporal worker"
echo "  make api       # FastAPI on http://localhost:8000  (docs: /docs)"
echo "Then: make smoke-worker   to run a workflow through your running worker."
