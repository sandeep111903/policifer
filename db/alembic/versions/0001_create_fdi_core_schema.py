"""Create hardened fdi_platform (3 tables) and fdi_core (30 tables) schemas.

Revision ID: 0001_create_fdi_core_schema
Revises: None
Create Date: 2026-12-23

Implements all 7 DBA Panel Blockers + 6 High Findings:
- Composite tenant FKs (tenant_id, id) eliminating cross-tenant FK bypasses
- Pooled-safe FORCE ROW LEVEL SECURITY: NULLIF(current_setting('app.tenant_id', true), '')::uuid
- fdi_core.tenants revoked from fdi_app_rw + SECURITY DEFINER resolve_tenant(slug)
- Hardened WORM tables (REVOKE UPDATE/DELETE/TRUNCATE + BEFORE TRUNCATE + ENABLE ALWAYS)
- Serialized audit hash chain via pg_advisory_xact_lock + chain_seq + built-in sha256()
- Separate insert-only audit_anchors & snapshot_anchors tables (zero UPDATE on WORM)
- Corporate-only DB CHECK + 4-eyes SoD DB CHECK (checker_actor_id <> maker_actor_id)
"""

from __future__ import annotations

from alembic import op

revision = "0001_create_fdi_core_schema"
down_revision = None
branch_labels = None
depends_on = None

# All 37 FORCE-RLS-protected tenant tables in fdi_core (tenants itself is revoked from fdi_app_rw)
ACTUAL_RLS_TABLES = [
    "tenant_idp_configs",
    "storage_repository_configs",
    "ai_provider_configs",
    "canonical_fields",
    "idempotency_keys",
    "counterparties",
    "cases",
    "documents",
    "jobs",
    "job_steps",
    "pages",
    "fin_tables",
    "fin_table_rows",
    "mapping_runs",
    "financial_periods",
    "financial_states",
    "row_mappings",
    "conflict_cards",
    "validation_results",
    "case_ratios",
    "override_audit_log",
    "audit_anchors",
    "verified_snapshots",
    "snapshot_anchors",
    "dmn_models",
    "policy_packs",
    "policy_rag_chunks",
    "prompt_registry",
    "prompt_eval_runs",
    "approval_requests",
    "case_chunks",
    "section_briefs",
    "qualitative_facts",
    "webhook_subscriptions",
    "outbox_events",
    "case_missing_docs",
    "kpi_events",
]


