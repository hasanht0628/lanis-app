# Lanis

AI-native debt collections law firm platform: **PydanticAI** agents, **Temporal** durable workflows,
**PostgreSQL + pgvector**, **FastAPI**. Inference via **Amazon Bedrock**.

> Status: **Phase 1 - local foundation** (Postgres, Temporal, FastAPI, worker, test workflow).
> Database schema (Phase 2) and agents (Phase 3+) come next.
> Architecture inputs: [docs/ai_law_firm_claude_code_architecture_v1_2/](docs/ai_law_firm_claude_code_architecture_v1_2/)

## How it fits together

```
 FastAPI (uv, :8000) ──┐                        ┌── Postgres 17 + pgvector (Docker, :5433)
                       ├── start / signal ──►  Temporal server (Docker, :7233) ──► UI (:8233)
 Worker  (uv)  ◄───────┘    poll tasks              │ persists to its own DBs in the same Postgres
   └── workflows (deterministic) + activities (DB, LLM, network) ──► Postgres (app data)
```

- **Postgres** is the system of record (cases, approvals, events). **Temporal** owns execution
  state (waits, retries, timers). Workflow payloads carry IDs only - never consumer PII.
- Postgres and Temporal run in Docker. FastAPI and the worker run natively for hot reload.
- **AWS later:** Postgres → RDS (`DATABASE_URL`, `DATABASE_SSL_MODE=verify-full`); Temporal, API and
  worker on one server. Only environment variables change.

## Prerequisites

| Tool | macOS | Linux |
|---|---|---|
| uv | `brew install uv` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Docker engine | `brew install colima docker docker-compose` | Docker Engine + compose plugin |

macOS/Homebrew: make `docker compose` find the plugin by adding this to `~/.docker/config.json`:
```json
"cliPluginsExtraDirs": ["/opt/homebrew/lib/docker/cli-plugins"]
```
Python 3.13 is installed automatically by `uv`. Allow ~8 GB free disk.

## Quick start

```bash
make setup     # checks prerequisites, creates .env, installs deps, starts services,
               # runs migrations and an end-to-end smoke test. Safe to re-run.
```

Then in two terminals:

```bash
make worker    # Temporal worker
make api       # FastAPI → http://localhost:8000/docs
```

| What | Where |
|---|---|
| API docs | http://localhost:8000/docs |
| Health | http://localhost:8000/health |
| Temporal UI | http://localhost:8233 |
| Postgres | `localhost:5433`, db `lanis`, user `lanis` (password in `.env`) - or `make psql` |

## Daily commands

```bash
make up            # start Postgres + Temporal (starts Colima if it isn't running)
make down          # stop them - data is kept
colima stop        # (macOS) also free the VM's memory when you're done for the day
make api / worker  # app processes
make test          # unit + workflow tests (no Docker needed)
make test-integration   # tests against the running services
make smoke         # end-to-end check   |  make smoke-worker  (through your running worker)
make lint / fmt
make logs s=temporal    # service logs
make help          # everything
```

### Database

```bash
make migrate       # apply migrations
make reset-db      # drop + recreate the app DB 'lanis' (Temporal data kept)
make reset-all     # wipe ALL local data (app + Temporal) and start fresh
```

## Try the durable workflow

```bash
# start a workflow: 1 simulated transient failure, then a 60s durable timer
curl -s -X POST localhost:8000/workflows/hello \
  -H 'content-type: application/json' \
  -d '{"name": "Lanis", "wait_seconds": 60, "fail_first_attempts": 1}'

curl -s localhost:8000/workflows/hello/<workflow_id>     # status, stage, result
```

**Restart test:** while it is waiting, stop `make worker` (Ctrl+C). The workflow stays *Running*
in the Temporal UI. Start the worker again - it completes, and the history shows the activity was
scheduled only once. `make test-integration` automates this check.

## Project layout

```
app/
  main.py            FastAPI app factory
  core/              config (env-driven), error types
  observability/     structured logging + PII redaction
  db/                SQLAlchemy base, async session; models/ (Phase 2)
  api/               routes, dependencies, middleware, error handlers
  orchestration/     Temporal client, worker, registry, interceptors (not the server itself)
  workflows/         deterministic workflow code; contracts/ = payload models
  activities/        side effects (DB, LLM, network)
migrations/          Alembic
deploy/              Postgres init + Temporal schema/namespace scripts for compose
scripts/             setup, services, reset, smoke test
tests/               unit/, workflows/ (time-skipping), integration/ (needs services)
```

## Security notes

- Synthetic data only until production controls are validated.
- `.env` is git-ignored and created with random passwords; all service ports bind to `127.0.0.1`.
- Logs are redacted (SSNs, long account numbers, credentials, sensitive keys) - but log IDs, not PII.
- Error messages reach Temporal history and API responses: never include consumer data in them.

## Troubleshooting

- **`Cannot connect to the Docker daemon`** → `colima start` (or `make up`, which does it).
- **Colima fails on first start** (e.g. `error retrieving current runtime: empty value`) → `make up`
  retries up to 3 times automatically. If it still fails: `colima stop --force && colima start`.
- **`Docker cannot see files in ...`** → Colima only shares your home directory. Clone the repo
  somewhere under `~`, or add the path to `mounts` in `~/.colima/default/colima.yaml` and
  `colima restart`.
- **`docker: 'compose' is not a docker command`** → see the `cliPluginsExtraDirs` note above.
- **Port already in use** → change `POSTGRES_PORT` / `TEMPORAL_UI_PORT` in `.env`.
- **A one-off container failed** (`temporal-schema`, `temporal-namespace`) → `make logs s=<name>`.
