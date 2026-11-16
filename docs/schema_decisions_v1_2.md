# V1.2 schema decisions and deviations

This file makes explicit the assumptions missing from diagrams. The original V1.1 SQL provides source types/defaults/constraints; the agreed V1.2 docs override it where specified.

1. **Single firm:** removed `law_firms`, `firm_memberships` and `law_firm_id` everywhere, including composite foreign keys, unique indexes, RLS and old firm-specific triggers. Single-column FKs used instead. Kept case/account/client consistency via `(account_id, client_id)` -> `accounts(id, client_id)`.
2. **Module 1 actual types:** inherited V1.1 PostgreSQL types and nullability for existing fields. New `clients.client_type` is non-null text with `other` default; `clients.intake_config` and `intake_batches.mapping_snapshot` are JSONB with `{}` defaults; `mapping_sha256` nullable text; `users.roles` JSONB non-null array default `['operator']`.
3. **Uniqueness:** retained original global duplicate-prevention constraints and indexes minus the firm identifier (including case number, account/case 1:1, intake record line, SOP version, agent definition version, policy version, outbox dedupe, operation idempotency, and payment provider refs). For document version grouping, retained `(document_family_id,version)` uniqueness; null family IDs are not unique in PostgreSQL, so application must assign a family ID when versioning. *(Superseded by #22: `document_family_id` is now NOT NULL and self-rooted.)*
4. **Embeddings:** preserved `sop_chunks.embedding vector(1536)` from the V1.2 docs. **Do not use Titan v2 vectors of 1024 (or any different dimension) without modifying this schema and rebuilding indexes.** Model choice is not finalized.
5. **`event_outbox.correlation_id`:** ordinary UUID (no referenced target).
6. **`integrations.client_id`:** nullable FK to `clients(id)`, NULL for firm-wide integrations.
7. **`documents.document_family_id`:** ~~nullable self-FK to `documents(id)` matching the V1.1 physical schema. Should point to the first document version when present.~~ *Superseded by #22.*
8. **`lawsuits.assigned_attorney_id`:** FK to `users(id)`; role enforcement occurs in app.
9. **`case_holds.restricted_capabilities`:** `text[]` inherited from V1.1.
10. **UUID arrays:** `agent_tasks.dependency_ids` and `communications.attachment_document_ids` remain `uuid[]` and are validated by application code.
11. **Currency and money:** V1.1 `numeric(18,2)` and `char(3)` used.
12. **`agent_executions`:** V1.2 lightweight 14-field definition with Temporal workflow/run IDs and Langfuse trace ID. No duplicated prompt/tool/token telemetry.
13. **Human approval:** Removed reviewer membership FK; revised trigger verifies `users.roles` (values restricted by #21), `users.status`, document hash; finalized decisions are locked against changes to key decision fields. For production, require an append-only audit and explicit revocation workflow.
14. **Indexes:** preserved core V1.1 workload indexes, adjusting former tenant-leading keys to single-firm keys.
15. **Access control:** firm-based PostgreSQL RLS policies removed; authorization for users and client-specific operations must be implemented and tested in the application.
16. **`agents` pre-case work:** agent tasks/executions remain independently scoped to exactly one of case, intake record or ingestion item. Plans remain case-scoped.
17. **Not fully constrained:** arrays of UUIDs, polymorphic actor/target IDs, historical document family semantics and cross-table matching beyond the explicit case/account/client constraint require service-layer verification.
18. **No separate client memory module** added; that work is deferred.
19. **No new business tables:** exactly 35 tables.

## Revision 2 - approved fixes (2026-11-12)

Applied to `ai_law_firm_v1_2_complete_schema.sql` before the Alembic migration was generated. Still exactly 35 business tables; no columns added or removed.

20. **Append-only history.** `case_events` and `audit_events` reject `UPDATE`, `DELETE` and `TRUNCATE` via `reject_append_only_change_v12()` (row triggers for UPDATE/DELETE, statement triggers for TRUNCATE). Corrections are recorded as new events. Note: plain `TRUNCATE case_events` is already refused by PostgreSQL because other tables reference it; the trigger also blocks `TRUNCATE ... CASCADE`. **Production:** a table owner can disable triggers, so runtime traffic must use a non-owner application role (migrations run as the owner role; the app role gets only DML grants and no DDL). Local development uses one role for both.
21. **`users.roles` restricted.** `CHECK (valid_user_roles_v12(roles))` accepts only a JSON array of distinct strings from `firm_admin`, `attorney`, `reviewer`, `operator`, `client_viewer` - rejecting unknown, duplicate, null, empty-string, numeric, nested and non-array values. `CHECK (status <> 'active' OR roles <> '[]')` requires at least one role for active users; disabled users may have none. Who may assign roles is enforced in the service layer (`app/services/user_roles.py`: only an active `firm_admin`); every user-management API must call it.
22. **Self-rooted document families.** `document_family_id` is `NOT NULL`. Version 1 is the family root and references itself (`CHECK ((version = 1) = (document_family_id = id))`); later versions reference the root. Enforced declaratively by `UNIQUE (id, document_family_id)` plus `FOREIGN KEY (document_family_id, document_family_id) REFERENCES documents(id, document_family_id)`, which only matches a self-rooted row. Also `CHECK (version > 0)`; `UNIQUE (document_family_id, version)` retained. The single-column `fk_documents_document_family_id` is replaced by `fk_documents_family_root`. A root cannot be deleted while later versions exist.
23. **`updated_at` maintenance.** `set_updated_at_v12()` BEFORE UPDATE triggers on the 9 tables with `updated_at` (consumers, accounts, cases, agent_plans, lawsuits, judgments, payment_plans, payment_records, integrations); explicit writes to `updated_at` are overridden with `now()`.
24. **Other approved defaults.** `pgcrypto` removed (`gen_random_uuid()` is built into PostgreSQL 13+). `vector(1536)` retained until the embedding model is chosen (#4). Seed data is synthetic only (two clients, one user per role, six consumers/accounts/cases, the Case Assessment Agent definition - finalised and activated in Phase 3); SSNs, `policy_rules` and `case_deadlines` are intentionally left empty. Seeded `lifecycle_stage` stays at the only documented value, `intake`.

### Implementation notes
- ORM models: `app/db/models/` (one module per V1.2 module). Constraint and index names match the canonical SQL exactly (`app/db/base.py` naming convention + explicit names).
- Migration: `migrations/versions/*_v1_2_schema_35_business_tables.py`; functions/triggers are copied verbatim from the canonical SQL.
- `tests/integration/test_schema_equivalence.py` builds one fresh database from this SQL and one from Alembic and compares tables, column order/types/nullability/defaults/generated columns, every constraint (with names), indexes, triggers, functions and extensions. Any change to the schema must update the canonical SQL, the models and a new migration together.
