# Standalone FDI — `fdi_core` Entity-Relationship Data Model (Consultation Draft)

> **Status**: **DRAFT FOR REVIEW & SIGN-OFF** *(Zero SQL migrations or database changes have been executed. Legacy `fin.*` v1 schema remains 100% untouched.)*
> **Target Migration Engine**: **Alembic** (`db/alembic/versions/0001_create_fdi_core_schema.py`) on **PostgreSQL 16 + `pgvector`**
> **Aligned Blueprint**: [`docs/FDI_ARCHITECTURE_BLUEPRINT.md`](../FDI_ARCHITECTURE_BLUEPRINT.md) *(All 10 Enterprise Architecture Decisions Locked)*

---

## 1. Schema-Wide Security & Integrity Invariants (Applied to Every Table)

1. **Dedicated Clean Schema (`fdi_core`)**: Completely separated from frozen legacy `fin.*` tables.
2. **Database-Enforced Tenant Isolation (`FORCE RLS`)**:
   - Every tenant-owned table includes `tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id)`.
   - Every tenant table enables `ALTER TABLE ... ENABLE ROW LEVEL SECURITY; ALTER TABLE ... FORCE ROW LEVEL SECURITY;` with policy `tenant_id = current_setting('app.tenant_id', true)::uuid`.
   - Runtime FastAPI & Temporal workers connect as a **non-owner, non-superuser role** (`fdi_app_rw`) that sets `SET LOCAL app.tenant_id = '<uuid>';` inside every transaction. Alembic migrations run under a separate privileged role (`fdi_migrator`).
3. **Append-Only WORM Enforcement**: `override_audit_log` and `verified_snapshots` attach `BEFORE UPDATE OR DELETE` PostgreSQL triggers raising an exception (`WORM_IMMUTABILITY_VIOLATION`), plus SHA-256 hash chaining (`prev_hash -> entry_hash`) anchored periodically to S3 Object Lock.
4. **Zero Plaintext Secrets in Postgres**: `ai_provider_configs`, `storage_repository_configs`, and `tenants` store **only vaulted secret ARNs/references** (`*_secret_ref`), never raw API keys, passwords, or webhook secrets.
5. **Exact Financial Precision**: Monetary values and ratios use `NUMERIC(20, 6)` (mapped to Python `Decimal` / DMN FEEL `BigDecimal`), never `FLOAT`/`DOUBLE PRECISION`.

---

## 2. Core Entity-Relationship Diagram (6-Level Domain Backbone + Governance)

```mermaid
erDiagram
    TENANTS ||--o{ COUNTERPARTIES : owns
    TENANTS ||--o{ AI_PROVIDER_CONFIGS : configures
    TENANTS ||--o{ STORAGE_REPOSITORY_CONFIGS : configures
    TENANTS ||--o{ DMN_MODELS : governs
    TENANTS ||--o{ POLICY_PACKS : governs
    TENANTS ||--o{ PROMPT_REGISTRY : governs
    TENANTS ||--o{ APPROVAL_REQUESTS : tracks

    COUNTERPARTIES ||--o{ CASES : has
    COUNTERPARTIES ||--o{ VERIFIED_SNAPSHOTS : accumulates

    CASES ||--o{ DOCUMENTS : ingests
    CASES ||--o{ JOBS : tracks
    CASES ||--o{ FINANCIAL_PERIODS : analyzes
    CASES ||--o{ CASE_MISSING_DOCS : chases
    CASES }o--o| POLICY_PACKS : pins

    DOCUMENTS ||--o{ PAGES : splits
    DOCUMENTS ||--o{ FIN_TABLES : extracts
    DOCUMENTS ||--o{ CASE_CHUNKS : embeds
    FIN_TABLES ||--o{ FIN_TABLE_ROWS : contains
    FIN_TABLES ||--o{ MAPPING_RUNS : replays

    FINANCIAL_PERIODS ||--o{ FINANCIAL_STATES : holds
    FINANCIAL_PERIODS ||--o{ CASE_RATIOS : evaluates
    FINANCIAL_PERIODS ||--o{ VALIDATION_RESULTS : checks

    FINANCIAL_STATES ||--o{ ROW_MAPPINGS : traces
    FINANCIAL_STATES ||--o{ CONFLICT_CARDS : flags
    FINANCIAL_STATES ||--o{ OVERRIDE_AUDIT_LOG : audits
    FINANCIAL_STATES }o--o| VERIFIED_SNAPSHOTS : carries_from

    POLICY_PACKS ||--o{ POLICY_RAG_CHUNKS : indexes
    POLICY_PACKS }o--o| DMN_MODELS : binds
```

