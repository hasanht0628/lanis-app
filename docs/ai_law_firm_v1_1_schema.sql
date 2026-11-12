-- AI Law Firm V1.1 — PostgreSQL 16+ / pgvector
-- Draft architecture. Requires security, legal-policy and migration review prior to production.
-- One case has exactly one account; case.account_id is UNIQUE in V1.
-- API authenticates and authorizes tenant; SET LOCAL app.law_firm_id is defense in depth, not an identity proof.
-- Actor references (actor_type / actor_id) are polymorphic; audit names and evidence are immutable at the application layer.
BEGIN;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

-- ORGANIZATIONS & ACCESS
CREATE TABLE law_firms (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text NOT NULL,
 status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','archived')),
 settings jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE clients (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 name text NOT NULL, external_client_code text,
 config jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (law_firm_id, external_client_code)
);
CREATE TABLE users (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), email text NOT NULL UNIQUE,
 display_name text NOT NULL, identity_provider_subject text UNIQUE,
 status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE firm_memberships (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 user_id uuid NOT NULL REFERENCES users(id),
 role text NOT NULL CHECK (role IN ('firm_admin','attorney','reviewer','operator','client_viewer')),
 active boolean NOT NULL DEFAULT true, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (law_firm_id, user_id, role)
);

-- INTAKE & CASE CORE
CREATE TABLE consumers (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 legal_name text NOT NULL, dob date, encrypted_ssn bytea,
 contact_data jsonb NOT NULL DEFAULT '{}'::jsonb,
 identity_review_status text NOT NULL DEFAULT 'unverified',
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE accounts (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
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
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 client_id uuid NOT NULL, account_id uuid NOT NULL UNIQUE,
 case_number text NOT NULL,
 lifecycle_stage text NOT NULL DEFAULT 'intake',
 status text NOT NULL DEFAULT 'intake_review' CHECK (status IN ('intake_review','active','paused','closed')),
 opened_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz,
 closure_reason text, summary jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (law_firm_id, case_number),
 CHECK ((status = 'closed') = (closed_at IS NOT NULL))
);
CREATE TABLE intake_batches (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 client_id uuid NOT NULL, original_filename text NOT NULL,
 storage_key text NOT NULL, sha256 text NOT NULL, layout_version text,
 status text NOT NULL DEFAULT 'received',
 totals jsonb NOT NULL DEFAULT '{}'::jsonb,
 received_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz
);
CREATE TABLE intake_records (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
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
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid NOT NULL, event_type text NOT NULL, event_schema_version int NOT NULL DEFAULT 1,
 actor_type text NOT NULL CHECK (actor_type IN ('human','agent','system','vendor')),
 actor_id uuid, payload jsonb NOT NULL DEFAULT '{}'::jsonb,
 source_reference text, correlation_id uuid,
 occurred_at timestamptz NOT NULL DEFAULT now(), recorded_at timestamptz NOT NULL DEFAULT now()
);

-- COMPLIANCE & HUMAN AUTHORIZATION
CREATE TABLE compliance_checks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid NOT NULL, check_type text NOT NULL,
 status text NOT NULL DEFAULT 'requested' CHECK (status IN ('requested','processing','completed','failed','inconclusive')),
 result text, vendor_name text, integration_operation_id uuid,
 evidence_document_id uuid, raw_response_key text,
 requested_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
 valid_until timestamptz, metadata jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE case_holds (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid NOT NULL, hold_type text NOT NULL,
 status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','resolved')),
 reason text, restricted_capabilities text[] NOT NULL DEFAULT ARRAY[]::text[],
 source_event_id uuid, opened_at timestamptz NOT NULL DEFAULT now(),
 resolved_at timestamptz, resolved_by_user_id uuid,
 resolution_evidence_document_id uuid,
 CHECK ((status = 'resolved') = (resolved_at IS NOT NULL))
);
CREATE TABLE approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid NOT NULL, approval_type text NOT NULL,
 target_type text NOT NULL, target_id uuid NOT NULL, target_hash text,
 target_document_id uuid, requested_by_agent_execution_id uuid, reviewer_user_id uuid,
 reviewer_membership_id uuid,
 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','changes_requested','withdrawn')),
 request_summary text, review_notes text,
 requested_at timestamptz NOT NULL DEFAULT now(), decided_at timestamptz,
 CHECK (status = 'pending' OR status = 'withdrawn' OR decided_at IS NOT NULL),
 CHECK (target_type <> 'document' OR (target_document_id IS NOT NULL AND target_hash IS NOT NULL)),
 CHECK (target_document_id IS NULL OR target_id = target_document_id)
);
CREATE TABLE case_deadlines (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid NOT NULL, deadline_type text NOT NULL,
 due_at timestamptz NOT NULL, jurisdiction_timezone text NOT NULL,
 status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','completed','cancelled','superseded')),
 source_event_id uuid, approved_rule_ref text, calculation_inputs jsonb NOT NULL DEFAULT '{}'::jsonb,
 responsible_user_id uuid, completed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now()
);

-- AGENT OPERATIONAL STATE: detailed traces belong in observability platform
CREATE TABLE agent_definitions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid REFERENCES law_firms(id),
 stable_name text NOT NULL, version int NOT NULL CHECK (version > 0),
 role_description text, system_prompt text NOT NULL, model_config jsonb NOT NULL DEFAULT '{}'::jsonb,
 allowed_capabilities text[] NOT NULL DEFAULT ARRAY[]::text[],
 active boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (law_firm_id, stable_name, version)
);
CREATE TABLE agent_plans (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid NOT NULL, goal text NOT NULL, plan jsonb NOT NULL DEFAULT '{}'::jsonb,
 version int NOT NULL DEFAULT 1, status text NOT NULL DEFAULT 'draft',
 created_by_execution_id uuid, rationale_summary text,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE agent_tasks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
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
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid, created_by_execution_id uuid,
 memory_type text NOT NULL, content text NOT NULL,
 structured_data jsonb NOT NULL DEFAULT '{}'::jsonb,
 evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
 verification_status text NOT NULL DEFAULT 'unverified',
 active boolean NOT NULL DEFAULT true, expires_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE agent_executions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid, intake_record_id uuid, ingestion_item_id uuid, task_id uuid, agent_definition_id uuid NOT NULL,
 parent_execution_id uuid, status text NOT NULL DEFAULT 'queued'
 CHECK (status IN ('queued','running','waiting','completed','failed','cancelled')),
 attempt_number int NOT NULL DEFAULT 1, trace_provider text, trace_id text,
 runtime_thread_id text, checkpoint_ref text, waiting_for jsonb,
 error_code text, started_at timestamptz, finished_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK (num_nonnulls(case_id, intake_record_id, ingestion_item_id) = 1)
);

