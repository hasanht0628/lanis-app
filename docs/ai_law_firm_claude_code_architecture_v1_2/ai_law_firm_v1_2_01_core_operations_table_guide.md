# Core Operations — Organizations, Intake, Cases & Compliance

**AI Law Firm — Database V1.2 | Single-firm table reference**

## Purpose and assumptions

- **One law firm:** this is our firm's internal AI-operated collections platform, not a multi-law-firm SaaS application. `law_firms`, `firm_memberships`, and firm-scoping `law_firm_id` have been removed from this domain.
- **Multiple placing clients:** `clients` are debt buyers, original creditors or other placement organizations. Each client can have a different intake format, field mapping and business instructions.
- **Unified case model:** every validated placement is normalized to `consumers`, `accounts` and `cases`. V1 allows one account per case and at most one case for an account.
- **Agent-led execution:** PydanticAI proposes actions; Temporal handles execution and human-review waits. Mandatory legal policy, permissions and approvals are enforced by the backend.
- **Evidence:** source documents and original intake bytes are preserved in secure object storage; the operational database stores references, facts and business decisions.
- **Column note:** this describes the agreed V1.2 Mermaid design, not an already-applied SQL migration. Mermaid's `json`, `string` and `timestamp` labels are shorthand for intended PostgreSQL types such as `jsonb`, `text` and `timestamptz`.

## Intake and case flow

`clients` → `intake_batches` → `intake_records` → validated `consumers` + `accounts` → `cases` → `case_events`, `compliance_checks`, `case_holds`, `approvals`, `case_deadlines`.

The exact client mapping is snapshotted with every intake batch. Firm-wide legal requirements apply across all clients; client-specific settings cannot override mandatory legal restrictions.

## Table index

| Table | What it represents |
|---|---|
| `clients` | Organizations that place debt accounts with our single AI law firm, including debt buyers, original creditors and other placing entities; their configuration and intake mapping. |
| `users` | People operating our law firm: attorneys, reviewers, staff, administrators, and other authorized users. |
| `consumers` | Consumer identity and sensitive personal/contact information: name, DOB, encrypted SSN, contact data and identity-review status. |
| `accounts` | The underlying debt and its financial/placement attributes: placing client, consumer, source identifiers, creditor, product, charge-off date and balances. |
| `cases` | Our firm’s operational record for collecting or litigating one account: case number, stage, status, summary, opening and closure dates. |
| `intake_batches` | Each received placement file or import batch, with client, original filename, source object key, checksum, layout and processing totals. |
| `intake_records` | Individual source lines or input records: type, line number, raw/normalized external case ID, parsed values, validation issues, matching status. |
| `case_events` | Append-only significant case events, including event type, actor, structured payload, source and relevant timestamps. |
| `compliance_checks` | Compliance screening requests and results including check type, vendor, result, time validity and underlying evidence. |
| `case_holds` | Active or resolved restrictions on a case: reason, affected capabilities, source event and resolution evidence. |
| `approvals` | Requests for human authorization and their decisions: approval purpose, target/action, exact target/document hash, reviewer and notes. |
| `case_deadlines` | Legal and operational due dates with timezone, source event, approved calculation rule, inputs, owner and completion status. |

## Tables

### `clients`

**What it stores:** Organizations that place debt accounts with our single AI law firm, including debt buyers, original creditors and other placing entities; their configuration and intake mapping.

**Why we need it:** Every client may supply a different placement format, external codes and operational requirements. We normalize all inputs into one internal account/case model.

**Key relationships:** Parent of `accounts`, `cases` and `intake_batches`.

**Example:** A debt buyer submits fixed-width YGC files while an original creditor supplies CSV; each has its own versioned mapping.

**Important limitation / rule:** `client_type` describes the placing organization, not proof of ownership or litigation standing. `intake_config` defines parser/mapping/validation rules; `config` contains general client settings.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `name` | `string` | — |
| `client_type` | `string` | — |
| `external_client_code` | `string` | — |
| `config` | `json` | — |
| `intake_config` | `json` | — |
| `created_at` | `timestamp` | — |

