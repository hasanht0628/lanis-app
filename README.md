# Lanis

AI-native debt collections law firm platform: **PydanticAI** agents, **Temporal** durable workflows,
**PostgreSQL + pgvector**, **FastAPI**. Inference via **Amazon Bedrock**.

> Status: **Phase 3 + 3b** - Case Assessment Agent and placement intake (YGC files, firm rules,
> Notes Extraction Agent) on Claude Opus 5.5. Next: running these inside Temporal (Phase 4).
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
make test-live     # REAL Claude calls (costs money) - only when you mean it
make assess case=SYN-00002   # assess one case with Claude (costs money)
make intake client=NPF file="docs/case file/NPF_PLACEMENT_20261102.ygc"   # (~$4 for 159 cases)
make eval-intake   # score intake against the 22 NPF test cases with Claude (~$0.50)
make load-rules    # apply edits in rules/*.yaml as new rule versions
make smoke         # end-to-end check   |  make smoke-worker  (through your running worker)
make lint / fmt
make logs s=temporal    # service logs
make help          # everything
```

### Database

```bash
make migrate       # apply migrations
make seed          # load synthetic dev data (idempotent; local/test only)
make reset-db      # drop + recreate the app DB 'lanis', migrate, seed (Temporal data kept)
make reset-all     # wipe ALL local data (app + Temporal) and start fresh
```

### Schema (V1.2)

- **Source of truth:** [docs/ai_law_firm_v1_2_complete_schema.sql](docs/ai_law_firm_v1_2_complete_schema.sql),
  with every deviation from the V1.2 docs explained in
  [docs/schema_decisions_v1_2.md](docs/schema_decisions_v1_2.md).
- **ORM models:** `app/db/models/` (one file per module). **Migrations:** `migrations/versions/`.
- **Guard rails in the database:** `case_events` / `audit_events` are append-only; `users.roles`
  only accepts known roles; document versions must point at their version-1 root; `updated_at`
  is maintained by triggers; approvals are validated and locked by trigger.
- **Equivalence test:** `make test-integration` builds one fresh database from the canonical SQL
  and one from Alembic and fails on any difference (columns, types, nullability, defaults,
  constraints, indexes, triggers, functions). To change the schema, update the canonical SQL,
  the models and add a migration (`uv run alembic revision --autogenerate -m "..."`) together.
- **Seed data** is synthetic only. SSNs, compliance policy rules and legal deadline rules are
  deliberately left empty.

## Case Assessment Agent (Phase 3)

Add your key to `.env` (`ANTHROPIC_API_KEY=...`), then:

```bash
make assess case=SYN-00002     # any seeded case: SYN-00001 .. SYN-00006
```

- **What it does:** loads one case (read-only), sends Claude a minimised summary (never the SSN; date of birth included;
  account numbers and contact details only as "on file / missing"), and gets back a structured
  assessment: summary, cited facts, missing information, data-quality issues, suggested next
  steps, open questions, confidence. No deadlines, compliance decisions or legal advice.
- **Guard rails in code:** the agent has no tools (it cannot touch the database); every citation
  must match a record that was sent, or Claude gets one correction and then the run fails.
- **Saved on the case:** each run is an `agent_executions` row plus a `case_assessment.completed`
  (or `.failed`) case event - append-only, re-runs add history. Every assessment is marked
  `requires_attorney_review` by code, with the agent version, model, effort and token usage.
- **Switching model/provider** is configuration: `LLM_PROVIDER`, `LLM_MODEL`, `LLM_EFFORT`
  (default `claude-opus-5-5`, effort `medium`). Only `app/agents/models.py` knows providers.
- **Prompt** lives in `agent_definitions` (versioned); change it with a new version, not in place.

## Placement intake (Phase 3b)

```bash
make intake client=NPF file="docs/case file/NPF_PLACEMENT_20261102.ygc"
```

1. **Parse** the client's fixed-width file using the layout in that client's `intake_config`.
2. **Check** the data deterministically (missing SSN/DOB, PO box, ZIP vs state, unknown product,
   blank dates, duplicate placements).
3. **Extract** facts from each placement's free-text notes with the Notes Extraction Agent
   (bankruptcy, deceased, active duty, disputes, counsel, payments, media...) - every fact cites
   its note line; the agent decides nothing.
4. **Decide** with firm rules from `policy_rules`: ACCEPT / FLAG / HOLD / ROUTE / REJECT, recorded
   with the rule version used. Non-rejected placements become cases (+ holds for restrictions).

**Rules** are edited in [rules/baseline_rules.yaml](rules/baseline_rules.yaml), then
`make load-rules` - each change becomes a new version (old one retired, never overwritten). The
suit minimum is a **placeholder** and the SOL items marked `needs_attorney_confirmation` need an
attorney's sign-off. **SSNs** are encrypted at rest (`PII_ENCRYPTION_KEY` in `.env`, created by
`make setup`) and never stored in JSON. Test status: 22/22 expected outcomes, offline
(`make test-integration`) and with real Claude (`make eval-intake`).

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
  db/                SQLAlchemy base, async session; models/ = the 35 V1.2 tables
  agents/            PydanticAI agents (models.py = provider switch; case_assessment/, notes_extraction/)
  intake/            placement files: parser, data checks, decision engine (deterministic)
  rules/             policy_rules loading + versioning (rule text lives in /rules/*.yaml)
  services/          business rules between API/agents and the DB (role assignment, case assessment)
  api/               routes, dependencies, middleware, error handlers
  orchestration/     Temporal client, worker, registry, interceptors (not the server itself)
  workflows/         deterministic workflow code; contracts/ = payload models
  activities/        side effects (DB, LLM, network)
migrations/          Alembic
deploy/              Postgres init + Temporal schema/namespace scripts for compose
scripts/             setup, services, reset, seed, smoke test
tests/               unit/, workflows/ (time-skipping), integration/ (needs services;
                     schema tests use throwaway lanis_scratch_* databases)
```

## Security notes

- Synthetic data only until production controls are validated.
- `.env` is git-ignored and created with random passwords; all service ports bind to `127.0.0.1`.
- Logs are redacted (SSNs, long account numbers, credentials, sensitive keys) - but log IDs, not PII.
- Error messages reach Temporal history and API responses: never include consumer data in them.
- Production must connect the app as a **non-owner** DB role: a table owner can disable the
  append-only triggers. Locally one role does both.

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
