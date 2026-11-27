# Lanis

AI-native platform for a US debt-collection law firm. Placing clients send account files; the
system reads them, applies the firm's rules, opens cases and runs each case through the firm's
collections lifecycle, with AI agents preparing work for attorney review.

**Stack:** Python 3.13 · FastAPI · PydanticAI agents · Claude (Anthropic API now, Amazon Bedrock
later) · Temporal durable workflows · PostgreSQL 17 + pgvector · SQLAlchemy 2 + Alembic · uv.

> **Docs:** how a placement file and a case run through the collections lifecycle (with diagrams):
> [docs/collections_lifecycle.md](docs/collections_lifecycle.md) · codebase knowledge for agents
> and new developers: [memory.md](memory.md) · schema decisions:
> [docs/schema_decisions_v1_2.md](docs/schema_decisions_v1_2.md).

> **Golden rule:** AI agents only *read and extract*. Every legal / compliance outcome is decided
> by deterministic code applying versioned firm rules, and every AI output needs attorney review.
> Development uses **synthetic data only**.

## What's built so far

| Phase | What you get | Try it |
|---|---|---|
| 1 - Platform | One-command local setup: Postgres, self-hosted Temporal, API, worker; durable demo workflow | `make smoke` |
| 2 - Database | The V1.2 schema (35 tables + `workflow_definitions` + 2 document-template tables), migrations, DB-level guard rails, synthetic seed data | `make psql` |
| 3b - Placement intake | Reads a client's YGC file, checks the data, extracts facts from notes with Claude, applies firm rules, opens cases | `make intake client=NPF file=...` |
| 4 - Durable execution | Intake and case lifecycles run as Temporal workflows (crash-safe, retries, encrypted payloads); approvals wait durably for the right person | `make worker` |
| 4b - Case lifecycle | Editable, versioned workflow definitions run by one generic Temporal workflow: stages 01-04 (intake → scrubs → attorney pre-demand review → validation notice) + the pre-suit wait, holds at any stage, fake vendors | `make lifecycle case=SYN-00002` |
| 5 - Staff API + web app | Signed-in staff API (`/api/v1`, dev sign-in locally, OIDC-ready) and a React app: approvals inbox with the agent's evidence, cases with their lifecycle, agent activity, needs attention | `make api` + `make web` |
| 4c - Document templates | The firm's 56 Ohio letter/court templates + 15 clients' wording, versioned in the DB (attorney-approved, never edited in place), filled strictly from case data and turned into PDFs by Gotenberg (headless Chromium) - all 62 preview PDFs reproduced exactly | `make render-template id=L01` |

Next: SSO sign-in in the browser, Langfuse tracing (6), lifecycle stages 05-11 + real vendors. Later: client/consumer memory layer, web UI, AWS.

## How it fits together

