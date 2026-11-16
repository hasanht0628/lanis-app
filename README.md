# Lanis

AI-native platform for a US debt-collection law firm. Placing clients send account files; the
system reads them, applies the firm's rules, opens cases and has AI agents assess them for
attorney review.

**Stack:** Python 3.13 · FastAPI · PydanticAI agents · Claude (Anthropic API now, Amazon Bedrock
later) · Temporal durable workflows · PostgreSQL 17 + pgvector · SQLAlchemy 2 + Alembic · uv.

> **Golden rule:** AI agents only *read and extract*. Every legal / compliance outcome is decided
> by deterministic code applying versioned firm rules, and every AI output needs attorney review.
> Development uses **synthetic data only**.

## What's built so far

| Phase | What you get | Try it |
|---|---|---|
| 1 - Platform | One-command local setup: Postgres, self-hosted Temporal, API, worker; durable demo workflow | `make smoke` |
| 2 - Database | The V1.2 schema (35 tables + `workflow_definitions`), migrations, DB-level guard rails, synthetic seed data | `make psql` |
| 3 - Case Assessment Agent | Claude reads one case through read-only tools and recommends ONE action from a fixed list | `make assess case=SYN-00002` |
| 3b - Placement intake | Reads a client's YGC file, checks the data, extracts facts from notes with Claude, applies firm rules, opens cases | `make intake client=NPF file=...` |
| 4 - Durable execution | Intake and assessment run as Temporal workflows (crash-safe, retries, encrypted payloads); a proposed action waits durably for a reviewer, then is re-checked and executed | `make worker` + `make assess` + `make decide` |
| 4b - Case lifecycle | Editable, versioned workflow definitions run by one generic Temporal workflow: stages 01-04 (intake → scrubs → attorney pre-demand review → validation notice) + the pre-suit wait, holds at any stage, fake vendors | `make lifecycle case=SYN-00002` |

Next: human approvals API (5), Langfuse tracing (6), lifecycle stages 05-11 + real vendors. Later: client/consumer memory layer, web UI, AWS.

## How it fits together

```
 placement file (YGC) ──► intake: parse ─► data checks ─► Notes Extraction Agent ─► firm rules ─► cases
                                                              (Claude)          (policy_rules)    │
 FastAPI (:8000) ─┐                                                                                ▼
 Worker ──────────┴─► Temporal (:7233, UI :8233)        Case Assessment Agent (Claude) ──► case_events
                                                                                                   │
                         PostgreSQL 17 + pgvector (:5433) ◄── system of record ◄──────────────────┘
```

- **Postgres** is the system of record: cases, decisions, rule versions, every agent run.
  **Temporal** owns execution state: every Claude call and DB step is a Temporal activity, so a
  crash resumes where it stopped and provider errors are retried automatically.
- Postgres and Temporal run in Docker; the API, worker and scripts run natively via `uv`.
- **AWS later:** Postgres → RDS, Claude → Bedrock, Temporal/API/worker on one server. Only
  environment variables change.

## Getting started

### 1. Prerequisites

| Tool | macOS | Linux |
|---|---|---|
| uv | `brew install uv` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Docker engine | `brew install colima docker docker-compose` | Docker Engine + compose plugin |

macOS/Homebrew: let `docker compose` find its plugin by adding this to `~/.docker/config.json`:
```json
"cliPluginsExtraDirs": ["/opt/homebrew/lib/docker/cli-plugins"]
```
Clone the repo **somewhere under your home folder** (Colima only shares `~`). Python 3.13 is
installed by `uv`. Allow ~8 GB free disk.

### 2. Set up (one command, safe to re-run)

```bash
make setup
```

It checks prerequisites, creates `.env` (random DB passwords + the SSN encryption key), installs
dependencies, starts Postgres + Temporal (and Colima on macOS), runs migrations, loads synthetic
seed data and the firm rules, then runs an end-to-end smoke test.

### 3. Add your Anthropic API key

Open `.env` and set `ANTHROPIC_API_KEY=...` (`.env` is git-ignored). Needed only for commands
that call Claude: `make assess`, `make intake`, `make eval-intake`, `make test-live`.

### 4. Try it

Start the worker in its own terminal first - intake and assessment run on it:

```bash
make worker                    # terminal 1 (keep running)
```