---

## 3. Complete Table-by-Table Specification (26 Tables in 5 Domains)

### Domain A — Tenant Onboarding, Isolation & Platform Configuration (5 Tables)

| Table | Purpose | Key Columns, Constraints & Notes |
|---|---|---|
| **`fdi_core.tenants`** | Root tenant entity seeded in Onboarding Tab 1 | `id UUID PK`, `tenant_slug TEXT UNIQUE NOT NULL` *(immutable regex `^[a-z0-9][a-z0-9-]{2,31}$` — seeds Keycloak Realm, Temporal Namespace, S3 prefix)*, `legal_name TEXT NOT NULL`, `country_code TEXT NOT NULL`, `primary_gaap TEXT NOT NULL`, `default_currency TEXT DEFAULT 'EUR'`, `status TEXT CHECK IN ('ONBOARDING','ACTIVE','SUSPENDED')`, `data_residency_mode TEXT CHECK IN ('SYNTHETIC_MVP','EU_VPC_ONLY','BYOC')`, `keycloak_realm TEXT UNIQUE NOT NULL`, `temporal_namespace TEXT UNIQUE NOT NULL`, `sod_enforced BOOLEAN DEFAULT TRUE`, `webhook_url TEXT`, `webhook_secret_ref TEXT`, `webhook_allowlist TEXT[]`, `created_at`, `activated_at`. *(No RLS — queried by auth middleware before tenant context.)* |
| **`fdi_core.storage_repository_configs`** | Onboarding Tab 2 (`StoragePort`) | `id UUID PK`, `tenant_id UUID FK`, `provider TEXT CHECK IN ('AWS_S3','S3_COMPAT','AZURE_BLOB')`, `repository_name TEXT NOT NULL` *(bucket)*, `region TEXT NOT NULL`, `endpoint_url TEXT`, `base_prefix TEXT NOT NULL`, `kms_key_arn TEXT`, `object_lock_mode TEXT`, `credential_ref TEXT NOT NULL`, `is_active BOOLEAN`, `last_verified_at TIMESTAMPTZ`. **Unique**: `(tenant_id) WHERE is_active = TRUE`. |
| **`fdi_core.ai_provider_configs`** | Onboarding Tab 3 — **4 Configurable HTTPS Endpoints** | `id UUID PK`, `tenant_id UUID FK`, `endpoint_role TEXT CHECK IN ('PARSER','LLM','VLM','EMBEDDING')`, `provider_type TEXT CHECK IN ('MODAL_HTTPS','AWS_VPC_VLLM','BEDROCK_EU','BYOC_HTTPS')`, `endpoint_url TEXT NOT NULL`, `model_id TEXT NOT NULL` *(DB CHECK blocks `jina-embeddings-v3` and non-Apache `Qwen2.5-VL-3B/72B`)*, `compute_tier TEXT`, `timeout_s INTEGER DEFAULT 120`, `max_cold_start_wait_s INTEGER DEFAULT 180`, `options JSONB` *(e.g. `ocr_languages`, `max_pages`)*, `api_key_ref TEXT NOT NULL`, `hmac_secret_ref TEXT`, `readiness_status TEXT CHECK IN ('COLD','WARMING','READY','ERROR')`, `last_warmed_at TIMESTAMPTZ`, `is_active BOOLEAN`. **Unique**: `(tenant_id, endpoint_role) WHERE is_active = TRUE`. |
| **`fdi_core.canonical_fields`** | Tenant-seeded 53 core fields + custom fields + synonyms | `id UUID PK`, `tenant_id UUID FK`, `field_id TEXT NOT NULL`, `field_class TEXT CHECK IN ('EXTRACTED','DERIVED','CONTEXT','CASE_INPUT','CUSTOM')`, `statement_type TEXT`, `display_name TEXT`, `unit TEXT`, `synonyms JSONB NOT NULL DEFAULT '{}'::jsonb` *(keyed by language/GAAP)*, `version INTEGER NOT NULL`, `status TEXT CHECK IN ('DRAFT','ACTIVE','RETIRED')`, `approved_by TEXT`. **Unique**: `(tenant_id, field_id, version)`. |
| **`fdi_core.idempotency_keys`** | Integration Contract Pillar #2 | `tenant_id UUID FK`, `idempotency_key UUID NOT NULL`, `endpoint TEXT NOT NULL`, `request_hash TEXT NOT NULL`, `response_status INTEGER`, `response_body JSONB`, `created_at TIMESTAMPTZ`, `expires_at TIMESTAMPTZ NOT NULL` *(24h TTL)*. **PK**: `(tenant_id, idempotency_key)`. |

