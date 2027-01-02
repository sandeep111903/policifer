# FDI Architecture Blueprint & Build Plan

> **Document Status**: **FINALIZED ARCHITECTURE BLUEPRINT (Sprints 0–3.5 Verified Live on AWS — Standardized on `fdi_core` Schema, `/fdi-core` APIs & Built-In Curated EU/IFRS/FINREP/Local-GAAP/EBA Baselines)**
> **Date**: 2026-12-30
> **Locked Core Decisions**:
> - **Versioning & Reuse Strategy**: **Legacy `v1` stays frozen untouched** (`v1.0-baseline` tag; zero backwards-compatibility burden for legacy Pega `Financial_1`). All standalone product capabilities build cleanly under **`/fdi-core/...` APIs** and a clean **`fdi_core`** Postgres schema, **inheriting/reusing** existing core Python logic (`src/fin/`, `src/policifer/`) and retrofitting only where needed.
> - **4 Standardized Enterprise Roles**: **`Financial Specialist`** (1st-line analyst), **`Admin`** (Maker / configurator), **`Credit Risk Officer`** (2nd-line Checker / approver — mandatory 4-eyes SoD), **`Auditor`** (read-only oversight & compliance export).
> - **Workflow & Approval Engine**: **Temporal** *(MIT; single-container on Docker Postgres 16 in MVP-1 → managed RDS Postgres in Pilot/Prod; pluggable `ApprovalWorkflowPort` for Flowable/Operaton BPMN 2.0)*.
> - **Unified Calculation & Policy Decision Engine**: **Apache KIE DMN 1.5 (FEEL `BigDecimal`)** *(Apache-2.0; single visual, standards-based, non-Python engine for **both** neutral formulas and bank policy rules, paired with embeddable `@kie-tools/dmn-editor`)*; **`C-01..C-14`** remain locked double-entry integrity invariants.
> - **Python Backend Stack**: **FastAPI + Pydantic v2 + Temporal SDK + Alembic + pure Python libraries** *(no Django, LangChain, or LlamaIndex)*.
> - **Infrastructure, CI/CD & Testing**: **Terraform** + **GitHub Actions** (`DEV → Staging/UAT → PROD`, branch protection on `main`) + **Tiered Minor (Unit/DMN/ARM64) vs. Major (E2E/Replay/RLS/Load) Test Gates**.
> - **Product Plan**: [`docs/FDI_STANDALONE_PRODUCT_PLAN.md`](FDI_STANDALONE_PRODUCT_PLAN.md)

---

## 1. Visual Architecture Diagram (Component Reuse & Layer Map)

- **Green** = **Existing Policifer asset reused as-is**
- **Amber** = **Existing Policifer logic inherited & retrofitted into `/fdi-core` + `fdi_core`**
- **Blue** = **New 100% OSI-permissive open-source component**

```mermaid
flowchart TD
    subgraph L1["Layer 1: Channels, Identity and Access Governance"]
        UI["FDI Studio Workbench (React + TypeScript + PDF.js + DMN Editor)"]
        SDK["Embeddable Web Components SDK"]
        LOS["Bank LOS / Pega Consumers (OpenAPI 3.1 + CloudEvents v1.0)"]
        GW["API Gateway / Ingress (Caddy in MVP-1 / Envoy or Traefik in Launch - TLS 1.3 and mTLS)"]
        IDP["Keycloak SSO (Apache-2.0 - Dedicated Realm per Tenant, OIDC/SAML, MFA)"]
        OPA["Open Policy Agent / OPA (Apache-2.0 - 4-Role RBAC, Portfolio Walls, Admin != Credit Risk Officer)"]
    end

    subgraph L2["Layer 2: Configurable Sovereign AI and Parsing Plane (4 HTTPS Endpoints)"]
        TEMP["Temporal Server and Python Workers (MIT - Dedicated Namespace per Tenant, ID-Only Encrypted Payloads)"]
        DOC["Endpoint 1: PARSER - Docling + RapidOCR (Modal HTTPS in MVP-1 / Bank VPC or BYOC in Launch)"]
        TEX["Retrofitted table_extractor.py (Docling AST + Cell BBoxes + Injection Checks + openpyxl/defusedxml)"]
        VLLM["Endpoint 2 & 3: LLM (Mistral-Small-3.2-24B) & VLM (Qwen2.5-VL-7B/32B Apache-2.0) via HTTPS"]
        PROMPTREG["Immutable Prompt Registry (fdi_core.prompt_registry + Optional Masked Langfuse MIT)"]
        LLMGW["Retrofitted LLMGateway (Dynamic Prompts + Locked JSON Schema + xgrammar + Cold-Start Pause/Retry)"]
        BGE["Endpoint 4: EMBEDDING - BAAI/bge-m3 (MIT, 1024-d via HTTPS - Modal in MVP-1 / VPC in Launch)"]
        EMBGW["Retrofitted EmbeddingGateway (Configurable HTTPS Client Replacing Modal RPC)"]
        POLRAG["Retrofitted Policy RAG (Onboarded Fresh into fdi_core via Docling + BGE-M3)"]
    end

    subgraph L3["Layer 3: Deterministic Core Engine, Unified DMN and Approvals"]
        FINAPI["clean `/fdi-core` FastAPI Service (OpenAPI 3.1, Idempotency Keys, RFC 9457, CloudEvents Outbox)"]
        AGG["Retrofitted CaseAggregator (Carry-Over, 3-Step Precedence, Row Remap, Conflict Cards)"]
        CHK["Locked Double-Entry Integrity Checks (checks.py C-01..C-14)"]
        REG["Retrofitted CanonicalFieldRegistry (93 v2.0 Platform Seed Fields: 53 Core + 16 Context + 24 Case Inputs + Local Synonyms)"]
        REGPACK["Built-In Curated Regulatory Baselines (fdi_platform: EU-IFRS / IFRS 18 / FINREP / NL BW2-SBR / UK FRS 102 / DE HGB / EBA GL 2020-06)"]
        DMN["Apache KIE DMN 1.5 Unified Engine (FEEL BigDecimal: Editable Country-GAAP Baseline DMN + Optional Policy Overlay DMN)"]
        APPR["4-Eyes Approval Workflow (Temporal Signals + Postgres Inbox + OPA SoD: Admin Draft -> CRO Approve for All Baseline & Overlay Edits)"]
        SNAP["Verified Snapshot Sealer and 1-Click Exit Exporter (SHA-256 + S3 Object Lock Anchor)"]
    end

    subgraph L4["Layer 4: Data Sovereignty, Storage, Secrets and Observability"]
        PG["PostgreSQL 16 + pgvector (Clean fdi_core Schema, Alembic, Non-Owner Role + FORCE RLS + SET LOCAL)"]
        WORM["Append-Only WORM Tables (5-W Hash-Chained Audit Log + Frozen Verified Snapshots)"]
        OBJ["S3-Compatible Object Storage (Per-Tenant Bucket/Prefix + SSE-KMS/BYOK + Object Lock)"]
        KMS["Secrets and KMS (MVP-1: AWS Secrets Manager / Launch: Per-Tenant CMK & OpenBao MPL-2.0)"]
        OBS["OpenTelemetry W3C traceparent + Prometheus + Grafana + Bank SIEM + Admin KPI Metrics"]
        SUPPLY["Security CI Gate (gitleaks + Semgrep + Syft SBOM/AI-BOM + Trivy + Cosign + Dependency-Track)"]
    end

    UI --> GW
    SDK --> GW
    LOS --> GW
    GW --> IDP
    GW --> OPA
    GW --> FINAPI

    FINAPI --> TEMP
    FINAPI --> AGG
    FINAPI --> REG
    FINAPI --> APPR
    FINAPI --> SNAP
    FINAPI --> PG

    TEMP --> TEX
    TEX --> DOC
    TEX --> LLMGW
    LLMGW --> PROMPTREG
    LLMGW --> REG
    LLMGW --> VLLM
    TEMP --> EMBGW
    EMBGW --> BGE
    TEMP --> AGG
    TEMP --> POLRAG
    POLRAG --> DOC
    POLRAG --> BGE

    AGG --> CHK
    AGG --> DMN
    AGG --> REG
    AGG --> PG
    REGPACK --> REG
    REGPACK --> DMN
    APPR --> DMN
    APPR --> OPA
    APPR --> PG
    APPR --> PROMPTREG
    SNAP --> WORM
    SNAP --> OBJ

    FINAPI --> OBJ
    TEMP --> OBJ
    PG --> WORM
    FINAPI --> KMS
    FINAPI --> OBS
    TEMP --> OBS

    classDef reused fill:#d4edda,stroke:#2e7d32,stroke-width:2px,color:#111111
    classDef retrofitted fill:#fff3cd,stroke:#d39e00,stroke-width:2px,color:#111111
    classDef newcomp fill:#d6eaf8,stroke:#1f618d,stroke-width:2px,color:#111111

    class DOC,CHK,PG reused
    class TEX,LLMGW,EMBGW,POLRAG,AGG,REG retrofitted
    class UI,SDK,LOS,GW,IDP,OPA,TEMP,VLLM,PROMPTREG,BGE,FINAPI,REGPACK,DMN,APPR,SNAP,WORM,OBJ,KMS,OBS,SUPPLY newcomp
```