```bash
make assess case=SYN-00002     # Claude assesses a seeded case (~$0.05)
make eval-intake               # intake scored against the 22 NPF test cases (~$0.50, 22/22)
make intake client=NPF file="docs/case file/NPF_PLACEMENT_20261102.ygc"   # all 159 (~$3.60)
make intake client=NPF file=... assess=true   # + assess every case created (~$0.05 per case)
make psql                      # look at the results (queries below)
```

| What | Where |
|---|---|
| Temporal UI | http://localhost:8233 |
| API docs / health (after `make api`) | http://localhost:8000/docs · http://localhost:8000/health |
| Postgres | `localhost:5433`, db `lanis`, user `lanis` (password in `.env`) - or `make psql` |

## Placement intake

`make intake` runs four steps per placement (`app/services/intake.py`):

1. **Parse** the fixed-width file with the layout stored in the client's `intake_config` (each
   placing client can have its own format). Every line becomes an `intake_records` row.
2. **Check** the data in code: missing SSN/DOB, PO box only, ZIP vs state, unknown product code,
   blank dates, duplicate placements.
3. **Extract** facts from the free-text notes with the **Notes Extraction Agent** (Claude):
   bankruptcy, deceased, active duty, disputes, counsel, cease-communication, payments, media,
   the client's SOL calculation... Every fact cites its note line; the agent decides nothing.
4. **Decide** with firm rules from `policy_rules` + the data checks:

| Outcome | Meaning | What happens |
|---|---|---|
| ACCEPT | No issues | Case created, status `active` |
| FLAG | Proceed, but a person must look (data issue or contact restriction) | Case `intake_review` (+ hold if a rule restricts contact) |
| HOLD | Cannot proceed until something is resolved (dispute, media, SCRA) | Case `paused` + hold |
| ROUTE | Needs different handling (e.g. deceased → probate) | Case `paused` + hold |
| REJECT | Not taken (time-barred, bankruptcy, below minimum, outside footprint) | No case; reasons stay on the intake records |

Each case gets an `intake.decision` event with the reasons, the **rule version** each came from
(e.g. `rule:intake.sol.NY@v1`) and the extracted facts. Re-running a file never duplicates cases.

**Test data** is in [docs/case file/](docs/case%20file/): the NPF placement file (synthetic), its
layout, and 22 test cases with expected outcomes. Results: 22/22 offline and with real Claude,
and all 137 other placements accepted with no false flags.

## Durable execution (Temporal)

`make intake` and `make assess` start **Temporal workflows** and need `make worker` running
(watch them at http://localhost:8233). Add `--direct` to the scripts to run in-process instead.

| Workflow | Id (business key) | What it does |
|---|---|---|
| `PlacementIntakeWorkflow` | `intake-<client>-<file sha256>` | Registers the file once, processes placements in pages (8 at a time) as child workflows, continue-as-new per page, completes the batch. The same file can't run twice. |
| `PlacementWorkflow` | `<intake id>-<case id>` | Notes Extraction Agent → decide → persist; with `assess=true` also starts the assessment. |
| `CaseAssessmentWorkflow` | `assess-<case uuid>` | Case Assessment Agent → saved on the case. One at a time per case. |

- **Crash-safe:** stop the worker mid-file and start it again - it resumes; finished placements
  are never redone (tested: one extraction run and one decision per placement).
- **Retries:** every Claude call is a Temporal activity with up to 5 attempts (2s → 60s
  backoff). Refusals / invalid output aren't retried - the placement is flagged
  `extraction_failed`, never accepted.
- **Encrypted:** every payload Temporal stores (inputs, tool results, prompts, responses) is
  AES-256-GCM ciphertext (`TEMPORAL_PAYLOAD_ENCRYPTION_KEY`, created by `make setup`). Temporal's
  UI shows encrypted payloads; workflow ids stay readable, so they never contain consumer data.
- **Agents** use PydanticAI's `TemporalDurability` (model requests and tool calls are
  activities); the model is resolved on the worker from `LLM_*` settings. Never rename a deployed agent or workflow (names are in Temporal history);
  change workflow code compatibly (`workflow.patch`) once real workflows are in flight.
- **API** (local only until authentication exists - Phase 5), after `make api`:

```bash
curl -s -X POST localhost:8000/intake/batches -H 'content-type: application/json' \
  -d '{"client_code": "NPF", "file_path": "docs/case file/NPF_PLACEMENT_20261102.ygc", "assess": false}'
curl -s localhost:8000/intake/batches/<workflow_id>        # status, live progress, result
curl -s -X POST localhost:8000/cases/<case uuid>/assessments
curl -s localhost:8000/assessments/<workflow_id>
```

## Firm rules

Rules live in the **`policy_rules` table** - that is what the system reads and what decisions
reference. They are **edited** in [rules/baseline_rules.yaml](rules/baseline_rules.yaml) (until
there is an admin screen), then applied with:

```bash
make load-rules   # each changed rule becomes a NEW version; the old one is retired, never overwritten
```

Intake baseline (production baseline, 11 rules): footprint (FL excluded), suit minimum
(**$250 placeholder**), NY limitations, fallback to the client's SOL calculation in other states,
bankruptcy, deceased, SCRA, unverified dispute, media required, cease-communication, counsel.
Plus `agent_action.*` (what agents may propose) and `lifecycle.*` (approval roles, the attorney
sign-off gate, SCRA freshness 30 days, 45 days from notice to suit - timings from the firm's 2023
lifecycle map, marked `needs_attorney_confirmation`).

## Case Assessment Agent and approvals

```bash
make assess case=SYN-00002        # agent assesses + proposes; the workflow waits for a reviewer
make approvals                    # list pending approvals
make decide approval=<id> decision=approve reviewer=attorney@example.com notes="..."
#   decision: approve | reject | request_changes      (dev tool - Phase 5 adds the authed API)
```

1. The agent gets only the case id and reads the case through **read-only tools** (case,
   client, account, consumer, holds, documents, compliance checks, events). No tool accepts an
   id, so it can't read another case. Data is minimised (no SSN; account numbers / contact
   details only as "on file / missing").
2. It returns a cited assessment (every citation must be a record a tool returned) and ONE
   **recommended action**: `request_compliance_review`, `request_human_review`, `place_on_hold`
   or `insufficient_information`. No deadlines, compliance decisions or legal advice.
3. The assessment is saved as a case event; the action becomes an **`agent_tasks`** row. Firm
   rules (`agent_action.*` in `rules/baseline_rules.yaml`) decide if it needs approval and who
   may decide; an action with no rule is **denied**.
4. The workflow **waits durably** (no worker held, survives restarts). The decision arrives as a
   Temporal Update and is saved to PostgreSQL (role-checked) before anything continues.
5. **Approve** → re-check approval, rule and active holds, then carry out the action (create the
   hold / compliance-check request). **Reject** → nothing happens. **Request changes** → the
   agent re-runs with the reviewer's notes (max 2 rounds).

## Case lifecycle (workflow definitions)

A case's journey is a **workflow definition** - data, not code - edited in
[workflow_definitions/collections_lifecycle.yaml](workflow_definitions/collections_lifecycle.yaml)
and loaded with `make load-workflows` (validated first; a change becomes a new version in the
`workflow_definitions` table). One generic Temporal workflow (`CaseLifecycleWorkflow`, id
`lifecycle-<case id>`) runs any definition. A case is **pinned** to the version it started on.

```bash
make lifecycle case=SYN-00002                       # start (needs `make worker`)
make lifecycle case=SYN-00004 fake=lexisnexis=bankruptcy   # steer the FAKE vendors (dev only)
make case-status case=SYN-00002                     # stage, step, holds, every step's outcome
make approvals / make decide approval=<id> decision=approve reviewer=attorney@example.com
make case-event case=SYN-00002 event=dispute_received by=operator@example.com note="..."
make release-hold case=SYN-00002 hold=<hold id> by=attorney@example.com
make resume case=SYN-00002 to=stage:pre_demand_review by=attorney@example.com
make intake client=NPF file=... lifecycle=true      # start a lifecycle for every case created
```

**The definition:** stages → steps. Each step has one **kind** and maps every **outcome** it can
return to a transition (`next`, `step:<id>`, `stage:<key>`, `hold:<type>`, `end:<ending>`,
`escalate`). Validation proves every outcome is handled, every target exists, every stage is
reachable and every referenced rule/agent/vendor exists.

