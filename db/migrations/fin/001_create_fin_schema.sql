-- ============================================================================
-- Migration: 001_create_fin_schema.sql
-- Description: Creates/updates schema `fin` and all tables for HyperCred v2
--              Financial Document Ingestion, Consistency Checks, & Ratio Engine
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS fin;

-- Enable pgvector if not already enabled
CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Jobs (orchestrator async tracking)
CREATE TABLE IF NOT EXISTS fin.jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    document_id UUID,
    status TEXT NOT NULL DEFAULT 'QUEUED' 
        CHECK (status IN ('QUEUED', 'PREPROCESSING', 'EXTRACTING', 'MAPPING', 'VALIDATING', 'NARRATIVE', 'COMPLETED', 'NEEDS_REVIEW', 'FAILED')),
    current_step TEXT NOT NULL DEFAULT 'queued',
    progress_pct INTEGER NOT NULL DEFAULT 0,
    step_log JSONB NOT NULL DEFAULT '[]'::jsonb,
    webhook_url TEXT,
    webhook_secret TEXT,
    error TEXT,
    result JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_fin_jobs_tenant_case ON fin.jobs(tenant_id, case_id);
CREATE INDEX IF NOT EXISTS idx_fin_jobs_status ON fin.jobs(status);

-- 2. Documents
CREATE TABLE IF NOT EXISTS fin.documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    file_name TEXT NOT NULL,
    drive_file_id TEXT,
    sha256 TEXT NOT NULL,
    mime_type TEXT,
    page_count INTEGER,
    has_text_layer BOOLEAN,
    language TEXT,
    doc_class TEXT DEFAULT 'ANNUAL_REPORT'
        CHECK (doc_class IN ('ANNUAL_REPORT', 'LE', 'MGMT_ACCOUNTS', 'TAX_RETURN', 'TRADING_UPDATE', 'PROJECTION', 'OTHER')),
    country TEXT DEFAULT 'NL',
    gaap TEXT DEFAULT 'DUTCH_GAAP',
    fiscal_year TEXT,
    period_start DATE,
    period_end DATE,
    currency TEXT DEFAULT 'EUR',
    scale NUMERIC DEFAULT 1,
    consolidated BOOLEAN DEFAULT TRUE,
    s3_uris JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_doc_tenant_case_sha UNIQUE (tenant_id, case_id, sha256)
);

CREATE INDEX IF NOT EXISTS idx_fin_docs_tenant_case ON fin.documents(tenant_id, case_id);

-- 3. Pages
CREATE TABLE IF NOT EXISTS fin.pages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES fin.documents(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    page_type TEXT NOT NULL DEFAULT 'OTHER'
        CHECK (page_type IN ('BALANCE_SHEET', 'INCOME_STATEMENT', 'CASH_FLOW', 'NOTES', 'AUDITOR_REPORT', 'DIRECTORS_REPORT', 'NARRATIVE', 'OTHER')),
    classifier_method TEXT NOT NULL DEFAULT 'HEURISTIC'
        CHECK (classifier_method IN ('HEURISTIC', 'LLM', 'MANUAL')),
    confidence NUMERIC DEFAULT 1.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_page UNIQUE (document_id, page_no)
);

CREATE INDEX IF NOT EXISTS idx_fin_pages_doc ON fin.pages(document_id, page_type);

-- 4. Financial Tables
CREATE TABLE IF NOT EXISTS fin.fin_tables (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES fin.documents(id) ON DELETE CASCADE,
    table_ref TEXT NOT NULL,
    statement_type TEXT NOT NULL
        CHECK (statement_type IN ('BALANCE_SHEET', 'INCOME_STATEMENT', 'CASH_FLOW', 'NOTES_TABLE', 'OTHER')),
    pages INTEGER[] NOT NULL,
    scale NUMERIC DEFAULT 1000,
    currency TEXT DEFAULT 'EUR',
    periods TEXT[] NOT NULL DEFAULT '{}',
    is_continued BOOLEAN DEFAULT FALSE,
    raw_json JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_table UNIQUE (document_id, table_ref)
);