### `users`

**What it stores:** People operating our law firm: attorneys, reviewers, staff, administrators, and other authorized users.

**Why we need it:** Humans must review legal actions, manage exceptions, make accountable decisions and access the case system.

**Key relationships:** Referenced by `approvals.reviewer_user_id`, `case_holds.resolved_by_user_id`, and `case_deadlines.responsible_user_id`.

**Example:** An attorney logs in and approves the exact document version proposed for mailing.

**Important limitation / rule:** `roles` supports one or more roles without `firm_memberships`. Backend authorization must verify permissions and attorney qualifications before restricted actions.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `email` | `string` | — |
| `display_name` | `string` | — |
| `identity_provider_subject` | `string` | — |
| `status` | `string` | — |
| `roles` | `json` | — |
| `created_at` | `timestamp` | — |

### `consumers`

**What it stores:** Consumer identity and sensitive personal/contact information: name, DOB, encrypted SSN, contact data and identity-review status.

**Why we need it:** Agents and staff need dependable consumer identity for matching, correspondence, compliance screening, and case work.

**Key relationships:** One `consumers` row can be referenced by many `accounts`; each account has one primary consumer in V1.

**Example:** An account is linked to a consumer record after identity validation and duplicate detection.

**Important limitation / rule:** Protect SSNs and PII; do not use unverified contact information or assume multiple obligors are supported in V1.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `legal_name` | `string` | — |
| `dob` | `date` | — |
| `encrypted_ssn` | `binary` | — |
| `contact_data` | `json` | — |
| `identity_review_status` | `string` | — |
| `created_at` | `timestamp` | — |
| `updated_at` | `timestamp` | — |

### `accounts`

**What it stores:** The underlying debt and its financial/placement attributes: placing client, consumer, source identifiers, creditor, product, charge-off date and balances.

**Why we need it:** Debt facts and financial information must be separate from a case’s operational stage and activity.

**Key relationships:** Each account belongs to one `client` and one `consumer`; an account is associated with at most one `case` in V1.

**Example:** The same client submits an account with an original account ID and a stated balance; validation keeps the imported source reference.

**Important limitation / rule:** `current_balance` must come from verified financial posting/reconciliation, not an agent estimate. A placing client is not necessarily the current debt owner.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `client_id` | `uuid` | FK |
| `consumer_id` | `uuid` | FK |
| `external_account_id` | `string` | — |
| `original_ygc_case_id` | `string` | — |
| `product_code` | `string` | — |
| `creditor_name` | `string` | — |
| `charge_off_date` | `date` | — |
| `opening_balance` | `decimal` | — |
| `currency` | `string` | — |
| `current_balance` | `decimal` | — |
| `balance_verified_at` | `timestamp` | — |
| `data_quality_status` | `string` | — |
| `extra_data` | `json` | — |
| `created_at` | `timestamp` | — |
| `updated_at` | `timestamp` | — |

### `cases`

**What it stores:** Our firm’s operational record for collecting or litigating one account: case number, stage, status, summary, opening and closure dates.

**Why we need it:** Agents and staff need a stable unit of work with independent lifecycle state, approvals, holds, deadlines and events.

**Key relationships:** Belongs to `clients` and uniquely references `accounts`; parent of case events, checks, holds, approvals and deadlines.

**Example:** An account successfully placed by a client becomes an open case that agents can evaluate.

**Important limitation / rule:** V1 requires one case per account. Mandatory legal/compliance gates are implemented in backend policy, not solely encoded by `lifecycle_stage`.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `client_id` | `uuid` | FK |
| `account_id` | `uuid` | FK |
| `case_number` | `string` | — |
| `lifecycle_stage` | `string` | — |
| `status` | `string` | — |
| `opened_at` | `timestamp` | — |
| `closed_at` | `timestamp` | — |
| `closure_reason` | `string` | — |
| `summary` | `json` | — |
| `created_at` | `timestamp` | — |
| `updated_at` | `timestamp` | — |

