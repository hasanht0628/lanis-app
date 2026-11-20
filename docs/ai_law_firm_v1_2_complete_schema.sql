-- AI Law Firm V1.2 | Single firm | PostgreSQL 16+ with pgvector
-- Canonical schema: 38 business tables (the 35 V1.2 tables + workflow_definitions, revision 6,
-- + document_templates and document_template_uses, revision 9),
-- derived from V1.1 DDL + finalized V1.2 diagrams/guides.
-- For a FRESH, EMPTY development database; NOT an in-place ALTER migration.
-- Embedding: vector(1536) reflects V1.2 docs; verify model dimensionality BEFORE ingesting chunks.
-- API must enforce access control, client-scope and capability checks. No tenant RLS is installed.
-- Not a substitute for application authorization, legal approval procedures, or verified policies.
-- AI Law Firm V1.2 — PostgreSQL 16+ / pgvector
-- Draft architecture. Requires security, legal-policy and migration review prior to production.
-- One case has exactly one account; case.account_id is UNIQUE in V1.
-- Single law firm. API enforces user roles, client scope and case access; no tenant RLS.
-- Actor references (actor_type / actor_id) are polymorphic; protect audit history in application/database controls.
-- Revision 2 (approved fixes, see schema_decisions_v1_2.md #20-#24): append-only case_events/audit_events,
-- restricted users.roles, self-rooted document families, updated_at triggers, no pgcrypto
-- (gen_random_uuid() is built into PostgreSQL 13+).
-- Revision 6 (schema_decisions_v1_2.md #38): workflow_definitions - versioned case-lifecycle definitions.
-- Revision 9 (schema_decisions_v1_2.md #45-#47): document_templates + document_template_uses.
BEGIN;
CREATE EXTENSION IF NOT EXISTS vector;

-- users.roles must be a JSON array of distinct, known role names (no nulls, numbers or nesting).
CREATE FUNCTION valid_user_roles_v12(roles jsonb) RETURNS boolean LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT CASE WHEN jsonb_typeof(roles) <> 'array' THEN false
   ELSE roles <@ '["firm_admin","attorney","reviewer","operator","client_viewer"]'::jsonb
    AND jsonb_array_length(roles) = (SELECT count(DISTINCT r) FROM jsonb_array_elements(roles) AS r)
 END
$$;

-- ORGANIZATIONS & ACCESS
CREATE TABLE clients (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 name text NOT NULL, client_type text NOT NULL DEFAULT 'other', external_client_code text,
 config jsonb NOT NULL DEFAULT '{}'::jsonb,
 intake_config jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (external_client_code)
);
CREATE TABLE users (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), email text NOT NULL UNIQUE,
 display_name text NOT NULL, identity_provider_subject text UNIQUE,
 status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
 roles jsonb NOT NULL DEFAULT '["operator"]'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(),
 CONSTRAINT users_roles_valid_check CHECK (valid_user_roles_v12(roles)),
 CONSTRAINT users_active_has_role_check CHECK (status <> 'active' OR roles <> '[]'::jsonb)
);

-- INTAKE & CASE CORE
CREATE TABLE consumers (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 legal_name text NOT NULL, dob date, encrypted_ssn bytea,
 contact_data jsonb NOT NULL DEFAULT '{}'::jsonb,
 identity_review_status text NOT NULL DEFAULT 'unverified',
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE accounts (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 client_id uuid NOT NULL, consumer_id uuid NOT NULL,
 external_account_id text, original_ygc_case_id text,
 product_code text, creditor_name text, charge_off_date date,
 opening_balance numeric(18,2), currency char(3) NOT NULL DEFAULT 'USD',
 current_balance numeric(18,2), balance_verified_at timestamptz,
 data_quality_status text NOT NULL DEFAULT 'pending',
 extra_data jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK (opening_balance IS NULL OR opening_balance >= 0)
);
CREATE TABLE cases (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 client_id uuid NOT NULL, account_id uuid NOT NULL UNIQUE,
 case_number text NOT NULL,
 lifecycle_stage text NOT NULL DEFAULT 'intake',
 status text NOT NULL DEFAULT 'intake_review' CHECK (status IN ('intake_review','active','paused','closed')),
 opened_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz,
 closure_reason text, summary jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (case_number),
 CHECK ((status = 'closed') = (closed_at IS NOT NULL))
);
CREATE TABLE intake_batches (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 client_id uuid NOT NULL, original_filename text NOT NULL,
 storage_key text NOT NULL, sha256 text NOT NULL, layout_version text,
 mapping_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb, mapping_sha256 text,
 status text NOT NULL DEFAULT 'received',
 totals jsonb NOT NULL DEFAULT '{}'::jsonb,
 received_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz
);
CREATE TABLE intake_records (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 batch_id uuid NOT NULL, line_number int NOT NULL CHECK (line_number > 0),
 record_type text NOT NULL, external_case_id_raw text,
 normalized_external_case_id text,
 parsed_data jsonb NOT NULL DEFAULT '{}'::jsonb,
 validation_issues jsonb NOT NULL DEFAULT '[]'::jsonb,
 matched_case_id uuid, status text NOT NULL DEFAULT 'unprocessed',
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (batch_id, line_number)
);
CREATE TABLE case_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, event_type text NOT NULL, event_schema_version int NOT NULL DEFAULT 1,
 actor_type text NOT NULL CHECK (actor_type IN ('human','agent','system','vendor')),
 actor_id uuid, payload jsonb NOT NULL DEFAULT '{}'::jsonb,
 source_reference text, correlation_id uuid,
 occurred_at timestamptz NOT NULL DEFAULT now(), recorded_at timestamptz NOT NULL DEFAULT now()
);

-- COMPLIANCE & HUMAN AUTHORIZATION
CREATE TABLE compliance_checks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, check_type text NOT NULL,
 status text NOT NULL DEFAULT 'requested' CHECK (status IN ('requested','processing','completed','failed','inconclusive')),
 result text, vendor_name text, integration_operation_id uuid,
 evidence_document_id uuid, raw_response_key text,
 requested_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
 valid_until timestamptz, metadata jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE case_holds (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, hold_type text NOT NULL,
 status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','resolved')),
 reason text, restricted_capabilities text[] NOT NULL DEFAULT ARRAY[]::text[],
 source_event_id uuid, opened_at timestamptz NOT NULL DEFAULT now(),
 resolved_at timestamptz, resolved_by_user_id uuid,
 resolution_evidence_document_id uuid,
 CHECK ((status = 'resolved') = (resolved_at IS NOT NULL))
);
CREATE TABLE approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, approval_type text NOT NULL,
 target_type text NOT NULL, target_id uuid NOT NULL, target_hash text,
 target_document_id uuid, requested_by_agent_execution_id uuid, reviewer_user_id uuid,

 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','changes_requested','withdrawn')),
 request_summary text, review_notes text,
 requested_at timestamptz NOT NULL DEFAULT now(), decided_at timestamptz,
 CHECK (status = 'pending' OR status = 'withdrawn' OR decided_at IS NOT NULL),
 CHECK (target_type <> 'document' OR (target_document_id IS NOT NULL AND target_hash IS NOT NULL)),
 CHECK (target_document_id IS NULL OR target_id = target_document_id)
);
CREATE TABLE case_deadlines (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, deadline_type text NOT NULL,
 due_at timestamptz NOT NULL, jurisdiction_timezone text NOT NULL,
 status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','completed','cancelled','superseded')),
 source_event_id uuid, approved_rule_ref text, calculation_inputs jsonb NOT NULL DEFAULT '{}'::jsonb,
 responsible_user_id uuid, completed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now()
);

-- AGENT OPERATIONAL STATE: detailed traces belong in observability platform
CREATE TABLE agent_definitions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 stable_name text NOT NULL, version int NOT NULL CHECK (version > 0),
 role_description text, system_prompt text NOT NULL, model_config jsonb NOT NULL DEFAULT '{}'::jsonb,
 allowed_capabilities text[] NOT NULL DEFAULT ARRAY[]::text[],
 active boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (stable_name, version)
);
CREATE TABLE agent_plans (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, goal text NOT NULL, plan jsonb NOT NULL DEFAULT '{}'::jsonb,
 version int NOT NULL DEFAULT 1, status text NOT NULL DEFAULT 'draft',
 created_by_execution_id uuid, rationale_summary text,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE agent_tasks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid, intake_record_id uuid, ingestion_item_id uuid, plan_id uuid, parent_task_id uuid,
 title text NOT NULL, instructions text,
 assigned_agent_definition_id uuid, assigned_user_id uuid,
 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','waiting','blocked','completed','failed','cancelled')),
 priority int NOT NULL DEFAULT 0, input_refs jsonb NOT NULL DEFAULT '{}'::jsonb,
 result_refs jsonb NOT NULL DEFAULT '{}'::jsonb, dependency_ids uuid[] NOT NULL DEFAULT ARRAY[]::uuid[],
 due_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
 CHECK (num_nonnulls(case_id, intake_record_id, ingestion_item_id) = 1)
);
CREATE TABLE agent_memories (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid, created_by_execution_id uuid,
 memory_type text NOT NULL, content text NOT NULL,
 structured_data jsonb NOT NULL DEFAULT '{}'::jsonb,
 evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
 verification_status text NOT NULL DEFAULT 'unverified',
 active boolean NOT NULL DEFAULT true, expires_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE agent_executions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid, intake_record_id uuid, ingestion_item_id uuid, task_id uuid,
 agent_definition_id uuid NOT NULL, parent_execution_id uuid,
 status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','waiting','completed','failed','cancelled')),
 temporal_workflow_id text, temporal_run_id text, langfuse_trace_id text,
 started_at timestamptz, finished_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK (num_nonnulls(case_id, intake_record_id, ingestion_item_id) = 1)
);