```
 placement file (YGC) ──► intake: parse ─► data checks ─► Notes Extraction Agent ─► firm rules ─► cases
                                                              (Claude)          (policy_rules)    │
 FastAPI (:8000) ─┐                                                                                ▼
 Worker ──────────┴─► Temporal (:7233, UI :8233)        Case lifecycle (stages 01-04) ──► case_events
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
that call Claude: `make intake`, `make lifecycle`, `make eval-intake`, `make test-live`.

### 4. Try it

Start the worker in its own terminal first - intake and case lifecycles run on it:

```bash
make worker                    # terminal 1 (keep running)
```

```bash
make lifecycle case=SYN-00002  # run a seeded case through stages 01-04 (Claude fills the checklist)
make eval-intake               # intake scored against the 22 NPF test cases (~$0.50, 22/22)
make intake client=NPF file="docs/case file/NPF_PLACEMENT_20261102.ygc"   # all 159 (~$3.60)
make intake client=NPF file=... lifecycle=true   # + start every created case's lifecycle
make psql                      # look at the results (queries below)
```

| What | Where |
|---|---|
| Temporal UI | http://localhost:8233 |
| Gotenberg (HTML → PDF) | http://localhost:3000/health |
| Staff web app (after `make api` + `make web`) | http://localhost:5173 |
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

`make intake` and `make lifecycle` start **Temporal workflows** and need `make worker` running
(watch them at http://localhost:8233). Add `--direct` to the scripts to run in-process instead.

| Workflow | Id (business key) | What it does |
|---|---|---|
| `PlacementIntakeWorkflow` | `intake-<client>-<file sha256>` | Registers the file once, processes placements in pages (8 at a time) as child workflows, continue-as-new per page, completes the batch. The same file can't run twice. |
| `PlacementWorkflow` | `<intake id>-<case id>` | Notes Extraction Agent → decide → persist; with `lifecycle=true` also starts the case's lifecycle. |
| `CaseLifecycleWorkflow` | `lifecycle-<case uuid>` | Runs the case through its workflow definition (see Case lifecycle). One per case. |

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
  -d '{"client_code": "NPF", "file_path": "docs/case file/NPF_PLACEMENT_20261102.ygc", "lifecycle": false}'
curl -s localhost:8000/intake/batches/<workflow_id>        # status, live progress, result
curl -s -X POST localhost:8000/cases/<case uuid>/lifecycle -H 'content-type: application/json' -d '{}'
curl -s localhost:8000/cases/<case uuid>/lifecycle          # status, live progress, result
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
Plus `lifecycle.*` (approval roles, the attorney
sign-off gate, SCRA freshness 30 days, 45 days from notice to suit - timings from the firm's 2023
lifecycle map, marked `needs_attorney_confirmation`).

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
| document | case data built from the database (no AI) → newest approved template → PDF → `documents` (encrypted file) | validation notice (L01, Reg F Model Form B-1); other templates: `make case-data-coverage` |
| action | deterministic internal action | release a hold after an approved review |
| wait | durable timer from a firm rule → `case_deadlines` | 45 days from notice mailed to suit eligibility |

**Holds** can open at any stage - at intake (intake rules name a hold type), from a step (scrub
match) or from a reported event (dispute, cease and desist, bankruptcy, death, active duty,
hardship, recall, complaint, fraud...). There is ONE set of hold types, defined in the workflow
YAML: what each blocks, who may release it, where it routes the case. A hold blocks the
capabilities it lists: a step needing one **waits** until a permitted role releases the hold. A
hold with `on_open` (e.g. bankruptcy → closing review, deceased → a person) routes the case -
immediately if it was opened at intake. Where the client's test cases
(`docs/case file/NPF_test_cases.csv`) and the lifecycle map differ, the test cases win; the 22
cases are verified end to end (intake → lifecycle) by a test. **Gate:** before a step runs, `can_act` checks active holds AND sign-off rules
(`lifecycle.signoff.*`): no validation notice without an approved attorney pre-demand review,
whatever the YAML says. **Escalation:** an unhandled failure, a missing sign-off or a loop
(`max_visits`) stops the case and waits for an attorney/reviewer to `resume` it.

**Approvals:** an approval step creates an `approvals` row and the workflow waits durably (no
worker held, survives restarts). `make approvals` lists them; `make decide` sends the decision as
a Temporal Update, saved to PostgreSQL - role-checked against the step's rule (`approver_roles`)
and the approvals trigger (attorney approvals need the attorney role) - before the case continues.
Approve / reject / request changes each lead where the definition says.

Records: `agent_plans` (one per lifecycle run, pins the definition version), `agent_tasks` (one
per step), `case_events` (history), `case_holds`, `approvals`, `compliance_checks` (scrubs),
`documents`, `communications` + `communication_deliveries`, `integration_operations`,
`case_deadlines`, `cases.lifecycle_stage`.

## Staff web app and API

```bash
make api       # API on :8000
make worker    # needed for live progress, decisions and case actions
make web       # web app on http://localhost:5173 - pick a seeded synthetic user to sign in
```

- **Screens:** Inbox (approvals waiting, with the checklist agent's findings and citations;
  approve / request changes / reject), Cases (filters, each case's lifecycle steps, holds,
  documents, history; report an event, release a hold, resume an escalated case), Agent activity
  (every run: agent, version, case, result, model, tokens, time, output), Needs attention,
  Agent stats (what ran / failed / is waiting, approval rate per step, oversight interventions,
  tokens and people's time; by period and workflow version).
- **API:** `/api/v1` (`app/api/v1/`), every route needs a bearer token. Reads come from
  `app/queries/`; actions go through the case's workflow (`app/services/case_actions.py`,
  `approvals.submit_decision`), so the API cannot bypass the role checks the workflows and the
  database apply. Interactive docs at http://localhost:8000/docs.
- **Sign-in:** `AUTH_MODE=dev` (local/test only - refused otherwise): pick a seeded user, the API
  issues a token signed with `AUTH_DEV_SIGNING_KEY`. `AUTH_MODE=oidc`: tokens from the firm's
  identity provider (Microsoft Entra ID / Google / Cognito...), checked against its JWKS
  (`AUTH_OIDC_ISSUER`, `AUTH_OIDC_AUDIENCE`); users must already exist in `users`. The browser
  side of SSO is not built yet.
- **Changing the API:** run `make web-types` (regenerates the web app's types; a unit test fails
  if you forget). Folder structure and conventions: [web/README.md](web/README.md).

### Demo: approvals

Four synthetic cases run the collections lifecycle and stop for a person. The pre-demand
checklist is the **real** agent (a few cents of Claude per run, so `ANTHROPIC_API_KEY` must be
set).

```bash
make up        # Postgres, Temporal, Gotenberg
make api       # terminal 1: API on :8000
make worker    # terminal 2: must run the CURRENT code - restart it after pulling or changing code
make web       # terminal 3: web app on http://localhost:5173
make demo      # terminal 4: starts the 4 lifecycles, waits until their approvals are in the inbox
```

`make demo` gives the seeded accounts the itemization figures the validation notice needs (no
data is deleted), starts the lifecycles and waits for the approvals:

| Case | Waits for | Sign in as |
|---|---|---|
| SYN-00001, SYN-00005 | Review of a flagged placement (intake review) | Synthetic Reviewer |
| SYN-00002, SYN-00004 | Attorney pre-demand review and sign-off, with the checklist agent's findings and citations | Synthetic Attorney |

Then, at http://localhost:5173:

1. **Attorney, approve SYN-00002.** Within seconds the lifecycle generates the L01 validation
   notice and the fake print vendor "mails" it: open the case -> **Documents** -> **Open** to see
   the PDF.
2. **Attorney, request changes on SYN-00004** (a note is required). The agent runs again with
   your note and a new approval appears in the inbox.
3. **Reviewer, approve SYN-00001.** It continues to the scrubs and the checklist agent, then
   waits for the attorney.
4. **Operator, open any approval.** It can be read, not decided: the firm rule names the roles,
   and the workflow and the database check them again.
5. **Agent stats:** the runs, the approval rate per step, your intervention (the changes
   request) and your active review time.

A case's lifecycle can be started only once: running `make demo` again changes nothing. To
demo from scratch, `make reset-db` (recreates the app database - **all** dev data, including any
imported placement files, is lost) and then `make demo` again.

## Document templates

The firm's template library lives in [document_templates/](document_templates/): 56 Jinja2 HTML
templates (22 letters, 28 Ohio court documents, 6 client-only), each client's wording
(`config/clients/*.json`), Ohio constants, the firm's details, the case-data JSON Schema, a
synthetic sample case with 10 variant scenarios, and preview PDFs. Index:
[TEMPLATE_INDEX.md](document_templates/templates/TEMPLATE_INDEX.md).

```bash
make load-templates by=attorney@example.com    # validate everything, then load changed files as new versions
make render-template id=L01 client=bank_of_america scenario=attorney_copy,boa   # preview PDF in .data/rendered/
```

- **Changing a template:** edit the file in `document_templates/`, then `make load-templates
  by=<attorney>`. The whole package is validated first (manifest vs files, client lists, schema vs
  samples, every template rendered for every client and scenario - about 1,300 renders); any error
  and nothing loads. Each changed template or wording file becomes a new version in
  `document_templates`; only an active attorney can approve one (database trigger), versions are
  never edited or deleted. New documents use the newest version immediately; documents already
  made keep theirs.
- **Making a document** (`app/services/documents.py`): case data in the schema's shape → strict
  render (client allowed, data matches the schema, no missing values, no unfilled `[Insert …]`
  wording) → PDF via Gotenberg → encrypted file → `documents` row + `document_template_uses` (the
  exact template, firm, state, client and schema versions) + a `document.generated` event.
- **Which client wording a case uses:** `clients.config.document_settings` (e.g.
  `bank_of_america`); default `default`.
- **Firm details:** `document_templates/config/firm.json` (copy of `firm.example.json`). Until it
  exists the example firm is used, which is refused outside local/test.

## Agents and models

- Two agents, both tied to a lifecycle step: the **Notes Extraction Agent** (intake; reads only
  the placement's notes, no tools) and the **Pre-demand Checklist Agent** (stage 03; read-only
  case tools in `app/agents/case_tools/` - no tool accepts an id, no SSN, contact details only as
  counts/states; every citation must be a record a tool returned). Neither can write anything.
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
SELECT c.case_number, c.lifecycle_stage, e.event_type, e.occurred_at FROM case_events e JOIN cases c ON c.id = e.case_id ORDER BY e.occurred_at DESC LIMIT 30;
SELECT rule_key, version, status, parameters FROM policy_rules ORDER BY rule_key, version;
```

## Commands

```bash
make up / down          # start / stop Postgres + Temporal + Gotenberg (data kept); `colima stop` frees the VM
make api / worker       # FastAPI on :8000 / Temporal worker
make migrate | seed | load-rules | load-agents | load-workflows
make load-templates by=<attorney> | render-template id=L01
make web | web-install | web-types | web-check | web-build
make demo               # approvals demo on the synthetic cases (needs make worker; real Claude, a few cents)
make lifecycle | case-status | case-event | release-hold | resume
make reset-db           # recreate the app DB, migrate, seed, load rules + workflows + templates (Temporal kept)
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
  db/                SQLAlchemy base, async session; models/ = the 38 tables
  agents/            PydanticAI agents: models.py (provider switch), notes_extraction/, pre_demand/,
                     case_tools/ (read-only case tools + citation guard)
  lifecycle/         workflow definition format + validation, catalog of step building blocks, loading
  integrations/      vendor adapters (fakes for dev)
  storage/           encrypted object storage (local files now, S3 later)
  documents/         document templates: read/validate the package, render (Jinja2), PDF (Gotenberg)
  intake/            placement files: parser, data checks, decision engine (deterministic)
  rules/             policy_rules loading + versioning
  auth/              sign-in: tokens (dev / OIDC), the signed-in staff member, role sets
  queries/           read models for the staff UI (approvals, cases, agent runs, attention)
  services/          intake, lifecycle (+ steps), approvals, case actions, documents, roles
  api/               routes, dependencies, middleware, error handlers
  orchestration/     Temporal client, worker, registry, interceptors
  workflows/         deterministic workflow code; contracts/ = payload models
  activities/        side effects (DB, LLM, network)
web/                 the staff web app (React) - see web/README.md
rules/               firm rules to edit (YAML) -> `make load-rules`
workflow_definitions/ case lifecycles to edit (YAML) -> `make load-workflows`
agents/              agent prompts (YAML) -> `make load-agents`
document_templates/  the firm's letter/court templates + client wording -> `make load-templates`
docs/                V1.2 design inputs, canonical schema + decisions, test placement files
migrations/          Alembic
deploy/              Postgres init + Temporal schema/namespace scripts for compose
scripts/             setup, services, reset, seed, load_*, intake, lifecycle, approvals, smoke test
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