---

### Domain B — Core 6-Level Financial Analysis Backbone (10 Tables)

| Table | Purpose | Key Columns, Constraints & Notes |
|---|---|---|
| **`fdi_core.counterparties`** | Corporate entity profile enabling multi-year carry-over | `id UUID PK`, `tenant_id UUID FK`, `external_ref TEXT` *(bank CIF/LOS ID)*, `legal_name TEXT NOT NULL`, `entity_type TEXT NOT NULL DEFAULT 'CORPORATE' CHECK (entity_type = 'CORPORATE')` *(EU AI Act MVP technical block on natural persons)*, `registration_number TEXT` *(KvK / Companies House / HRB)*, `company_registration_date DATE`, `country_code TEXT`, `nace_code TEXT`, `is_cyclical_sector BOOLEAN`, `portfolio_id TEXT` *(for OPA portfolio walls)*, `created_at`, `updated_at`. **Unique**: `(tenant_id, registration_number, country_code)` *(partial where not null)*. |
| **`fdi_core.cases`** | Multi-year review case | `id UUID PK`, `tenant_id UUID FK`, `counterparty_id UUID NOT NULL FK`, `external_case_ref TEXT`, `status TEXT CHECK IN ('OPEN','IN_REVIEW','READY_TO_FREEZE','FROZEN','ARCHIVED')`, `overlay_enabled BOOLEAN DEFAULT FALSE` *(Neutral Default = `FALSE`)*, `pinned_neutral_dmn_id UUID FK`, `pinned_policy_pack_id UUID FK`, `case_inputs JSONB DEFAULT '{}'::jsonb` *(facility terms, requested debt for Policy Overlay)*, `context_overrides JSONB DEFAULT '{}'::jsonb`, `created_by TEXT`, `created_at`, `updated_at`. |
| **`fdi_core.documents`** | Ingested files across Categories 1–5 | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `counterparty_id UUID NOT NULL FK`, `original_file_name TEXT NOT NULL` *(display only)*, `storage_object_key TEXT NOT NULL` *(server-derived `<tenant_slug>/<case_id>/<uuid>.<ext>`)*, `sha256 TEXT NOT NULL`, `mime_type TEXT NOT NULL`, `page_count INTEGER`, `has_text_layer BOOLEAN`, `language TEXT`, `doc_category TEXT CHECK IN ('CAT1_STATUTORY_ACCOUNTS','CAT2_INTERIM_FORECAST','CAT3_BANK_CASHFLOW','CAT4_TAX_REGISTRY','CAT5_RISK_COLLATERAL')`, `doc_class TEXT`, `ingestion_source TEXT CHECK IN ('MANUAL_UPLOAD','SBR_API','OPEN_BANKING','ERP_CONNECTOR') DEFAULT 'MANUAL_UPLOAD'`, `source_trust_tier INTEGER CHECK (source_trust_tier BETWEEN 1 AND 4)`, `assurance_type TEXT CHECK IN ('AUDITED','REVIEWED','COMPILED','UNAUDITED','INTERNAL')`, `audit_opinion TEXT`, `going_concern_flag BOOLEAN DEFAULT FALSE`, `integrity_status TEXT CHECK IN ('CLEAN','INJECTION_FLAGGED','QUARANTINED') DEFAULT 'CLEAN'`, `country TEXT`, `gaap TEXT`, `currency TEXT DEFAULT 'EUR'`, `scale NUMERIC DEFAULT 1`, `consolidated BOOLEAN DEFAULT TRUE`, `created_at`. **Unique**: `(tenant_id, case_id, sha256)`. |
| **`fdi_core.jobs`** | Async Temporal job tracking (incl. `WARMING_UP`) | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `document_id UUID FK`, `temporal_workflow_id TEXT NOT NULL`, `temporal_run_id TEXT`, `correlation_id TEXT NOT NULL` *(W3C traceparent)*, `status TEXT CHECK IN ('QUEUED','WARMING_UP','PARSING','EXTRACTING','MAPPING','VALIDATING','NARRATIVE','COMPLETED','NEEDS_REVIEW','FAILED','CANCELLED')`, `current_step TEXT`, `progress_pct INTEGER DEFAULT 0`, `step_log JSONB DEFAULT '[]'::jsonb`, `heartbeat_at TIMESTAMPTZ`, `error_code TEXT` *(RFC 9457 code e.g. `AI_ENDPOINT_UNAVAILABLE`)*, `error_detail TEXT`, `created_at`, `updated_at`. |
| **`fdi_core.pages`** & **`fdi_core.fin_tables`** & **`fdi_core.fin_table_rows`** | Document AST, tables & raw rows *(reused from v1 + `tenant_id`)* | Same proven v1 structure (`page_no`, `page_type`, `table_ref`, `statement_type`, `scale`, `periods`, `row_ref`, `label_orig`, `label_norm`, `values JSONB`, `bbox JSONB`, `cell_bboxes JSONB`) **plus** `tenant_id UUID NOT NULL FK` for strict `FORCE RLS` and `injection_flags JSONB` on rows for hidden/off-page text detection. |
| **`fdi_core.mapping_runs`** | Deterministic LLM/synonym replay log | `id UUID PK`, `tenant_id UUID FK`, `table_id UUID NOT NULL FK`, `input_hash TEXT NOT NULL`, `prompt_id UUID FK`, `prompt_sha256 TEXT NOT NULL`, `model_id TEXT NOT NULL`, `synonym_version TEXT`, `validated_output JSONB`, `redacted_trace_ref TEXT`, `created_at`. *(Replaces raw unredacted prompt blobs in v1.)* |
| **`fdi_core.financial_periods`** | Explicit multi-year & scenario spine | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `period_label TEXT NOT NULL` *(e.g. `FY2024`, `H1-2025`)*, `period_start DATE`, `period_end DATE NOT NULL`, `period_days INTEGER`, `scenario TEXT NOT NULL CHECK IN ('ACTUAL','INTERIM','FORECAST','PRO_FORMA')`, `accounting_basis TEXT CHECK IN ('CONSOLIDATED','STANDALONE') DEFAULT 'CONSOLIDATED'`, `currency TEXT DEFAULT 'EUR'`, `source_priority_rank INTEGER`, `created_at`. **Unique**: `(tenant_id, case_id, period_label, scenario, accounting_basis)`. |
| **`fdi_core.financial_states`** | Aggregated cell values (Carry-Over + Precedence + Lock) | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `period_id UUID NOT NULL FK`, `field_id TEXT NOT NULL`, `value NUMERIC(20,6)`, `unit TEXT DEFAULT 'EUR'`, `currency TEXT DEFAULT 'EUR'`, `status TEXT CHECK IN ('POPULATED','MISSING','CONFLICT','OVERRIDDEN')`, `field_type TEXT CHECK IN ('EXTRACTED','DERIVED','MANUAL','CARRIED_OVER')`, `provenance_type TEXT CHECK IN ('DOCUMENT','CARRIED_SNAPSHOT','DMN_DERIVED','SPECIALIST_OVERRIDE')`, `carried_from_snapshot_id UUID FK`, `source_document_id UUID FK`, `source_page INTEGER`, `bbox JSONB`, `confidence NUMERIC(5,4)`, `method TEXT`, `is_override_locked BOOLEAN DEFAULT FALSE`, `override_lock_tier TEXT CHECK IN ('NONE','SPECIALIST','DUAL_CONTROL') DEFAULT 'NONE'`, `conflict_state TEXT CHECK IN ('NONE','OPEN','RESOLVED') DEFAULT 'NONE'`, `failed_checks TEXT[] DEFAULT '{}'`, `narrative TEXT`, `updated_at`. **Unique**: `(tenant_id, case_id, period_id, field_id)`. |

