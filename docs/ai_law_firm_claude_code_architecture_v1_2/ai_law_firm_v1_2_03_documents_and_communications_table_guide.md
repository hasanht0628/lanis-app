# Documents, Communications & Inbound Ingestion

**AI Law Firm — Database V1.2 | Table Reference**

This document explains **5 Module 3 tables** in the V1.2 single-law-firm design, adapted from the V1.1 SQL draft. The V1.2 SQL migration has not yet been implemented.

## Assumptions and conventions

- **V1 case model:** one case has one account; one account can belong to at most one case.

- **Agent-led workflows:** agents plan the work; backend services enforce mandatory rules and human authorization.

- **Source of truth:** relational records contain authoritative facts; original files and evidence live in secure object storage.

- **Single law firm:** No `law_firms` table or `law_firm_id` columns. Access to case documents and correspondence is controlled by our application roles and case permissions.

- **JSONB:** flexible metadata and snapshots, not a substitute for integrity checks or independently auditable events.

- **Columns below:** reflect the SQL draft. “Required” means `NOT NULL` in the column declaration, not necessarily business-validated.

## How this domain fits into the system

A source produces an ingestion item; a verified match links it to a case; correspondence and documents are stored separately; every outbound attempt is tracked.

## Table index

| Table | Purpose |
|---|---|
| [`documents`](#documents) | Metadata and immutable/versioned file references for intake evidence, generated letters, filings, templates, receipts and attachments. |
| [`communications`](#communications) | Inbound or outbound correspondence records: channel, direction, content reference, sender/recipient snapshots, attachments and status. |
| [`communication_deliveries`](#communication_deliveries) | Each attempt to deliver an outbound communication, including recipient snapshot, provider, idempotency key, status and proof. |
| [`ingestion_sources`](#ingestion_sources) | Configured incoming feeds such as email mailbox, scanned-mail inbox, court site or creditor portal, plus sync cursor. |
| [`ingestion_items`](#ingestion_items) | Raw inbound items before case matching/classification: original location, checksum, source ID, timestamps, candidates and review status. |

## Evidence and correspondence

### `documents`

**What it stores:** Metadata and immutable/versioned file references for intake evidence, generated letters, filings, templates, receipts and attachments.

**Why we need it:** Need to know what exact evidence existed and what exact version was approved or sent.

**Key relationships:** Optionally belongs to `cases`; referenced by approvals, court activity, and communications.

**Example:** A validation notice has versions 1 and 2, each with its own stored file and hash.

**Important limitation / rule:** PDF bytes live in encrypted object storage; Document versions are individual rows grouped by `document_family_id`.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `case_id` | `uuid` | optional |
| `document_family_id` | `uuid` | optional |
| `version` | `int` | required |
| `document_type` | `text` | required |
| `title` | `text` | required |
| `source_type` | `text` | optional |
| `storage_key` | `text` | required |
| `sha256` | `text` | required |
| `mime_type` | `text` | required |
| `status` | `text` | required |
| `created_by_actor_type` | `text` | optional |
| `created_by_actor_id` | `uuid` | optional |
| `created_at` | `timestamptz` | required |

### `communications`

**What it stores:** Inbound or outbound correspondence records: channel, direction, content reference, sender/recipient snapshots, attachments and status.

**Why we need it:** Provides a consolidated correspondence history across email, scanned mail, and other channels.

**Key relationships:** Optionally associated with `cases` and `ingestion_items`; has delivery attempts in `communication_deliveries`.

**Example:** A scanned dispute letter becomes an inbound communication linked to its source item.

**Important limitation / rule:** Court docket data from scraping may be an ingestion item without being human correspondence.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `case_id` | `uuid` | optional |
| `ingestion_item_id` | `uuid` | optional |
| `channel` | `text` | required |
| `direction` | `text` | required |
| `subject` | `text` | optional |
| `content_storage_key` | `text` | optional |
| `body_excerpt` | `text` | optional |
| `sender_snapshot` | `jsonb` | required |
| `recipients_snapshot` | `jsonb` | required |
| `attachment_document_ids` | `uuid[]` | required |
| `status` | `text` | required |
| `created_by_execution_id` | `uuid` | optional |
| `occurred_at` | `timestamptz` | optional |
| `created_at` | `timestamptz` | required |

### `communication_deliveries`

**What it stores:** Each attempt to deliver an outbound communication, including recipient snapshot, provider, idempotency key, status and proof.

**Why we need it:** A provider accepting a job is not the same as printing, sending or delivering; retries must not duplicate letters.

**Key relationships:** Belongs to `communications`; may reference `integration_operations`.

**Example:** Mail vendor times out, then original job is reconciled rather than blindly resubmitted.

**Important limitation / rule:** Separate logical communication from each physical provider attempt.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `communication_id` | `uuid` | required |
| `recipient_snapshot` | `jsonb` | required |
| `integration_operation_id` | `uuid` | optional |
| `provider` | `text` | optional |
| `provider_job_id` | `text` | optional |
| `idempotency_key` | `text` | required |
| `attempt_number` | `int` | required |
| `status` | `text` | required |
| `evidence_storage_key` | `text` | optional |
| `submitted_at` | `timestamptz` | optional |
| `delivered_at` | `timestamptz` | optional |
| `created_at` | `timestamptz` | required |

## Inbound ingestion

### `ingestion_sources`

**What it stores:** Configured incoming feeds such as email mailbox, scanned-mail inbox, court site or creditor portal, plus sync cursor.

**Why we need it:** One common ingestion system should handle multiple external channels without custom downstream case logic.

**Key relationships:** May link to an `integrations` configuration; parent of `ingestion_items`. Sources may be configured for individual client channels without introducing another table.

**Example:** A Microsoft 365 shared inbox is configured as an input source.

**Important limitation / rule:** Credentials must be stored via secret references, not source `config` JSON.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `source_type` | `text` | required |
| `display_name` | `text` | required |
| `integration_id` | `uuid` | optional |
| `config` | `jsonb` | required |
| `enabled` | `boolean` | required |
| `cursor_ref` | `text` | optional |
| `last_synced_at` | `timestamptz` | optional |
| `created_at` | `timestamptz` | required |

### `ingestion_items`

**What it stores:** Raw inbound items before case matching/classification: original location, checksum, source ID, timestamps, candidates and review status.

**Why we need it:** Agents need to safely process unmatched mail and court data without attaching it to the wrong case.

**Key relationships:** Belongs to `ingestion_sources`; optional matched case; can scope pre-case `agent_tasks`.

**Example:** A scanned letter arrives with ambiguous case number and is routed for review.

**Important limitation / rule:** Track `physical_received_at` separately from scan-email receipt time.

**Columns in V1.2 design**

| Column | SQL type | Declaration |
|---|---|---|
| `id` | `uuid` | primary key |
| `source_id` | `uuid` | required |
| `external_id` | `text` | optional |
| `content_type` | `text` | required |
| `raw_storage_key` | `text` | required |
| `sha256` | `text` | required |
| `captured_at` | `timestamptz` | required |
| `received_at` | `timestamptz` | optional |
| `physical_received_at` | `timestamptz` | optional |
| `matched_case_id` | `uuid` | optional |
| `candidate_matches` | `jsonb` | required |
| `match_status` | `text` | required |
| `classification` | `text` | optional |
| `status` | `text` | required |
| `metadata` | `jsonb` | required |

## Changes from V1.1 to V1.2

- Removed `law_firm_id` from `documents`, `communications`, `communication_deliveries`, `ingestion_sources`, and `ingestion_items`.
- No new tables were introduced, and all five tables retain their existing responsibilities.
- Relationships to `cases`, `integrations`, and `integration_operations` remain; references to these tables are cross-module.
- A client-specific inbound mailbox or portal can be configured through `ingestion_sources.config` and its linked integration. The schema does not add a separate `client_id` column in this revision; client ownership is established through the matched case where applicable, or through validated source configuration.
- The high-level Module 3 diagram is unchanged.

## Before implementation

This is a documentation of the **draft schema**, not a declaration that all business rules are already enforced. Execute migrations in a test PostgreSQL instance and validate foreign keys, case access controls, legal-policy checks, evidence versioning, exception handling and idempotent external actions. These V1.2 changes have not yet been applied or verified in a live PostgreSQL migration.