-- 5. Financial Table Rows
CREATE TABLE IF NOT EXISTS fin.fin_table_rows (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    table_id UUID NOT NULL REFERENCES fin.fin_tables(id) ON DELETE CASCADE,
    row_ref TEXT NOT NULL,
    label_orig TEXT NOT NULL,
    label_norm TEXT NOT NULL,
    is_subtotal BOOLEAN NOT NULL DEFAULT FALSE,
    note_ref TEXT,
    values JSONB NOT NULL DEFAULT '{}'::jsonb,
    bbox JSONB,
    cell_bboxes JSONB,
    crosscheck_ok BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_row UNIQUE (table_id, row_ref)
);

CREATE INDEX IF NOT EXISTS idx_fin_rows_table ON fin.fin_table_rows(table_id);

-- 6. Mapping Replay Log
CREATE TABLE IF NOT EXISTS fin.mapping_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    table_id UUID NOT NULL REFERENCES fin.fin_tables(id) ON DELETE CASCADE,
    input_hash TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model_version TEXT NOT NULL,
    provider TEXT NOT NULL,
    synonym_pack TEXT NOT NULL,
    raw_response JSONB,
    validated_output JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 7. Document Field Values (extracted from this document)
CREATE TABLE IF NOT EXISTS fin.field_values (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES fin.documents(id) ON DELETE CASCADE,
    field_id TEXT NOT NULL,
    period TEXT NOT NULL,
    value NUMERIC NOT NULL,
    unit TEXT DEFAULT 'EUR',
    scale NUMERIC DEFAULT 1,
    currency TEXT DEFAULT 'EUR',
    basis TEXT DEFAULT 'CONSOLIDATED',
    source_page INTEGER,
    source_table_ref TEXT,
    source_rows TEXT[],
    bboxes JSONB,
    source_label TEXT,
    confidence NUMERIC DEFAULT 1.0,
    method TEXT NOT NULL DEFAULT 'SYNONYM'
        CHECK (method IN ('SYNONYM', 'LLM', 'COMPUTED', 'MANUAL', 'FAILED')),
    route TEXT NOT NULL DEFAULT 'AUTO'
        CHECK (route IN ('AUTO', 'REVIEW_PREFILLED', 'REVIEW_REQUIRED')),
    validated_by TEXT,
    attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_doc_field UNIQUE (document_id, field_id, period)
);

ALTER TABLE fin.field_values ADD COLUMN IF NOT EXISTS attributes JSONB NOT NULL DEFAULT '{}'::jsonb;

CREATE INDEX IF NOT EXISTS idx_fin_field_vals_doc ON fin.field_values(document_id, period);

-- 8. Case Financial State (Aggregated across all documents under the case)
CREATE TABLE IF NOT EXISTS fin.case_financial_state (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    period TEXT NOT NULL,
    field_id TEXT NOT NULL,
    value NUMERIC,
    unit TEXT DEFAULT 'EUR',
    scale NUMERIC DEFAULT 1,
    currency TEXT DEFAULT 'EUR',
    status TEXT NOT NULL DEFAULT 'POPULATED'
        CHECK (status IN ('POPULATED', 'MISSING')),
    field_type TEXT NOT NULL DEFAULT 'EXTRACTED',
    attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
    provenance TEXT DEFAULT 'EXTRACTED',
    failed_checks TEXT[] NOT NULL DEFAULT '{}',
    narrative TEXT,
    source_document_id UUID REFERENCES fin.documents(id) ON DELETE SET NULL,
    source_document_name TEXT,
    source_page INTEGER,
    bbox JSONB,
    confidence NUMERIC,
    method TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_case_field UNIQUE (tenant_id, case_id, period, field_id)
);

ALTER TABLE fin.case_financial_state ADD COLUMN IF NOT EXISTS field_type TEXT NOT NULL DEFAULT 'EXTRACTED';
ALTER TABLE fin.case_financial_state ADD COLUMN IF NOT EXISTS attributes JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE fin.case_financial_state ADD COLUMN IF NOT EXISTS provenance TEXT DEFAULT 'EXTRACTED';
ALTER TABLE fin.case_financial_state ADD COLUMN IF NOT EXISTS failed_checks TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE fin.case_financial_state ADD COLUMN IF NOT EXISTS narrative TEXT;

CREATE INDEX IF NOT EXISTS idx_fin_case_state ON fin.case_financial_state(tenant_id, case_id, period);