---

## 2. End-to-End Runtime & 4-Eyes Approval Flow

```mermaid
sequenceDiagram
    actor Spec as Financial Specialist
    actor Admin as Admin (Maker)
    actor CRO as Credit Risk Officer (Checker)
    participant Auth as Keycloak + OPA
    participant API as `/fdi-core` FastAPI Service
    participant WF as Temporal Workflow Engine
    participant AI as Configurable HTTPS AI Plane (Docling, LLM, VLM, BGE-M3)
    participant Core as Aggregator + C-01..C-14 + Apache KIE DMN 1.5
    participant DB as Postgres 16 fdi_core (FORCE RLS + WORM)

    Note over Spec,DB: Track A — Multi-Year Case Analysis and Verified Snapshot
    Spec->>Auth: Authenticate via Tenant Keycloak Realm (OIDC/SAML)
    Auth-->>Spec: JWT (tenant_slug, role=FINANCIAL_SPECIALIST, portfolio_ids)
    Spec->>API: Open Corporate Case (entity_type=CORPORATE) + Upload Docs (with Idempotency-Key)
    API->>DB: Carry over prior Verified Snapshots (fill order: Snapshot -> Doc -> Missing)
    API->>WF: Start Durable Ingestion Workflow in Tenant Namespace (ID-only encrypted payload)
    WF->>AI: Pre-Flight Readiness Check (if COLD/WARMING: mark job WARMING_UP, pause via Temporal timer, retry once READY)
    WF->>AI: Docling Parse (HTTPS) + Injection Check + Active Prompt & Synonyms (LLM/VLM) + BGE-M3
    AI-->>WF: Structured rows, bboxes, confidences, mapping_runs (pinned prompt_sha256 + model)
    WF->>Core: 3-Step Precedence + Conflict Detection + Locked C-01..C-14 + Neutral Health DMN (BigDecimal)
    Core->>DB: Persist financial_state, exceptions (Tier 1/2/3), Conflict Cards
    Spec->>API: Resolve Tier 1 items (Row Remap/Split, Conflict Pick, or 5-W Override Lock)
    API->>DB: Append hash-chained 5-W entry to override_audit_log (materiality check on large edits)
    API->>Core: Instant recalculation (~5-15ms via Apache KIE DMN: Neutral DMN + Policy Overlay DMN if ON)
    Spec->>API: Freeze Verified Financial Health Snapshot (0 Tier 1 blockers required)
    API->>DB: Write immutable SHA-256 sealed snapshot + anchor hash head to S3 Object Lock + emit CloudEvent

    Note over Admin,DB: Track B — Governed DMN Formula, Policy Pack, Synonym and Prompt Change (Mandatory 4-Eyes SoD)
    Admin->>API: Edit Neutral/Policy DMN Model / Synonym Lexicon OR Draft New Prompt Version
    API->>Core: Run Automated Gate (DMN Unit & Golden-Vector Dry-Run | Prompts: Linter + Schema + Golden-Filing)
    Core-->>Admin: Return Before/After Numeric or Extraction Precision/Recall Diff
    Admin->>WF: Submit Draft for Mandatory Credit Risk Officer Approval
    WF->>CRO: Route to Approval Inbox with Visual DMN Diff Report (Zero Live Impact Until Approved)
    CRO->>Auth: Approve Action (OPA enforces actor_id != maker_id and role=CREDIT_RISK_OFFICER)
    Auth-->>WF: SoD Verified
    WF->>DB: Promote immutable version to ACTIVE (Zero Redeploy; 1-Click Rollback; In-Flight Cases Pinned)
```

---

## 3. Core Architecture Stack & Locked Engine Choices