### `intake_batches`

**What it stores:** Each received placement file or import batch, with client, original filename, source object key, checksum, layout and processing totals.

**Why we need it:** Supports traceability, repeatable parsing, error handling, and reconciliation for client-specific formats.

**Key relationships:** Belongs to `clients`; parent of `intake_records`.

**Example:** A monthly YGC placement from Client A is stored as an immutable original, with the actual mapping used for parsing.

**Important limitation / rule:** `mapping_snapshot` and `mapping_sha256` preserve the exact mapping/configuration applied at import time. Original bytes belong in secure object storage.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `client_id` | `uuid` | FK |
| `original_filename` | `string` | — |
| `storage_key` | `string` | — |
| `sha256` | `string` | — |
| `layout_version` | `string` | — |
| `mapping_snapshot` | `json` | — |
| `mapping_sha256` | `string` | — |
| `status` | `string` | — |
| `totals` | `json` | — |
| `received_at` | `timestamp` | — |
| `completed_at` | `timestamp` | — |

### `intake_records`

**What it stores:** Individual source lines or input records: type, line number, raw/normalized external case ID, parsed values, validation issues, matching status.

**Why we need it:** We need to audit and fix malformed source rows without losing the original context or accidentally creating duplicate cases.

**Key relationships:** Belongs to `intake_batches`, optionally matches a `case`.

**Example:** A `01` YGC account line, `02` consumer line, or `09` historical note can be validated and tracked separately.

**Important limitation / rule:** `parsed_data` is derived; immutable source files are authoritative. Never assume raw external IDs are unique.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `batch_id` | `uuid` | FK |
| `line_number` | `int` | — |
| `record_type` | `string` | — |
| `external_case_id_raw` | `string` | — |
| `normalized_external_case_id` | `string` | — |
| `parsed_data` | `json` | — |
| `validation_issues` | `json` | — |
| `matched_case_id` | `uuid` | FK |
| `status` | `string` | — |
| `created_at` | `timestamp` | — |

### `case_events`

**What it stores:** Append-only significant case events, including event type, actor, structured payload, source and relevant timestamps.

**Why we need it:** Creates a durable, auditable timeline of case changes and business activity independent of the AI observability platform.

**Key relationships:** Belongs to `cases`; may be referenced by holds and deadlines.

**Example:** A compliance restriction is applied, an attorney approves a letter, or the case is closed.

**Important limitation / rule:** Do not confuse this legally meaningful business timeline with Langfuse traces or Temporal workflow history.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `case_id` | `uuid` | FK |
| `event_type` | `string` | — |
| `event_schema_version` | `int` | — |
| `actor_type` | `string` | — |
| `actor_id` | `uuid` | — |
| `payload` | `json` | — |
| `source_reference` | `string` | — |
| `correlation_id` | `uuid` | — |
| `occurred_at` | `timestamp` | — |
| `recorded_at` | `timestamp` | — |

### `compliance_checks`

**What it stores:** Compliance screening requests and results including check type, vendor, result, time validity and underlying evidence.

**Why we need it:** Required checks must be recorded and evaluated before restricted collection or litigation actions can proceed.

**Key relationships:** Belongs to `cases`; may link to an `integration_operation` and evidence `document`.

**Example:** Bankruptcy or SCRA result is received and stored along with the vendor evidence and its date.

**Important limitation / rule:** Keep raw vendor response references, differentiate result from status, and require fresh/appropriate checks when rules demand them.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `case_id` | `uuid` | FK |
| `check_type` | `string` | — |
| `status` | `string` | — |
| `result` | `string` | — |
| `vendor_name` | `string` | — |
| `integration_operation_id` | `uuid` | FK |
| `evidence_document_id` | `uuid` | FK |
| `raw_response_key` | `string` | — |
| `requested_at` | `timestamp` | — |
| `completed_at` | `timestamp` | — |
| `valid_until` | `timestamp` | — |
| `metadata` | `json` | — |