def upgrade() -> None:
    # 0. Assert out-of-band pgvector extension exists in extensions schema
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
                RAISE EXCEPTION 'Required extension vector is not installed in extensions schema';
            END IF;
        END $$;
        """
    )

    # =========================================================================
    # SCHEMA 1: fdi_platform (3 read-only platform reference tables)
    # =========================================================================
    op.execute(
        """
        CREATE TABLE fdi_platform.seed_canonical_fields (
            field_id TEXT PRIMARY KEY,
            field_class TEXT NOT NULL
                CONSTRAINT chk_seed_field_class CHECK (field_class IN ('EXTRACTED','DERIVED','CONTEXT','CASE_INPUT')),
            statement_type TEXT,
            display_name TEXT NOT NULL,
            unit TEXT NOT NULL DEFAULT 'EUR',
            default_synonyms JSONB NOT NULL DEFAULT '{}'::jsonb,
            schema_version INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE fdi_platform.default_dmn_templates (
            template_key TEXT NOT NULL,
            version INTEGER NOT NULL,
            dmn_xml TEXT NOT NULL,
            xml_sha256 TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (template_key, version)
        );

        CREATE TABLE fdi_platform.locked_prompts (
            prompt_key TEXT NOT NULL,
            tier TEXT NOT NULL
                CONSTRAINT chk_locked_prompt_tier CHECK (tier IN ('PLATFORM_LOCKED','COUNTRY_GAAP')),
            country_code CHAR(2),
            language_code TEXT NOT NULL DEFAULT 'en',
            version INTEGER NOT NULL,
            template_text TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (prompt_key, version)
        );
        """
    )

    # Shared updated_at + row_version trigger function
    op.execute(
        """
        CREATE OR REPLACE FUNCTION fdi_core.touch_updated_at()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$;

        CREATE OR REPLACE FUNCTION fdi_core.bump_row_version()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            NEW.row_version := OLD.row_version + 1;
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$;

        CREATE OR REPLACE FUNCTION fdi_core.block_worm_mutation()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'WORM_IMMUTABILITY_VIOLATION: % on %.% is prohibited',
                TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = '55000';
        END;
        $$;
        """
    )

    # =========================================================================
    # SCHEMA 2: fdi_core — Domain A (6 Tables: tenants, IdP, storage, AI, fields, idempotency)
    # =========================================================================
    op.execute(
        """
        CREATE TABLE fdi_core.tenants (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_slug TEXT NOT NULL UNIQUE
                CONSTRAINT chk_tenant_slug_fmt CHECK (tenant_slug ~ '^[a-z0-9][a-z0-9-]{2,31}$'),
            legal_name TEXT NOT NULL,
            country_code CHAR(2) NOT NULL
                CONSTRAINT chk_tenant_country CHECK (country_code ~ '^[A-Z]{2}$'),
            default_language TEXT NOT NULL DEFAULT 'en',
            supported_languages TEXT[] NOT NULL DEFAULT ARRAY['en']::text[],
            primary_gaap TEXT NOT NULL DEFAULT 'IFRS',
            default_currency CHAR(3) NOT NULL DEFAULT 'EUR'
                CONSTRAINT chk_tenant_currency CHECK (default_currency ~ '^[A-Z]{3}$'),
            fiscal_year_convention TEXT NOT NULL DEFAULT 'CALENDAR',
            status TEXT NOT NULL DEFAULT 'ONBOARDING'
                CONSTRAINT chk_tenant_status CHECK (status IN ('ONBOARDING','ACTIVE','SUSPENDED','OFFBOARDED')),
            data_residency_mode TEXT NOT NULL DEFAULT 'SYNTHETIC_MVP'
                CONSTRAINT chk_tenant_residency CHECK (data_residency_mode IN ('SYNTHETIC_MVP','EU_VPC_ONLY','BYOC')),
            keycloak_realm TEXT NOT NULL UNIQUE,
            temporal_namespace TEXT NOT NULL UNIQUE,
            portfolio_walls_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            sod_enforced BOOLEAN NOT NULL DEFAULT TRUE,
            dek_kms_key_ref TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            activated_at TIMESTAMPTZ
        );

        CREATE TRIGGER trg_tenants_updated BEFORE UPDATE ON fdi_core.tenants
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();

        -- SECURITY DEFINER lookup function (replaces direct SELECT on fdi_core.tenants for fdi_app_rw)
        CREATE OR REPLACE FUNCTION fdi_core.resolve_tenant(p_slug TEXT)
        RETURNS TABLE (
            tenant_id UUID,
            tenant_slug TEXT,
            keycloak_realm TEXT,
            temporal_namespace TEXT,
            status TEXT,
            data_residency_mode TEXT,
            portfolio_walls_enabled BOOLEAN,
            sod_enforced BOOLEAN,
            default_language TEXT,
            supported_languages TEXT[]
        )
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = fdi_core, pg_catalog
        AS $$
            SELECT
                t.id, t.tenant_slug, t.keycloak_realm, t.temporal_namespace,
                t.status, t.data_residency_mode, t.portfolio_walls_enabled,
                t.sod_enforced, t.default_language, t.supported_languages
            FROM fdi_core.tenants t
            WHERE t.tenant_slug = p_slug;
        $$;

        CREATE TABLE fdi_core.tenant_idp_configs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            idp_protocol TEXT NOT NULL
                CONSTRAINT chk_idp_protocol CHECK (idp_protocol IN ('OIDC','SAML')),
            idp_issuer_url TEXT NOT NULL,
            client_id TEXT NOT NULL,
            client_secret_ref TEXT NOT NULL,
            role_claim_map JSONB NOT NULL DEFAULT '{}'::jsonb,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_idp_tenant_id UNIQUE (tenant_id, id)
        );
        CREATE UNIQUE INDEX uq_idp_active_per_tenant
            ON fdi_core.tenant_idp_configs (tenant_id) WHERE is_active = TRUE;

        CREATE TABLE fdi_core.storage_repository_configs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            provision_mode TEXT NOT NULL
                CONSTRAINT chk_storage_prov_mode CHECK (provision_mode IN ('AUTO_CREATE','CONNECT_EXISTING')),
            provider TEXT NOT NULL
                CONSTRAINT chk_storage_provider CHECK (provider IN ('AWS_S3','S3_COMPAT','AZURE_BLOB')),
            repository_name TEXT NOT NULL,
            region TEXT NOT NULL,
            endpoint_url TEXT,
            base_prefix TEXT NOT NULL,
            kms_key_arn TEXT,
            object_lock_mode TEXT NOT NULL DEFAULT 'GOVERNANCE'
                CONSTRAINT chk_storage_lock_mode CHECK (object_lock_mode IN ('NONE','GOVERNANCE')),
            credential_ref TEXT NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            last_verified_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_storage_tenant_id UNIQUE (tenant_id, id)
        );
        CREATE UNIQUE INDEX uq_storage_active_per_tenant
            ON fdi_core.storage_repository_configs (tenant_id) WHERE is_active = TRUE;

        CREATE TABLE fdi_core.ai_provider_configs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            endpoint_role TEXT NOT NULL
                CONSTRAINT chk_ai_endpoint_role CHECK (endpoint_role IN ('PARSER','LLM','VLM','EMBEDDING')),
            provider_type TEXT NOT NULL
                CONSTRAINT chk_ai_provider_type CHECK (provider_type IN ('MODAL_HTTPS','AWS_VPC_VLLM','BEDROCK_EU','BYOC_HTTPS')),
            endpoint_url TEXT NOT NULL,
            model_id TEXT NOT NULL,
            compute_tier TEXT,
            timeout_s INTEGER NOT NULL DEFAULT 120 CONSTRAINT chk_ai_timeout CHECK (timeout_s BETWEEN 5 AND 900),
            max_cold_start_wait_s INTEGER NOT NULL DEFAULT 180 CONSTRAINT chk_ai_cold_wait CHECK (max_cold_start_wait_s BETWEEN 10 AND 600),
            options JSONB NOT NULL DEFAULT '{}'::jsonb,
            api_key_ref TEXT NOT NULL,
            hmac_secret_ref TEXT,
            egress_check_status TEXT NOT NULL DEFAULT 'PENDING'
                CONSTRAINT chk_ai_egress_status CHECK (egress_check_status IN ('PENDING','PASSED','FAILED')),
            license_check_status TEXT NOT NULL DEFAULT 'PENDING'
                CONSTRAINT chk_ai_license_status CHECK (license_check_status IN ('PENDING','PASSED','FAILED')),
            readiness_status TEXT NOT NULL DEFAULT 'COLD'
                CONSTRAINT chk_ai_readiness CHECK (readiness_status IN ('COLD','WARMING','READY','ERROR')),
            last_warmed_at TIMESTAMPTZ,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_ai_cfg_tenant_id UNIQUE (tenant_id, id)
        );
        CREATE UNIQUE INDEX uq_ai_cfg_active_role
            ON fdi_core.ai_provider_configs (tenant_id, endpoint_role) WHERE is_active = TRUE;

        CREATE TABLE fdi_core.canonical_fields (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            field_id TEXT NOT NULL,
            field_class TEXT NOT NULL
                CONSTRAINT chk_cf_class CHECK (field_class IN ('EXTRACTED','DERIVED','CONTEXT','CASE_INPUT','CUSTOM')),
            statement_type TEXT,
            display_name TEXT NOT NULL,
            unit TEXT NOT NULL DEFAULT 'EUR',
            synonyms JSONB NOT NULL DEFAULT '{}'::jsonb,
            version INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'ACTIVE'
                CONSTRAINT chk_cf_status CHECK (status IN ('DRAFT','PENDING_APPROVAL','ACTIVE','RETIRED')),
            created_by_actor_id TEXT,
            approved_by_actor_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_cf_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_cf_tenant_field_ver UNIQUE (tenant_id, field_id, version)
        );
        CREATE UNIQUE INDEX uq_cf_active_field
            ON fdi_core.canonical_fields (tenant_id, field_id) WHERE status = 'ACTIVE';

        CREATE TABLE fdi_core.idempotency_keys (
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            principal_actor_id TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            idempotency_key UUID NOT NULL,
            request_hash TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'IN_PROGRESS'
                CONSTRAINT chk_idem_state CHECK (state IN ('IN_PROGRESS','COMPLETED')),
            response_status INTEGER,
            response_body JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (tenant_id, principal_actor_id, endpoint, idempotency_key)
        );
        CREATE INDEX idx_idempotency_expires ON fdi_core.idempotency_keys (expires_at);
        """
    )

    # =========================================================================
    # SCHEMA 2: fdi_core — Domain D Early Parents (dmn_models, policy_packs, prompt_registry)
    # Created before Domain B so cases / mapping_runs can declare composite FKs cleanly.
    # =========================================================================
    op.execute(
        """
        CREATE TABLE fdi_core.dmn_models (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            model_key TEXT NOT NULL,
            layer TEXT NOT NULL
                CONSTRAINT chk_dmn_layer CHECK (layer IN ('NEUTRAL_HEALTH','POLICY_OVERLAY')),
            version INTEGER NOT NULL DEFAULT 1,
            dmn_xml TEXT NOT NULL,
            xml_sha256 TEXT NOT NULL,
            platform_template_key TEXT,
            golden_vector_report JSONB,
            status TEXT NOT NULL DEFAULT 'DRAFT'
                CONSTRAINT chk_dmn_status CHECK (status IN ('DRAFT','PENDING_APPROVAL','ACTIVE','RETIRED')),
            row_version INTEGER NOT NULL DEFAULT 1,
            created_by_actor_id TEXT,
            approved_by_actor_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            activated_at TIMESTAMPTZ,
            CONSTRAINT uq_dmn_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_dmn_tenant_key_ver UNIQUE (tenant_id, model_key, version)
        );
        CREATE UNIQUE INDEX uq_dmn_active_key
            ON fdi_core.dmn_models (tenant_id, model_key) WHERE status = 'ACTIVE';
        CREATE TRIGGER trg_dmn_row_ver BEFORE UPDATE ON fdi_core.dmn_models
            FOR EACH ROW EXECUTE FUNCTION fdi_core.bump_row_version();

        CREATE TABLE fdi_core.policy_packs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            pack_code TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            document_language TEXT NOT NULL DEFAULT 'en',
            effective_from DATE,
            dmn_model_id UUID,
            source_document_uris JSONB NOT NULL DEFAULT '[]'::jsonb,
            status TEXT NOT NULL DEFAULT 'DRAFT'
                CONSTRAINT chk_pp_status CHECK (status IN ('DRAFT','PENDING_APPROVAL','ACTIVE','RETIRED')),
            row_version INTEGER NOT NULL DEFAULT 1,
            created_by_actor_id TEXT,
            approved_by_actor_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            activated_at TIMESTAMPTZ,
            CONSTRAINT uq_pp_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_pp_tenant_code_ver UNIQUE (tenant_id, pack_code, version),
            CONSTRAINT fk_pp_dmn FOREIGN KEY (tenant_id, dmn_model_id)
                REFERENCES fdi_core.dmn_models(tenant_id, id) ON DELETE SET NULL (dmn_model_id)
        );
        CREATE UNIQUE INDEX uq_pp_active_code
            ON fdi_core.policy_packs (tenant_id, pack_code) WHERE status = 'ACTIVE';
        CREATE TRIGGER trg_pp_row_ver BEFORE UPDATE ON fdi_core.policy_packs
            FOR EACH ROW EXECUTE FUNCTION fdi_core.bump_row_version();

        CREATE TABLE fdi_core.policy_rag_chunks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            policy_pack_id UUID NOT NULL,
            source_file_name TEXT NOT NULL,
            document_language TEXT NOT NULL DEFAULT 'en',
            section_path TEXT,
            page_no INTEGER,
            chunk_index INTEGER NOT NULL,
            body TEXT NOT NULL,
            content_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', body)) STORED,
            embedding extensions.vector(1024),
            embedding_model_version TEXT NOT NULL DEFAULT 'BAAI/bge-m3',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_prag_pack_chunk UNIQUE (tenant_id, policy_pack_id, source_file_name, chunk_index),
            CONSTRAINT fk_prag_pack FOREIGN KEY (tenant_id, policy_pack_id)
                REFERENCES fdi_core.policy_packs(tenant_id, id) ON DELETE CASCADE
        );
        CREATE INDEX idx_prag_tenant_pack ON fdi_core.policy_rag_chunks (tenant_id, policy_pack_id);
        CREATE INDEX idx_prag_tsv ON fdi_core.policy_rag_chunks USING gin (content_tsv);
        CREATE INDEX idx_prag_hnsw ON fdi_core.policy_rag_chunks
            USING hnsw (embedding extensions.vector_cosine_ops) WITH (m = 16, ef_construction = 64);

        CREATE TABLE fdi_core.prompt_registry (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            prompt_key TEXT NOT NULL,
            tier TEXT NOT NULL
                CONSTRAINT chk_pr_tier CHECK (tier IN ('COUNTRY_GAAP','TENANT_APPENDIX')),
            version INTEGER NOT NULL DEFAULT 1,
            template_text TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'DRAFT'
                CONSTRAINT chk_pr_status CHECK (status IN ('DRAFT','PENDING_APPROVAL','ACTIVE','RETIRED')),
            row_version INTEGER NOT NULL DEFAULT 1,
            created_by_actor_id TEXT,
            approved_by_actor_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_pr_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_pr_tenant_key_ver UNIQUE (tenant_id, prompt_key, version)
        );
        CREATE UNIQUE INDEX uq_pr_active_key
            ON fdi_core.prompt_registry (tenant_id, prompt_key) WHERE status = 'ACTIVE';
        CREATE TRIGGER trg_pr_row_ver BEFORE UPDATE ON fdi_core.prompt_registry
            FOR EACH ROW EXECUTE FUNCTION fdi_core.bump_row_version();

        CREATE TABLE fdi_core.prompt_eval_runs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            prompt_id UUID NOT NULL,
            golden_precision NUMERIC(5,4) CONSTRAINT chk_pe_prec CHECK (golden_precision BETWEEN 0 AND 1),
            golden_recall NUMERIC(5,4) CONSTRAINT chk_pe_rec CHECK (golden_recall BETWEEN 0 AND 1),
            redteam_passed BOOLEAN NOT NULL DEFAULT FALSE,
            report JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_pe_prompt FOREIGN KEY (tenant_id, prompt_id)
                REFERENCES fdi_core.prompt_registry(tenant_id, id) ON DELETE CASCADE
        );
        """
    )

    # =========================================================================
    # SCHEMA 2: fdi_core — Domain B (11 Tables: 6-level financial backbone & AST)
    # =========================================================================
    op.execute(
        """
        CREATE TABLE fdi_core.counterparties (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            external_ref TEXT,
            legal_name TEXT NOT NULL,
            entity_type TEXT NOT NULL DEFAULT 'CORPORATE'
                CONSTRAINT chk_counterparty_corporate_only CHECK (entity_type = 'CORPORATE'),
            registration_number TEXT,
            company_registration_date DATE,
            country_code CHAR(2) NOT NULL
                CONSTRAINT chk_cp_country CHECK (country_code ~ '^[A-Z]{2}$'),
            nace_code TEXT,
            is_cyclical_sector BOOLEAN,
            portfolio_id TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_cp_tenant_id UNIQUE (tenant_id, id)
        );
        CREATE UNIQUE INDEX uq_cp_tenant_reg_country
            ON fdi_core.counterparties (tenant_id, registration_number, country_code)
            WHERE registration_number IS NOT NULL;
        CREATE INDEX idx_cp_tenant_portfolio ON fdi_core.counterparties (tenant_id, portfolio_id);
        CREATE TRIGGER trg_cp_updated BEFORE UPDATE ON fdi_core.counterparties
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();

        CREATE TABLE fdi_core.cases (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            counterparty_id UUID NOT NULL,
            portfolio_id TEXT NOT NULL,
            external_case_ref TEXT,
            requested_periods TEXT[] NOT NULL DEFAULT '{}'::text[],
            status TEXT NOT NULL DEFAULT 'OPEN'
                CONSTRAINT chk_case_status CHECK (status IN ('OPEN','IN_REVIEW','READY_TO_FREEZE','FROZEN','ARCHIVED')),
            overlay_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            overlay_recalculated_at TIMESTAMPTZ,
            pinned_neutral_dmn_id UUID,
            pinned_policy_pack_id UUID,
            case_inputs JSONB NOT NULL DEFAULT '{}'::jsonb,
            context_overrides JSONB NOT NULL DEFAULT '{}'::jsonb,
            row_version INTEGER NOT NULL DEFAULT 1,
            created_by_actor_id TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_cases_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_cases_tenant_id_cp UNIQUE (tenant_id, id, counterparty_id),
            CONSTRAINT fk_cases_cp FOREIGN KEY (tenant_id, counterparty_id)
                REFERENCES fdi_core.counterparties(tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_cases_dmn FOREIGN KEY (tenant_id, pinned_neutral_dmn_id)
                REFERENCES fdi_core.dmn_models(tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_cases_pp FOREIGN KEY (tenant_id, pinned_policy_pack_id)
                REFERENCES fdi_core.policy_packs(tenant_id, id) ON DELETE RESTRICT
        );
        CREATE INDEX idx_cases_tenant_cp ON fdi_core.cases (tenant_id, counterparty_id);
        CREATE INDEX idx_cases_tenant_extref ON fdi_core.cases (tenant_id, external_case_ref)
            WHERE external_case_ref IS NOT NULL;
        CREATE TRIGGER trg_cases_row_ver BEFORE UPDATE ON fdi_core.cases
            FOR EACH ROW EXECUTE FUNCTION fdi_core.bump_row_version();

        CREATE TABLE fdi_core.documents (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID NOT NULL,
            counterparty_id UUID NOT NULL,
            portfolio_id TEXT NOT NULL,
            storage_config_id UUID,
            original_file_name TEXT NOT NULL,
            storage_object_key TEXT NOT NULL,
            size_bytes BIGINT NOT NULL CONSTRAINT chk_doc_size CHECK (size_bytes >= 0),
            sha256 TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            upload_status TEXT NOT NULL DEFAULT 'PENDING_UPLOAD'
                CONSTRAINT chk_doc_upload_status CHECK (upload_status IN ('PENDING_UPLOAD','UPLOADED','VERIFIED','QUARANTINED','FAILED')),
            page_count INTEGER,
            has_text_layer BOOLEAN,
            language TEXT,
            doc_category TEXT
                CONSTRAINT chk_doc_cat CHECK (doc_category IN ('CAT1_STATUTORY_ACCOUNTS','CAT2_INTERIM_FORECAST','CAT3_BANK_CASHFLOW','CAT4_TAX_REGISTRY','CAT5_RISK_COLLATERAL')),
            doc_class TEXT,
            scenario TEXT
                CONSTRAINT chk_doc_scenario CHECK (scenario IN ('ACTUAL','INTERIM','FORECAST','PRO_FORMA')),
            ingestion_source TEXT NOT NULL DEFAULT 'MANUAL_UPLOAD'
                CONSTRAINT chk_doc_source CHECK (ingestion_source IN ('MANUAL_UPLOAD','SBR_API','OPEN_BANKING','ERP_CONNECTOR')),
            source_trust_tier INTEGER CONSTRAINT chk_doc_trust_tier CHECK (source_trust_tier BETWEEN 1 AND 4),
            assurance_type TEXT
                CONSTRAINT chk_doc_assurance CHECK (assurance_type IN ('AUDITED','REVIEWED','COMPILED','UNAUDITED','INTERNAL')),
            audit_opinion TEXT,
            going_concern_flag BOOLEAN NOT NULL DEFAULT FALSE,
            integrity_status TEXT NOT NULL DEFAULT 'CLEAN'
                CONSTRAINT chk_doc_integrity CHECK (integrity_status IN ('CLEAN','INJECTION_FLAGGED','QUARANTINED')),
            country_code CHAR(2),
            gaap TEXT,
            currency CHAR(3) NOT NULL DEFAULT 'EUR'
                CONSTRAINT chk_doc_currency CHECK (currency ~ '^[A-Z]{3}$'),
            scale NUMERIC(20,6) NOT NULL DEFAULT 1 CONSTRAINT chk_doc_scale CHECK (scale > 0),
            consolidated BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_docs_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_docs_case_cp FOREIGN KEY (tenant_id, case_id, counterparty_id)
                REFERENCES fdi_core.cases(tenant_id, id, counterparty_id) ON DELETE RESTRICT,
            CONSTRAINT fk_docs_storage FOREIGN KEY (tenant_id, storage_config_id)
                REFERENCES fdi_core.storage_repository_configs(tenant_id, id) ON DELETE SET NULL (storage_config_id)
        );
        CREATE UNIQUE INDEX uq_docs_case_sha_nonfailed
            ON fdi_core.documents (tenant_id, case_id, sha256) WHERE upload_status <> 'FAILED';
        CREATE INDEX idx_docs_tenant_case ON fdi_core.documents (tenant_id, case_id);
        CREATE TRIGGER trg_docs_updated BEFORE UPDATE ON fdi_core.documents
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();

        CREATE TABLE fdi_core.jobs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            job_type TEXT NOT NULL
                CONSTRAINT chk_job_type CHECK (job_type IN ('CASE_DOCUMENT','POLICY_RAG','OVERLAY_RECALC','WARMUP','EXIT_EXPORT')),
            case_id UUID,
            document_id UUID,
            temporal_workflow_id TEXT NOT NULL,
            temporal_run_id TEXT,
            correlation_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'QUEUED'
                CONSTRAINT chk_job_status CHECK (status IN ('QUEUED','WARMING_UP','PARSING','EXTRACTING','MAPPING','VALIDATING','NARRATIVE','COMPLETED','NEEDS_REVIEW','FAILED','CANCELLED')),
            current_step TEXT NOT NULL DEFAULT 'queued',
            progress_pct INTEGER NOT NULL DEFAULT 0 CONSTRAINT chk_job_progress CHECK (progress_pct BETWEEN 0 AND 100),
            heartbeat_at TIMESTAMPTZ,
            error_code TEXT,
            error_summary TEXT,
            created_by_actor_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_jobs_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_jobs_case FOREIGN KEY (tenant_id, case_id)
                REFERENCES fdi_core.cases(tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_jobs_doc FOREIGN KEY (tenant_id, document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE SET NULL (document_id)
        );
        CREATE INDEX idx_jobs_tenant_case ON fdi_core.jobs (tenant_id, case_id);
        CREATE INDEX idx_jobs_tenant_status ON fdi_core.jobs (tenant_id, status);
        CREATE TRIGGER trg_jobs_updated BEFORE UPDATE ON fdi_core.jobs
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();

        CREATE TABLE fdi_core.job_steps (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            job_id UUID NOT NULL,
            step_seq INTEGER NOT NULL,
            step_name TEXT NOT NULL,
            status TEXT NOT NULL,
            duration_ms INTEGER,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CONSTRAINT uq_job_steps_seq UNIQUE (tenant_id, job_id, step_seq),
            CONSTRAINT fk_job_steps_job FOREIGN KEY (tenant_id, job_id)
                REFERENCES fdi_core.jobs(tenant_id, id) ON DELETE CASCADE
        );

        CREATE TABLE fdi_core.pages (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            page_no INTEGER NOT NULL,
            page_type TEXT NOT NULL DEFAULT 'OTHER'
                CONSTRAINT chk_page_type CHECK (page_type IN ('BALANCE_SHEET','INCOME_STATEMENT','CASH_FLOW','NOTES','AUDITOR_REPORT','DIRECTORS_REPORT','NARRATIVE','OTHER')),
            classifier_method TEXT NOT NULL DEFAULT 'HEURISTIC'
                CONSTRAINT chk_page_method CHECK (classifier_method IN ('HEURISTIC','LLM','MANUAL')),
            confidence NUMERIC(5,4) NOT NULL DEFAULT 1.0 CONSTRAINT chk_page_conf CHECK (confidence BETWEEN 0 AND 1),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_pages_doc_no UNIQUE (tenant_id, document_id, page_no),
            CONSTRAINT fk_pages_doc FOREIGN KEY (tenant_id, document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE CASCADE
        );

        CREATE TABLE fdi_core.fin_tables (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            table_ref TEXT NOT NULL,
            statement_type TEXT NOT NULL
                CONSTRAINT chk_ft_stmt_type CHECK (statement_type IN ('BALANCE_SHEET','INCOME_STATEMENT','CASH_FLOW','NOTES_TABLE','OTHER')),
            pages INTEGER[] NOT NULL,
            scale NUMERIC(20,6) NOT NULL DEFAULT 1000 CONSTRAINT chk_ft_scale CHECK (scale > 0),
            currency CHAR(3) NOT NULL DEFAULT 'EUR',
            periods TEXT[] NOT NULL DEFAULT '{}'::text[],
            is_continued BOOLEAN NOT NULL DEFAULT FALSE,
            raw_json JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_ft_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_ft_doc_ref UNIQUE (tenant_id, document_id, table_ref),
            CONSTRAINT fk_ft_doc FOREIGN KEY (tenant_id, document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE CASCADE
        );

        CREATE TABLE fdi_core.fin_table_rows (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            table_id UUID NOT NULL,
            row_ref TEXT NOT NULL,
            label_orig TEXT NOT NULL,
            label_norm TEXT NOT NULL,
            is_subtotal BOOLEAN NOT NULL DEFAULT FALSE,
            note_ref TEXT,
            values JSONB NOT NULL DEFAULT '{}'::jsonb,
            bbox JSONB,
            cell_bboxes JSONB,
            confidence NUMERIC(5,4) DEFAULT 1.0 CONSTRAINT chk_ftr_conf CHECK (confidence BETWEEN 0 AND 1),
            crosscheck_ok BOOLEAN NOT NULL DEFAULT TRUE,
            injection_flags JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_ftr_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_ftr_table_ref UNIQUE (tenant_id, table_id, row_ref),
            CONSTRAINT fk_ftr_table FOREIGN KEY (tenant_id, table_id)
                REFERENCES fdi_core.fin_tables(tenant_id, id) ON DELETE CASCADE
        );
        CREATE INDEX idx_ftr_tenant_table ON fdi_core.fin_table_rows (tenant_id, table_id);

        CREATE TABLE fdi_core.mapping_runs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            table_id UUID NOT NULL,
            input_hash TEXT NOT NULL,
            prompt_id UUID,
            prompt_sha256 TEXT NOT NULL,
            model_id TEXT NOT NULL,
            synonym_version TEXT,
            validated_output JSONB,
            redacted_trace_ref TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_mr_table FOREIGN KEY (tenant_id, table_id)
                REFERENCES fdi_core.fin_tables(tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_mr_prompt FOREIGN KEY (tenant_id, prompt_id)
                REFERENCES fdi_core.prompt_registry(tenant_id, id) ON DELETE SET NULL (prompt_id)
        );

        CREATE TABLE fdi_core.financial_periods (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID NOT NULL,
            period_label TEXT NOT NULL,
            period_start DATE,
            period_end DATE NOT NULL,
            period_days INTEGER,
            scenario TEXT NOT NULL
                CONSTRAINT chk_fp_scenario CHECK (scenario IN ('ACTUAL','INTERIM','FORECAST','PRO_FORMA')),
            accounting_basis TEXT NOT NULL DEFAULT 'CONSOLIDATED'
                CONSTRAINT chk_fp_basis CHECK (accounting_basis IN ('CONSOLIDATED','STANDALONE')),
            currency CHAR(3) NOT NULL DEFAULT 'EUR',
            source_priority_rank INTEGER,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_fp_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_fp_tenant_case_id UNIQUE (tenant_id, case_id, id),
            CONSTRAINT uq_fp_case_label_scen UNIQUE (tenant_id, case_id, period_label, scenario, accounting_basis),
            CONSTRAINT fk_fp_case FOREIGN KEY (tenant_id, case_id)
                REFERENCES fdi_core.cases(tenant_id, id) ON DELETE RESTRICT
        );
        CREATE TRIGGER trg_fp_updated BEFORE UPDATE ON fdi_core.financial_periods
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();
        """
    )

    # =========================================================================
    # SCHEMA 2: fdi_core — Domain C (WORM Snapshots/Audit + Financial States + Checks/Ratios)
    # =========================================================================
    op.execute(
        """
        CREATE TABLE fdi_core.verified_snapshots (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            counterparty_id UUID NOT NULL,
            case_id UUID NOT NULL,
            portfolio_id TEXT NOT NULL,
            snapshot_version INTEGER NOT NULL,
            pinned_case_row_version INTEGER NOT NULL,
            periods_covered TEXT[] NOT NULL,
            neutral_dmn_sha256 TEXT NOT NULL,
            policy_pack_id UUID,
            payload_enc BYTEA NOT NULL,
            payload_sha256 TEXT NOT NULL,
            signoff_note TEXT,
            sealed_by_actor_id TEXT NOT NULL,
            sealed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            retention_until DATE NOT NULL,
            CONSTRAINT uq_vs_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_vs_cp_ver UNIQUE (tenant_id, counterparty_id, snapshot_version),
            CONSTRAINT fk_vs_case_cp FOREIGN KEY (tenant_id, case_id, counterparty_id)
                REFERENCES fdi_core.cases(tenant_id, id, counterparty_id) ON DELETE RESTRICT,
            CONSTRAINT fk_vs_pp FOREIGN KEY (tenant_id, policy_pack_id)
                REFERENCES fdi_core.policy_packs(tenant_id, id) ON DELETE RESTRICT
        );
        CREATE TRIGGER trg_vs_worm_row BEFORE UPDATE OR DELETE ON fdi_core.verified_snapshots
            FOR EACH ROW EXECUTE FUNCTION fdi_core.block_worm_mutation();
        CREATE TRIGGER trg_vs_worm_trunc BEFORE TRUNCATE ON fdi_core.verified_snapshots
            FOR EACH STATEMENT EXECUTE FUNCTION fdi_core.block_worm_mutation();
        ALTER TABLE fdi_core.verified_snapshots ENABLE ALWAYS TRIGGER trg_vs_worm_row;
        ALTER TABLE fdi_core.verified_snapshots ENABLE ALWAYS TRIGGER trg_vs_worm_trunc;

        CREATE TABLE fdi_core.snapshot_anchors (
            snapshot_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            s3_anchor_uri TEXT NOT NULL,
            anchored_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CONSTRAINT fk_sa_snapshot FOREIGN KEY (tenant_id, snapshot_id)
                REFERENCES fdi_core.verified_snapshots(tenant_id, id) ON DELETE RESTRICT
        );
        CREATE TRIGGER trg_sa_worm_row BEFORE UPDATE OR DELETE ON fdi_core.snapshot_anchors
            FOR EACH ROW EXECUTE FUNCTION fdi_core.block_worm_mutation();
        CREATE TRIGGER trg_sa_worm_trunc BEFORE TRUNCATE ON fdi_core.snapshot_anchors
            FOR EACH STATEMENT EXECUTE FUNCTION fdi_core.block_worm_mutation();
        ALTER TABLE fdi_core.snapshot_anchors ENABLE ALWAYS TRIGGER trg_sa_worm_row;
        ALTER TABLE fdi_core.snapshot_anchors ENABLE ALWAYS TRIGGER trg_sa_worm_trunc;

        CREATE TABLE fdi_core.approval_requests (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID,
            portfolio_id TEXT,
            temporal_workflow_id TEXT NOT NULL,
            request_type TEXT NOT NULL
                CONSTRAINT chk_ar_type CHECK (request_type IN (
                    'DMN_NEUTRAL_EDIT','POLICY_PACK_PROMOTE','PROMPT_PROMOTE','SYNONYM_PROMOTE',
                    'CONFIG_CHANGE','MATERIAL_OVERRIDE','TIER1_WAIVER','EXIT_EXPORT','DESTRUCTIVE_ADMIN'
                )),
            required_checker_role TEXT NOT NULL
                CONSTRAINT chk_ar_checker_role CHECK (required_checker_role IN ('CREDIT_RISK_OFFICER','FINANCIAL_SPECIALIST')),
            target_entity_type TEXT NOT NULL,
            target_entity_id UUID NOT NULL,
            diff_summary JSONB NOT NULL,
            maker_actor_id TEXT NOT NULL,
            maker_role TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING'
                CONSTRAINT chk_ar_status CHECK (status IN ('PENDING','APPROVED','REJECTED','CANCELLED','EXPIRED')),
            checker_actor_id TEXT,
            checker_role TEXT,
            decision_rationale TEXT,
            activated_version INTEGER,
            expires_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            decided_at TIMESTAMPTZ,
            CONSTRAINT uq_ar_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT chk_approval_sod CHECK (checker_actor_id IS NULL OR checker_actor_id <> maker_actor_id),
            CONSTRAINT fk_ar_case FOREIGN KEY (tenant_id, case_id)
                REFERENCES fdi_core.cases(tenant_id, id) ON DELETE RESTRICT
        );
        CREATE INDEX idx_ar_tenant_status ON fdi_core.approval_requests (tenant_id, status, required_checker_role);

        CREATE TABLE fdi_core.financial_states (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID NOT NULL,
            period_id UUID NOT NULL,
            field_id TEXT NOT NULL,
            value NUMERIC(20,6),
            unit TEXT NOT NULL DEFAULT 'EUR',
            currency CHAR(3) NOT NULL DEFAULT 'EUR',
            status TEXT NOT NULL DEFAULT 'POPULATED'
                CONSTRAINT chk_fs_status CHECK (status IN ('POPULATED','MISSING','CONFLICT','OVERRIDDEN')),
            field_type TEXT NOT NULL DEFAULT 'EXTRACTED'
                CONSTRAINT chk_fs_field_type CHECK (field_type IN ('EXTRACTED','DERIVED','MANUAL','CARRIED_OVER')),
            provenance_type TEXT NOT NULL DEFAULT 'DOCUMENT'
                CONSTRAINT chk_fs_prov_type CHECK (provenance_type IN ('DOCUMENT','CARRIED_SNAPSHOT','DMN_DERIVED','SPECIALIST_OVERRIDE')),
            carried_from_snapshot_id UUID,
            source_document_id UUID,
            source_page INTEGER,
            bbox JSONB,
            confidence NUMERIC(5,4) CONSTRAINT chk_fs_conf CHECK (confidence BETWEEN 0 AND 1),
            method TEXT,
            is_override_locked BOOLEAN NOT NULL DEFAULT FALSE,
            override_lock_tier TEXT NOT NULL DEFAULT 'NONE'
                CONSTRAINT chk_fs_lock_tier CHECK (override_lock_tier IN ('NONE','SPECIALIST','PEER_DUAL_CONTROL')),
            pending_approval_id UUID,
            conflict_state TEXT NOT NULL DEFAULT 'NONE'
                CONSTRAINT chk_fs_conflict CHECK (conflict_state IN ('NONE','OPEN','RESOLVED')),
            failed_checks TEXT[] NOT NULL DEFAULT '{}'::text[],
            narrative TEXT,
            row_version INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_fs_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_fs_case_period_field UNIQUE (tenant_id, case_id, period_id, field_id),
            CONSTRAINT fk_fs_period FOREIGN KEY (tenant_id, case_id, period_id)
                REFERENCES fdi_core.financial_periods(tenant_id, case_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_fs_snapshot FOREIGN KEY (tenant_id, carried_from_snapshot_id)
                REFERENCES fdi_core.verified_snapshots(tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_fs_doc FOREIGN KEY (tenant_id, source_document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE SET NULL (source_document_id),
            CONSTRAINT fk_fs_approval FOREIGN KEY (tenant_id, pending_approval_id)
                REFERENCES fdi_core.approval_requests(tenant_id, id) ON DELETE SET NULL (pending_approval_id)
        );
        CREATE INDEX idx_fs_tenant_case_period ON fdi_core.financial_states (tenant_id, case_id, period_id);
        CREATE TRIGGER trg_fs_row_ver BEFORE UPDATE ON fdi_core.financial_states
            FOR EACH ROW EXECUTE FUNCTION fdi_core.bump_row_version();

        CREATE TABLE fdi_core.row_mappings (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            financial_state_id UUID NOT NULL,
            table_row_id UUID,
            action TEXT NOT NULL
                CONSTRAINT chk_rm_action CHECK (action IN ('MAP','SPLIT','COMBINE','EXCLUDE','UNMAPPED_RESIDUAL')),
            weight_pct NUMERIC(7,4) NOT NULL DEFAULT 100.0
                CONSTRAINT chk_rm_weight CHECK (weight_pct > 0 AND weight_pct <= 100),
            contributed_value NUMERIC(20,6),
            is_manual_remap BOOLEAN NOT NULL DEFAULT FALSE,
            mapped_by_actor_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_rm_fs FOREIGN KEY (tenant_id, financial_state_id)
                REFERENCES fdi_core.financial_states(tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_rm_row FOREIGN KEY (tenant_id, table_row_id)
                REFERENCES fdi_core.fin_table_rows(tenant_id, id) ON DELETE SET NULL (table_row_id)
        );
        CREATE INDEX idx_rm_tenant_fs ON fdi_core.row_mappings (tenant_id, financial_state_id);

        CREATE TABLE fdi_core.conflict_cards (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID NOT NULL,
            period_id UUID NOT NULL,
            field_id TEXT NOT NULL,
            candidates JSONB NOT NULL,
            recommended_candidate_idx INTEGER,
            status TEXT NOT NULL DEFAULT 'OPEN'
                CONSTRAINT chk_cc_status CHECK (status IN ('OPEN','RESOLVED')),
            chosen_candidate_idx INTEGER,
            resolution_rationale TEXT,
            resolved_by_actor_id TEXT,
            resolved_at TIMESTAMPTZ,
            row_version INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_cc_period FOREIGN KEY (tenant_id, case_id, period_id)
                REFERENCES fdi_core.financial_periods(tenant_id, case_id, id) ON DELETE RESTRICT
        );
        CREATE UNIQUE INDEX uq_cc_open_cell
            ON fdi_core.conflict_cards (tenant_id, case_id, period_id, field_id) WHERE status = 'OPEN';
        CREATE TRIGGER trg_cc_row_ver BEFORE UPDATE ON fdi_core.conflict_cards
            FOR EACH ROW EXECUTE FUNCTION fdi_core.bump_row_version();

        CREATE TABLE fdi_core.validation_results (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID NOT NULL,
            period_id UUID NOT NULL,
            check_id TEXT NOT NULL,
            exception_tier TEXT NOT NULL
                CONSTRAINT chk_vr_tier CHECK (exception_tier IN ('TIER1_BLOCKER','TIER2_WARNING','TIER3_INFO')),
            status TEXT NOT NULL
                CONSTRAINT chk_vr_status CHECK (status IN ('PASSED','FAILED','WARNING','SKIPPED','PENDING_WAIVER','WAIVED')),
            expected NUMERIC(20,6),
            actual NUMERIC(20,6),
            residual NUMERIC(20,6),
            tolerance NUMERIC(20,6),
            affected_fields TEXT[] NOT NULL DEFAULT '{}'::text[],
            details JSONB NOT NULL DEFAULT '{}'::jsonb,
            waiver_document_id UUID,
            waived_by_actor_id TEXT,
            waiver_rationale TEXT,
            waived_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_vr_cell_check UNIQUE (tenant_id, case_id, period_id, check_id),
            CONSTRAINT fk_vr_period FOREIGN KEY (tenant_id, case_id, period_id)
                REFERENCES fdi_core.financial_periods(tenant_id, case_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_vr_waiver_doc FOREIGN KEY (tenant_id, waiver_document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE SET NULL (waiver_document_id)
        );
        CREATE TRIGGER trg_vr_updated BEFORE UPDATE ON fdi_core.validation_results
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();

        CREATE TABLE fdi_core.case_ratios (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID NOT NULL,
            period_id UUID NOT NULL,
            ratio_id TEXT NOT NULL,
            layer TEXT NOT NULL
                CONSTRAINT chk_cr_layer CHECK (layer IN ('NEUTRAL_HEALTH','POLICY_OVERLAY')),
            dmn_model_id UUID NOT NULL,
            dmn_xml_sha256 TEXT NOT NULL,
            value NUMERIC(20,6),
            unit TEXT NOT NULL DEFAULT 'x',
            status TEXT NOT NULL
                CONSTRAINT chk_cr_status CHECK (status IN (
                    'OK','INSUFFICIENT_DATA','DIV_BY_ZERO','NEGATIVE_OR_ZERO_EBITDA',
                    'NET_CASH','NEGATIVE_EBIT','NEGATIVE_EQUITY','INPUT_CHECK_FAILED',
                    'POLICY_UNDEFINED','EXEMPT','NOT_APPLICABLE'
                )),
            threshold_verdict TEXT NOT NULL DEFAULT 'NONE'
                CONSTRAINT chk_cr_verdict CHECK (threshold_verdict IN ('NONE','PASS','ADVISORY','BREACH','EXEMPT')),
            uwc_clause TEXT,
            input_trace JSONB NOT NULL DEFAULT '{}'::jsonb,
            narrative TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_cr_cell_layer UNIQUE (tenant_id, case_id, period_id, ratio_id, layer),
            CONSTRAINT fk_cr_period FOREIGN KEY (tenant_id, case_id, period_id)
                REFERENCES fdi_core.financial_periods(tenant_id, case_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_cr_dmn FOREIGN KEY (tenant_id, dmn_model_id)
                REFERENCES fdi_core.dmn_models(tenant_id, id) ON DELETE RESTRICT
        );
        CREATE TRIGGER trg_cr_updated BEFORE UPDATE ON fdi_core.case_ratios
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();

        -- Hardened WORM Audit Log with serialized hash chain (DBA Blocker #4 & #5)
        CREATE TABLE fdi_core.override_audit_log (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            chain_seq BIGINT NOT NULL,
            case_id UUID,
            entity_type TEXT NOT NULL,
            entity_id UUID,
            who_actor_id TEXT NOT NULL,
            who_role TEXT NOT NULL,
            what_old_value_enc BYTEA,
            what_new_value_enc BYTEA,
            why_rationale TEXT NOT NULL,
            where_provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
            when_utc TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            materiality_flag BOOLEAN NOT NULL DEFAULT FALSE,
            dual_control_approver_actor_id TEXT,
            hash_alg TEXT NOT NULL DEFAULT 'SHA-256',
            prev_hash TEXT NOT NULL,
            entry_hash TEXT NOT NULL,
            retention_until DATE NOT NULL DEFAULT (CURRENT_DATE + INTERVAL '7 years')::date,
            CONSTRAINT uq_audit_tenant_seq UNIQUE (tenant_id, chain_seq),
            CONSTRAINT uq_audit_tenant_prev UNIQUE (tenant_id, prev_hash),
            CONSTRAINT fk_audit_case FOREIGN KEY (tenant_id, case_id)
                REFERENCES fdi_core.cases(tenant_id, id) ON DELETE RESTRICT
        );
        CREATE INDEX idx_audit_tenant_case ON fdi_core.override_audit_log (tenant_id, case_id, chain_seq);

        CREATE OR REPLACE FUNCTION fdi_core.compute_audit_chain()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        DECLARE
            v_prev_seq BIGINT;
            v_prev_hash TEXT;
            v_payload TEXT;
        BEGIN
            -- Serialize writers per tenant so the hash chain can never fork
            PERFORM pg_advisory_xact_lock(hashtextextended('audit:' || NEW.tenant_id::text, 0));

            SELECT chain_seq, entry_hash
            INTO v_prev_seq, v_prev_hash
            FROM fdi_core.override_audit_log
            WHERE tenant_id = NEW.tenant_id
            ORDER BY chain_seq DESC
            LIMIT 1;

            IF v_prev_seq IS NULL THEN
                NEW.chain_seq := 1;
                NEW.prev_hash := 'GENESIS:' || NEW.tenant_id::text;
            ELSE
                NEW.chain_seq := v_prev_seq + 1;
                NEW.prev_hash := v_prev_hash;
            END IF;

            NEW.when_utc := clock_timestamp();
            NEW.hash_alg := 'SHA-256';
            v_payload := concat_ws('|',
                NEW.tenant_id::text,
                NEW.chain_seq::text,
                coalesce(NEW.case_id::text, ''),
                NEW.entity_type,
                coalesce(NEW.entity_id::text, ''),
                NEW.who_actor_id,
                NEW.who_role,
                coalesce(encode(NEW.what_old_value_enc, 'hex'), ''),
                coalesce(encode(NEW.what_new_value_enc, 'hex'), ''),
                NEW.why_rationale,
                NEW.where_provenance::text,
                to_char(NEW.when_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                NEW.prev_hash
            );
            NEW.entry_hash := encode(sha256(convert_to(v_payload, 'UTF8')), 'hex');
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER trg_audit_chain BEFORE INSERT ON fdi_core.override_audit_log
            FOR EACH ROW EXECUTE FUNCTION fdi_core.compute_audit_chain();
        CREATE TRIGGER trg_audit_worm_row BEFORE UPDATE OR DELETE ON fdi_core.override_audit_log
            FOR EACH ROW EXECUTE FUNCTION fdi_core.block_worm_mutation();
        CREATE TRIGGER trg_audit_worm_trunc BEFORE TRUNCATE ON fdi_core.override_audit_log
            FOR EACH STATEMENT EXECUTE FUNCTION fdi_core.block_worm_mutation();
        ALTER TABLE fdi_core.override_audit_log ENABLE ALWAYS TRIGGER trg_audit_chain;
        ALTER TABLE fdi_core.override_audit_log ENABLE ALWAYS TRIGGER trg_audit_worm_row;
        ALTER TABLE fdi_core.override_audit_log ENABLE ALWAYS TRIGGER trg_audit_worm_trunc;

        CREATE TABLE fdi_core.audit_anchors (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            upto_chain_seq BIGINT NOT NULL,
            head_hash TEXT NOT NULL,
            s3_anchor_uri TEXT NOT NULL,
            anchored_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CONSTRAINT uq_aa_tenant_seq UNIQUE (tenant_id, upto_chain_seq)
        );
        CREATE TRIGGER trg_aa_worm_row BEFORE UPDATE OR DELETE ON fdi_core.audit_anchors
            FOR EACH ROW EXECUTE FUNCTION fdi_core.block_worm_mutation();
        CREATE TRIGGER trg_aa_worm_trunc BEFORE TRUNCATE ON fdi_core.audit_anchors
            FOR EACH STATEMENT EXECUTE FUNCTION fdi_core.block_worm_mutation();
        ALTER TABLE fdi_core.audit_anchors ENABLE ALWAYS TRIGGER trg_aa_worm_row;
        ALTER TABLE fdi_core.audit_anchors ENABLE ALWAYS TRIGGER trg_aa_worm_trunc;
        """
    )

    # =========================================================================
    # SCHEMA 2: fdi_core — Domain E (7 Tables: Narrative RAG, Webhooks, Outbox, Missing Docs, KPIs)
    # =========================================================================
    op.execute(
        """
        CREATE TABLE fdi_core.case_chunks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID NOT NULL,
            document_id UUID NOT NULL,
            period_label TEXT,
            section_type TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            linked_fields TEXT[] NOT NULL DEFAULT '{}'::text[],
            page_start INTEGER NOT NULL,
            page_end INTEGER NOT NULL,
            bboxes JSONB,
            language TEXT NOT NULL DEFAULT 'en',
            header TEXT,
            body TEXT NOT NULL,
            content_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', body)) STORED,
            embedding extensions.vector(1024),
            embedding_model_version TEXT NOT NULL DEFAULT 'BAAI/bge-m3',
            embedding_status TEXT NOT NULL DEFAULT 'PENDING'
                CONSTRAINT chk_cc_emb_status CHECK (embedding_status IN ('PENDING','READY','FAILED')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_case_chunks_doc_idx UNIQUE (tenant_id, document_id, chunk_index),
            CONSTRAINT fk_cc_case FOREIGN KEY (tenant_id, case_id)
                REFERENCES fdi_core.cases(tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_cc_doc FOREIGN KEY (tenant_id, document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE CASCADE
        );
        -- Exact KNN filtered by (tenant_id, case_id) avoids HNSW recall collapse under RLS
        CREATE INDEX idx_case_chunks_tenant_case ON fdi_core.case_chunks (tenant_id, case_id);
        CREATE INDEX idx_case_chunks_tsv ON fdi_core.case_chunks USING gin (content_tsv);

        CREATE TABLE fdi_core.section_briefs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            section_type TEXT NOT NULL,
            summary TEXT NOT NULL,
            key_statements JSONB NOT NULL DEFAULT '[]'::jsonb,
            risks JSONB NOT NULL DEFAULT '[]'::jsonb,
            model_id TEXT,
            prompt_sha256 TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_sb_doc_section UNIQUE (tenant_id, document_id, section_type),
            CONSTRAINT fk_sb_doc FOREIGN KEY (tenant_id, document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE CASCADE
        );

        CREATE TABLE fdi_core.qualitative_facts (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            fact_id TEXT NOT NULL,
            value JSONB NOT NULL,
            quote TEXT,
            source_page INTEGER,
            confidence NUMERIC(5,4) NOT NULL DEFAULT 1.0 CONSTRAINT chk_qf_conf CHECK (confidence BETWEEN 0 AND 1),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_qf_doc FOREIGN KEY (tenant_id, document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE CASCADE
        );

        CREATE TABLE fdi_core.webhook_subscriptions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            target_url TEXT NOT NULL,
            event_types TEXT[] NOT NULL,
            active_secret_ref TEXT NOT NULL,
            previous_secret_ref TEXT,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE TRIGGER trg_ws_updated BEFORE UPDATE ON fdi_core.webhook_subscriptions
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();

        CREATE TABLE fdi_core.outbox_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            seq BIGINT GENERATED ALWAYS AS IDENTITY,
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            subject_id TEXT,
            subject_seq BIGINT,
            event_type TEXT NOT NULL,
            correlation_id TEXT NOT NULL,
            cloudevent_json JSONB NOT NULL,
            delivery_status TEXT NOT NULL DEFAULT 'PENDING'
                CONSTRAINT chk_oe_status CHECK (delivery_status IN ('PENDING','DELIVERED','DEAD_LETTER')),
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            delivered_at TIMESTAMPTZ
        );
        CREATE INDEX idx_outbox_pending
            ON fdi_core.outbox_events (delivery_status, created_at) WHERE delivery_status = 'PENDING';

        CREATE TABLE fdi_core.case_missing_docs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID NOT NULL,
            period_label TEXT,
            required_doc_category TEXT NOT NULL,
            reason TEXT,
            status TEXT NOT NULL DEFAULT 'MISSING'
                CONSTRAINT chk_cmd_status CHECK (status IN ('MISSING','REQUESTED','RECEIVED','WAIVED')),
            requested_at TIMESTAMPTZ,
            resolved_document_id UUID,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_cmd_case FOREIGN KEY (tenant_id, case_id)
                REFERENCES fdi_core.cases(tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_cmd_doc FOREIGN KEY (tenant_id, resolved_document_id)
                REFERENCES fdi_core.documents(tenant_id, id) ON DELETE SET NULL (resolved_document_id)
        );
        CREATE TRIGGER trg_cmd_updated BEFORE UPDATE ON fdi_core.case_missing_docs
            FOR EACH ROW EXECUTE FUNCTION fdi_core.touch_updated_at();

        CREATE TABLE fdi_core.kpi_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES fdi_core.tenants(id) ON DELETE RESTRICT,
            case_id UUID,
            metric_name TEXT NOT NULL,
            metric_value NUMERIC(20,6) NOT NULL,
            dimensions JSONB NOT NULL DEFAULT '{}'::jsonb,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CONSTRAINT fk_kpi_case FOREIGN KEY (tenant_id, case_id)
                REFERENCES fdi_core.cases(tenant_id, id) ON DELETE SET NULL (case_id)
        );
        CREATE INDEX idx_kpi_recorded_brin ON fdi_core.kpi_events USING brin (recorded_at);
        """
    )

    # =========================================================================
    # FORCE ROW LEVEL SECURITY + STRICT ROLE GRANTS (DBA Blockers #2, #3, #4)
    # =========================================================================
    # 1. Platform tables: read-only for app_rw, onboarding, backup
    op.execute(
        """
        GRANT SELECT ON ALL TABLES IN SCHEMA fdi_platform TO fdi_app_rw, fdi_onboarding, fdi_backup;
        REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA fdi_platform FROM fdi_app_rw, fdi_onboarding;
        """
    )

    # 2. fdi_core.tenants: REVOKE ALL from fdi_app_rw; grant only resolve_tenant(slug)
    op.execute(
        """
        REVOKE ALL ON fdi_core.tenants FROM PUBLIC, fdi_app_rw, fdi_maintenance;
        GRANT SELECT, INSERT, UPDATE ON fdi_core.tenants TO fdi_onboarding;
        GRANT SELECT ON fdi_core.tenants TO fdi_backup;
        REVOKE ALL ON FUNCTION fdi_core.resolve_tenant(TEXT) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION fdi_core.resolve_tenant(TEXT) TO fdi_app_rw, fdi_onboarding, fdi_maintenance;
        """
    )

    # 3. Enable & FORCE RLS on all 37 tenant tables in fdi_core (pooled-safe NULLIF expression!)
    worm_tables = {"override_audit_log", "audit_anchors", "verified_snapshots", "snapshot_anchors"}
    for tbl in ACTUAL_RLS_TABLES:
        op.execute(f"ALTER TABLE fdi_core.{tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE fdi_core.{tbl} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY p_tenant_{tbl} ON fdi_core.{tbl}
                FOR ALL TO fdi_app_rw, fdi_onboarding
                USING (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid))
                WITH CHECK (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid));
            """
        )
        if tbl in worm_tables:
            # WORM tables: strictly INSERT + SELECT only for app_rw/onboarding (NO UPDATE/DELETE/TRUNCATE)
            op.execute(
                f"""
                REVOKE ALL ON fdi_core.{tbl} FROM PUBLIC, fdi_app_rw, fdi_onboarding;
                GRANT SELECT, INSERT ON fdi_core.{tbl} TO fdi_app_rw, fdi_onboarding;
                GRANT SELECT ON fdi_core.{tbl} TO fdi_backup;
                """
            )
        else:
            op.execute(
                f"""
                REVOKE ALL ON fdi_core.{tbl} FROM PUBLIC, fdi_app_rw, fdi_onboarding;
                GRANT SELECT, INSERT, UPDATE, DELETE ON fdi_core.{tbl} TO fdi_app_rw, fdi_onboarding;
                GRANT SELECT ON fdi_core.{tbl} TO fdi_backup;
                """
            )

    # 4. Narrow cross-tenant policies for fdi_maintenance (outbox relay & expired idempotency purge only)
    op.execute(
        """
        GRANT SELECT, UPDATE ON fdi_core.outbox_events TO fdi_maintenance;
        CREATE POLICY p_maint_outbox ON fdi_core.outbox_events
            FOR ALL TO fdi_maintenance USING (TRUE) WITH CHECK (TRUE);

        GRANT SELECT, DELETE ON fdi_core.idempotency_keys TO fdi_maintenance;
        CREATE POLICY p_maint_idempotency ON fdi_core.idempotency_keys
            FOR ALL TO fdi_maintenance USING (expires_at < now());
        """
    )

    # 5. Seed initial platform locked safety prompt & baseline neutral template placeholder
    op.execute(
        """
        INSERT INTO fdi_platform.locked_prompts (prompt_key, tier, country_code, language_code, version, template_text, sha256)
        VALUES (
            'platform_safety_header',
            'PLATFORM_LOCKED',
            NULL,
            'en',
            1,
            'STRICT GUARDRAIL: Output canonical row IDs only. Never invent, alter, or compute financial numbers. Never output credit ratings or approve/decline verdicts.',
            encode(sha256(convert_to('STRICT GUARDRAIL: Output canonical row IDs only. Never invent, alter, or compute financial numbers. Never output credit ratings or approve/decline verdicts.', 'UTF8')), 'hex')
        );
        """
    )


def downgrade() -> None:
    for tbl in reversed(ACTUAL_RLS_TABLES):
        op.execute(f"DROP TABLE IF EXISTS fdi_core.{tbl} CASCADE;")
    op.execute("DROP FUNCTION IF EXISTS fdi_core.resolve_tenant(TEXT);")
    op.execute("DROP TABLE IF EXISTS fdi_core.tenants CASCADE;")
    op.execute("DROP FUNCTION IF EXISTS fdi_core.compute_audit_chain();")
    op.execute("DROP FUNCTION IF EXISTS fdi_core.block_worm_mutation();")
    op.execute("DROP FUNCTION IF EXISTS fdi_core.bump_row_version();")
    op.execute("DROP FUNCTION IF EXISTS fdi_core.touch_updated_at();")
    op.execute("DROP TABLE IF EXISTS fdi_platform.locked_prompts CASCADE;")
    op.execute("DROP TABLE IF EXISTS fdi_platform.default_dmn_templates CASCADE;")
    op.execute("DROP TABLE IF EXISTS fdi_platform.seed_canonical_fields CASCADE;")
