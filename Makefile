.DEFAULT_GOAL := help
.PHONY: help setup up down status logs api worker migrate seed load-rules rules-status load-agents load-workflows load-templates render-template case-data-coverage doc-approvals doc-show doc-attach doc-list web web-install web-types web-check web-build demo ingest inbox inbox-show inbox-decide eval-inbound approvals decide intake eval-intake lifecycle case-status case-event release-hold resume smoke smoke-worker test test-live test-integration lint fmt psql reset-db reset-all

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------- setup & services
setup: ## One-command setup for a fresh clone (safe to re-run)
	@./scripts/setup.sh

up: ## Start Postgres + Temporal (starts Colima if needed)
	@./scripts/services.sh up

down: ## Stop services (data is kept)
	@./scripts/services.sh down

status: ## Show service containers
	@docker compose ps -a

logs: ## Tail service logs, e.g. `make logs s=temporal`
	@docker compose logs -f --tail 100 $(s)

# ---------------------------------------------------------------- app processes
api: ## Run FastAPI with hot reload on :8000
	uv run uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000

worker: ## Run the Temporal worker
	uv run python -m app.orchestration.worker

intake: ## Durable intake via Temporal (needs `make worker`; calls Claude per case; lifecycle=true starts each case's lifecycle), e.g. `make intake client=NPF file="docs/case file/NPF_PLACEMENT_20261102.ygc"`
	@test -n "$(client)" -a -n "$(file)" || (echo 'usage: make intake client=NPF file="path.ygc" [lifecycle=true]' && exit 2)
	uv run python scripts/intake.py --client "$(client)" --file "$(file)" $(if $(filter true,$(lifecycle)),--lifecycle,)

ingest: ## Ingest an incoming document (PDF): stored encrypted, read by the inbound agent, proposed for verification, e.g. `make ingest file=letter.pdf source=mail [received=2026-11-20]`
	@test -n "$(file)" -a -n "$(source)" || (echo "usage: make ingest file=<pdf> source=mail|email|court|vendor [received=YYYY-MM-DD]" && exit 2)
	uv run python scripts/inbound.py ingest --file "$(file)" --source "$(source)" $(if $(received),--received "$(received)",)

inbox: ## Inbound documents waiting for a person, most urgent first, e.g. `make inbox [all=1]`
	uv run python scripts/inbound.py inbox $(if $(all),--all,)

inbox-show: ## An inbound document's proposal with its citations (writes the PDF to .data/review/), e.g. `make inbox-show item=<id>`
	@test -n "$(item)" || (echo "usage: make inbox-show item=<id>" && exit 2)
	uv run python scripts/inbound.py show --item "$(item)"

inbox-decide: ## Confirm / correct / reject an inbound proposal or file it as account media, e.g. `make inbox-decide item=<id> by=operator@example.com action=confirm`
	@test -n "$(item)" -a -n "$(by)" -a -n "$(action)" || (echo "usage: make inbox-decide item=<id> by=<email> action=confirm|correct|reject|media [type=] [case=] [fields='{}'] [events=a,b] [occurred_on=] [kind=] [reason=]" && exit 2)
	uv run python scripts/inbound.py decide --item "$(item)" --by "$(by)" --action "$(action)" $(if $(type),--type "$(type)",) $(if $(case),--case "$(case)",) $(if $(fields),--fields '$(fields)',) $(if $(events),--events "$(events)",) $(if $(occurred_on),--occurred_on "$(occurred_on)",) $(if $(kind),--kind "$(kind)",) $(if $(reason),--reason "$(reason)",)

eval-inbound: ## Score the inbound agent on the synthetic inbound set - REAL Claude calls (~$3-5); any safety miss fails. Run before each merge and on any prompt or model change (D82)
	uv run pytest -m live_llm tests/integration/test_live_inbound_eval.py -s

eval-intake: ## Score intake against the 22 NPF test cases - REAL Claude calls (~$1)
	uv run pytest -m live_llm tests/integration/test_live_intake_eval.py -s