| Capability | Locked Choice | License | Role & Rationale |
| :--- | :--- | :--- | :--- |
| **API & Python Stack** *(LOCKED)* | **FastAPI + Pydantic v2 + Python 3.12 + Alembic + pure Python libraries** (`psycopg3`, `httpx`, `openpyxl`, `defusedxml`, `jsonschema`, `PyYAML`) | MIT / BSD | Clean `/fdi-core` APIs inheriting/retrofitting `src/fin/` business logic; deliberately avoids Django, LangChain, and LlamaIndex to minimize CVE surface and keep auditing deterministic. |
| **Workflow & Approval Engine** *(LOCKED)* | **Temporal** *(single-container on Docker Postgres 16 in MVP-1 → managed RDS/clustered Temporal in Launch; dedicated Namespace per tenant)* | **MIT** | Native Python SDK for durable ingestion, cold-start timers, retries, and Phase 2 bulk fan-out; handles 4-eyes approval flows via Signals + Postgres Inbox behind `ApprovalWorkflowPort` *(swappable to Flowable/Operaton BPMN 2.0)*. |
| **Unified Calculation & Policy Engine** *(LOCKED — Point #7)* | **Apache KIE DMN 1.5 (FEEL `BigDecimal`)** *(lightweight JVM REST service hot-reloading `.dmn` XML from Postgres + embeddable `@kie-tools/dmn-editor`)* + **Locked `checks.py` (`C-01..C-14`)** | **Apache-2.0** | **Single visual, OMG-standard, non-Python engine** for **100% of formulas AND policy rules**—eliminates bespoke Python math-parser validation risk, gives Credit Risk Officers visual DRD auditability, native `BigDecimal` math, and 100% DORA exit portability (`.dmn` XML runs on any compliant engine). |
| **Document Parsing & OCR** *(LOCKED — Point #2)* | **Configurable HTTPS Endpoint (`PARSER`)**: **Docling + RapidOCR** (reusing existing Modal deployment in MVP-1 → bank VPC/BYOC container in Launch) + local `openpyxl`/`defusedxml` (+ ClamAV in Launch) | **MIT** / **Apache-2.0** | Keeps heavy 2–4 GB RAM PDF parsing completely off the `t4g.medium` control plane; 5–10× faster GPU parsing; extracts tables + cell bounding boxes + hidden-text injection checks behind `DocumentParserPort`. |
| **Configurable LLM & VLM** *(LOCKED — Point #2)* | **Admin-Studio-configured OpenAI-compatible HTTPS Endpoints + Thin Python Invoker**: **LLM** (`Mistral-Small-3.2-24B`, vLLM + `xgrammar`) & **VLM** (**`Qwen2.5-VL-7B` or `32B` strictly pinned to Apache-2.0 sizes**) — Modal in MVP-1 → EU AWS VPC PrivateLink / Bank BYOC in Launch | **Apache-2.0** | Zero `modal` SDK inside core AWS containers; single thin HTTPS adapter reads `(endpoint_url, vaulted_key, model_id, compute_tier)` from Admin Studio; non-Apache Qwen sizes explicitly prohibited. |
| **Self-Hosted Embeddings** *(LOCKED — Point #2)* | **Configurable HTTPS Endpoint (`EMBEDDING`)**: **`BAAI/bge-m3`** (`1024-d`, OpenAI-compatible `/v1/embeddings` on Modal in MVP-1 → EU VPC/BYOC in Launch) | **MIT** | Exact `1024-d` multilingual embeddings; eliminates `jina-embeddings-v3` (`CC-BY-NC-4.0`) license trap and `trust_remote_code=True` RCE risk; resolves prior EC2 RAM conflict. |
| **Prompt Registry & Eval** | **PostgreSQL `fdi_core.prompt_registry`** + optional self-hosted **Langfuse v3** *(masked/metadata-only or omitted in bank deployments)* | **PostgreSQL** / **MIT** | Decouples all 12 prompts from container rebuilds; separates Synonym Lexicon updates from prompt edits; mandatory Golden-Filing eval + Credit Risk Officer promotion. |
| **Database, Storage, Identity & KMS** | **PostgreSQL 16 + `pgvector`** (`fdi_core`, `FORCE RLS`), **S3-API** (AWS S3 / SeaweedFS / Ceph + Object Lock), **Keycloak + OPA**, **AWS Secrets Manager / OpenBao (MPL-2.0)** | OSI-Permissive | Avoids AGPL-3.0 (MinIO), non-OSI (Camunda 8), and BSL (HashiCorp Vault) license traps. |
| **Standalone UI** | **React 19 + TypeScript + PDF.js + TanStack Table + `@kie-tools/dmn-editor`** | **MIT** / **Apache-2.0** | Turnkey **FDI Studio** + embeddable Web Components SDK; auto-typed from `contracts/openapi-fdi-core.yaml`. |

---

## 3B. Prompt Versioning, Synonym Isolation & Human-in-the-Loop Governance

1. **Dynamic Synonym Lexicon vs. Prompt Reasoning**: Missed figures caused by regional accounting labels are fixed via Financial Specialist Row Remap → Credit Risk Officer promotion into `CanonicalFieldRegistry` (injected as `{{synonyms}}` / `{{canonical_fields}}`), without touching prompt text or redeploying code.
2. **Immutable DB Prompt Registry (`fdi_core.prompt_registry`)**: All 12 prompts move out of hardcoded disk reads into versioned, signed DB rows (`prompt_key`, `version`, `sha256`, `template_text`, `scope`, `status`), resolved dynamically by `LLMGateway` (Git files kept only as fail-safe fallback). Every `mapping_runs` row and Verified Snapshot pins `prompt_version + prompt_sha256 + model_version`.
3. **Hard API Contract Isolation & 3-Tier Inheritance**: Output JSON schemas (`response_format`, `xgrammar`, `jsonschema`) stay **code-locked**; prompts compose dynamically (*Locked Platform Safety Header* → *Country/GAAP Pack* → *Optional Tenant Appendix*).
4. **Mandatory 4-Eyes Promotion & Rollback**: `DRAFT` → Automated Linter + Golden-Filing Regression Eval + LLM Red-Team Check → **Credit Risk Officer Approval** (`OPA` enforces `actor_id != maker_id`) → `ACTIVE` (zero redeploy + 1-click rollback).

---

## 3C. Hexagonal Port & Adapter Decoupling Contract (Swappable Engines)

Core business modules under `src/fin/` import **only Python `typing.Protocol` Ports and canonical DTOs**—never `temporalio`, KIE DMN XML helpers, `modal`, or vendor SDKs directly:

| Port Interface | Core Contract | Locked MVP-1 Adapter | Swappable Launch / Future Adapters |
| :--- | :--- | :--- | :--- |
| **`IngestionWorkflowPort`** | `start_ingestion`, `get_status`, `cancel` | **Temporal Python SDK** | Celery/Dramatiq, Flowable OSS, Step Functions |
| **`ApprovalWorkflowPort`** | `submit_for_approval`, `record_decision`, `list_pending` | **Temporal Signals + Postgres Inbox** | **Flowable OSS** or **Operaton** (BPMN 2.0) |
| **`DecisionAndFormulaPort`** | `evaluate_neutral_health`, `evaluate_policy_overlay`, `validate_dmn`, `publish_dmn` | **Apache KIE DMN 1.5 REST Service** *(single engine for formulas + policy)* | Any OMG DMN 1.5 engine (Camunda DMN, Kogito, IBM ODM) |
| **`LLMProviderPort` & `VLMProviderPort`** | `invoke_llm(task, messages, locked_schema)` & `invoke_vlm(task, images, messages, locked_schema)` | **`LLMGateway`** *(TLS 1.3 + Bearer + HMAC HTTPS client reading Admin Studio URL + Key; MVP-1 on Modal vLLM)* | Self-Hosted EU AWS VPC vLLM (`Mistral-Small-3.2-24B` + `Qwen2.5-VL-7B/32B`), Bank BYOC GPU |
| **`EmbeddingProviderPort`** | `embed(texts, task) -> list[vector_1024]` | **`EmbeddingGateway`** *(HTTPS `/v1/embeddings` client for `BAAI/bge-m3` on Modal in MVP-1)* | EU AWS VPC / Bank BYOC `BAAI/bge-m3` or `multilingual-e5-large-instruct` |
| **`DocumentParserPort`** | `parse_tables_and_text(bytes, mime) -> CanonicalDocAST` | **Configurable HTTPS Docling + RapidOCR** *(existing Modal Docling in MVP-1)* + local `openpyxl`/`defusedxml` | Bank VPC/BYOC Docling container, XBRL/SBR parser |
| **`StoragePort`** | `put/get_object(tenant_prefix, key)`, `test_connection()` | **Admin-Studio-Configured Document Repository** *(bucket/prefix + vaulted `credential_ref`/IAM role — never caller-supplied)* | AWS S3, SeaweedFS, Ceph RGW, Azure Blob, or Bank BYOC Object Store |
| **`EventDeliveryPort`** | `publish_event(cloudevent_v1)` | **Transactional Outbox + Temporal Signed HTTPS Webhooks** *(CloudEvents v1.0)* | Kafka, AWS EventBridge, Azure Event Grid |
| **`AuthzPolicyPort`** | `authorize(jwt, action, resource)` | **Keycloak OIDC + OPA (Apache-2.0)** | Bank-native IdP / RBAC engine |

---

## 3D. Unified Apache KIE DMN 1.5 Calculation & Policy Architecture *(Locked — Point #7)*

Code audit of `config/fin/ratio_registry.yaml`, `config/fin/canonical_fields.yaml`, `src/fin/validation/checks.py`, and `src/fin/ratios/ratios.py` confirmed all **21 universal health ratios** and **11 derived fields** follow sound IFRS/European math. To eliminate dual-engine overlap and maximize European/UK bank auditability, **100% of calculations and policy rules unify onto Apache KIE DMN 1.5 (`FEEL BigDecimal`)** in two clean `.dmn` layers:

1. **Zero-Overlap 3-Part Architecture**:
   - **Locked Double-Entry Integrity Checks (`C-01..C-14`)**: Stay immutable in `checks.py` (pre-DMN accounting invariants—never editable by Admin or policy).
   - **Layer A — Built-In Neutral Health DMN (`neutral-health-ifrs.dmn`)** *(Always active out of the box — preserves zero-policy positive path)*: Holds the **11 derived fields + 21 universal health ratios** in OMG DMN 1.5 FEEL (`BigDecimal`, banker's rounding, explicit `INSUFFICIENT_DATA` / `DIV_BY_ZERO` null-propagation, zero `TEST-CRP-001` references, zero policy thresholds). Admin Studio offers both a clean **"Simple Formula Form"** (translating directly into DMN Boxed Expressions) and the full visual **`@kie-tools/dmn-editor`** DRD view, always showing immutable IFRS defaults alongside Admin edits.
   - **Layer B — Optional Bank Policy Overlay DMN (`bank-policy-vX.dmn`)** *(Active only when toggled ON)*: Imports Layer A outputs and defines policy-only formulas (`BCR_HISTORICAL`, `BCR_PROJECTED`, `DEBTOR_CONCENTRATION`, `OPERATING_HISTORY_YEARS`, `FIGURES_TIMELINESS_MONTHS`), neutral reference bands (`WITHIN_REFERENCE | ADVISORY_REFERENCE | OUTSIDE_REFERENCE | NOT_APPLICABLE_EXEMPT | POLICY_UNDEFINED` — aligned with Product Plan §1.4, zero credit verdicts), `EXEMPT_IF` exemptions, staleness rules, UWC clause citations, and exception routing.
2. **Retire Legacy Hardcoded Python Ratios**: Replace the 1,777-line hardcoded methods in `ratios.py` and the custom AST math engine with `DecisionAndFormulaPort` → Apache KIE DMN 1.5 (~5–15 ms over private localhost/internal network). Every computed figure records `(dmn_model_id, version, xml_sha256, input_values)` for bit-for-bit regulatory reproduction and DORA exit portability.
3. **Four Verified Scope Fixes Carried into DMN**:
   - **`BCR_HISTORICAL` & `BCR_PROJECTED`**: Excluded from Neutral Health DMN; governed exclusively inside the bank's Policy Overlay DMN (eliminating the `TEST-CRP-001` input/DSCR-threshold mismatch).
   - **`DEBT_TO_EBITDA` in Neutral View**: Returns **`OK` with numeric value** when no Policy Overlay is attached (`isCyclicalSector` / `POLICY_UNDEFINED` evaluated only in Policy Overlay DMN).
   - **EU/UK Naming Neutrality**: Canonical `companyRegistrationDate` (UK Companies House / DE Handelsregister / NL KvK).
   - **Corporate-Only Guardrail**: `legalForm.is_natural_person == true` technically blocked in MVP (EU AI Act boundary).

---

## 3E. Tenant Onboarding & First-Run Configuration Workflow *(6-Tab Portal Matrix — Locked)*

Whenever Standalone FDI is deployed for a new tenant (bank), the Admin completes a guided **6-Tab First-Run Onboarding Wizard** in Admin Studio. Clicking **Activate Tenant** launches a durable **Temporal Onboarding Workflow** that provisions and verifies every dependency before flipping tenant status from `ONBOARDING` → `ACTIVE` *(live case creation remains blocked until mandatory Tabs 1–4 and Tab 6 pass)*.

| Tab | Configuration Domain | Exact Portal Fields Captured | Automated Background Provisioning & Verification |
| :--- | :--- | :--- | :--- |
| **Tab 1** | **Tenant Identity, Slug & SSO** *(Mandatory)* | **Unique immutable `tenant_slug`** *(lowercase alphanumeric/hyphens, e.g., `acme-bank-nl` — seeds all isolation walls)*, Legal Entity Name, Primary Country/Jurisdiction, IdP Protocol (`OIDC` / `SAML 2.0`), IdP Issuer/Metadata URL, Client ID & Vaulted Client Secret Ref, Role Claim Mappings (`Financial Specialist`, `Admin`, `Credit Risk Officer`, `Auditor`), 4-Eyes SoD Toggle (`ON` default), `data_residency_mode` (`SYNTHETIC_MVP` \| `EU_VPC_ONLY` \| `BYOC`). | Auto-provisions dedicated **Keycloak Realm (`<tenant_slug>`)**, dedicated **Temporal Namespace (`fdi-<tenant_slug>`)**, and Postgres `fdi_core.tenants` record + `FORCE RLS` context. |
| **Tab 2** | **Document Storage Repository (`StoragePort`)** *(Mandatory)* | Provision Mode (`Auto-Create via Bootstrap` \| `Connect Existing Bucket`), Provider (`AWS S3` \| `S3-Compatible` \| `Azure Blob`), `repository_name` (bucket), `region`, optional `endpoint_url`, `base_prefix` (defaults to `<tenant_slug>/`), SSE-KMS Key ARN / BYOK Ref, Object Lock Retention Mode, Vaulted `credential_ref` / IAM Role ARN. | Creates or binds tenant bucket/prefix, verifies SSE-KMS + Object Lock settings, runs write/read/delete `test_connection()` probe. |
| **Tab 3** | **4 Configurable AI & Parsing Endpoints** *(Mandatory)* | For each of the **4 roles (`PARSER` [Docling], `LLM` [Mistral-Small-3.2-24B], `VLM` [Qwen2.5-VL-7B/32B], `EMBEDDING` [BAAI/bge-m3])**: `endpoint_url`, `model_id`, `compute_tier`, `timeout_s`, `ocr_languages` (for `PARSER`), Vaulted `api_key_ref`, HMAC Signing Secret Ref. | Validates HTTPS TLS 1.3, enforces `data_residency_mode` egress check (blocks public Modal URLs for live bank tenants), verifies Apache-2.0 model allow-list, and probes `/health` / readiness. |
| **Tab 4** | **Accounting, Schema, Benchmark Test Criteria & Integration Defaults** *(Mandatory)* | Primary Accounting Standard (`IFRS` \| `DUTCH_GAAP` \| `UK_GAAP` \| `HGB`), Reporting Currency (`EUR` \| `GBP`), Fiscal Year Convention, **Benchmark Test Case Criteria** *(target borrower segments: `SME_GENERAL`, `FOOD_AGRI`, `COMMERCIAL_REAL_ESTATE`, `STARTER`, `FACTORING` + dry-run materiality tolerance %, e.g. `2%` + optional LLM-assisted synthetic candidate profile generation)*, Outbound CloudEvents Webhook URL + Egress Allow-List Domains + Vaulted HMAC Signing Secret, Default Cold-Start Max Wait (`180s`). | Seeds tenant's 93 v2.0 canonical fields (`53` core + `16` context + `24` case inputs), matching Country/GAAP baseline DMN pack (`neutral-health-ifrs.dmn` live today; `NL`/`UK`/`DE` in Sprint 5), immutable v1.0 prompts, and **auto-assigns matching baseline Golden Test Vector company profiles** (plus optional LLM-drafted, `C-01..C-14`-validated synthetic candidate profiles) for future DMN/policy dry-run diffs. |
| **Tab 5** | **Optional Bank Policy Bundle & RAG** *(Skip for Positive-Path Default)* | Upload Bank Policy PDFs (e.g., `Policy_v1.63.pdf` + annexes) and/or Initial `.dmn` Policy Overlay XML, Policy Version Label, Effective Date. | If uploaded: parses & chunks policy PDFs via `PARSER` (Docling) + embeds fresh into `fdi_core` via **`BAAI/bge-m3` (`1024-d`)**; routes draft Policy Overlay `.dmn` to **Credit Risk Officer** Approval Inbox. If skipped: tenant launches immediately in Neutral Health mode. |
| **Tab 6** | **Automated Go-Live Verification Gate** *(Mandatory)* | Read-only live verification checklist + **Activate Tenant** button. | Executes: (1) Cross-tenant `FORCE RLS` negative probe, (2) Storage `test_connection()`, (3) Neutral Health DMN Golden-Vector smoke test, (4) Audit WORM write test. Flips tenant `ONBOARDING → ACTIVE` only on 100% pass. |

---

## 4. Existing Policifer Code Reuse & Retrofit Map (`/fdi-core` + `fdi_core`)

Legacy `v1` (`fin.*` schema and existing 21 `fin-api` routes) remains **100% frozen at tag `v1.0-baseline`** (zero Pega backwards-compatibility burden). New `/fdi-core` services **inherit and reuse** proven Python domain modules and retrofit only where needed:

| Existing Module / Asset | `/fdi-core` Reuse & Retrofit Plan |
| :--- | :--- |
| `src/fin/api/app.py` & `schemas.py` | Keep frozen on `v1.0-baseline`; create clean `/fdi-core` FastAPI routers with Keycloak JWT + OPA + `FORCE RLS`, OpenAPI 3.1 contract export, `Idempotency-Key`, RFC 9457 errors, and CloudEvents v1.0 outbox. |
| `src/fin/orchestrator/job_runner.py` | Inherit 7-step orchestration logic and wrap as idempotent **Temporal Activities** with cold-start pause/retry, carry-over check, and W3C `traceparent` propagation. |
| `src/fin/preprocess/` & `src/fin/extraction/` | Reuse XLSX/CSV & scale/period normalization logic; retrofit PDF extraction to call configurable HTTPS **`DocumentParserPort` (Docling + RapidOCR)** returning cell bounding boxes & hidden-text injection flags. |
| `src/fin/mapping/` *(6 modules)* | Reuse deterministic + semantic + LLM mapping logic; wire into Row-Level Remap → Synonym Lexicon 4-eyes promotion (`Admin` → `Credit Risk Officer`) and multi-language synonym packs. |
| `src/fin/validation/checks.py` | **Reuse as-is** (`C-01..C-14` locked accounting identities); retrofit `CaseAggregator` for Carry-Over, 3-Step Precedence, Conflict Cards, 5-W Cell Override Locks, and `DecisionAndFormulaPort` → **Apache KIE DMN 1.5**. |
| `src/fin/ratios/ratios.py` | **Retire** hardcoded Python methods; port the verified 11 derived fields + 21 universal health ratios into **`neutral-health-ifrs.dmn`** (Apache KIE DMN 1.5 FEEL `BigDecimal`). |
| `src/fin/llm/` & `src/fin/embedding/` | Reuse & retrofit `LLMGateway` (configurable HTTPS URLs + `PromptRegistry` + locked schemas + separated transport vs. JSON-repair retries) and `EmbeddingGateway` (configurable HTTPS `BAAI/bge-m3`, removing `jina-v3` and Modal RPC). |
| `src/policifer/` | Reuse Docling + structure-aware chunking logic to populate `fdi_core` Policy RAG fresh via `BAAI/bge-m3` (`1024-d`) during Tenant Onboarding Tab 5. |

---

## 5. Security, Compliance, Service Auth & Data Egress *(Locked — Point #9)*

### A. 6 Explicit Trust Boundaries & Service-to-Service Security

| Boundary | Crossing Input | MVP-1 Control | Full Product Launch Target |
| :--- | :--- | :--- | :--- |
| **TB1 — Edge / LOS → API Gateway** | API calls, JWTs, webhook URLs | TLS 1.3, Keycloak OIDC JWT validation, explicit CORS, per-tenant rate & upload caps, webhook SSRF allow-list (block RFC1918/metadata IPs) + HMAC-SHA256 CloudEvents. | Same + WAF + mutual TLS client certs for bank LOS integrations. |
| **TB2 — API → Object Store & Parser (`PARSER`)** | Untrusted PDF/XLSX/CSV files | Server-derived `<tenant_slug>/...` S3 keys, UUID sanitized filenames, MIME sniffing, zip-bomb caps, `defusedxml`, Docling isolated on Modal HTTPS (TLS 1.3 + Bearer + HMAC). | Bank VPC / BYOC sandboxed Docling container (no egress, read-only FS, seccomp, non-root) + ClamAV sidecar. |
| **TB3 — Parsed Text → LLM / VLM (`LLM`, `VLM`)** | Document text / page images | AI outputs **row IDs only (never numbers)**; locked JSON schemas + `xgrammar`; hidden-text detection; explicit untrusted-content delimiters; TLS 1.3 + rotated Bearer + HMAC to Modal. | Zero public internet egress: **EU AWS VPC PrivateLink** or **Bank BYOC GPU cluster** + Garak/PyRIT red-teaming per prompt version. |
| **TB4 — Internal Service Mesh (`FastAPI ↔ KIE DMN ↔ Temporal ↔ Postgres`)** | Internal RPC / SQL / DMN calls | Private Docker bridge network (only Caddy `:443` exposed publicly), per-service auth tokens, non-owner Postgres role + TLS. | **Strict mTLS** across every internal service hop (auto-rotated internal PKI / service mesh) preventing lateral spoofing. |
| **TB5 — Workers → Model & Package Registries** | Weights, Python/npm/JVM packages | Remove `trust_remote_code=True`; pin model commits by SHA; safetensors-only; **pin Qwen2.5-VL strictly to Apache-2.0 (`7B`/`32B`)**; Syft SBOM/AI-BOM + Trivy + `gitleaks` in CI. | Internal mirrored artifact & model registry + Cosign image signing + OWASP Dependency-Track + ModelScan. |
| **TB6 — Tenant A ↔ Tenant B** | DB queries, Temporal, Keycloak, S3 | Unique `tenant_slug` → dedicated Keycloak Realm, dedicated Temporal Namespace, Postgres `FORCE RLS` + `SET LOCAL app.tenant_id`, per-tenant S3 prefix, ID-only encrypted Temporal payloads. | Dedicated per-tenant KMS CMK / BYOK + optional physical single-tenant DB / full bank BYOC deployment. |

### B. 3-Tier Data Classification & Egress Policy *(Point #9)*
- **Class 1 — Public / Zero-PII Synthetic Demo Data**: Permitted to invoke Modal HTTPS endpoints (`PARSER`, `LLM`, `VLM`, `EMBEDDING`) in MVP-1.
- **Class 2 — Confidential Corporate Financial Data (Live Bank Filings)**: **Strictly EU-region / Bank-VPC only** — technically blocked from public internet AI endpoints via `data_residency_mode` guardrails unless signed EU DPA + DORA addendum + VPC PrivateLink is verified.
- **Class 3 — Restricted Secrets, Keys & Natural-Person PII**: Never exits VPC, never enters AI prompts or external telemetry (Langfuse/logs masked); natural-person filings (`is_natural_person == true`, personal tax `IB`, `BKR`) technically blocked in MVP (EU AI Act Annex III 5(b) guardrail).

### C. Code Security Backlog (Milestone 0), Vulnerability Portal & EU AI Act Controls
- **Milestone 0 Credential Hygiene**: Rotate live credentials (`DATABASE_URL` Postgres password, `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`, `HF_TOKEN`, any `secrets/` OAuth keys, Modal/LLM tokens); add strict `.gitignore` + `.gitleaks.toml` + GitHub Actions secret scan; clean local `master` / `github-backup/policifer`. *(GitHub `origin/main` verified clean.)*
- **Eliminate Legacy Code Findings `F-02`–`F-09` in `/fdi-core`**: Enforce `tenant_slug` + `FORCE RLS` on every route (zero IDOR), remove caller-supplied S3 keys, sanitize filenames, vault all webhook/provider secrets, drop `jina-v3` + `trust_remote_code=True`, gate destructive admin endpoints behind 4-eyes approval, remove `CORS *`.
- **Admin Portal Vulnerability & SBOM Monitor (`/fdi-core/admin/security/vulnerabilities`, `/fdi-core/admin/security/sbom`)**: Visible to `Admin` and `Auditor`; backed by Syft CycloneDX SBOM + AI-BOM and OWASP Dependency-Track / scheduled Trivy + OSV-Scanner; live `Critical/High/Medium/Low` alerts, SLA countdowns (Critical 7d / High 30d / Medium 90d), VEX triage, and 1-click CRA/DORA audit export.
- **Compliance & EU AI Act**: OWASP ASVS 5.0 L2/L3; DORA, EU CRA, EBA/GL/2019/04 & 2020/06, BCBS 239, UK PRA SS1/23 & PS21/3, GDPR/UK GDPR; written Art. 6(3) non-high-risk record + Art. 49(2) registration + Art. 4 literacy + Art. 50 AI-narrative labeling + narrative guardrail linter blocking evaluative creditworthiness verdicts.

---

## 6. Target `fdi_core` Data Model, Integration Contracts & Enterprise Readiness Matrix *(Points #3–#10)*

### A. Clean `fdi_core` Entity Backbone (Alembic-Managed — Pending Line-by-Line Schema Sign-Off)
All new standalone tables live in a clean **`fdi_core`** Postgres schema with `tenant_id` + **`FORCE ROW LEVEL SECURITY`** from migration `0001`:
- **6-Level Core Domain Chain**: `tenants` (`tenant_slug`, `data_residency_mode`) → `counterparties` (`entity_type = CORPORATE`, registration ID, sector) → `cases` (pinned `policy_pack_version`) → `documents` (Categories 1–5, trust tier, assurance type) → `financial_periods` + `scenario` (`ACTUAL | INTERIM | FORECAST | PRO_FORMA`) → `financial_states` (with `row_mappings`, `conflict_cards`, WORM hash-chained `override_audit_log`) → `verified_snapshots` (SHA-256 sealed, auto-carries over into next review cycle).
- **Governance, Config & Integration Tables**: `dmn_models` (Neutral Health DMN + Policy Overlay DMN XML + SHA-256), `policy_packs` & `policy_rag_chunks` (`vector(1024)` + `embedding_model_version`, populated fresh via `BAAI/bge-m3` during Onboarding Tab 5), `prompt_registry`, `prompt_eval_runs`, `approval_requests`, `ai_provider_configs` (4 roles: `PARSER | LLM | VLM | EMBEDDING`), `storage_repository_configs`, `idempotency_keys`, `outbox_events` (CloudEvents v1.0), `case_missing_docs`, `kpi_events`.

### B. 5-Pillar Integration Contracts *(Point #6)*
1. **OpenAPI 3.1 Contract-First**: Auto-exported from FastAPI + Pydantic v2 to `contracts/openapi-fdi-core.yaml`, generating TypeScript clients for FDI Studio & SDK; CI fails on breaking diffs (`oasdiff`).
2. **Idempotency Keys**: Mandatory `Idempotency-Key` header (UUID, 24h per-tenant TTL in `fdi_core.idempotency_keys`) on `POST /fdi-core/jobs`, `/cases`, `/snapshots/freeze`, and `/approvals/{id}/decide`.
3. **CloudEvents v1.0 Outbound Envelopes**: Standardized signed envelopes (`fdi.job.completed`, `fdi.job.warming_up`, `fdi.snapshot.frozen`, `fdi.approval.decided`, `fdi.cve.detected`) via transactional outbox + Temporal retries (webhooks in MVP-1 → Kafka/EventBridge adapter in Launch).
4. **RFC 9457 Problem Details Errors**: Uniform `application/problem+json` (`error_code`, `correlation_id`, `Retry-After` on `503`).
5. **Contract Tests & Deprecation**: Automated `oasdiff`/schema checks on every PR; minimum 6-month `Deprecation`/`Sunset` window before retiring any major API version at Launch.

### C. Explicit MVP-1 vs. Full Product Launch Discipline *(Points #4, #5, #8, #10)*

| Enterprise Area | MVP-1 Implementation *(Speed & `<= €25/mo` AWS)* | Full Product Launch Target *(Bank Pilot / Production)* |
| :--- | :--- | :--- |
| **NFRs & DORA Resilience (#4)** | `RPO <= 24h` (nightly encrypted `pg_dump` to S3), `RTO <= 4h`, demo-hours uptime (auto-stop), UI `< 500ms` p95, warm 30p PDF `< 90s`, **1 verified restore drill** before Demo Gate. | **`RPO <= 5 min`** (RDS PITR + WAL), **`RTO <= 1h`** (Multi-AZ), **`99.5%` Pilot / `99.9%` Prod**, `>= 10` concurrent filings/tenant, **quarterly automated restore + WORM hash check**. |
| **Multi-Tenancy (#5)** | Unique `tenant_slug` → dedicated Keycloak Realm, dedicated Temporal Namespace, shared Postgres 16 + `FORCE RLS` + non-owner app role, per-tenant S3 prefix + shared KMS. | Same + **per-tenant AWS KMS CMK / BYOK** + optional dedicated single-tenant DB or full Bank BYOC cluster. |
| **Ops, IaC & Release (#8)** | **Terraform** (AWS VPC, EC2, S3, KMS, IAM, Budgets) + **GitHub Actions** (`DEV → Staging`), **Alembic** `fdi_core` migrations, **W3C `traceparent` / `X-Correlation-ID`** across all hops, core operational runbooks (`docs/runbooks/`). | Full **`DEV → Staging/UAT → PROD`** gated promotion + Helm charts for K8s/BYOC + enforced GitHub branch protection on `main` + signed Cosign container provenance. |
| **Tiered Test Strategy (#10)** | **Minor Changes / PRs (Fast Unit Gate)**: `pytest` (`C-01..C-14`, domain units), **Apache KIE DMN unit & Golden-Vector tests**, `oasdiff` contract diff, `gitleaks`/Semgrep, **ARM64 (`linux/arm64`) Docker build check**. | **Major Changes / Releases (Full Regression Gate)**: Golden Filing E2E regression, **Temporal workflow replay tests**, cross-tenant `FORCE RLS` tests, **load/stress tests (`k6`/`Locust`)**, and Garak/PyRIT LLM red-teaming. |

---

## 7. Phased Build Roadmap & AWS Ultra-Lean MVP-1 Deployment Profile

### A. 5-Milestone Build Plan

```mermaid
flowchart LR
    M0["M0: Security Hygiene and Foundation (Rotate Keys, .gitignore + gitleaks CI, Terraform AWS VPC/EC2/Budgets, Temporal, Keycloak/OPA, KIE DMN)"]
    M1["M1: fdi_core Alembic Schema and Core Engines (FORCE RLS, Configurable 4-Endpoint AI Plane, Neutral Health DMN + Policy DMN, Prompt Registry, Carry-Over, Remap, 5-W Audit)"]
    M2["M2: Governance, Onboarding and Audit Exit (6-Tab Onboarding Wizard, 4-Role RBAC, Temporal 4-Eyes Inbox, Verified Snapshot + S3 Object Lock, CloudEvents, KPIs)"]
    M3["M3: FDI Studio UI and Bank Pilot Gate (React Workbench + PDF.js BBoxes + DMN Editor, Public + Synthetic Golden Pack, EU VPC vLLM Parity, Restore Drill, SBOM/Trivy)"]
    M4["M4: Phase 2 Market Expansion (Live SBR/XBRL, PSD2, Accounting/Registry/Bank ERP Connectors, Multi-PDF DMN Compiler, Bulk Portfolio Screening)"]

    M0 --> M1 --> M2 --> M3 --> M4

    style M0 fill:#d6eaf8,stroke:#1f618d,stroke-width:2px,color:#111111
    style M1 fill:#fff3cd,stroke:#d39e00,stroke-width:2px,color:#111111
    style M2 fill:#d4edda,stroke:#2e7d32,stroke-width:2px,color:#111111
    style M3 fill:#e8daef,stroke:#6c3483,stroke-width:2px,color:#111111
    style M4 fill:#f2f3f4,stroke:#566573,stroke-width:2px,color:#111111
```

### B. AWS Ultra-Lean MVP-1 Deployment Profile (`<= €25/month`, Swappable to Enterprise Scale)
- **Ultra-Lean MVP-1 Control-Plane Host (`t4g.medium` — 2 vCPU ARM64, 4 GB RAM + 4 GB EBS Swap Safety Net)**:
  - Runs **only** the deterministic control plane: Temporal (~600 MB) + Apache KIE DMN JVM (`-Xmx512m`, ~700 MB RSS) + `/fdi-core` FastAPI & workers (~400 MB) + Docker Postgres 16/`pgvector` (~400 MB) + Keycloak/OPA/Caddy (~600 MB) = **~2.7 GB active RAM** (clean headroom, zero OOMs).
  - **Staying Strictly `<= €25/month` in AWS (`eu-central-1` Frankfurt)**:
    - Run **PostgreSQL 16 + `pgvector` inside Docker on EC2** with nightly encrypted `pg_dump` backups to S3 (promoted to managed RDS PITR for Pilot/Prod).
    - Schedule **auto-stop overnight / start on-demand before demos** (~10–12 hrs/day active = **~€11–14/month**; 30 GB gp3 EBS + S3 + Secrets Manager = **~€4–5/month**).
    - Offload **all 4 heavy AI/ML workloads (`PARSER`/Docling, `LLM` Mistral-Small-3.2-24B, `VLM` Qwen2.5-VL-7B/32B, and `EMBEDDING` BAAI/bge-m3)** to **Modal scale-to-zero HTTPS endpoints** (~€3–6/month MVP usage).
    - Run security scanners (**Trivy / Syft / OSV-Scanner / `gitleaks`**) in GitHub Actions CI in MVP-1; promote RDS, ClamAV, OWASP Dependency-Track, and EU VPC GPUs with **zero code changes** for Bank Pilot/Prod.
- **Mandatory AWS Cost Guardrail (`€25/month` Best-Practice Budget & Kill-Switch)**:
  - **AWS Budgets** (provisioned via Terraform) capped at **$27 USD (~€25/month)** routing via **Amazon SNS** at **50% (€12.50 actual)**, **80% (€20.00 actual & forecasted)**, and **100% (€25.00 actual & forecasted)**—plus optional 100% auto-stop Budget Action, free **AWS Cost Anomaly Detection**, **85% Free Tier alerts**, and mandatory cost tags (`Project=FDI`, `Env=mvp1`, `Owner`).
  - **Modal Native Cap *(MVP-1 Only, Not Core Product)***: Configure Modal's built-in **Spend Limit** and **Environment Budget** directly in Modal's *Usage & Billing* dashboard—zero custom billing watchdog in core code.
- **4-Endpoint On-Demand Warmup & 7 Cold-Start Controls**:
  - **Strictly On-Demand Manual Warmup (Never Scheduled)**: `POST /fdi-core/admin/ai-endpoints/warmup` (`202 Accepted` async) + `GET /fdi-core/admin/ai-endpoints/status` (`COLD | WARMING | READY`) wakes all **4 endpoints (`PARSER`, `LLM`, `VLM`, `EMBEDDING`) in parallel** right before a demo.
  - **7 Built-In Cold-Start Controls**: (1) `'WARMING_UP'` status + live heartbeats in `fdi_core.jobs`, (2) single-flight warmup lock per endpoint ID (prevents thundering herd), (3) strict split between transport/cold-start retries (Temporal non-blocking pause) and JSON-repair retries inside `LLMGateway`, (4) explicit `503 + Retry-After` on synchronous UI calls (zero silent degraded fallbacks), (5) async `202` warmup endpoint (no gateway timeouts), (6) parallel warmup + cold-start retry attached to **every** AI/parser Temporal activity (idempotent against mid-pipeline scale-down), and (7) bounded max wait (`180s` configurable → clean `AI_ENDPOINT_UNAVAILABLE` RFC 9457 error).

---

## 8. Next Step
1. **Milestone 0 (Active Now)**: Rotate exposed local credentials, enforce `.gitignore` + `gitleaks` CI secret gate, scrub local `master`/backup copies, and stand up the Terraform AWS foundation.
2. **Pre-Coding Sign-Off**: Line-by-line review and approval of the **`fdi_core` ER Data Model (Alembic `0001`)** and **`contracts/openapi-fdi-core.yaml` DTO contracts** before writing Milestone 1 application code.


---

## 9. Curated Regulatory & GAAP Onboarding Baseline Packs (Locked 2026-12-30)

> **Design Rule**: Official international and national accounting/supervisory frameworks are **pre-loaded deterministically** as curated, versioned `fdi_platform` baseline packs selected automatically by `country_code` (Tab 1) + `primary_gaap` (Tab 4). They are **never** auto-generated at onboarding by LLM-parsing raw EUR-Lex legal PDFs.

### A. Three-Layer Baseline & Overlay Model
1. **Layer 1 — Pre-Loaded Country + GAAP Baseline Pack (`fdi_platform`, keyed by `(country_code, primary_gaap)`)**:
   - **Authoritative Scope**:
     - **EU-Endorsed IFRS** (`Reg. (EU) 2023/1803`) + **IFRS 18** (`Reg. (EU) 2026/338`, effective Jan 2027) + **EBA FINREP** (`Sep 2027`) — drives the 93 canonical v2.0 fields, Operating/Investing/Financing P&L taxonomy readiness, and locked deterministic accounting checks `C-01..C-14`.
     - **National GAAP & Statutory Audit Law** (e.g., **Dutch Book 2 BW Art. 2:393/2:396** + mandatory **SBR** filing from Jan 1, 2026; **UK FRS 102**; **German HGB**) — drives local statutory synonym packs and deterministic statutory-audit requirement flags (e.g., 2-of-3 BW2 size criteria using extracted `totalAssets`, `revenue`, `employeesFte`).
     - **Supervisory Health & Assurance Baselines** (**EBA/GL/2020/06** Loan Origination & Monitoring + **IAASB ISA 570** Going Concern) — drives the 21 Neutral Health DMN ratios (`neutral-health-ifrs.dmn` live today; regional packs added in Sprint 5), statement-aging/assurance flags (`goingConcernParagraph`, `auditOpinion`), four-eyes approval, and WORM audit lineage.
   - **Explicit Boundary (Out of Neutral DMN)**: CRR III / CRD VI (`Reg. (EU) 2024/1623` RWA/PD/LGD/Output floors) and IFRS 9 ECL belong to the bank's downstream Risk Modeling engine (e.g. RSME 2.0), never Standalone FDI verdicts; AMLR/AMLD6, CSRD/ISSA 5000, CRA, and BCBS Internal Audit remain outside core financial spreading (optional metadata/Policy RAG reference only).
2. **Layer 2 — Tenant Editable Baseline + Bank Policy Overlay (`bank-policy-vX.dmn`, Sprint 5)**:
   - Banks can **both** edit cloned defaults from their pre-loaded country/GAAP baseline **and** layer proprietary bank credit policy formulas/thresholds (e.g., `Policy_v1.63.pdf` / BCR / internal UWC bands) on top.
   - **Locked Core**: Deterministic accounting reconciliation checks (`C-01..C-14`) remain strictly non-editable to protect mathematical integrity.
3. **Layer 3 — Mandatory Four-Eyes Approval Flow (Applies to ALL Edits)**:
   - **Every** modification—whether editing a pre-loaded baseline DMN rule or adding a bank policy overlay—creates a new versioned **`DRAFT`** DMN model, must pass automated **FEEL validation + Golden Test Vector dry-run**, and requires explicit **Credit Risk Officer (2nd Line) approval** (mutually exclusive from the **Admin** who authored/edited it) before becoming **`ACTIVE`**.
   - Optional **read-only Regulatory Reference RAG** (Sprint 5) can index official EUR-Lex / EBA / Overheid.nl reference PDFs alongside the tenant's own internal policy pack for clickable regulatory citations.

### B. Pack Delivery & Update Rule (Locked 2026-12-30)
- Baseline packs and their statutory updates (e.g., IFRS amendments, IFRS 18, FINREP, national GAAP changes) are **authored, Golden-Vector tested, versioned, and shipped as part of platform releases**. The platform **never** fetches regulatory documents from the web at onboarding or runtime, guaranteeing deterministic, offline-capable, fully auditable baselines with zero runtime drift.
- Each pack version records its official source URLs (EUR-Lex / EBA / national law) and the platform `release_tag` that shipped it.

### C. Phased Delivery
| Phase | Sprint | Scope |
|---|---|---|
| **Phase 1** | Sprint 4 kickoff | Documentation only (this section, `GEMINI.md`, product plan, memory log) + archive `docs/reviews/SPRINT_0_3_ARCHITECTURE_REVIEW.md`. No schema change. |
| **Phase 2** | Sprint 5 | Alembic `0003_baseline_pack_columns` (approved structured columns: `country_code`, `primary_gaap`, `effective_from`/`effective_to`, `source_references`, `release_tag` on `fdi_platform.default_dmn_templates`), onboarding pack resolution from Tab 1 + Tab 4, curated `NL_BW2_SBR` / `UK_FRS102` / `DE_HGB` packs, and baseline-pack list/view/clone/active/upgrade APIs. |

**Open decisions (Sprint 5 kickoff)**: tenant adoption of new pack releases (recommended: "upgrade available" + diff + CRO approval), source-template lineage columns on `fdi_core.dmn_models`, and country build order (recommended NL → UK → DE).

### D. Configurable Benchmark Test Cases & Champion-vs-Challenger Impact Testing (Locked 2026-12-30)
To mirror how European bank Model Risk / Credit Risk teams validate policy or baseline-pack upgrades before go-live (EBA/GL/2020/06 & PRA SS1/23), dry-run impact testing runs across **three configurable test layers**:
1. **Auto-Assigned Built-In Golden Vectors (Onboarding Tab 4)**: Selecting `(country_code, primary_gaap)` + **target borrower segments** (`SME_GENERAL`, `FOOD_AGRI`, `COMMERCIAL_REAL_ESTATE`, `STARTER`, `FACTORING`) and dry-run impact tolerance automatically assigns matching curated synthetic company profiles (our 22 universal IFRS vectors + country/GAAP edge cases such as Dutch *garantievermogen* / Book 2 BW audit-size thresholds, UK FRS 102, DE HGB).
2. **Custom & LLM-Synthesized Tenant Candidate Profiles (Onboarding Tab 4 / Admin Studio — Sprint 5)**: Admins can upload/edit custom reference company profiles **or** invoke the configured LLM (`LLMGateway`) to synthesize realistic, zero-PII candidate company profiles tailored to the tenant's `(country_code, primary_gaap, target_segments)` and edge-case criteria (e.g. stressed Dutch dairy farm, starter `< 3m`, cyclical German manufacturer). **Mandatory Deterministic Guardrail**: the LLM only drafts raw input figures; every candidate profile MUST pass locked `C-01..C-14` double-entry reconciliation (auto-repaired/rejected if unbalanced) and have its expected ratios computed deterministically by Apache KIE DMN 1.5—never by the LLM—before the Admin reviews and pins it to the tenant test suite.
3. **Real Portfolio Back-Testing via Pinned Verified Snapshots (Champion vs. Challenger — Sprint 5)**: Once live cases exist, Admins / Credit Risk Officers can pin frozen **Verified Snapshots** as benchmark test cases so every draft DMN or platform baseline upgrade automatically replays the active ("Champion") vs. draft ("Challenger") rules across real historical cases—showing exact ratio shifts, reference-band shifts (`WITHIN_REFERENCE ↔ OUTSIDE_REFERENCE`), and BCR impacts before CRO approval.