| Kind | Does | Built today |
|---|---|---|
| check | deterministic check | intake outcome, SCRA freshness (rule), notice pre-print checks |
| integration | vendor call, idempotent (`integration_operations`) | DMDC SCRA, LexisNexis scrub, print & mail - **fakes only** |
| agent | PydanticAI agent; outcome computed by code | Pre-demand Checklist Agent (cited, read-only tools) |
| approval | durable wait for a person (Temporal Update, role-checked) | intake review, attorney pre-demand, litigious review, closing |
| document | locked, versioned template → `documents` (encrypted file) | validation notice (**placeholder text** until the attorney-approved Reg F form) |
| action | deterministic internal action | release a hold after an approved review |
| wait | durable timer from a firm rule → `case_deadlines` | 45 days from notice mailed to suit eligibility |

**Holds** can open at any stage - from a step (scrub match) or a reported event (dispute, cease
and desist, bankruptcy, death, active duty, hardship, recall, complaint, fraud...). A hold blocks
the capabilities it lists: a step needing one **waits** until a permitted role releases the hold.
A hold with `on_open` (e.g. bankruptcy → closing review) interrupts the current step and routes
the case. **Gate:** before a step runs, `can_act` checks active holds AND sign-off rules
(`lifecycle.signoff.*`): no validation notice without an approved attorney pre-demand review,
whatever the YAML says. **Escalation:** an unhandled failure, a missing sign-off or a loop
(`max_visits`) stops the case and waits for an attorney/reviewer to `resume` it.

Records: `agent_plans` (one per lifecycle run, pins the definition version), `agent_tasks` (one
per step), `case_events` (history), `case_holds`, `approvals`, `compliance_checks` (scrubs),
`documents`, `communications` + `communication_deliveries`, `integration_operations`,
`case_deadlines`, `cases.lifecycle_stage`.

## Agents and models

- Agents (`app/agents/`) can't write anything: the Case Assessment and Pre-demand Checklist
  Agents have read-only tools scoped to their case; the Notes Extraction Agent has none.
- **Prompts** are edited in [agents/definitions.yaml](agents/definitions.yaml), then
  `make load-agents` (also run by `make seed`): a change becomes a new active version in
  `agent_definitions`; old versions stay, so past runs point at the exact prompt they used.
- Provider / model / effort are configuration: `LLM_PROVIDER`, `LLM_MODEL` (default
  `claude-opus-5-5`), `LLM_EFFORT` (default `medium`). Only `app/agents/models.py` knows providers.
- Every run is an `agent_executions` row; results record the model, effort and token usage.

## Database

- **Schema source of truth:** [docs/ai_law_firm_v1_2_complete_schema.sql](docs/ai_law_firm_v1_2_complete_schema.sql);
  every deviation from the V1.2 design docs is in [docs/schema_decisions_v1_2.md](docs/schema_decisions_v1_2.md).
- **Guard rails in the database:** `case_events` / `audit_events` are append-only; `users.roles`
  only accepts known roles; document versions must point at their version-1 root; approvals are
  validated and locked by trigger; `updated_at` is maintained by triggers.
- **SSNs** are encrypted at rest (AES-256-GCM, `PII_ENCRYPTION_KEY` in `.env`) and never stored
  in JSON. **Back up that key** - losing it makes stored SSNs unreadable.
- **Changing the schema:** update the canonical SQL, the models (`app/db/models/`) and add a
  migration (`uv run alembic revision --autogenerate -m "..."`) together - the equivalence test
  fails otherwise.

Useful queries (`make psql`):
```sql
SELECT case_number, status, summary->>'intake_outcome' FROM cases ORDER BY case_number;
SELECT normalized_external_case_id, validation_issues FROM intake_records WHERE status = 'rejected' AND record_type = '01';
SELECT c.case_number, h.hold_type, h.restricted_capabilities FROM case_holds h JOIN cases c ON c.id = h.case_id;
SELECT event_type, payload->'assessment'->>'summary' FROM case_events WHERE event_type LIKE 'case_assessment%';
SELECT rule_key, version, status, parameters FROM policy_rules ORDER BY rule_key, version;
```

## Commands

```bash
make up / down          # start / stop Postgres + Temporal (data kept); `colima stop` frees the VM
make api / worker       # FastAPI on :8000 / Temporal worker
make migrate | seed | load-rules | load-agents | load-workflows
make lifecycle | case-status | case-event | release-hold | resume
make reset-db           # recreate the app DB, migrate, seed, load rules + workflows (Temporal kept)
make reset-all          # wipe ALL local data and start fresh
make test               # unit + workflow tests (no Docker, no API calls)
make test-integration   # against running services; schema tests use throwaway lanis_scratch_* DBs
make test-live          # REAL Claude calls - costs money
make eval-intake        # 22-case durable intake scorecard with real Claude (~$0.50)
make smoke | smoke-worker
make lint / fmt
make logs s=temporal
make help               # everything
```