approvals: ## List pending approvals (dev tool; Phase 5 adds the authenticated API)
	uv run python scripts/approvals.py list

decide: ## Decide an approval, e.g. `make decide approval=<id> decision=approve reviewer=attorney@example.com notes="..."`
	@test -n "$(approval)" -a -n "$(decision)" -a -n "$(reviewer)" || (echo 'usage: make decide approval=<id> decision=approve|reject|request_changes reviewer=<email> [notes="..."]' && exit 2)
	uv run python scripts/approvals.py decide --approval "$(approval)" --decision "$(decision)" --reviewer "$(reviewer)" --notes "$(notes)" $(if $(choices),--choices '$(choices)',)

doc-approvals: ## Documents waiting for approval (dev tool), then `make doc-show` / `make decide`
	uv run python scripts/documents.py list

doc-show: ## Write a document's PDF to .data/review/ to view it, e.g. `make doc-show document=<id> [by=attorney@example.com]`
	@test -n "$(document)" || (echo 'usage: make doc-show document=<id> [by=<email>]' && exit 2)
	uv run python scripts/documents.py show --document "$(document)" $(if $(by),--by "$(by)",)

doc-attach: ## Attach an account document (PDF) to a case, e.g. `make doc-attach case=SYN-00002 file=agreement.pdf kind=agreement title="Cardmember agreement" by=reviewer@example.com`
	@test -n "$(case)" -a -n "$(file)" -a -n "$(kind)" -a -n "$(title)" -a -n "$(by)" || (echo 'usage: make doc-attach case=<case> file=<pdf> kind=agreement|statement|bill_of_sale|chain_of_title|payment_history|other title="..." by=<email>' && exit 2)
	uv run python scripts/documents.py attach --case "$(case)" --file "$(file)" --kind "$(kind)" --title "$(title)" --by "$(by)"

doc-list: ## A case's documents (letters and account documents), e.g. `make doc-list case=SYN-00002`
	@test -n "$(case)" || (echo 'usage: make doc-list case=<case>' && exit 2)
	uv run python scripts/documents.py cases --case "$(case)"

# ---------------------------------------------------------------- case lifecycle
lifecycle: ## Start a case's lifecycle workflow (needs `make worker`), e.g. `make lifecycle case=SYN-00002 [fake=lexisnexis=bankruptcy]`
	@test -n "$(case)" || (echo "usage: make lifecycle case=SYN-00002 [fake=provider=outcome]" && exit 2)
	uv run python scripts/lifecycle.py start $(case) $(if $(fake),--fake $(fake),)

case-status: ## Where a case is in its lifecycle, e.g. `make case-status case=SYN-00002`
	@test -n "$(case)" || (echo "usage: make case-status case=SYN-00002" && exit 2)
	uv run python scripts/lifecycle.py status $(case)

case-event: ## Report an event (may open a hold and/or end an await), e.g. `make case-event case=SYN-00002 event=dispute_received by=operator@example.com [note="..."] [occurred_on=2026-11-20]`
	@test -n "$(case)" -a -n "$(event)" -a -n "$(by)" || (echo 'usage: make case-event case=<case> event=<event> by=<email> [note="..."] [occurred_on=YYYY-MM-DD]' && exit 2)
	uv run python scripts/lifecycle.py event $(case) $(event) --by "$(by)" $(if $(note),--note "$(note)",) $(if $(occurred_on),--occurred-on "$(occurred_on)",) $(if $(details),--details '$(details)',)

release-hold: ## Release a hold, e.g. `make release-hold case=SYN-00002 hold=<hold id> by=attorney@example.com`
	@test -n "$(case)" -a -n "$(hold)" -a -n "$(by)" || (echo 'usage: make release-hold case=<case> hold=<id> by=<email> [note="..."]' && exit 2)
	uv run python scripts/lifecycle.py release $(case) $(hold) --by "$(by)" $(if $(note),--note "$(note)",)