-- 9. Case Ratios (Computed dynamically on case_financial_state)
CREATE TABLE IF NOT EXISTS fin.case_ratios (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    period TEXT NOT NULL,
    ratio_id TEXT NOT NULL,
    formula_id TEXT,
    registry_version TEXT,
    period_type TEXT DEFAULT 'FINAL',
    value NUMERIC,
    unit TEXT DEFAULT 'x',
    status TEXT NOT NULL DEFAULT 'OK',
    secondary_flags TEXT[] NOT NULL DEFAULT '{}',
    missing_inputs TEXT[] DEFAULT '{}',
    computed_inputs JSONB DEFAULT '{}'::jsonb,
    input_provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
    failed_checks TEXT[] NOT NULL DEFAULT '{}',
    policy_threshold JSONB,
    policy_gap TEXT[] NOT NULL DEFAULT '{}',
    period_basis TEXT,
    sub_metrics JSONB,
    narrative TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_case_ratio UNIQUE (tenant_id, case_id, period, ratio_id)
);

-- Drop legacy restrictive status check constraint if it exists and replace with HyperCred v2 12-status check
ALTER TABLE fin.case_ratios DROP CONSTRAINT IF EXISTS case_ratios_status_check;
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS formula_id TEXT;
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS registry_version TEXT;
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS period_type TEXT DEFAULT 'FINAL';
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS unit TEXT DEFAULT 'x';
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS secondary_flags TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS input_provenance JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS failed_checks TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS policy_threshold JSONB;
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS policy_gap TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS period_basis TEXT;
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS sub_metrics JSONB;
ALTER TABLE fin.case_ratios ADD COLUMN IF NOT EXISTS narrative TEXT;
ALTER TABLE fin.case_ratios ADD CONSTRAINT case_ratios_status_check CHECK (
    status IN (
        'OK',
        'MISSING_INPUTS',
        'PARTIAL',
        'DIVISION_BY_ZERO',
        'NEGATIVE_OR_ZERO_EBITDA',
        'NOT_APPLICABLE',
        'NET_CASH',
        'NEGATIVE_EBIT',
        'NEGATIVE_EQUITY',
        'NEGATIVE_NUMERATOR',
        'INPUT_CHECK_FAILED',
        'POLICY_UNDEFINED',
        'DEPENDS_ON_REVIEW',
        'INVALID_TOTAL_ASSETS'
    )
);

CREATE INDEX IF NOT EXISTS idx_fin_case_ratios ON fin.case_ratios(tenant_id, case_id, period);

-- 10. Context Fields
CREATE TABLE IF NOT EXISTS fin.context_fields (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES fin.documents(id) ON DELETE CASCADE,
    reporting_currency TEXT DEFAULT 'EUR',
    scale NUMERIC DEFAULT 1,
    period_start DATE,
    period_end DATE,
    period_days INTEGER,
    period_type TEXT DEFAULT 'FINAL',
    consolidated BOOLEAN DEFAULT TRUE,
    assurance_type TEXT,
    audit_opinion TEXT,
    going_concern_paragraph BOOLEAN DEFAULT FALSE,
    fiscal_year_end DATE,
    figures_submission_date DATE,
    legal_form TEXT,
    kvk_registration_date DATE,
    nace_code TEXT,
    is_cyclical_sector BOOLEAN,
    source_pages JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_context UNIQUE (document_id)
);

ALTER TABLE fin.context_fields ADD COLUMN IF NOT EXISTS period_days INTEGER;
ALTER TABLE fin.context_fields ADD COLUMN IF NOT EXISTS period_type TEXT DEFAULT 'FINAL';
ALTER TABLE fin.context_fields ADD COLUMN IF NOT EXISTS fiscal_year_end DATE;
ALTER TABLE fin.context_fields ADD COLUMN IF NOT EXISTS figures_submission_date DATE;
ALTER TABLE fin.context_fields ADD COLUMN IF NOT EXISTS legal_form TEXT;
ALTER TABLE fin.context_fields ADD COLUMN IF NOT EXISTS kvk_registration_date DATE;
ALTER TABLE fin.context_fields ADD COLUMN IF NOT EXISTS nace_code TEXT;
ALTER TABLE fin.context_fields ADD COLUMN IF NOT EXISTS is_cyclical_sector BOOLEAN;

-- 10b. Case Inputs & Context Overrides (Section 2.4 & 2.6)
CREATE TABLE IF NOT EXISTS fin.case_inputs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    period TEXT NOT NULL DEFAULT 'CASE',
    inputs JSONB NOT NULL DEFAULT '{}'::jsonb,
    context_overrides JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_case_inputs UNIQUE (tenant_id, case_id, period)
);