-- SOP / RAG: version rows in sop_documents; immutable content under version+hash
CREATE TABLE sop_documents (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 logical_document_key text NOT NULL, version int NOT NULL CHECK (version > 0),
 title text NOT NULL, source_system text NOT NULL DEFAULT 'google_drive',
 source_file_id text, file_sha256 text NOT NULL, storage_key text NOT NULL,
 category text, applicability jsonb NOT NULL DEFAULT '{}'::jsonb,
 status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','retired')),
 effective_from timestamptz, effective_until timestamptz,
 approved_by_user_id uuid, indexed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (logical_document_key, version),
 CHECK (effective_until IS NULL OR effective_from IS NULL OR effective_until > effective_from)
);
CREATE TABLE sop_chunks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 sop_document_id uuid NOT NULL, chunk_index int NOT NULL,
 page_start int, page_end int, section_title text,
 content text NOT NULL, embedding vector(1536),
 search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE (sop_document_id, chunk_index)
);
CREATE TABLE policy_rules (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 rule_key text NOT NULL, version int NOT NULL CHECK (version > 0),
 description text NOT NULL, capability text NOT NULL,
 enforcement_type text NOT NULL CHECK (enforcement_type IN ('deny','require_approval','require_evidence','deadline_check')),
 parameters jsonb NOT NULL DEFAULT '{}'::jsonb,
 jurisdiction text, client_id uuid,
 scope_priority integer NOT NULL DEFAULT 0, conflict_resolution text NOT NULL DEFAULT 'escalate'
 CHECK (conflict_resolution IN ('escalate','deny')),
 source_sop_document_id uuid, approved_by_user_id uuid,
 status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','retired')),
 effective_from timestamptz, effective_until timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (rule_key, version)
);