---

### Domain C — Row Remap, Conflicts, Checks, DMN Ratios & Immutable Audit/Snapshots (6 Tables)

| Table | Purpose | Key Columns, Constraints & Notes |
|---|---|---|
| **`fdi_core.row_mappings`** | Full cell-to-row lineage supporting Split / Combine / Remap / Exclude | `id UUID PK`, `tenant_id UUID FK`, `financial_state_id UUID NOT NULL FK`, `table_row_id UUID FK`, `action TEXT CHECK IN ('MAP','SPLIT','COMBINE','EXCLUDE','UNMAPPED_RESIDUAL')`, `weight_pct NUMERIC(7,4) DEFAULT 100.0`, `contributed_value NUMERIC(20,6)`, `is_manual_remap BOOLEAN DEFAULT FALSE`, `mapped_by TEXT`, `created_at`. |
| **`fdi_core.conflict_cards`** | Multi-document discrepancies for same period/field | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `period_id UUID NOT NULL FK`, `field_id TEXT NOT NULL`, `candidates JSONB NOT NULL` *(array of `{document_id, doc_class, assurance_type, value, page, bbox, confidence}`)*, `recommended_candidate_idx INTEGER`, `status TEXT CHECK IN ('OPEN','RESOLVED') DEFAULT 'OPEN'`, `chosen_candidate_idx INTEGER`, `resolution_rationale TEXT`, `resolved_by TEXT`, `resolved_at TIMESTAMPTZ`. |
| **`fdi_core.validation_results`** | Locked Double-Entry Checks (`C-01..C-14`) & Exception Tiers | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `period_id UUID NOT NULL FK`, `check_id TEXT NOT NULL`, `exception_tier TEXT CHECK IN ('TIER1_BLOCKER','TIER2_WARNING','TIER3_INFO')`, `status TEXT CHECK IN ('PASSED','FAILED','WARNING','SKIPPED','WAIVED')`, `expected NUMERIC(20,6)`, `actual NUMERIC(20,6)`, `residual NUMERIC(20,6)`, `tolerance NUMERIC(20,6)`, `affected_fields TEXT[]`, `details JSONB`, `waived_by TEXT`, `waiver_rationale TEXT`, `created_at`. |
| **`fdi_core.case_ratios`** | Computed DMN 1.5 Outputs (Neutral + Policy Overlay) | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `period_id UUID NOT NULL FK`, `ratio_id TEXT NOT NULL`, `layer TEXT CHECK IN ('NEUTRAL_HEALTH','POLICY_OVERLAY')`, `dmn_model_id UUID NOT NULL FK`, `dmn_xml_sha256 TEXT NOT NULL`, `value NUMERIC(20,6)`, `unit TEXT`, `status TEXT` *(explicit `OK \| INSUFFICIENT_DATA \| DIV_BY_ZERO \| POLICY_UNDEFINED \| EXEMPT \| ...`)*, `threshold_verdict TEXT CHECK IN ('NONE','PASS','ADVISORY','BREACH','EXEMPT')`, `uwc_clause TEXT`, `input_trace JSONB NOT NULL` *(exact inputs fed to DMN for bit-for-bit replay)*, `narrative TEXT`, `updated_at`. **Unique**: `(tenant_id, case_id, period_id, ratio_id, layer)`. |
| **`fdi_core.override_audit_log`** *(WORM)* | Immutable 5-W Hash-Chained Audit Trail | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `entity_type TEXT`, `entity_id UUID`, `who_actor_id TEXT NOT NULL`, `who_role TEXT NOT NULL`, `what_old_value JSONB`, `what_new_value JSONB`, `why_rationale TEXT NOT NULL`, `where_provenance JSONB`, `when_utc TIMESTAMPTZ NOT NULL DEFAULT NOW()`, `materiality_flag BOOLEAN DEFAULT FALSE`, `dual_control_approver TEXT`, `prev_hash TEXT NOT NULL`, `entry_hash TEXT NOT NULL` *(SHA-256 chain)*. **Trigger blocks UPDATE/DELETE.** |
| **`fdi_core.verified_snapshots`** *(WORM)* | Immutable Sealed Multi-Year Snapshot (Carry-Over Source + S3 Anchor) | `id UUID PK`, `tenant_id UUID FK`, `counterparty_id UUID NOT NULL FK`, `case_id UUID NOT NULL FK`, `snapshot_version INTEGER NOT NULL`, `periods_covered TEXT[] NOT NULL`, `neutral_dmn_sha256 TEXT NOT NULL`, `policy_pack_id UUID FK`, `payload_json JSONB NOT NULL` *(full frozen states, ratios, checks, provenance)*, `payload_sha256 TEXT NOT NULL`, `s3_anchor_uri TEXT` *(S3 Object Lock receipt)*, `sealed_by TEXT NOT NULL`, `sealed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`. **Trigger blocks UPDATE/DELETE.** |

