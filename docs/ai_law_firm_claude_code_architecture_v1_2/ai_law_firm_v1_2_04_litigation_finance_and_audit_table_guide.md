# Litigation, Financial Operations, Integrations & Audit

**AI Law Firm — Database V1.2 | Table Reference**

This document explains the **9 Module 4 business tables** in the V1.2 single-law-firm design. It adapts the V1.1 SQL draft and applies the agreed single-law-firm changes. The V1.2 SQL migration has not yet been implemented. `cases`, `accounts`, and `event_outbox` are cross-module reference entities on the ERD, not additional Module 4 tables.

## Assumptions and conventions

- **V1 case model:** one case has one account; one account can belong to at most one case.

- **Agent-led workflows:** agents plan the work; backend services enforce mandatory rules and human authorization.

- **Source of truth:** relational records contain authoritative facts; original files and evidence live in secure object storage.

- **Single law firm:** There is no `law_firms` table and no `law_firm_id` on any Module 4 table. Enforce role-based authorization and appropriate client/case access in the application and database policies. Client identity is not the same as debt ownership or plaintiff identity.

- **JSONB:** flexible metadata and snapshots, not a substitute for integrity checks or independently auditable events.

- **Columns below:** reflect the proposed V1.2 design derived from the SQL draft. “Required” means `NOT NULL` in the proposed declaration, not necessarily business-validated. `integrations.client_id` is a **new nullable V1.2 column**; all other changes here remove `law_firm_id`.

## How this domain fits into the system

A case can have lawsuits; an account has posted transactions; a case has payment arrangements and provider payment records. Integrations preserve external side effects and audit records preserve sensitive changes.

## Table index