### `case_holds`

**What it stores:** Active or resolved restrictions on a case: reason, affected capabilities, source event and resolution evidence.

**Why we need it:** A dispute, bankruptcy, cease-and-desist or other restriction must block the specific prohibited actions until safely resolved.

**Key relationships:** Belongs to `cases`; optional resolver is a `user` and source is a `case_event`.

**Example:** A consumer dispute puts outbound collection actions on hold until approved review resolves it.

**Important limitation / rule:** Multiple holds may coexist. `restricted_capabilities` must be interpreted by deterministic policy checks; an agent cannot override a hold.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `case_id` | `uuid` | FK |
| `hold_type` | `string` | — |
| `status` | `string` | — |
| `reason` | `string` | — |
| `restricted_capabilities` | `string` | — |
| `source_event_id` | `uuid` | FK |
| `opened_at` | `timestamp` | — |
| `resolved_at` | `timestamp` | — |
| `resolved_by_user_id` | `uuid` | FK |
| `resolution_evidence_document_id` | `uuid` | FK |

### `approvals`

**What it stores:** Requests for human authorization and their decisions: approval purpose, target/action, exact target/document hash, reviewer and notes.

**Why we need it:** Some legal actions require an accountable person to approve the exact proposal before execution.

**Key relationships:** Belongs to `cases`; reviewer references `users`; may reference a `document` or `agent_execution`.

**Example:** A lawyer approves a specific validation notice version; the workflow resumes after verifying approval.

**Important limitation / rule:** Approved target content must not change unnoticed. Temporal manages waits; this table is the business authority for human decisions.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `case_id` | `uuid` | FK |
| `approval_type` | `string` | — |
| `target_type` | `string` | — |
| `target_id` | `uuid` | — |
| `target_hash` | `string` | — |
| `target_document_id` | `uuid` | FK |
| `requested_by_agent_execution_id` | `uuid` | FK |
| `reviewer_user_id` | `uuid` | FK |
| `status` | `string` | — |
| `request_summary` | `string` | — |
| `review_notes` | `string` | — |
| `requested_at` | `timestamp` | — |
| `decided_at` | `timestamp` | — |

### `case_deadlines`

**What it stores:** Legal and operational due dates with timezone, source event, approved calculation rule, inputs, owner and completion status.

**Why we need it:** Cases need auditable deadlines rather than dates guessed by agents.

**Key relationships:** Belongs to `cases`; may reference a triggering `case_event` and responsible `user`.

**Example:** A verified service event creates a jurisdiction-specific response deadline subject to approved calculation rules.

**Important limitation / rule:** Date calculations must be jurisdiction-appropriate and reviewed; the database records, but does not itself validate, legal rules.

**Columns (V1.2 ERD)**

| Column | ERD type | Key |
|---|---|---|
| `id` | `uuid` | PK |
| `case_id` | `uuid` | FK |
| `deadline_type` | `string` | — |
| `due_at` | `timestamp` | — |
| `jurisdiction_timezone` | `string` | — |
| `status` | `string` | — |
| `source_event_id` | `uuid` | FK |
| `approved_rule_ref` | `string` | — |
| `calculation_inputs` | `json` | — |
| `responsible_user_id` | `uuid` | FK |
| `completed_at` | `timestamp` | — |
| `created_at` | `timestamp` | — |

## Changes from V1.1

- Removed `law_firms` and `firm_memberships`.
- Removed `law_firm_id` from all Domain 1 tables.
- Added `clients.client_type` and `clients.intake_config`.
- Added `users.roles` and replaced `approvals.reviewer_membership_id` with `approvals.reviewer_user_id`.
- Added `intake_batches.mapping_snapshot` and `intake_batches.mapping_sha256`.
- Preserved the existing case/account, compliance, intake and event entities.

**Other domains:** their obsolete `law_firm_id` columns and foreign keys still need removal during V1.2 updates. The existing V1.1 SQL has not been migrated by this documentation.