resume: ## Continue an escalated case, e.g. `make resume case=SYN-00002 to=stage:pre_demand_review by=attorney@example.com`
	@test -n "$(case)" -a -n "$(to)" -a -n "$(by)" || (echo 'usage: make resume case=<case> to=stage:<key>|step:<id>|end:<ending> by=<email> [note="..."]' && exit 2)
	uv run python scripts/lifecycle.py resume $(case) $(to) --by "$(by)" $(if $(note),--note "$(note)",)

# ---------------------------------------------------------------- web app (staff UI)
web-install: ## Install the web app's dependencies (web/, needs Node 22+)
	cd web && npm ci

web: ## Run the staff web app on http://localhost:5173 (needs `make api`; sign in as a seeded user)
	cd web && npm run dev

web-types: ## Regenerate the web app's API types after changing the API (web/openapi.json -> src/api/schema.d.ts)
	uv run python scripts/export_openapi.py
	cd web && npm run api-types

web-check: ## Type-check and lint the web app
	cd web && npm run check

web-build: ## Production build of the web app (web/dist)
	cd web && npm run build

demo: ## Approvals demo on the synthetic cases: starts 4 lifecycles that stop for a reviewer / an attorney (needs `make worker`; real Claude, a few cents)
	uv run python scripts/demo.py

# ---------------------------------------------------------------- database
migrate: ## Apply database migrations
	uv run alembic upgrade head

seed: ## Load synthetic dev data (idempotent; local/test only)
	uv run python scripts/seed.py

load-agents: ## Load agents/definitions.yaml (changed prompts -> new agent versions)
	uv run python scripts/load_agents.py

rules-status: ## List every rule / calendar in force that still needs attorney confirmation (refused outside local/test)
	uv run python scripts/rules_status.py

load-rules: ## Load rules/*.yaml into policy_rules (changed rules -> new versions)
	uv run python scripts/load_rules.py

load-workflows: ## Validate + load workflow_definitions/*.yaml (changed definitions -> new versions)
	uv run python scripts/load_workflows.py

load-templates: ## Validate + load document_templates/ (changed files -> new versions), e.g. `make load-templates by=attorney@example.com`
	@test -n "$(by)" || (echo "usage: make load-templates by=<attorney email>" && exit 2)
	uv run python scripts/load_templates.py --by "$(by)"

render-template: ## Preview a template as PDF with the synthetic sample case, e.g. `make render-template id=L01 [client=bank_of_america] [scenario=attorney_copy,boa]`
	@test -n "$(id)" || (echo "usage: make render-template id=L01 [client=<id>] [scenario=a,b] [out=file.pdf]" && exit 2)
	uv run python scripts/render_template.py "$(id)" $(if $(client),--client "$(client)",) $(if $(scenario),--scenario "$(scenario)",) $(if $(out),--out "$(out)",)

case-data-coverage: ## Which templates the case data builder can build today, e.g. `make case-data-coverage [case=SYN-00002]`
	uv run python scripts/case_data_coverage.py $(if $(case),--case "$(case)",)

psql: ## Open psql on the app database
	docker compose exec postgres psql -U lanis -d lanis

reset-db: ## Recreate the app database + migrate + seed (keeps Temporal data)
	@./scripts/reset_db.sh

reset-all: ## Delete ALL local data (app + Temporal) and start fresh
	@./scripts/reset_db.sh --all

# ---------------------------------------------------------------- quality
smoke: ## End-to-end check (temporary in-process worker)
	uv run python scripts/smoke_test.py

smoke-worker: ## End-to-end check through your running `make worker`
	uv run python scripts/smoke_test.py --use-running-worker

test: ## Unit + workflow tests (no Docker needed)
	uv run pytest

test-integration: ## Integration tests (needs `make up`)
	uv run pytest -m integration

test-live: ## Live LLM tests - REAL API calls, costs money (needs ANTHROPIC_API_KEY + `make up`)
	uv run pytest -m live_llm

lint: ## Lint and format check
	uv run ruff check . && uv run ruff format --check .

fmt: ## Auto-fix lint and format
	uv run ruff check --fix . && uv run ruff format .