## Durable workflow demo (Phase 1)

```bash
make worker   # terminal 1
make api      # terminal 2
curl -s -X POST localhost:8000/workflows/hello -H 'content-type: application/json' \
  -d '{"name": "Lanis", "wait_seconds": 60, "fail_first_attempts": 1}'
curl -s localhost:8000/workflows/hello/<workflow_id>
```
While it waits, stop the worker (Ctrl+C): the workflow stays *Running* in the Temporal UI. Start
the worker again and it completes without re-running finished work.

## Project layout

```
app/
  main.py            FastAPI app factory
  core/              config (env-driven), error types, SSN encryption (pii.py)
  observability/     structured logging + PII redaction
  db/                SQLAlchemy base, async session; models/ = the 36 tables
  agents/            PydanticAI agents: models.py (provider switch), case_assessment/, notes_extraction/,
                     pre_demand/
  lifecycle/         workflow definition format + validation, catalog of step building blocks, loading
  integrations/      vendor adapters (fakes for dev)
  storage/           encrypted object storage (local files now, S3 later)
  intake/            placement files: parser, data checks, decision engine (deterministic)
  rules/             policy_rules loading + versioning
  services/          orchestration of agents + DB: case assessment, intake, role assignment
  api/               routes, dependencies, middleware, error handlers
  orchestration/     Temporal client, worker, registry, interceptors
  workflows/         deterministic workflow code; contracts/ = payload models
  activities/        side effects (DB, LLM, network)
rules/               firm rules to edit (YAML) -> `make load-rules`
workflow_definitions/ case lifecycles to edit (YAML) -> `make load-workflows`
agents/              agent prompts (YAML) -> `make load-agents`
templates/           locked, versioned document templates
docs/                V1.2 design inputs, canonical schema + decisions, test placement files
migrations/          Alembic
deploy/              Postgres init + Temporal schema/namespace scripts for compose
scripts/             setup, services, reset, seed, load_rules, intake, assess_case, smoke test
tests/               unit/, workflows/, integration/ (live_llm tests run only on request)
```

## Security notes

- Synthetic data only until production controls are validated. Claude is called directly via
  the Anthropic API during development; production consumer data goes through Bedrock.
- Temporal payloads are encrypted with our own key (decision #35): Temporal's server, database and
  UI only see ciphertext. Workflow ids are readable - never put consumer data in them.
- `.env` is git-ignored; all service ports bind to `127.0.0.1`.
- Documents and raw vendor responses are stored encrypted (AES-256-GCM, `PII_ENCRYPTION_KEY`)
  under `.data/objects/` (git-ignored) until S3 + KMS.
- Logs are redacted (SSNs, long account numbers, credentials) - log IDs, never consumer data.
  Prompts and model outputs are not logged.
- Error messages reach API responses and logs: never include consumer data in them.
- Production must connect the app as a **non-owner** DB role: a table owner can disable the
  append-only triggers. Locally one role does both.

## Troubleshooting

- **`Cannot connect to the Docker daemon`** → `make up` (starts Colima) or `colima start`.
- **Colima fails on first start** (e.g. `error retrieving current runtime: empty value`) → `make up`
  retries 3 times automatically; otherwise `colima stop --force && colima start`.
- **`Docker cannot see files in ...`** → clone the repo under `~`, or add the path to `mounts` in
  `~/.colima/default/colima.yaml` and `colima restart`.
- **`docker: 'compose' is not a docker command`** → see the `cliPluginsExtraDirs` note above.
- **`ANTHROPIC_API_KEY is not set`** → add it to `.env` (step 3).
- **`PII_ENCRYPTION_KEY` / `TEMPORAL_PAYLOAD_ENCRYPTION_KEY is not set`** → re-run `make setup`
  (it adds missing keys to an existing `.env`). Back both up: without them, stored SSNs and old
  Temporal histories can't be read.
- **Port already in use** → change `POSTGRES_PORT` / `TEMPORAL_UI_PORT` in `.env`.
- **A one-off container failed** (`temporal-schema`, `temporal-namespace`) → `make logs s=<name>`.