| Table | Purpose |
|---|---|
| [`lawsuits`](#lawsuits) | Court-proceeding identity and status: jurisdiction, court number, filing time, parties snapshot, attorney and metadata. |
| [`court_activities`](#court_activities) | Individual verified or reported court events: filings, service, answers, motions, hearings and enforcement. |
| [`judgments`](#judgments) | Judgment facts including date, awarded amount, rate, status, renewal/expiration and supporting evidence. |
| [`account_transactions`](#account_transactions) | Posted financial entries such as payments, fees, interest, adjustments and reversals, with effective date and source. |
| [`payment_plans`](#payment_plans) | Negotiated payment-plan/settlement terms, agreed amount, installment schedule snapshot, start date, status and approval. |
| [`payment_records`](#payment_records) | Individual provider payment attempts or payments, statuses, provider IDs, scheduled/settled dates and posting link. |
| [`integrations`](#integrations) | External service configuration: provider, type, enabled state, nonsecret config and secret-reference locator. |
| [`integration_operations`](#integration_operations) | Significant external API actions with idempotency key, request/response evidence refs, retries, provider IDs and status. |
| [`audit_events`](#audit_events) | Security and sensitive data-change history: actor, action, entity, before/after snapshots and correlation ID. |

## Courts and litigation

### `lawsuits`

**What it stores:** Court-proceeding identity and status: jurisdiction, court number, filing time, parties snapshot, attorney and metadata.

**Why we need it:** A collection case may have a legal action with its own court identity and history.

**Key relationships:** Belongs to `cases`; parent of `court_activities` and `judgments`.

**Example:** An approved complaint is filed in county court and receives a docket number.

**Important limitation / rule:** A case may have multiple lawsuits over time; V1 does not merge multiple accounts into a lawsuit.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `case_id` | `uuid` | required |
| `court_name` | `text` | optional |
| `court_identifier` | `text` | optional |
| `jurisdiction` | `text` | required |
| `court_case_number` | `text` | optional |
| `filed_at` | `timestamptz` | optional |
| `status` | `text` | required |
| `plaintiff_snapshot` | `text` | optional |
| `defendant_snapshot` | `text` | optional |
| `assigned_attorney_id` | `uuid` | optional |
| `metadata` | `jsonb` | required |
| `created_at` | `timestamptz` | required |
| `updated_at` | `timestamptz` | required |

### `court_activities`

**What it stores:** Individual verified or reported court events: filings, service, answers, motions, hearings and enforcement.

**Why we need it:** Legal actions have timestamps, results and supporting evidence that must be distinguishable from an AI suggestion.

**Key relationships:** Belongs to `lawsuits`; can reference supporting `documents`.

**Example:** Court portal shows an answer filed; agent checks its authenticity and records it.

**Important limitation / rule:** `metadata` is flexible, but important activity types need typed validation and provenance.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `lawsuit_id` | `uuid` | required |
| `activity_type` | `text` | required |
| `description` | `text` | optional |
| `status` | `text` | required |
| `event_at` | `timestamptz` | optional |
| `document_id` | `uuid` | optional |
| `external_reference` | `text` | optional |
| `event_schema_version` | `int` | required |
| `verification_status` | `text` | required |
| `metadata` | `jsonb` | required |
| `actor_type` | `text` | optional |
| `actor_id` | `uuid` | optional |
| `created_at` | `timestamptz` | required |

### `judgments`

**What it stores:** Judgment facts including date, awarded amount, rate, status, renewal/expiration and supporting evidence.

**Why we need it:** Judgment execution and renewal need a distinct court-authoritative record.

**Key relationships:** Belongs to `lawsuits`; may reference a document for evidence.

**Example:** A judgment is entered and later partially satisfied or renewed.

**Important limitation / rule:** `remaining_balance` must be reconciled with ledger and governing rules, not written from model estimates.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `lawsuit_id` | `uuid` | required |
| `judgment_date` | `date` | required |
| `amount` | `numeric(18,2)` | required |
| `remaining_balance` | `numeric(18,2)` | optional |
| `interest_rate` | `numeric(12,8)` | optional |
| `status` | `text` | required |
| `expiration_date` | `date` | optional |
| `last_renewal_date` | `date` | optional |
| `evidence_document_id` | `uuid` | optional |
| `metadata` | `jsonb` | required |
| `created_at` | `timestamptz` | required |
| `updated_at` | `timestamptz` | required |

## Financial records

### `account_transactions`

**What it stores:** Posted financial entries such as payments, fees, interest, adjustments and reversals, with effective date and source.

**Why we need it:** Authoritative financial history requires entries instead of overwriting balances without explanation.

**Key relationships:** Belongs to `accounts`; may be linked from `payment_records` on settlement.

**Example:** A verified $500 payment posts an entry against the account.

**Important limitation / rule:** Use deterministic posting, financial sign conventions and reversals; not a complete trust-account ledger.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `account_id` | `uuid` | required |
| `transaction_type` | `text` | required |
| `amount` | `numeric(18,2)` | required |
| `currency` | `char(3)` | required |
| `effective_date` | `date` | required |
| `description` | `text` | optional |
| `source` | `text` | optional |
| `source_reference` | `text` | optional |
| `reversal_of_transaction_id` | `uuid` | optional |
| `evidence_storage_key` | `text` | optional |
| `metadata` | `jsonb` | required |
| `posted_at` | `timestamptz` | required |

### `payment_plans`

**What it stores:** Negotiated payment-plan/settlement terms, agreed amount, installment schedule snapshot, start date, status and approval.

**Why we need it:** Agents must know the contractual schedule independently of actual money received.

**Key relationships:** Belongs to `cases`; may reference `approvals`; parent of `payment_records`.

**Example:** A consumer agrees to three $1,000 installments.

**Important limitation / rule:** `terms_snapshot` is a schedule, not proof that installments cleared.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `case_id` | `uuid` | required |
| `plan_type` | `text` | required |
| `original_balance` | `numeric(18,2)` | optional |
| `agreed_amount` | `numeric(18,2)` | optional |
| `terms_snapshot` | `jsonb` | required |
| `start_date` | `date` | optional |
| `status` | `text` | required |
| `approval_id` | `uuid` | optional |
| `created_at` | `timestamptz` | required |
| `updated_at` | `timestamptz` | required |

### `payment_records`

**What it stores:** Individual provider payment attempts or payments, statuses, provider IDs, scheduled/settled dates and posting link.

**Why we need it:** Scheduled, submitted, processing and settled are distinct; idempotent reconciliation is essential.

**Key relationships:** Belongs to `cases`; optionally to `payment_plans`, and may link to a posted `account_transactions` entry.

**Example:** A checkbook payment has an external ID but is not treated as settled until confirmed.

**Important limitation / rule:** Partial unique index protects duplicate provider payment IDs; returned payments require correction/reversal handling.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `case_id` | `uuid` | required |
| `payment_plan_id` | `uuid` | optional |
| `amount` | `numeric(18,2)` | required |
| `method` | `text` | optional |
| `provider` | `text` | optional |
| `provider_payment_id` | `text` | optional |
| `scheduled_date` | `date` | optional |
| `status` | `text` | required |
| `settled_at` | `timestamptz` | optional |
| `account_transaction_id` | `uuid` | optional |
| `metadata` | `jsonb` | required |
| `created_at` | `timestamptz` | required |
| `updated_at` | `timestamptz` | required |

## External systems and audit

### `integrations`

**What it stores:** External service configuration: provider, type, enabled state, nonsecret config and secret-reference locator.

**Why we need it:** Our law firm uses external APIs for email, mail, scrubs, payments and court data. Some connections apply to the whole firm; others are dedicated to a placing client, such as its creditor portal.

**Key relationships:** Optionally belongs to a placing `client` (`client_id`); a null `client_id` means firm-wide configuration. Parent of `integration_operations` and optionally linked from `ingestion_sources`.

**Example:** Our firm configures a shared Microsoft Graph mailbox integration, while a particular debt-buyer client has its own creditor-portal connection.

**Important limitation / rule:** Never store raw API credentials in `config`. A client-specific integration must be authorized for that client; sharing an integration must not expose another client’s records.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `client_id` | `uuid` | optional; FK to `clients.id`, null for firm-wide integration |
| `integration_type` | `text` | required |
| `provider_name` | `text` | required |
| `display_name` | `text` | required |
| `config` | `jsonb` | required |
| `credential_secret_ref` | `text` | optional |
| `enabled` | `boolean` | required |
| `last_success_at` | `timestamptz` | optional |
| `created_at` | `timestamptz` | required |
| `updated_at` | `timestamptz` | required |

### `integration_operations`

**What it stores:** Significant external API actions with idempotency key, request/response evidence refs, retries, provider IDs and status.

**Why we need it:** Agent tool requests must be durable and reconciled after timeouts to prevent duplicate mail, payments or filings.

**Key relationships:** Belongs to `integrations`, optionally a `case` and an `agent_execution`.

**Example:** A mail submission times out; the system checks the external job before retrying.

**Important limitation / rule:** An observability trace is not a replacement for legal/business operation evidence.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `integration_id` | `uuid` | required |
| `case_id` | `uuid` | optional |
| `agent_execution_id` | `uuid` | optional |
| `operation_type` | `text` | required |
| `idempotency_key` | `text` | required |
| `status` | `text` | required |
| `request_storage_key` | `text` | optional |
| `response_storage_key` | `text` | optional |
| `external_operation_id` | `text` | optional |
| `attempts` | `int` | required |
| `error_code` | `text` | optional |
| `created_at` | `timestamptz` | required |
| `completed_at` | `timestamptz` | optional |

### `audit_events`

**What it stores:** Security and sensitive data-change history: actor, action, entity, before/after snapshots and correlation ID.

**Why we need it:** Investigations and access reviews require a record of who changed settings or sensitive records, distinct from case activity.

**Key relationships:** Optionally belongs to a case; points polymorphically to changed entities. This is a firm-wide audit log, with case/client access controls enforced outside this table.

**Example:** An administrator updates a client-scoped integration configuration or an internal user’s role.

**Important limitation / rule:** Redact sensitive PII and enforce append-only handling with appropriate retention.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `case_id` | `uuid` | optional |
| `actor_type` | `text` | required |
| `actor_id` | `uuid` | optional |
| `action` | `text` | required |
| `entity_type` | `text` | required |
| `entity_id` | `uuid` | optional |
| `before_snapshot` | `jsonb` | optional |
| `after_snapshot` | `jsonb` | optional |
| `correlation_id` | `uuid` | optional |
| `metadata` | `jsonb` | required |
| `occurred_at` | `timestamptz` | required |

## V1.1 → V1.2 changes (Module 4 only)

- Removed `law_firm_id` from the nine Module 4 business tables and from the cross-module reference entities shown in the ERD.
- Added **nullable `integrations.client_id`**. `NULL` = shared firm integration; non-null = dedicated to a particular placing client (e.g., a creditor portal).
- Kept `integration_operations.integration_id` and case/agent execution references. The integration's client scope must be checked against any related case's `client_id` before a tool call executes.
- Kept litigation, payments, ledger, integration operations, and audit behavior otherwise unchanged. No new business tables.
- Rebuild the integration operation uniqueness constraint as `(integration_id, idempotency_key)` after removing `law_firm_id`; verify all original tenant-scoped keys/indexes/FKs are adjusted consistently.
- Existing `event_outbox` belongs to Module 2, and is shown only as a related reference in the Module 4 ERD.

## Before implementation

This is a documentation of the **draft schema**, not a declaration that all business rules are already enforced. Execute the V1.2 migration in a test PostgreSQL instance; replace firm-scoped composite foreign keys and unique indexes, preserve client/case consistency, verify internal user authorization, and test legal-policy checks, evidence versioning, exception handling and idempotent external actions. The V1.2 design has not yet been validated by a live migration.