-- SOP / RAG: version rows in sop_documents; immutable content under version+hash
CREATE TABLE sop_documents (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 logical_document_key text NOT NULL, version int NOT NULL CHECK (version > 0),
 title text NOT NULL, source_system text NOT NULL DEFAULT 'google_drive',
 source_file_id text, file_sha256 text NOT NULL, storage_key text NOT NULL,
 category text, applicability jsonb NOT NULL DEFAULT '{}'::jsonb,
 status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','retired')),
 effective_from timestamptz, effective_until timestamptz,
 approved_by_user_id uuid, indexed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (law_firm_id, logical_document_key, version),
 CHECK (effective_until IS NULL OR effective_from IS NULL OR effective_until > effective_from)
);
CREATE TABLE sop_chunks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 sop_document_id uuid NOT NULL, chunk_index int NOT NULL,
 page_start int, page_end int, section_title text,
 content text NOT NULL, embedding vector(1536),
 search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE (sop_document_id, chunk_index)
);
CREATE TABLE policy_rules (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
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
 UNIQUE (law_firm_id, rule_key, version)
);

-- DOCUMENTS, CORRESPONDENCE, AND UNIVERSAL INBOX
CREATE TABLE documents (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid, document_family_id uuid, version int NOT NULL DEFAULT 1,
 document_type text NOT NULL, title text NOT NULL, source_type text,
 storage_key text NOT NULL, sha256 text NOT NULL, mime_type text NOT NULL,
 status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','review','approved','final','archived')),
 created_by_actor_type text, created_by_actor_id uuid,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (law_firm_id, document_family_id, version)
);
CREATE TABLE communications (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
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
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 communication_id uuid NOT NULL, recipient_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
 integration_operation_id uuid, provider text, provider_job_id text,
 idempotency_key text NOT NULL, attempt_number int NOT NULL DEFAULT 1,
 status text NOT NULL DEFAULT 'queued', evidence_storage_key text,
 submitted_at timestamptz, delivered_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (law_firm_id, idempotency_key, attempt_number),
 CHECK (attempt_number > 0)
);
CREATE TABLE ingestion_sources (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 source_type text NOT NULL CHECK (source_type IN ('email','scanned_mail','court_site','creditor_portal','api','other')),
 display_name text NOT NULL, integration_id uuid,
 config jsonb NOT NULL DEFAULT '{}'::jsonb, enabled boolean NOT NULL DEFAULT true,
 cursor_ref text, last_synced_at timestamptz, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ingestion_items (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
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
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid NOT NULL, court_name text, court_identifier text,
 jurisdiction text NOT NULL, court_case_number text,
 filed_at timestamptz, status text NOT NULL DEFAULT 'preparing',
 plaintiff_snapshot text, defendant_snapshot text,
 assigned_attorney_id uuid, metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE court_activities (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 lawsuit_id uuid NOT NULL, activity_type text NOT NULL,
 description text, status text NOT NULL DEFAULT 'reported',
 event_at timestamptz, document_id uuid, external_reference text,
 event_schema_version int NOT NULL DEFAULT 1 CHECK (event_schema_version > 0),
 verification_status text NOT NULL DEFAULT 'unverified',
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 actor_type text, actor_id uuid, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE judgments (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 lawsuit_id uuid NOT NULL, judgment_date date NOT NULL,
 amount numeric(18,2) NOT NULL, remaining_balance numeric(18,2),
 interest_rate numeric(12,8), status text NOT NULL DEFAULT 'active',
 expiration_date date, last_renewal_date date,
 evidence_document_id uuid, metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);

-- FINANCIAL OPERATIONS
CREATE TABLE account_transactions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 account_id uuid NOT NULL, transaction_type text NOT NULL,
 amount numeric(18,2) NOT NULL, currency char(3) NOT NULL DEFAULT 'USD',
 effective_date date NOT NULL, description text,
 source text, source_reference text,
 reversal_of_transaction_id uuid, evidence_storage_key text,
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 posted_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE payment_plans (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid NOT NULL, plan_type text NOT NULL,
 original_balance numeric(18,2), agreed_amount numeric(18,2),
 terms_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
 start_date date, status text NOT NULL DEFAULT 'proposed',
 approval_id uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE payment_records (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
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
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 integration_type text NOT NULL, provider_name text NOT NULL,
 display_name text NOT NULL, config jsonb NOT NULL DEFAULT '{}'::jsonb,
 credential_secret_ref text, enabled boolean NOT NULL DEFAULT true,
 last_success_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE integration_operations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 integration_id uuid NOT NULL, case_id uuid, agent_execution_id uuid,
 operation_type text NOT NULL, idempotency_key text NOT NULL,
 status text NOT NULL DEFAULT 'pending'
 CHECK (status IN ('pending','running','succeeded','failed','reconciliation_required')),
 request_storage_key text, response_storage_key text, external_operation_id text,
 attempts int NOT NULL DEFAULT 0, error_code text,
 created_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
 UNIQUE (law_firm_id, integration_id, idempotency_key)
);
CREATE TABLE audit_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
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
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), law_firm_id uuid NOT NULL REFERENCES law_firms(id),
 case_id uuid, intake_record_id uuid, ingestion_item_id uuid,
 event_type text NOT NULL, event_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
 dedupe_key text NOT NULL, correlation_id uuid,
 status text NOT NULL DEFAULT 'pending'
 CHECK (status IN ('pending','processing','delivered','dead_letter')),
 next_attempt_at timestamptz NOT NULL DEFAULT now(), attempt_count int NOT NULL DEFAULT 0,
 locked_at timestamptz, last_error text,
 created_at timestamptz NOT NULL DEFAULT now(), delivered_at timestamptz,
 UNIQUE (law_firm_id, dedupe_key),
 CHECK (num_nonnulls(case_id, intake_record_id, ingestion_item_id) <= 1)
);

-- INDEXES for task queues, case navigation, evidence and retrieval
CREATE UNIQUE INDEX uq_payment_provider_ref ON payment_records(law_firm_id, provider, provider_payment_id) WHERE provider IS NOT NULL AND provider_payment_id IS NOT NULL;
CREATE UNIQUE INDEX uq_delivery_provider_job ON communication_deliveries(law_firm_id, provider, provider_job_id) WHERE provider IS NOT NULL AND provider_job_id IS NOT NULL;
CREATE INDEX idx_outbox_ready ON event_outbox(status, next_attempt_at) WHERE status IN ('pending','processing');
CREATE INDEX idx_cases_firm_stage ON cases(law_firm_id, status, lifecycle_stage);
CREATE INDEX idx_accounts_consumer ON accounts(law_firm_id, consumer_id);
CREATE INDEX idx_intake_lookup ON intake_records(law_firm_id, normalized_external_case_id);
CREATE INDEX idx_case_events_recent ON case_events(law_firm_id, case_id, occurred_at DESC);
CREATE INDEX idx_holds_active ON case_holds(law_firm_id, case_id) WHERE status='active';
CREATE INDEX idx_deadlines_open ON case_deadlines(law_firm_id, due_at) WHERE status='open';
CREATE INDEX idx_tasks_ready ON agent_tasks(law_firm_id, status, priority DESC, created_at) WHERE status IN ('pending','waiting');
CREATE INDEX idx_exec_status ON agent_executions(law_firm_id, status, created_at);
CREATE INDEX idx_sop_fts ON sop_chunks USING gin(search_vector);
-- 1536 dimensions assumes matching embedding model; change column + rebuild index if model changes.
CREATE INDEX idx_sop_vector ON sop_chunks USING hnsw(embedding vector_cosine_ops);
CREATE INDEX idx_ingest_queue ON ingestion_items(law_firm_id, status, captured_at);
CREATE INDEX idx_court_by_lawsuit ON court_activities(law_firm_id, lawsuit_id, event_at DESC);
CREATE INDEX idx_account_tx_date ON account_transactions(law_firm_id, account_id, effective_date DESC);
CREATE INDEX idx_payment_provider ON payment_records(law_firm_id, provider, provider_payment_id);
CREATE INDEX idx_audit_case ON audit_events(law_firm_id, case_id, occurred_at DESC);
CREATE INDEX idx_ops_pending ON integration_operations(law_firm_id,status,created_at) WHERE status IN ('pending','reconciliation_required');

-- Composite tenant keys and same-tenant foreign keys are appended below.

-- Database-enforced tenant consistency (including optional foreign keys).
ALTER TABLE clients ADD CONSTRAINT uq_clients_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE firm_memberships ADD CONSTRAINT uq_firm_memberships_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE consumers ADD CONSTRAINT uq_consumers_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE accounts ADD CONSTRAINT uq_accounts_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE cases ADD CONSTRAINT uq_cases_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE intake_batches ADD CONSTRAINT uq_intake_batches_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE intake_records ADD CONSTRAINT uq_intake_records_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE case_events ADD CONSTRAINT uq_case_events_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE compliance_checks ADD CONSTRAINT uq_compliance_checks_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE case_holds ADD CONSTRAINT uq_case_holds_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE approvals ADD CONSTRAINT uq_approvals_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE case_deadlines ADD CONSTRAINT uq_case_deadlines_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE agent_plans ADD CONSTRAINT uq_agent_plans_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE agent_tasks ADD CONSTRAINT uq_agent_tasks_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE agent_memories ADD CONSTRAINT uq_agent_memories_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE agent_executions ADD CONSTRAINT uq_agent_executions_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE sop_documents ADD CONSTRAINT uq_sop_documents_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE sop_chunks ADD CONSTRAINT uq_sop_chunks_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE policy_rules ADD CONSTRAINT uq_policy_rules_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE documents ADD CONSTRAINT uq_documents_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE communications ADD CONSTRAINT uq_communications_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE communication_deliveries ADD CONSTRAINT uq_communication_deliveries_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE ingestion_sources ADD CONSTRAINT uq_ingestion_sources_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE ingestion_items ADD CONSTRAINT uq_ingestion_items_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE lawsuits ADD CONSTRAINT uq_lawsuits_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE court_activities ADD CONSTRAINT uq_court_activities_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE judgments ADD CONSTRAINT uq_judgments_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE account_transactions ADD CONSTRAINT uq_account_transactions_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE payment_plans ADD CONSTRAINT uq_payment_plans_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE payment_records ADD CONSTRAINT uq_payment_records_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE integrations ADD CONSTRAINT uq_integrations_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE integration_operations ADD CONSTRAINT uq_integration_operations_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE audit_events ADD CONSTRAINT uq_audit_events_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE event_outbox ADD CONSTRAINT uq_event_outbox_tenant_id UNIQUE (law_firm_id, id);
ALTER TABLE accounts ADD CONSTRAINT fk_accounts_client_id_tenant FOREIGN KEY (law_firm_id, client_id) REFERENCES clients(law_firm_id, id);
ALTER TABLE accounts ADD CONSTRAINT fk_accounts_consumer_id_tenant FOREIGN KEY (law_firm_id, consumer_id) REFERENCES consumers(law_firm_id, id);
ALTER TABLE cases ADD CONSTRAINT fk_cases_client_id_tenant FOREIGN KEY (law_firm_id, client_id) REFERENCES clients(law_firm_id, id);
ALTER TABLE accounts ADD CONSTRAINT uq_accounts_firm_id_client UNIQUE (law_firm_id, id, client_id);
ALTER TABLE cases ADD CONSTRAINT fk_cases_account_client_consistency FOREIGN KEY (law_firm_id, account_id, client_id) REFERENCES accounts(law_firm_id, id, client_id);
ALTER TABLE intake_batches ADD CONSTRAINT fk_intake_batches_client_id_tenant FOREIGN KEY (law_firm_id, client_id) REFERENCES clients(law_firm_id, id);
ALTER TABLE intake_records ADD CONSTRAINT fk_intake_records_batch_id_tenant FOREIGN KEY (law_firm_id, batch_id) REFERENCES intake_batches(law_firm_id, id);
ALTER TABLE intake_records ADD CONSTRAINT fk_intake_records_matched_case_id_tenant FOREIGN KEY (law_firm_id, matched_case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE case_events ADD CONSTRAINT fk_case_events_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE compliance_checks ADD CONSTRAINT fk_compliance_checks_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE compliance_checks ADD CONSTRAINT fk_compliance_checks_evidence_document_id_tenant FOREIGN KEY (law_firm_id, evidence_document_id) REFERENCES documents(law_firm_id, id);
ALTER TABLE compliance_checks ADD CONSTRAINT fk_compliance_checks_integration_operation_id_tenant FOREIGN KEY (law_firm_id, integration_operation_id) REFERENCES integration_operations(law_firm_id, id);
ALTER TABLE case_holds ADD CONSTRAINT fk_case_holds_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE case_holds ADD CONSTRAINT fk_case_holds_source_event_id_tenant FOREIGN KEY (law_firm_id, source_event_id) REFERENCES case_events(law_firm_id, id);
ALTER TABLE case_holds ADD CONSTRAINT fk_case_holds_resolution_evidence_document_id_tenant FOREIGN KEY (law_firm_id, resolution_evidence_document_id) REFERENCES documents(law_firm_id, id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_target_document_id_tenant FOREIGN KEY (law_firm_id, target_document_id) REFERENCES documents(law_firm_id,id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_reviewer_membership_id_tenant FOREIGN KEY (law_firm_id, reviewer_membership_id) REFERENCES firm_memberships(law_firm_id,id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_reviewer_user_id FOREIGN KEY (reviewer_user_id) REFERENCES users(id);
ALTER TABLE approvals ADD CONSTRAINT fk_approvals_requested_by_agent_execution_id_tenant FOREIGN KEY (law_firm_id, requested_by_agent_execution_id) REFERENCES agent_executions(law_firm_id, id);
ALTER TABLE case_deadlines ADD CONSTRAINT fk_case_deadlines_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE case_deadlines ADD CONSTRAINT fk_case_deadlines_source_event_id_tenant FOREIGN KEY (law_firm_id, source_event_id) REFERENCES case_events(law_firm_id, id);
ALTER TABLE agent_plans ADD CONSTRAINT fk_agent_plans_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE agent_plans ADD CONSTRAINT fk_agent_plans_created_by_execution_id_tenant FOREIGN KEY (law_firm_id, created_by_execution_id) REFERENCES agent_executions(law_firm_id, id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_intake_record_id_tenant FOREIGN KEY (law_firm_id, intake_record_id) REFERENCES intake_records(law_firm_id, id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_ingestion_item_id_tenant FOREIGN KEY (law_firm_id, ingestion_item_id) REFERENCES ingestion_items(law_firm_id, id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_plan_id_tenant FOREIGN KEY (law_firm_id, plan_id) REFERENCES agent_plans(law_firm_id, id);
ALTER TABLE agent_tasks ADD CONSTRAINT fk_agent_tasks_parent_task_id_tenant FOREIGN KEY (law_firm_id, parent_task_id) REFERENCES agent_tasks(law_firm_id, id);
ALTER TABLE agent_memories ADD CONSTRAINT fk_agent_memories_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE agent_memories ADD CONSTRAINT fk_agent_memories_created_by_execution_id_tenant FOREIGN KEY (law_firm_id, created_by_execution_id) REFERENCES agent_executions(law_firm_id, id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_intake_record_id_tenant FOREIGN KEY (law_firm_id, intake_record_id) REFERENCES intake_records(law_firm_id, id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_ingestion_item_id_tenant FOREIGN KEY (law_firm_id, ingestion_item_id) REFERENCES ingestion_items(law_firm_id, id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_task_id_tenant FOREIGN KEY (law_firm_id, task_id) REFERENCES agent_tasks(law_firm_id, id);
ALTER TABLE agent_executions ADD CONSTRAINT fk_agent_executions_parent_execution_id_tenant FOREIGN KEY (law_firm_id, parent_execution_id) REFERENCES agent_executions(law_firm_id, id);
ALTER TABLE sop_chunks ADD CONSTRAINT fk_sop_chunks_sop_document_id_tenant FOREIGN KEY (law_firm_id, sop_document_id) REFERENCES sop_documents(law_firm_id, id);
ALTER TABLE policy_rules ADD CONSTRAINT fk_policy_rules_client_id_tenant FOREIGN KEY (law_firm_id, client_id) REFERENCES clients(law_firm_id, id);
ALTER TABLE policy_rules ADD CONSTRAINT fk_policy_rules_source_sop_document_id_tenant FOREIGN KEY (law_firm_id, source_sop_document_id) REFERENCES sop_documents(law_firm_id, id);
ALTER TABLE documents ADD CONSTRAINT fk_documents_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE documents ADD CONSTRAINT fk_documents_document_family_id_tenant FOREIGN KEY (law_firm_id, document_family_id) REFERENCES documents(law_firm_id, id);
ALTER TABLE communications ADD CONSTRAINT fk_communications_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE communications ADD CONSTRAINT fk_communications_ingestion_item_id_tenant FOREIGN KEY (law_firm_id, ingestion_item_id) REFERENCES ingestion_items(law_firm_id, id);
ALTER TABLE communications ADD CONSTRAINT fk_communications_created_by_execution_id_tenant FOREIGN KEY (law_firm_id, created_by_execution_id) REFERENCES agent_executions(law_firm_id, id);
ALTER TABLE communication_deliveries ADD CONSTRAINT fk_communication_deliveries_communication_id_tenant FOREIGN KEY (law_firm_id, communication_id) REFERENCES communications(law_firm_id, id);
ALTER TABLE communication_deliveries ADD CONSTRAINT fk_communication_deliveries_integration_operation_id_tenant FOREIGN KEY (law_firm_id, integration_operation_id) REFERENCES integration_operations(law_firm_id, id);
ALTER TABLE ingestion_sources ADD CONSTRAINT fk_ingestion_sources_integration_id_tenant FOREIGN KEY (law_firm_id, integration_id) REFERENCES integrations(law_firm_id, id);
ALTER TABLE ingestion_items ADD CONSTRAINT fk_ingestion_items_source_id_tenant FOREIGN KEY (law_firm_id, source_id) REFERENCES ingestion_sources(law_firm_id, id);
ALTER TABLE ingestion_items ADD CONSTRAINT fk_ingestion_items_matched_case_id_tenant FOREIGN KEY (law_firm_id, matched_case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE lawsuits ADD CONSTRAINT fk_lawsuits_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE court_activities ADD CONSTRAINT fk_court_activities_lawsuit_id_tenant FOREIGN KEY (law_firm_id, lawsuit_id) REFERENCES lawsuits(law_firm_id, id);
ALTER TABLE court_activities ADD CONSTRAINT fk_court_activities_document_id_tenant FOREIGN KEY (law_firm_id, document_id) REFERENCES documents(law_firm_id, id);
ALTER TABLE judgments ADD CONSTRAINT fk_judgments_lawsuit_id_tenant FOREIGN KEY (law_firm_id, lawsuit_id) REFERENCES lawsuits(law_firm_id, id);
ALTER TABLE judgments ADD CONSTRAINT fk_judgments_evidence_document_id_tenant FOREIGN KEY (law_firm_id, evidence_document_id) REFERENCES documents(law_firm_id, id);
ALTER TABLE account_transactions ADD CONSTRAINT fk_account_transactions_account_id_tenant FOREIGN KEY (law_firm_id, account_id) REFERENCES accounts(law_firm_id, id);
ALTER TABLE account_transactions ADD CONSTRAINT fk_account_transactions_reversal_of_transaction_id_tenant FOREIGN KEY (law_firm_id, reversal_of_transaction_id) REFERENCES account_transactions(law_firm_id, id);
ALTER TABLE payment_plans ADD CONSTRAINT fk_payment_plans_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE payment_plans ADD CONSTRAINT fk_payment_plans_approval_id_tenant FOREIGN KEY (law_firm_id, approval_id) REFERENCES approvals(law_firm_id, id);
ALTER TABLE payment_records ADD CONSTRAINT fk_payment_records_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE payment_records ADD CONSTRAINT fk_payment_records_payment_plan_id_tenant FOREIGN KEY (law_firm_id, payment_plan_id) REFERENCES payment_plans(law_firm_id, id);
ALTER TABLE payment_records ADD CONSTRAINT fk_payment_records_account_transaction_id_tenant FOREIGN KEY (law_firm_id, account_transaction_id) REFERENCES account_transactions(law_firm_id, id);
ALTER TABLE integration_operations ADD CONSTRAINT fk_integration_operations_integration_id_tenant FOREIGN KEY (law_firm_id, integration_id) REFERENCES integrations(law_firm_id, id);
ALTER TABLE integration_operations ADD CONSTRAINT fk_integration_operations_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE integration_operations ADD CONSTRAINT fk_integration_operations_agent_execution_id_tenant FOREIGN KEY (law_firm_id, agent_execution_id) REFERENCES agent_executions(law_firm_id, id);
ALTER TABLE audit_events ADD CONSTRAINT fk_audit_events_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id, id);
ALTER TABLE event_outbox ADD CONSTRAINT fk_event_outbox_case_id_tenant FOREIGN KEY (law_firm_id, case_id) REFERENCES cases(law_firm_id,id);
ALTER TABLE event_outbox ADD CONSTRAINT fk_event_outbox_intake_record_id_tenant FOREIGN KEY (law_firm_id, intake_record_id) REFERENCES intake_records(law_firm_id,id);
ALTER TABLE event_outbox ADD CONSTRAINT fk_event_outbox_ingestion_item_id_tenant FOREIGN KEY (law_firm_id, ingestion_item_id) REFERENCES ingestion_items(law_firm_id,id);


-- Execution and assigned task must reference the same intake item, ingestion item, or case.
CREATE FUNCTION validate_execution_scope_v11() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE t record;
BEGIN
 IF NEW.task_id IS NOT NULL THEN
   SELECT case_id, intake_record_id, ingestion_item_id INTO t
   FROM agent_tasks WHERE id=NEW.task_id AND law_firm_id=NEW.law_firm_id;
   IF NOT FOUND OR t.case_id IS DISTINCT FROM NEW.case_id
      OR t.intake_record_id IS DISTINCT FROM NEW.intake_record_id
      OR t.ingestion_item_id IS DISTINCT FROM NEW.ingestion_item_id THEN
     RAISE EXCEPTION 'Execution scope must match its task scope';
   END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER agent_executions_scope_v11 BEFORE INSERT OR UPDATE ON agent_executions
 FOR EACH ROW EXECUTE FUNCTION validate_execution_scope_v11();

-- Approval decisions must refer to an enabled member of the firm with appropriate role;
-- document approvals are tied to the exact immutable document row/hash.
CREATE FUNCTION validate_approval_v11() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE m record; d record;
BEGIN
 IF NEW.status IN ('approved','rejected','changes_requested') THEN
   IF NEW.reviewer_membership_id IS NULL OR NEW.reviewer_user_id IS NULL THEN
      RAISE EXCEPTION 'A human reviewer membership and identity are required';
   END IF;
   SELECT fm.user_id, fm.role, fm.active, u.status AS user_status INTO m
   FROM firm_memberships fm JOIN users u ON u.id = fm.user_id
   WHERE fm.id = NEW.reviewer_membership_id AND fm.law_firm_id = NEW.law_firm_id;
   IF NOT FOUND OR NOT m.active OR m.user_status <> 'active' OR m.user_id <> NEW.reviewer_user_id THEN
      RAISE EXCEPTION 'Reviewer must be an active member of this firm';
   END IF;
   IF NEW.approval_type IN ('legal_filing','attorney_review','judgment','enforcement') AND m.role <> 'attorney' THEN
      RAISE EXCEPTION 'Attorney membership required for this approval type';
   END IF;
   IF NEW.target_type = 'document' THEN
      SELECT d.id, d.sha256, d.case_id INTO d FROM documents d
      WHERE d.id=NEW.target_document_id AND d.law_firm_id=NEW.law_firm_id;
      IF NOT FOUND OR d.sha256 <> NEW.target_hash OR d.case_id IS DISTINCT FROM NEW.case_id THEN
        RAISE EXCEPTION 'Approval document must match exact case/version/content hash';
      END IF;
   END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER approvals_validate_v11 BEFORE INSERT OR UPDATE ON approvals
 FOR EACH ROW EXECUTE FUNCTION validate_approval_v11();

-- Disallow changes to document contents after the document row has been approved.
-- Changes require inserting a new document version (new row/hash).
CREATE FUNCTION prevent_approved_document_mutation_v11() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS (SELECT 1 FROM approvals a WHERE a.target_document_id=OLD.id AND a.status='approved') THEN
   IF TG_OP='DELETE' OR NEW.sha256 IS DISTINCT FROM OLD.sha256
      OR NEW.storage_key IS DISTINCT FROM OLD.storage_key
      OR NEW.version IS DISTINCT FROM OLD.version THEN
     RAISE EXCEPTION 'Approved document content/version is immutable';
   END IF;
 END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER documents_approved_immutable_v11 BEFORE UPDATE OR DELETE ON documents
 FOR EACH ROW EXECUTE FUNCTION prevent_approved_document_mutation_v11();

-- Tenant boundary: enforce RLS for application role and use SET LOCAL app.law_firm_id
-- in a transaction. Do not connect application traffic as a superuser or BYPASSRLS role.
-- The database owner may bypass RLS unless FORCE RLS is applied.
ALTER TABLE clients ENABLE ROW LEVEL SECURITY;
ALTER TABLE clients FORCE ROW LEVEL SECURITY;
CREATE POLICY clients_tenant_scope ON clients USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE firm_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE firm_memberships FORCE ROW LEVEL SECURITY;
CREATE POLICY firm_memberships_tenant_scope ON firm_memberships USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE consumers ENABLE ROW LEVEL SECURITY;
ALTER TABLE consumers FORCE ROW LEVEL SECURITY;
CREATE POLICY consumers_tenant_scope ON consumers USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE accounts FORCE ROW LEVEL SECURITY;
CREATE POLICY accounts_tenant_scope ON accounts USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE cases FORCE ROW LEVEL SECURITY;
CREATE POLICY cases_tenant_scope ON cases USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE intake_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE intake_batches FORCE ROW LEVEL SECURITY;
CREATE POLICY intake_batches_tenant_scope ON intake_batches USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE intake_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE intake_records FORCE ROW LEVEL SECURITY;
CREATE POLICY intake_records_tenant_scope ON intake_records USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE case_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE case_events FORCE ROW LEVEL SECURITY;
CREATE POLICY case_events_tenant_scope ON case_events USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE compliance_checks ENABLE ROW LEVEL SECURITY;
ALTER TABLE compliance_checks FORCE ROW LEVEL SECURITY;
CREATE POLICY compliance_checks_tenant_scope ON compliance_checks USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE case_holds ENABLE ROW LEVEL SECURITY;
ALTER TABLE case_holds FORCE ROW LEVEL SECURITY;
CREATE POLICY case_holds_tenant_scope ON case_holds USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE approvals ENABLE ROW LEVEL SECURITY;
ALTER TABLE approvals FORCE ROW LEVEL SECURITY;
CREATE POLICY approvals_tenant_scope ON approvals USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE case_deadlines ENABLE ROW LEVEL SECURITY;
ALTER TABLE case_deadlines FORCE ROW LEVEL SECURITY;
CREATE POLICY case_deadlines_tenant_scope ON case_deadlines USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE agent_plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_plans FORCE ROW LEVEL SECURITY;
CREATE POLICY agent_plans_tenant_scope ON agent_plans USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE agent_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_tasks FORCE ROW LEVEL SECURITY;
CREATE POLICY agent_tasks_tenant_scope ON agent_tasks USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE agent_memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_memories FORCE ROW LEVEL SECURITY;
CREATE POLICY agent_memories_tenant_scope ON agent_memories USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE agent_executions ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_executions FORCE ROW LEVEL SECURITY;
CREATE POLICY agent_executions_tenant_scope ON agent_executions USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE sop_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE sop_documents FORCE ROW LEVEL SECURITY;
CREATE POLICY sop_documents_tenant_scope ON sop_documents USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE sop_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE sop_chunks FORCE ROW LEVEL SECURITY;
CREATE POLICY sop_chunks_tenant_scope ON sop_chunks USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE policy_rules ENABLE ROW LEVEL SECURITY;
ALTER TABLE policy_rules FORCE ROW LEVEL SECURITY;
CREATE POLICY policy_rules_tenant_scope ON policy_rules USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
CREATE POLICY documents_tenant_scope ON documents USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE communications ENABLE ROW LEVEL SECURITY;
ALTER TABLE communications FORCE ROW LEVEL SECURITY;
CREATE POLICY communications_tenant_scope ON communications USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE communication_deliveries ENABLE ROW LEVEL SECURITY;
ALTER TABLE communication_deliveries FORCE ROW LEVEL SECURITY;
CREATE POLICY communication_deliveries_tenant_scope ON communication_deliveries USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE ingestion_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_sources FORCE ROW LEVEL SECURITY;
CREATE POLICY ingestion_sources_tenant_scope ON ingestion_sources USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE ingestion_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_items FORCE ROW LEVEL SECURITY;
CREATE POLICY ingestion_items_tenant_scope ON ingestion_items USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE lawsuits ENABLE ROW LEVEL SECURITY;
ALTER TABLE lawsuits FORCE ROW LEVEL SECURITY;
CREATE POLICY lawsuits_tenant_scope ON lawsuits USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE court_activities ENABLE ROW LEVEL SECURITY;
ALTER TABLE court_activities FORCE ROW LEVEL SECURITY;
CREATE POLICY court_activities_tenant_scope ON court_activities USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE judgments ENABLE ROW LEVEL SECURITY;
ALTER TABLE judgments FORCE ROW LEVEL SECURITY;
CREATE POLICY judgments_tenant_scope ON judgments USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE account_transactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE account_transactions FORCE ROW LEVEL SECURITY;
CREATE POLICY account_transactions_tenant_scope ON account_transactions USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE payment_plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE payment_plans FORCE ROW LEVEL SECURITY;
CREATE POLICY payment_plans_tenant_scope ON payment_plans USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE payment_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE payment_records FORCE ROW LEVEL SECURITY;
CREATE POLICY payment_records_tenant_scope ON payment_records USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE integrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE integrations FORCE ROW LEVEL SECURITY;
CREATE POLICY integrations_tenant_scope ON integrations USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE integration_operations ENABLE ROW LEVEL SECURITY;
ALTER TABLE integration_operations FORCE ROW LEVEL SECURITY;
CREATE POLICY integration_operations_tenant_scope ON integration_operations USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);
ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_events FORCE ROW LEVEL SECURITY;
CREATE POLICY audit_events_tenant_scope ON audit_events USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);

ALTER TABLE event_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE event_outbox FORCE ROW LEVEL SECURITY;
CREATE POLICY event_outbox_tenant_scope ON event_outbox USING (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid) WITH CHECK (law_firm_id = nullif(current_setting('app.law_firm_id', true), '')::uuid);

-- Shared agent_definitions and global user identities require explicit membership / authorization
-- checks in service code. Prefer a dedicated write API to direct agent SQL access.
-- Revoke DML on append-only evidence tables from general application roles; expose audited APIs.
-- If using a connection pool, SET LOCAL must be issued within the same transaction.
-- PENDING SERVICE-LEVEL GUARANTEES: policy precedence, closure readiness, same-tenant array/JSONB
-- reference validation, action gateway, event emission in the same DB transaction, receipt/reconciliation.
-- A SQL role able to SET app.law_firm_id is not independently authenticated by RLS.
COMMIT;