-- Case-lifecycle workflow definitions (revision 6, decision #38): versioned, authored in
-- workflow_definitions/*.yaml; each case's plan (agent_plans) pins the version it runs on.
CREATE TABLE workflow_definitions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 workflow_key text NOT NULL, version int NOT NULL CHECK (version > 0),
 title text NOT NULL, description text,
 definition jsonb NOT NULL DEFAULT '{}'::jsonb, definition_sha256 text NOT NULL,
 client_id uuid,
 status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','retired')),
 effective_from timestamptz, effective_until timestamptz,
 approved_by_user_id uuid,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (workflow_key, version),
 CHECK (effective_until IS NULL OR effective_from IS NULL OR effective_until > effective_from)
);

-- Document templates (revision 9, decisions #45-#47): every version of every letter/court template
-- and of every file that fills them (firm details, state constants, client wording, case-data schema).
-- Authored in document_templates/ and loaded with `make load-templates`. A version is never edited:
-- a change is a new version and the newest approved version of a key is the one used. Only an
-- active attorney can approve a version (validate_document_template_v12).
CREATE TABLE document_templates (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 template_key text NOT NULL, version int NOT NULL CHECK (version > 0),
 kind text NOT NULL CHECK (kind IN ('template','settings','schema')),
 title text NOT NULL, category text, jurisdiction text,
 manifest jsonb NOT NULL DEFAULT '{}'::jsonb,
 files jsonb NOT NULL, content_sha256 text NOT NULL,
 status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','retired')),
 approved_by_user_id uuid,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (template_key, version),
 CHECK (status = 'draft' OR approved_by_user_id IS NOT NULL)
);
-- Which template and settings versions produced each generated document.
CREATE TABLE document_template_uses (
 document_id uuid NOT NULL, document_template_id uuid NOT NULL,
 PRIMARY KEY (document_id, document_template_id)
);

-- DOCUMENTS, CORRESPONDENCE, AND UNIVERSAL INBOX
CREATE TABLE documents (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid, document_family_id uuid NOT NULL, version int NOT NULL DEFAULT 1,
 document_type text NOT NULL, title text NOT NULL, source_type text,
 storage_key text NOT NULL, sha256 text NOT NULL, mime_type text NOT NULL,
 status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','review','approved','final','archived')),
 created_by_actor_type text, created_by_actor_id uuid,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (document_family_id, version),
 -- Version 1 is the family root and references itself; later versions reference the root.
 CONSTRAINT documents_version_positive_check CHECK (version > 0),
 CONSTRAINT documents_family_root_check CHECK ((version = 1) = (document_family_id = id))
);
CREATE TABLE communications (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid, ingestion_item_id uuid,
 channel text NOT NULL, direction text NOT NULL CHECK (direction IN ('inbound','outbound')),
 subject text, content_storage_key text, body_excerpt text,
 sender_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
 recipients_snapshot jsonb NOT NULL DEFAULT '[]'::jsonb,
 attachment_document_ids uuid[] NOT NULL DEFAULT ARRAY[]::uuid[],
 status text NOT NULL DEFAULT 'draft', created_by_execution_id uuid,
 occurred_at timestamptz, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE communication_deliveries (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 communication_id uuid NOT NULL, recipient_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
 integration_operation_id uuid, provider text, provider_job_id text,
 idempotency_key text NOT NULL, attempt_number int NOT NULL DEFAULT 1,
 status text NOT NULL DEFAULT 'queued', evidence_storage_key text,
 submitted_at timestamptz, delivered_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (idempotency_key, attempt_number),
 CHECK (attempt_number > 0)
);
CREATE TABLE ingestion_sources (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 source_type text NOT NULL CHECK (source_type IN ('email','scanned_mail','court_site','creditor_portal','api','other')),
 display_name text NOT NULL, integration_id uuid,
 config jsonb NOT NULL DEFAULT '{}'::jsonb, enabled boolean NOT NULL DEFAULT true,
 cursor_ref text, last_synced_at timestamptz, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ingestion_items (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 source_id uuid NOT NULL, external_id text,
 content_type text NOT NULL, raw_storage_key text NOT NULL, sha256 text NOT NULL,
 captured_at timestamptz NOT NULL DEFAULT now(), received_at timestamptz,
 physical_received_at timestamptz,
 matched_case_id uuid, candidate_matches jsonb NOT NULL DEFAULT '[]'::jsonb,
 match_status text NOT NULL DEFAULT 'unmatched',
 classification text, status text NOT NULL DEFAULT 'received',
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE (source_id, external_id)
);

-- COURT OPERATIONS
CREATE TABLE lawsuits (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, court_name text, court_identifier text,
 jurisdiction text NOT NULL, court_case_number text,
 filed_at timestamptz, status text NOT NULL DEFAULT 'preparing',
 plaintiff_snapshot text, defendant_snapshot text,
 assigned_attorney_id uuid, metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE court_activities (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 lawsuit_id uuid NOT NULL, activity_type text NOT NULL,
 description text, status text NOT NULL DEFAULT 'reported',
 event_at timestamptz, document_id uuid, external_reference text,
 event_schema_version int NOT NULL DEFAULT 1 CHECK (event_schema_version > 0),
 verification_status text NOT NULL DEFAULT 'unverified',
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 actor_type text, actor_id uuid, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE judgments (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 lawsuit_id uuid NOT NULL, judgment_date date NOT NULL,
 amount numeric(18,2) NOT NULL, remaining_balance numeric(18,2),
 interest_rate numeric(12,8), status text NOT NULL DEFAULT 'active',
 expiration_date date, last_renewal_date date,
 evidence_document_id uuid, metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);

-- FINANCIAL OPERATIONS
CREATE TABLE account_transactions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid NOT NULL, transaction_type text NOT NULL,
 amount numeric(18,2) NOT NULL, currency char(3) NOT NULL DEFAULT 'USD',
 effective_date date NOT NULL, description text,
 source text, source_reference text,
 reversal_of_transaction_id uuid, evidence_storage_key text,
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 posted_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE payment_plans (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, plan_type text NOT NULL,
 original_balance numeric(18,2), agreed_amount numeric(18,2),
 terms_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
 start_date date, status text NOT NULL DEFAULT 'proposed',
 approval_id uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE payment_records (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid NOT NULL, payment_plan_id uuid,
 amount numeric(18,2) NOT NULL CHECK (amount > 0),
 method text, provider text, provider_payment_id text,
 scheduled_date date, status text NOT NULL DEFAULT 'scheduled'
 CHECK (status IN ('scheduled','submitted','processing','settled','failed','returned','cancelled')),
 settled_at timestamptz, account_transaction_id uuid,
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);

-- INTEGRATIONS & SECURITY AUDIT
CREATE TABLE integrations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), client_id uuid,
 integration_type text NOT NULL, provider_name text NOT NULL,
 display_name text NOT NULL, config jsonb NOT NULL DEFAULT '{}'::jsonb,
 credential_secret_ref text, enabled boolean NOT NULL DEFAULT true,
 last_success_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE integration_operations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 integration_id uuid NOT NULL, case_id uuid, agent_execution_id uuid,
 operation_type text NOT NULL, idempotency_key text NOT NULL,
 status text NOT NULL DEFAULT 'pending'
 CHECK (status IN ('pending','running','succeeded','failed','reconciliation_required')),
 request_storage_key text, response_storage_key text, external_operation_id text,
 attempts int NOT NULL DEFAULT 0, error_code text,
 created_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
 UNIQUE (integration_id, idempotency_key)
);
CREATE TABLE audit_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid, actor_type text NOT NULL, actor_id uuid,
 action text NOT NULL, entity_type text NOT NULL, entity_id uuid,
 before_snapshot jsonb, after_snapshot jsonb,
 correlation_id uuid, metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 occurred_at timestamptz NOT NULL DEFAULT now()
);

-- TRANSACTIONAL OUTBOX: persist enqueue intent atomically with business state changes.
-- A worker claims due entries with FOR UPDATE SKIP LOCKED, dispatches with an idempotency key,
-- and records delivery; never use case_events as a queue.
CREATE TABLE event_outbox (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 case_id uuid, intake_record_id uuid, ingestion_item_id uuid,
 event_type text NOT NULL, event_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
 dedupe_key text NOT NULL, correlation_id uuid,
 status text NOT NULL DEFAULT 'pending'
 CHECK (status IN ('pending','processing','delivered','dead_letter')),
 next_attempt_at timestamptz NOT NULL DEFAULT now(), attempt_count int NOT NULL DEFAULT 0,
 locked_at timestamptz, last_error text,
 created_at timestamptz NOT NULL DEFAULT now(), delivered_at timestamptz,
 UNIQUE (dedupe_key),
 CHECK (num_nonnulls(case_id, intake_record_id, ingestion_item_id) <= 1)
);

-- INDEXES for task queues, case navigation, evidence and retrieval
CREATE UNIQUE INDEX uq_payment_provider_ref ON payment_records(provider, provider_payment_id) WHERE provider IS NOT NULL AND provider_payment_id IS NOT NULL;
CREATE UNIQUE INDEX uq_delivery_provider_job ON communication_deliveries(provider, provider_job_id) WHERE provider IS NOT NULL AND provider_job_id IS NOT NULL;
CREATE INDEX idx_outbox_ready ON event_outbox(status, next_attempt_at) WHERE status IN ('pending','processing');
CREATE INDEX idx_cases_status_stage ON cases(status, lifecycle_stage);
CREATE INDEX idx_accounts_consumer ON accounts(consumer_id);
CREATE INDEX idx_intake_lookup ON intake_records(normalized_external_case_id);
CREATE INDEX idx_case_events_recent ON case_events(case_id, occurred_at DESC);
CREATE INDEX idx_holds_active ON case_holds(case_id) WHERE status='active';
CREATE INDEX idx_deadlines_open ON case_deadlines(due_at) WHERE status='open';
CREATE INDEX idx_tasks_ready ON agent_tasks(status, priority DESC, created_at) WHERE status IN ('pending','waiting');
CREATE INDEX idx_exec_status ON agent_executions(status, created_at);
CREATE INDEX idx_sop_fts ON sop_chunks USING gin(search_vector);
-- 1536 dimensions assumes matching embedding model; change column + rebuild index if model changes.
CREATE INDEX idx_sop_vector ON sop_chunks USING hnsw(embedding vector_cosine_ops);
CREATE INDEX idx_ingest_queue ON ingestion_items(status, captured_at);
CREATE INDEX idx_court_by_lawsuit ON court_activities(lawsuit_id, event_at DESC);
CREATE INDEX idx_account_tx_date ON account_transactions(account_id, effective_date DESC);
CREATE INDEX idx_payment_provider ON payment_records(provider, provider_payment_id);
CREATE INDEX idx_audit_case ON audit_events(case_id, occurred_at DESC);
CREATE INDEX idx_ops_pending ON integration_operations(status,created_at) WHERE status IN ('pending','reconciliation_required');
CREATE INDEX idx_workflow_definitions_in_force ON workflow_definitions(workflow_key) WHERE status='approved';
CREATE UNIQUE INDEX uq_document_templates_current ON document_templates(template_key) WHERE status='approved';
CREATE INDEX idx_document_template_uses_template ON document_template_uses(document_template_id);

-- Relationships (FKs) reconstructed from the V1.1 SQL and V1.2 ERDs.
ALTER TABLE accounts ADD CONSTRAINT uq_accounts_id_client UNIQUE (id, client_id);
ALTER TABLE accounts ADD CONSTRAINT fk_accounts_client_id FOREIGN KEY (client_id) REFERENCES clients(id);
ALTER TABLE accounts ADD CONSTRAINT fk_accounts_consumer_id FOREIGN KEY (consumer_id) REFERENCES consumers(id);
ALTER TABLE cases ADD CONSTRAINT fk_cases_client_id FOREIGN KEY (client_id) REFERENCES clients(id);
ALTER TABLE cases ADD CONSTRAINT fk_cases_account_client_consistency FOREIGN KEY (account_id, client_id) REFERENCES accounts(id, client_id);
ALTER TABLE intake_batches ADD CONSTRAINT fk_intake_batches_client_id FOREIGN KEY (client_id) REFERENCES clients(id);
ALTER TABLE intake_records ADD CONSTRAINT fk_intake_records_batch_id FOREIGN KEY (batch_id) REFERENCES intake_batches(id);
ALTER TABLE intake_records ADD CONSTRAINT fk_intake_records_matched_case_id FOREIGN KEY (matched_case_id) REFERENCES cases(id);
ALTER TABLE case_events ADD CONSTRAINT fk_case_events_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE compliance_checks ADD CONSTRAINT fk_compliance_checks_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE compliance_checks ADD CONSTRAINT fk_compliance_checks_evidence_document_id FOREIGN KEY (evidence_document_id) REFERENCES documents(id);
ALTER TABLE compliance_checks ADD CONSTRAINT fk_compliance_checks_integration_operation_id FOREIGN KEY (integration_operation_id) REFERENCES integration_operations(id);
ALTER TABLE case_holds ADD CONSTRAINT fk_case_holds_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE case_holds ADD CONSTRAINT fk_case_holds_source_event_id FOREIGN KEY (source_event_id) REFERENCES case_events(id);
ALTER TABLE case_holds ADD CONSTRAINT fk_case_holds_resolution_evidence_document_id FOREIGN KEY (resolution_evidence_document_id) REFERENCES documents(id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_target_document_id FOREIGN KEY (target_document_id) REFERENCES documents(id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_reviewer_user_id FOREIGN KEY (reviewer_user_id) REFERENCES users(id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_requested_by_agent_execution_id FOREIGN KEY (requested_by_agent_execution_id) REFERENCES agent_executions(id);
ALTER TABLE case_deadlines ADD CONSTRAINT fk_case_deadlines_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE case_deadlines ADD CONSTRAINT fk_case_deadlines_source_event_id FOREIGN KEY (source_event_id) REFERENCES case_events(id);
ALTER TABLE agent_plans ADD CONSTRAINT fk_agent_plans_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE agent_plans ADD CONSTRAINT fk_agent_plans_created_by_execution_id FOREIGN KEY (created_by_execution_id) REFERENCES agent_executions(id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_intake_record_id FOREIGN KEY (intake_record_id) REFERENCES intake_records(id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_ingestion_item_id FOREIGN KEY (ingestion_item_id) REFERENCES ingestion_items(id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_plan_id FOREIGN KEY (plan_id) REFERENCES agent_plans(id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_parent_task_id FOREIGN KEY (parent_task_id) REFERENCES agent_tasks(id);
ALTER TABLE agent_memories ADD CONSTRAINT fk_agent_memories_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE agent_memories ADD CONSTRAINT fk_agent_memories_created_by_execution_id FOREIGN KEY (created_by_execution_id) REFERENCES agent_executions(id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_intake_record_id FOREIGN KEY (intake_record_id) REFERENCES intake_records(id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_ingestion_item_id FOREIGN KEY (ingestion_item_id) REFERENCES ingestion_items(id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_task_id FOREIGN KEY (task_id) REFERENCES agent_tasks(id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_parent_execution_id FOREIGN KEY (parent_execution_id) REFERENCES agent_executions(id);
ALTER TABLE sop_chunks ADD CONSTRAINT fk_sop_chunks_sop_document_id FOREIGN KEY (sop_document_id) REFERENCES sop_documents(id);
ALTER TABLE policy_rules ADD CONSTRAINT fk_policy_rules_client_id FOREIGN KEY (client_id) REFERENCES clients(id);
ALTER TABLE policy_rules ADD CONSTRAINT fk_policy_rules_source_sop_document_id FOREIGN KEY (source_sop_document_id) REFERENCES sop_documents(id);
ALTER TABLE documents ADD CONSTRAINT fk_documents_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
-- A family reference must point at a ROOT row (one whose document_family_id is its own id).
ALTER TABLE documents ADD CONSTRAINT uq_documents_id_family UNIQUE (id, document_family_id);
ALTER TABLE documents ADD CONSTRAINT fk_documents_family_root FOREIGN KEY (document_family_id, document_family_id) REFERENCES documents(id, document_family_id);
ALTER TABLE communications ADD CONSTRAINT fk_communications_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE communications ADD CONSTRAINT fk_communications_ingestion_item_id FOREIGN KEY (ingestion_item_id) REFERENCES ingestion_items(id);
ALTER TABLE communications ADD CONSTRAINT fk_communications_created_by_execution_id FOREIGN KEY (created_by_execution_id) REFERENCES agent_executions(id);
ALTER TABLE communication_deliveries ADD CONSTRAINT fk_communication_deliveries_communication_id FOREIGN KEY (communication_id) REFERENCES communications(id);
ALTER TABLE communication_deliveries ADD CONSTRAINT fk_communication_deliveries_integration_operation_id FOREIGN KEY (integration_operation_id) REFERENCES integration_operations(id);
ALTER TABLE ingestion_sources ADD CONSTRAINT fk_ingestion_sources_integration_id FOREIGN KEY (integration_id) REFERENCES integrations(id);
ALTER TABLE ingestion_items ADD CONSTRAINT fk_ingestion_items_source_id FOREIGN KEY (source_id) REFERENCES ingestion_sources(id);
ALTER TABLE ingestion_items ADD CONSTRAINT fk_ingestion_items_matched_case_id FOREIGN KEY (matched_case_id) REFERENCES cases(id);
ALTER TABLE lawsuits ADD CONSTRAINT fk_lawsuits_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE court_activities ADD CONSTRAINT fk_court_activities_lawsuit_id FOREIGN KEY (lawsuit_id) REFERENCES lawsuits(id);
ALTER TABLE court_activities ADD CONSTRAINT fk_court_activities_document_id FOREIGN KEY (document_id) REFERENCES documents(id);
ALTER TABLE judgments ADD CONSTRAINT fk_judgments_lawsuit_id FOREIGN KEY (lawsuit_id) REFERENCES lawsuits(id);
ALTER TABLE judgments ADD CONSTRAINT fk_judgments_evidence_document_id FOREIGN KEY (evidence_document_id) REFERENCES documents(id);
ALTER TABLE account_transactions ADD CONSTRAINT fk_account_transactions_account_id FOREIGN KEY (account_id) REFERENCES accounts(id);
ALTER TABLE account_transactions ADD CONSTRAINT fk_account_transactions_reversal_of_transaction_id FOREIGN KEY (reversal_of_transaction_id) REFERENCES account_transactions(id);
ALTER TABLE payment_plans ADD CONSTRAINT fk_payment_plans_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE payment_plans ADD CONSTRAINT fk_payment_plans_approval_id FOREIGN KEY (approval_id) REFERENCES approvals(id);
ALTER TABLE payment_records ADD CONSTRAINT fk_payment_records_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE payment_records ADD CONSTRAINT fk_payment_records_payment_plan_id FOREIGN KEY (payment_plan_id) REFERENCES payment_plans(id);
ALTER TABLE payment_records ADD CONSTRAINT fk_payment_records_account_transaction_id FOREIGN KEY (account_transaction_id) REFERENCES account_transactions(id);
ALTER TABLE integration_operations ADD CONSTRAINT fk_integration_operations_integration_id FOREIGN KEY (integration_id) REFERENCES integrations(id);
ALTER TABLE integration_operations ADD CONSTRAINT fk_integration_operations_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE integration_operations ADD CONSTRAINT fk_integration_operations_agent_execution_id FOREIGN KEY (agent_execution_id) REFERENCES agent_executions(id);
ALTER TABLE audit_events ADD CONSTRAINT fk_audit_events_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE event_outbox ADD CONSTRAINT fk_event_outbox_case_id FOREIGN KEY (case_id) REFERENCES cases(id);
ALTER TABLE event_outbox ADD CONSTRAINT fk_event_outbox_intake_record_id FOREIGN KEY (intake_record_id) REFERENCES intake_records(id);
ALTER TABLE event_outbox ADD CONSTRAINT fk_event_outbox_ingestion_item_id FOREIGN KEY (ingestion_item_id) REFERENCES ingestion_items(id);
ALTER TABLE case_holds ADD CONSTRAINT fk_case_holds_resolved_by_user FOREIGN KEY (resolved_by_user_id) REFERENCES users(id);
ALTER TABLE case_deadlines ADD CONSTRAINT fk_case_deadlines_responsible_user FOREIGN KEY (responsible_user_id) REFERENCES users(id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_assigned_agent_definition FOREIGN KEY (assigned_agent_definition_id) REFERENCES agent_definitions(id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_assigned_user FOREIGN KEY (assigned_user_id) REFERENCES users(id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_agent_definition FOREIGN KEY (agent_definition_id) REFERENCES agent_definitions(id);
ALTER TABLE sop_documents ADD CONSTRAINT fk_sop_documents_approved_by FOREIGN KEY (approved_by_user_id) REFERENCES users(id);
ALTER TABLE policy_rules ADD CONSTRAINT fk_policy_rules_approved_by FOREIGN KEY (approved_by_user_id) REFERENCES users(id);
ALTER TABLE lawsuits ADD CONSTRAINT fk_lawsuits_assigned_attorney FOREIGN KEY (assigned_attorney_id) REFERENCES users(id);
ALTER TABLE integrations ADD CONSTRAINT fk_integrations_client FOREIGN KEY (client_id) REFERENCES clients(id);
ALTER TABLE workflow_definitions ADD CONSTRAINT fk_workflow_definitions_client_id FOREIGN KEY (client_id) REFERENCES clients(id);
ALTER TABLE workflow_definitions ADD CONSTRAINT fk_workflow_definitions_approved_by FOREIGN KEY (approved_by_user_id) REFERENCES users(id);
ALTER TABLE document_templates ADD CONSTRAINT fk_document_templates_approved_by FOREIGN KEY (approved_by_user_id) REFERENCES users(id);
ALTER TABLE document_template_uses ADD CONSTRAINT fk_document_template_uses_document_id FOREIGN KEY (document_id) REFERENCES documents(id);
ALTER TABLE document_template_uses ADD CONSTRAINT fk_document_template_uses_template_id FOREIGN KEY (document_template_id) REFERENCES document_templates(id);

-- Execution scope must match its associated task (when supplied).
CREATE FUNCTION validate_execution_scope_v12() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE t record;
BEGIN
 IF NEW.task_id IS NOT NULL THEN
   SELECT case_id, intake_record_id, ingestion_item_id INTO t FROM agent_tasks WHERE id=NEW.task_id;
   IF NOT FOUND OR t.case_id IS DISTINCT FROM NEW.case_id
      OR t.intake_record_id IS DISTINCT FROM NEW.intake_record_id
      OR t.ingestion_item_id IS DISTINCT FROM NEW.ingestion_item_id THEN
     RAISE EXCEPTION 'Execution scope must match its task scope';
   END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER agent_executions_scope_v12 BEFORE INSERT OR UPDATE ON agent_executions
 FOR EACH ROW EXECUTE FUNCTION validate_execution_scope_v12();

-- Check human identity and role when a decision is made; approved document hash must match.
CREATE FUNCTION validate_approval_v12() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE u record; d record;
BEGIN
 IF TG_OP = 'UPDATE' AND OLD.status IN ('approved','rejected','changes_requested','withdrawn') THEN
   IF NEW.status IS DISTINCT FROM OLD.status OR NEW.reviewer_user_id IS DISTINCT FROM OLD.reviewer_user_id
      OR NEW.target_id IS DISTINCT FROM OLD.target_id OR NEW.target_hash IS DISTINCT FROM OLD.target_hash
      OR NEW.target_document_id IS DISTINCT FROM OLD.target_document_id OR NEW.decided_at IS DISTINCT FROM OLD.decided_at THEN
      RAISE EXCEPTION 'Finalized approval decisions cannot be modified';
   END IF;
 END IF;
 IF NEW.status IN ('approved','rejected','changes_requested') THEN
   IF NEW.reviewer_user_id IS NULL OR NEW.decided_at IS NULL THEN
      RAISE EXCEPTION 'A reviewer and decision timestamp are required';
   END IF;
   SELECT status, roles INTO u FROM users WHERE id=NEW.reviewer_user_id;
   IF NOT FOUND OR u.status <> 'active' THEN
      RAISE EXCEPTION 'Reviewer must be an active user';
   END IF;
   IF NOT (u.roles ?| ARRAY['attorney','reviewer','firm_admin']) THEN
      RAISE EXCEPTION 'Reviewer lacks review permissions';
   END IF;
   IF NEW.approval_type IN ('legal_filing','attorney_review','judgment','enforcement')
      AND NOT (u.roles ? 'attorney') THEN
      RAISE EXCEPTION 'Attorney role is required for this approval type';
   END IF;
   IF NEW.target_type = 'document' THEN
      SELECT id,sha256,case_id INTO d FROM documents WHERE id=NEW.target_document_id;
      IF NOT FOUND OR d.sha256 <> NEW.target_hash OR d.case_id IS DISTINCT FROM NEW.case_id THEN
        RAISE EXCEPTION 'Approved document must match exact case/version/content hash';
      END IF;
   END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER approvals_validate_v12 BEFORE INSERT OR UPDATE ON approvals
 FOR EACH ROW EXECUTE FUNCTION validate_approval_v12();

CREATE FUNCTION prevent_approved_document_mutation_v12() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS (SELECT 1 FROM approvals a WHERE a.target_document_id=OLD.id AND a.status='approved') THEN
   IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Approved document is immutable'; END IF;
   IF NEW.sha256 IS DISTINCT FROM OLD.sha256 OR NEW.storage_key IS DISTINCT FROM OLD.storage_key
      OR NEW.version IS DISTINCT FROM OLD.version THEN
     RAISE EXCEPTION 'Approved document content/version is immutable';
   END IF;
 END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER documents_approved_immutable_v12 BEFORE UPDATE OR DELETE ON documents
 FOR EACH ROW EXECUTE FUNCTION prevent_approved_document_mutation_v12();

-- Template versions are immutable (only status moves draft -> approved -> retired) and never deleted;
-- approving one needs an active attorney ("only an attorney can change a template").
CREATE FUNCTION validate_document_template_v12() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE u record;
BEGIN
 IF TG_OP = 'DELETE' THEN
   RAISE EXCEPTION 'Document template versions cannot be deleted; retire them instead';
 END IF;
 IF TG_OP = 'UPDATE' THEN
   IF (to_jsonb(NEW) - 'status' - 'approved_by_user_id') IS DISTINCT FROM (to_jsonb(OLD) - 'status' - 'approved_by_user_id') THEN
     RAISE EXCEPTION 'Document template versions are immutable; load a new version instead';
   END IF;
   IF OLD.status = 'retired' AND NEW.status <> 'retired'
      OR OLD.status = 'approved' AND NEW.status = 'draft'
      OR OLD.approved_by_user_id IS NOT NULL AND NEW.approved_by_user_id IS DISTINCT FROM OLD.approved_by_user_id THEN
     RAISE EXCEPTION 'A template version can only move draft -> approved -> retired';
   END IF;
 END IF;
 IF NEW.status = 'approved' AND (TG_OP = 'INSERT' OR OLD.status = 'draft') THEN
   SELECT status, roles INTO u FROM users WHERE id = NEW.approved_by_user_id;
   IF NOT FOUND OR u.status <> 'active' OR NOT (u.roles ? 'attorney') THEN
     RAISE EXCEPTION 'Only an active attorney can approve a document template version';
   END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER document_templates_validate_v12 BEFORE INSERT OR UPDATE OR DELETE ON document_templates
 FOR EACH ROW EXECUTE FUNCTION validate_document_template_v12();

-- Append-only history: case_events and audit_events reject UPDATE, DELETE and TRUNCATE.
-- Corrections are recorded as new events. A table OWNER can still disable triggers, so production
-- traffic must use a non-owner application role (see schema_decisions_v1_2.md #20).
CREATE FUNCTION reject_append_only_change_v12() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION '% is append-only: % is not allowed; record a correcting event instead', TG_TABLE_NAME, TG_OP;
END $$;
CREATE TRIGGER case_events_append_only_v12 BEFORE UPDATE OR DELETE ON case_events
 FOR EACH ROW EXECUTE FUNCTION reject_append_only_change_v12();
CREATE TRIGGER case_events_no_truncate_v12 BEFORE TRUNCATE ON case_events
 FOR EACH STATEMENT EXECUTE FUNCTION reject_append_only_change_v12();
CREATE TRIGGER audit_events_append_only_v12 BEFORE UPDATE OR DELETE ON audit_events
 FOR EACH ROW EXECUTE FUNCTION reject_append_only_change_v12();
CREATE TRIGGER audit_events_no_truncate_v12 BEFORE TRUNCATE ON audit_events
 FOR EACH STATEMENT EXECUTE FUNCTION reject_append_only_change_v12();

-- updated_at is maintained by the database on every UPDATE, however the row is changed.
CREATE FUNCTION set_updated_at_v12() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 NEW.updated_at := now();
 RETURN NEW;
END $$;
CREATE TRIGGER consumers_set_updated_at_v12 BEFORE UPDATE ON consumers FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();
CREATE TRIGGER accounts_set_updated_at_v12 BEFORE UPDATE ON accounts FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();
CREATE TRIGGER cases_set_updated_at_v12 BEFORE UPDATE ON cases FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();
CREATE TRIGGER agent_plans_set_updated_at_v12 BEFORE UPDATE ON agent_plans FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();
CREATE TRIGGER lawsuits_set_updated_at_v12 BEFORE UPDATE ON lawsuits FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();
CREATE TRIGGER judgments_set_updated_at_v12 BEFORE UPDATE ON judgments FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();
CREATE TRIGGER payment_plans_set_updated_at_v12 BEFORE UPDATE ON payment_plans FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();
CREATE TRIGGER payment_records_set_updated_at_v12 BEFORE UPDATE ON payment_records FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();
CREATE TRIGGER integrations_set_updated_at_v12 BEFORE UPDATE ON integrations FOR EACH ROW EXECUTE FUNCTION set_updated_at_v12();

COMMIT;