CREATE INDEX IF NOT EXISTS idx_fin_case_inputs ON fin.case_inputs(tenant_id, case_id);

-- 11. Validation Results (Section 3 Consistency Checks C-01..C-14)
CREATE TABLE IF NOT EXISTS fin.validation_results (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT,
    case_id TEXT,
    document_id UUID REFERENCES fin.documents(id) ON DELETE CASCADE,
    check_id TEXT NOT NULL,
    period TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PASSED', 'FAILED', 'WARNING', 'SKIPPED')),
    expected NUMERIC,
    actual NUMERIC,
    residual NUMERIC,
    tolerance NUMERIC,
    affected_fields TEXT[],
    details JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE fin.validation_results ALTER COLUMN document_id DROP NOT NULL;
ALTER TABLE fin.validation_results ADD COLUMN IF NOT EXISTS tenant_id TEXT;
ALTER TABLE fin.validation_results ADD COLUMN IF NOT EXISTS case_id TEXT;
ALTER TABLE fin.validation_results ADD COLUMN IF NOT EXISTS residual NUMERIC;

CREATE INDEX IF NOT EXISTS idx_fin_val_case_period ON fin.validation_results(tenant_id, case_id, period);

-- 12. Corrections / Learning loop
CREATE TABLE IF NOT EXISTS fin.corrections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    label TEXT NOT NULL,
    country TEXT NOT NULL,
    gaap TEXT NOT NULL,
    wrong_field TEXT,
    correct_field TEXT NOT NULL,
    user_id TEXT,
    approved_by TEXT,
    synonym_pack_version TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 13. Case Chunks (Narrative Path — vector 1024 for Jina v3)
CREATE TABLE IF NOT EXISTS fin.case_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    document_id UUID NOT NULL REFERENCES fin.documents(id) ON DELETE CASCADE,
    fiscal_year TEXT,
    section_type TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    linked_fields TEXT[] DEFAULT '{}',
    page_start INTEGER NOT NULL,
    page_end INTEGER NOT NULL,
    bboxes JSONB,
    language TEXT DEFAULT 'nl',
    source_type TEXT NOT NULL DEFAULT 'CASE_DOC',
    header TEXT,
    body TEXT NOT NULL,
    content_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('dutch', body)) STORED,
    embedding VECTOR(1024),
    embedding_model TEXT,
    embedding_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (embedding_status IN ('PENDING', 'READY', 'FAILED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_chunk UNIQUE (document_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_fin_chunks_case ON fin.case_chunks(tenant_id, case_id);
CREATE INDEX IF NOT EXISTS idx_fin_chunks_tsv ON fin.case_chunks USING gin(content_tsv);
CREATE INDEX IF NOT EXISTS idx_fin_chunks_embedding ON fin.case_chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64) WHERE embedding_status = 'READY';

-- 14. Section Briefs
CREATE TABLE IF NOT EXISTS fin.section_briefs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES fin.documents(id) ON DELETE CASCADE,
    section_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    key_statements JSONB DEFAULT '[]'::jsonb,
    risks JSONB DEFAULT '[]'::jsonb,
    model_version TEXT,
    prompt_version TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_brief UNIQUE (document_id, section_type)
);

-- 15. Qualitative Facts
CREATE TABLE IF NOT EXISTS fin.qualitative_facts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES fin.documents(id) ON DELETE CASCADE,
    fact_id TEXT NOT NULL,
    value JSONB NOT NULL,
    quote TEXT,
    source_page INTEGER,
    confidence NUMERIC DEFAULT 1.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_fact UNIQUE (document_id, fact_id)
);

-- 16. Review Queue
CREATE TABLE IF NOT EXISTS fin.review_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    document_id UUID NOT NULL REFERENCES fin.documents(id) ON DELETE CASCADE,
    field_id TEXT NOT NULL,
    period TEXT NOT NULL,
    proposed_value NUMERIC,
    source_label TEXT,
    source_page INTEGER,
    confidence NUMERIC,
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'APPROVED', 'CORRECTED', 'REJECTED')),
    resolved_value NUMERIC,
    resolved_by TEXT,
    resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_fin_review_case ON fin.review_items(tenant_id, case_id, status);