---

### Domain D — Unified DMN Models, Policy RAG, Prompts & 4-Eyes Approvals (5 Tables)

| Table | Purpose | Key Columns, Constraints & Notes |
|---|---|---|
| **`fdi_core.dmn_models`** | Versioned `.dmn` XML for Neutral Health & Policy Overlays | `id UUID PK`, `tenant_id UUID FK`, `model_key TEXT NOT NULL` *(e.g. `neutral-health-ifrs`, `bank-policy-retail`)*, `layer TEXT CHECK IN ('NEUTRAL_HEALTH','POLICY_OVERLAY')`, `version TEXT NOT NULL`, `dmn_xml TEXT NOT NULL`, `xml_sha256 TEXT NOT NULL`, `default_ifrs_xml TEXT` *(immutable baseline always viewable alongside Admin edits)*, `golden_vector_report JSONB`, `status TEXT CHECK IN ('DRAFT','PENDING_APPROVAL','ACTIVE','RETIRED')`, `created_by TEXT`, `approved_by TEXT`, `activated_at TIMESTAMPTZ`. **Unique**: `(tenant_id, model_key, version)`. |
| **`fdi_core.policy_packs`** | Versioned Bank Policy Pack grouping PDFs + Policy Overlay DMN | `id UUID PK`, `tenant_id UUID FK`, `pack_code TEXT NOT NULL`, `version TEXT NOT NULL`, `effective_from DATE`, `dmn_model_id UUID FK`, `source_document_uris JSONB DEFAULT '[]'::jsonb`, `status TEXT CHECK IN ('DRAFT','PENDING_APPROVAL','ACTIVE','RETIRED')`, `created_by TEXT`, `approved_by TEXT`, `activated_at TIMESTAMPTZ`. |
| **`fdi_core.policy_rag_chunks`** | Tenant Policy RAG populated fresh during Onboarding Tab 5 | `id UUID PK`, `tenant_id UUID FK`, `policy_pack_id UUID NOT NULL FK`, `source_file_name TEXT NOT NULL`, `section_path TEXT`, `page_no INTEGER`, `chunk_index INTEGER`, `body TEXT NOT NULL`, `content_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', body)) STORED`, `embedding VECTOR(1024)`, `embedding_model_version TEXT NOT NULL DEFAULT 'BAAI/bge-m3'`, `created_at`. **Indexes**: GIN(`content_tsv`) + HNSW(`embedding vector_cosine_ops`). |
| **`fdi_core.prompt_registry`** & **`fdi_core.prompt_eval_runs`** | Immutable DB Prompt Versioning & Eval Gate | `prompt_registry`: `id UUID PK`, `tenant_id UUID FK`, `prompt_key TEXT`, `tier TEXT CHECK IN ('PLATFORM_LOCKED','COUNTRY_GAAP','TENANT_APPENDIX')`, `version TEXT`, `template_text TEXT`, `sha256 TEXT`, `status CHECK IN ('DRAFT','PENDING_APPROVAL','ACTIVE','RETIRED')`, `approved_by TEXT`. `prompt_eval_runs`: `id UUID PK`, `tenant_id UUID FK`, `prompt_id UUID FK`, `golden_precision NUMERIC`, `golden_recall NUMERIC`, `redteam_passed BOOLEAN`, `report JSONB`, `created_at`. |
| **`fdi_core.approval_requests`** | Temporal 4-Eyes Approval Inbox (`Admin` → `Credit Risk Officer`) | `id UUID PK`, `tenant_id UUID FK`, `temporal_workflow_id TEXT NOT NULL`, `request_type TEXT CHECK IN ('DMN_NEUTRAL_EDIT','POLICY_PACK_PROMOTE','PROMPT_PROMOTE','SYNONYM_PROMOTE','MATERIAL_OVERRIDE','DESTRUCTIVE_ADMIN')`, `target_entity_id UUID NOT NULL`, `diff_summary JSONB NOT NULL`, `maker_actor_id TEXT NOT NULL`, `maker_role TEXT NOT NULL`, `status TEXT CHECK IN ('PENDING','APPROVED','REJECTED','CANCELLED')`, `checker_actor_id TEXT`, `checker_role TEXT`, `decision_rationale TEXT`, `decided_at TIMESTAMPTZ`. **DB Constraint**: `CHECK (checker_actor_id IS NULL OR checker_actor_id <> maker_actor_id)`. |

---

### Domain E — Narrative RAG, Outbox Events, Missing Docs & KPIs (4 Tables)

| Table | Purpose | Key Columns, Constraints & Notes |
|---|---|---|
| **`fdi_core.case_chunks`** | Multi-language Case Document RAG (`BAAI/bge-m3`) | Same proven structure as v1 `fin.case_chunks` **upgraded** to language-neutral `to_tsvector('simple', body)` + `language TEXT`, `embedding VECTOR(1024)`, `embedding_model_version TEXT NOT NULL DEFAULT 'BAAI/bge-m3'`, and `FORCE RLS`. *(Companion `section_briefs` & `qualitative_facts` tables carry over with `tenant_id` + `FORCE RLS`.)* |
| **`fdi_core.outbox_events`** | Transactional CloudEvents v1.0 Outbox (`EventDeliveryPort`) | `id UUID PK`, `tenant_id UUID FK`, `event_type TEXT NOT NULL` *(e.g. `fdi.snapshot.frozen`)*, `correlation_id TEXT NOT NULL`, `cloudevent_json JSONB NOT NULL`, `delivery_status TEXT CHECK IN ('PENDING','DELIVERED','DEAD_LETTER')`, `attempts INTEGER DEFAULT 0`, `last_error TEXT`, `created_at`, `delivered_at`. |
| **`fdi_core.case_missing_docs`** | Missing-Document Chaser tracker | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID NOT NULL FK`, `period_label TEXT`, `required_doc_category TEXT`, `reason TEXT`, `status TEXT CHECK IN ('MISSING','REQUESTED','RECEIVED','WAIVED')`, `requested_at`, `resolved_document_id UUID FK`. |
| **`fdi_core.kpi_events`** | ROI & Accuracy Telemetry (Admin Portal) | `id UUID PK`, `tenant_id UUID FK`, `case_id UUID FK`, `metric_name TEXT` *(e.g. `extraction_auto_accept_rate`, `time_to_spread_sec`, `override_count`)*, `metric_value NUMERIC(20,6)`, `dimensions JSONB`, `recorded_at TIMESTAMPTZ`. |

---

## 4. Key Review Questions Before Generating Alembic `0001`

1. **Table Count & Scope**: Are all 26 tables needed in Milestone 1 (`Alembic 0001`), or would you like `kpi_events` and `case_missing_docs` deferred to Milestone 2 (`Alembic 0002`)?
2. **Corporate-Only Constraint**: Confirm you want `CHECK (entity_type = 'CORPORATE')` enforced right at the PostgreSQL column level in `fdi_core.counterparties` (EU AI Act safety rail).
3. **Database-Level 4-Eyes Check**: Confirm you like having `CHECK (checker_actor_id <> maker_actor_id)` directly in `fdi_core.approval_requests` as defense-in-depth behind OPA.
