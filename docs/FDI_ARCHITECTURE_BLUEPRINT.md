# FDI Architecture Blueprint & Build Plan

> **Document Status**: **CONSOLIDATED BLUEPRINT (Ready for Schema & DTO Consultation)** *(Zero code, DB schema, or API contract changes have been made)*
> **Date**: 2026-12-22
> **Locked Core Decisions**:
> - **Workflow & Approvals**: **Temporal** *(MIT; single-container on RDS Postgres in MVP, pluggable `ApprovalWorkflowPort` for Flowable/Operaton BPMN 2.0)*
> - **Declarative Policy Decisions**: **Apache KIE DMN 1.5** *(Apache-2.0; lightweight JVM REST wrapper hot-reloading `.dmn` XML + embeddable `@kie-tools/dmn-editor`)*
> - **Python Stack**: **FastAPI + Pydantic v2 + Temporal SDK + pure Python libraries** *(no Django, LangChain, or LlamaIndex)*
> - **Preservation Rule**: **100% of existing Policifer development** (`src/fin/`, `src/policifer/`, `config/fin/`, `fin.*` tables, and all 21 active `fin-api` routes serving Pega `Financial_1`) is preserved and extended additively.
> - **Product Plan**: [`docs/FDI_STANDALONE_PRODUCT_PLAN.md`](FDI_STANDALONE_PRODUCT_PLAN.md)

---

## 1. Visual Architecture Diagram (Component Reuse & Layer Map)

- **Green** = **Existing Policifer asset preserved as-is**
- **Amber** = **Existing Policifer service retrofitted (backwards-compatible with Pega `Financial_1`)**
- **Blue** = **New 100% OSI-permissive open-source component**

```mermaid
flowchart TD
    subgraph L1["Layer 1: Channels, Identity and Access Governance"]
        UI["FDI Studio Workbench (React + TypeScript + PDF.js + DMN Editor)"]
        SDK["Embeddable Web Components SDK"]
        PEGA["Existing Pega Financial_1 / Bank LOS (REST + Signed Webhooks)"]
        GW["API Gateway / Ingress (Caddy in MVP / Envoy or Traefik in Prod - TLS 1.3 and mTLS)"]
        IDP["Keycloak SSO (Apache-2.0 - OIDC/SAML, MFA, Tenant Claims)"]
        OPA["Open Policy Agent / OPA (Apache-2.0 - 4-Role RBAC, Portfolio Walls, Maker!=Checker)"]
    end

    subgraph L2["Layer 2: Sandboxed Ingestion and Configurable Sovereign AI Plane"]
        TEMP["Temporal Server and Python Workers (MIT - ID-Only Encrypted Payloads, Retries)"]
        DOC["Sandboxed Docling (MIT) + RapidOCR + openpyxl/defusedxml + ClamAV Sidecar"]
        TEX["Retrofitted table_extractor.py (PDF via Docling + Cell BBoxes + Injection Checks)"]
        VLLM["Configurable LLM Endpoint (MVP: Bedrock EU or Modal / Pilot: Self-Hosted EU vLLM)"]
        PROMPTREG["Immutable Prompt Registry (Postgres + Optional Masked Langfuse MIT - 3-Tier Inheritance)"]
        LLMGW["Retrofitted LLMGateway (Dynamic Prompt Resolution + Locked JSON Schema + xgrammar)"]
        BGE["Self-Hosted BAAI/bge-m3 Embeddings (MIT, 1024-d Drop-In on CPU or GPU)"]
        EMBGW["Retrofitted EmbeddingGateway (Configurable HTTP Client Replacing Modal RPC)"]
        POLRAG["Retrofitted src/policifer Policy RAG (Docling + BGE-M3 + VLM Figures)"]
    end

    subgraph L3["Layer 3: Deterministic Core Engine, Policy Decisions and Approvals"]
        FINAPI["Retrofitted fin-api FastAPI (All 21 Existing Routes + Additive MVP Extensions)"]
        AGG["Retrofitted CaseAggregator (Carry-Over, 3-Step Precedence, Row Remap, Conflict Cards)"]
        AST["Unified formula_eval.py AST Engine (Decimal, if_else, Golden Vectors) + Locked C-01..C-14"]
        REG["Existing CanonicalFieldRegistry (Dynamic Synonym Lexicon + Multi-Language Revisions)"]
        DMN["Apache KIE DMN 1.5 Decision Service (Apache-2.0 JVM - EXEMPT_IF, Thresholds, Staleness)"]
        APPR["Maker-Checker Approval Workflow (Temporal Human-Task Workflows + OPA SoD)"]
        SNAP["Verified Snapshot Sealer and 1-Click Exit Exporter (SHA-256 + External Anchor)"]
    end

    subgraph L4["Layer 4: Data Sovereignty, Storage, Secrets and Observability"]
        PG["Existing PostgreSQL 16 + pgvector (Non-Owner Role + FORCE RLS + SET LOCAL)"]
        WORM["Append-Only WORM Tables (5-W Hash-Chained Audit Log + Frozen Verified Snapshots)"]
        OBJ["S3-Compatible Object Storage (AWS S3 / SeaweedFS / Ceph + SSE-KMS + Object Lock)"]
        KMS["Secrets and KMS (MVP: AWS Secrets Manager / BYOC: OpenBao MPL-2.0)"]
        OBS["OpenTelemetry + Prometheus + Grafana + Bank SIEM + Admin KPI Metrics"]
        SUPPLY["Security CI Gate (gitleaks + Semgrep + Syft SBOM/AI-BOM + Trivy + Cosign + Dependency-Track)"]
    end

    UI --> GW
    SDK --> GW
    PEGA --> GW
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

    AGG --> AST
    AGG --> DMN
    AGG --> REG
    AGG --> PG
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

    class DOC,REG,PG reused
    class PEGA,TEX,LLMGW,EMBGW,POLRAG,FINAPI,AGG,AST retrofitted
    class UI,SDK,GW,IDP,OPA,TEMP,VLLM,PROMPTREG,BGE,DMN,APPR,SNAP,WORM,OBJ,KMS,OBS,SUPPLY newcomp
```

---

## 2. End-to-End Runtime & Maker-Checker Approval Flow

```mermaid
sequenceDiagram
    actor Spec as Financial Specialist
    actor Maker as Schema/Policy Admin (Maker)
    actor Checker as Risk Approver (Checker)
    participant Auth as Keycloak + OPA
    participant API as Retrofitted fin-api
    participant WF as Temporal Workflow Engine
    participant AI as Sandboxed Docling + vLLM + BGE-M3
    participant Core as Aggregator + AST + KIE DMN
    participant DB as Postgres 16 (FORCE RLS + WORM)

    Note over Spec,DB: Track A — Multi-Year Case Analysis and Verified Snapshot
    Spec->>Auth: Authenticate via Bank SSO (OIDC/SAML)
    Auth-->>Spec: JWT (tenant_id, role=SPECIALIST, portfolio_ids)
    Spec->>API: Open Corporate Case (entity_type=CORPORATE) + Upload Docs
    API->>DB: Carry over prior Verified Snapshots (fill order: Snapshot -> Doc -> Missing)
    API->>WF: Start Durable Ingestion Workflow (ID-only encrypted payload)
    WF->>AI: Pre-Flight Readiness Check (if COLD/WARMING: mark job WARMING_UP, pause via Temporal timer, retry once READY)
    WF->>AI: ClamAV + Sandboxed Docling + Injection Check + Active Prompt & Synonyms + BGE-M3
    AI-->>WF: Structured rows, bboxes, confidences, mapping_runs (pinned prompt_sha256 + model)
    WF->>Core: 3-Step Precedence + Conflict Detection + Locked C-01..C-14 + Neutral 21 Ratios (AST)
    Core->>DB: Persist case_financial_state, exceptions (Tier 1/2/3), Conflict Cards
    Spec->>API: Resolve Tier 1 items (Row Remap/Split, Conflict Pick, or 5-W Override Lock)
    API->>DB: Append hash-chained 5-W entry to override_audit_log (materiality check on large edits)
    API->>Core: Instant recalculation (AST Math + KIE DMN Policy Overlay if toggled ON)
    Spec->>API: Freeze Verified Financial Health Snapshot (0 Tier 1 blockers required)
    API->>DB: Write immutable SHA-256 sealed snapshot + anchor hash head to S3 Object Lock

    Note over Maker,DB: Track B — Governed Formula, Policy Pack, Synonym and Prompt Change (Mandatory 4-Eyes SoD)
    Maker->>API: Edit Formula / DMN Policy Pack / Synonym Lexicon OR Draft New Prompt Version
    API->>Core: Run Automated Gate (Formulas: 4-Layer + Golden Vectors | Prompts: Linter + Schema + Golden-Filing & Red-Team)
    Core-->>Maker: Return Before/After Numeric or Extraction Precision/Recall Diff
    Maker->>WF: Submit Draft for Mandatory Human Checker Approval
    WF->>Checker: Route to Approval Inbox with Diff Report (Zero Live Impact Until Approved)
    Checker->>Auth: Approve Action (OPA enforces actor_id != maker_id and role=CHECKER)
    Auth-->>WF: SoD Verified
    WF->>DB: Promote immutable version to ACTIVE (Zero Redeploy; 1-Click Rollback; In-Flight Cases Pinned)
```

---

## 3. Core Architecture Stack & Locked Engine Choices

| Capability | Locked / Recommended Choice | License | Role & Rationale |
| :--- | :--- | :--- | :--- |
| **API & Python Stack** *(LOCKED)* | **FastAPI + Pydantic v2 + Python 3.12 + pure Python libraries** (`psycopg3`, `Alembic`, `httpx`, `docling`, `openpyxl`, `defusedxml`, `jsonschema`, `PyYAML`) | MIT / BSD | Reuses all 21 existing routes; deliberately avoids heavy frameworks (Django, LangChain, LlamaIndex) for low CVE surface and deterministic auditing. |
| **Workflow & Approval Engine** *(LOCKED)* | **Temporal** *(single-container `auto-setup` on RDS Postgres in MVP; scales to cluster at enterprise load)* | **MIT** | Native Python SDK for durable ingestion, retries, and Phase 2 bulk fan-out; handles 5 fixed Maker-Checker flows via Signals + Postgres Inbox behind `ApprovalWorkflowPort` *(swappable to Flowable/Operaton BPMN 2.0)*. |
| **Decision Management Engine** *(LOCKED)* | **Apache KIE DMN 1.5** *(lightweight JVM REST wrapper hot-reloading `.dmn` XML from Postgres + embeddable `@kie-tools/dmn-editor`)* | **Apache-2.0** | OMG DMN 1.5 standard for `EXEMPT_IF`, threshold bands, staleness limits, precedence, custom bank validation conditions, and policy-only metrics. |
| **Math & Accounting Engine** *(LOCKED)* | **Locked `checks.py` (`C-01..C-14`)** + **Unified `formula_eval.py` AST Engine** | Internal / PSF | Zero `eval()`; `Decimal` precision, `if_else(...)`, `(t-1)` lag, DAG/unit checks, and Golden Test-Vector dry-runs. |
| **Document Parsing & OCR** | **Docling** + **RapidOCR / Tesseract** + **openpyxl/defusedxml** + **ClamAV** sidecar | **MIT** / **Apache-2.0** | Sandboxed worker (no network egress, read-only FS); extracts complex European tables + cell bounding boxes while screening for malware and hidden-text injection. |
| **Configurable LLM & VLM** | **Admin-Studio-configurable OpenAI-compatible HTTPS Endpoints + Thin Python Invoker**: **LLM** (`Mistral-Small-3.2-24B`, GPU via vLLM + `xgrammar`) & **VLM** (`Qwen2.5-VL-7B/32B`, GPU via vLLM) — hosted on **Modal (scale-to-zero)** or **AWS Bedrock EU** in MVP -> **self-hosted EU vLLM / BYOC** for bank pilots | **Apache-2.0** | One thin Python invoker reads `(endpoint_url, api_key, model_name, compute_tier)` from Admin Studio; zero `modal` SDK dependency in core AWS containers; mandatory Bearer-token auth + Golden-Set parity gate before bank pilot. |
| **Self-Hosted Embeddings** | **`BAAI/bge-m3`** (`1024-d`, standard OpenAI-compatible `/v1/embeddings` HTTPS endpoint on CPU or Modal scale-to-zero GPU) | **MIT** | Exact `1024-d` drop-in for `fin.case_chunks`; multilingual; eliminates `jina-embeddings-v3` (`CC-BY-NC-4.0`) license trap and `trust_remote_code=True` RCE risk. |
| **Prompt Registry & Eval** | **PostgreSQL `fin.prompt_registry`** + optional self-hosted **Langfuse v3** *(masked/metadata-only or omitted in bank deployments)* | **PostgreSQL** / **MIT** | Decouples all 12 prompts from container rebuilds; separates Synonym Lexicon updates from prompt edits; mandatory Golden-Filing eval + Maker-Checker promotion. |
| **Database, Storage, Identity & KMS** | **PostgreSQL 16 + `pgvector`** (`FORCE RLS`), **S3-API** (AWS S3 / SeaweedFS / Ceph + Object Lock), **Keycloak + OPA**, **AWS Secrets Manager / OpenBao (MPL-2.0)** | OSI-Permissive | Avoids AGPL-3.0 (MinIO), non-OSI (Camunda 8), and BSL (HashiCorp Vault) license traps. |
| **Standalone UI** | **React 19 + TypeScript + PDF.js + TanStack Table + `@kie-tools/dmn-editor`** | **MIT** / **Apache-2.0** | Turnkey **FDI Studio** + embeddable Web Components SDK; Pega remains a first-class REST consumer. |

---

## 3B. Prompt Versioning, Synonym Isolation & Human-in-the-Loop Governance

1. **Dynamic Synonym Lexicon vs. Prompt Reasoning**: Missed figures caused by regional accounting labels are fixed via Specialist Row Remap -> Maker-Checker promotion into `CanonicalFieldRegistry` (injected as `{{synonyms}}` / `{{canonical_fields}}`), without touching prompt text or redeploying code.
2. **Immutable DB Prompt Registry (`fin.prompt_registry`)**: All 12 prompts move out of hardcoded disk reads into versioned, signed DB rows (`prompt_key`, `version`, `sha256`, `template_text`, `scope`, `status`), resolved dynamically by `LLMGateway` (Git files kept only as fail-safe fallback). Every `mapping_runs` row and Verified Snapshot pins `prompt_version + prompt_sha256 + model_version`.
3. **Hard API Contract Isolation & 3-Tier Inheritance**: Output JSON schemas (`response_format`, `xgrammar`, `jsonschema`) stay **code-locked**; prompts compose dynamically (*Locked Platform Safety Header* -> *Country/GAAP Pack* -> *Optional Tenant Appendix*).
4. **Mandatory 4-Eyes Promotion & Rollback**: `DRAFT` -> Automated Linter + Golden-Filing Regression Eval + LLM Red-Team Check -> **Human Checker Approval** (`OPA` enforces `maker != checker`) -> `ACTIVE` (zero redeploy + 1-click rollback).

---

## 3C. Hexagonal Port & Adapter Decoupling Contract (Swappable Engines)

Core business modules under `src/fin/` import **only Python `typing.Protocol` Ports and canonical DTOs**—never `temporalio`, KIE DMN XML helpers, `modal`, or vendor SDKs directly:

| Port Interface | Core Contract | Locked MVP Adapter | Swappable Future Adapters |
| :--- | :--- | :--- | :--- |
| **`IngestionWorkflowPort`** | `start_ingestion`, `get_status`, `cancel` | **Temporal Python SDK** | Celery/Dramatiq, Flowable OSS, Step Functions |
| **`ApprovalWorkflowPort`** | `submit_for_approval`, `record_decision`, `list_pending` | **Temporal Signals + Postgres Inbox** | **Flowable OSS** or **Operaton** (BPMN 2.0) |
| **`PolicyDecisionPort`** | `evaluate_policy`, `validate_and_publish` | **Apache KIE DMN 1.5 REST Service** | GoRules ZEN Engine, external bank decision API |
| **`LLMProviderPort` & `VLMProviderPort`** | `invoke_llm(task, messages, locked_schema)` & `invoke_vlm(task, images, messages, locked_schema)` *(single thin Python invoker routing GPU/CPU tasks via config)* | **`LLMGateway`** *(Bearer-authenticated OpenAI-compatible HTTPS client reading Admin Studio URL + Key; MVP on Modal vLLM / Bedrock EU)* | Self-Hosted EU vLLM (`Mistral-Small-3.2-24B` + `Qwen2.5-VL`), Azure OpenAI EU, Bank BYOC GPU |
| **`EmbeddingProviderPort`** | `embed(texts, task) -> list[vector_1024]` | **`EmbeddingGateway`** *(Bearer-authenticated `/v1/embeddings` HTTPS client for `BAAI/bge-m3` on CPU or Modal)* | `multilingual-e5-large-instruct` (MIT, 1024-d) or bank embedding API |
| **`DocumentParserPort`** | `parse_tables_and_text(bytes, mime) -> CanonicalDocAST` | **Sandboxed Docling + RapidOCR + openpyxl** | XBRL/SBR parser, alternate OCR |
| **`StoragePort`** | `put/get_object(tenant_prefix, key)`, `test_connection()` | **Admin-Studio-Configured Document Repository** *(Admin sets `repository_name`/bucket, `region`, optional `endpoint_url`, `base_prefix`, and vaulted `credential_ref`/IAM role in Admin Portal; pipeline resolves bucket dynamically—never caller-supplied)* | AWS S3, SeaweedFS, Ceph RGW, Azure Blob, or Bank BYOC Object Store |
| **`AuthzPolicyPort`** | `authorize(jwt, action, resource)` | **Keycloak OIDC + OPA (Apache-2.0)** | Bank-native IdP / RBAC engine |

---

## 3D. Formula Registry Structure & 4 Verified Scope Fixes

Code audit of `config/fin/ratio_registry.yaml`, `config/fin/canonical_fields.yaml`, `src/fin/validation/checks.py`, and `src/fin/ratios/ratios.py` confirmed all **21 universal health ratios** and **11 derived fields** follow sound IFRS/European math, with **3 structural upgrades** and **4 specific fixes** locked for Milestone 1:

1. **Clean 3-Layer Split**:
   - **Locked Accounting Identities (`C-01..C-14`)**: Fixed in `checks.py`, visible read-only in Admin Studio (custom bank validation conditions live in Apache KIE DMN).
   - **Neutral Formula Catalog (`fin.formula_catalog`)**: Holds the 11 derived fields + 21 universal ratios with immutable IFRS `default_formula` always visible alongside Admin edits—zero `TEST-CRP-001` references and zero policy thresholds.
   - **Apache KIE DMN 1.5 Policy Packs**: Holds all `thresholds`, `uwc_id`, `clause`, `EXEMPT_IF`, and the 5 policy-only metrics (`BCR_HISTORICAL`, `BCR_PROJECTED`, `DEBTOR_CONCENTRATION`, `OPERATING_HISTORY_YEARS`, `FIGURES_TIMELINESS_MONTHS`).
2. **Retire Hardcoded Ratio Methods**: Replace the 1,777-line hardcoded methods and 3 `if/elif` threshold branches in `ratios.py` with the single **`formula_eval.py` AST engine** + **Apache KIE DMN**.
3. **AST Helper Upgrades**: Add safe `if_else(...)` (fixing `guaranteeCapital` where `(where subordinated_to_bank == true)` is currently stripped by regex), `Decimal` precision for monetary totals, and date math (`days_between` / `months_between` or DMN FEEL native dates).
4. **Four Formula & Scope Fixes**:
   - **`BCR_HISTORICAL` & `BCR_PROJECTED`**: Remove from default Neutral View; govern formula and thresholds strictly inside the bank's Policy Pack (eliminating the `TEST-CRP-001` input/DSCR-threshold mismatch).
   - **`DEBT_TO_EBITDA` in Neutral View**: Return **`OK` with numeric value** when no Policy Pack is attached (only evaluate `isCyclicalSector` / `POLICY_UNDEFINED` under an active Policy Overlay).
   - **EU/UK Naming Neutrality**: Keep `kvkRegistrationDate` as a Pega-compatible alias alongside generic `companyRegistrationDate` (UK Companies House / DE Handelsregister).
   - **Corporate-Only Guardrail**: Wire `legalForm.is_natural_person` to enforce corporate-only MVP scope (EU AI Act boundary).

---

## 3E. Tenant Onboarding & First-Run Configuration Workflow

Whenever Standalone FDI is deployed or provisioned for a new tenant (bank), a guided **Tenant Onboarding Workflow** (Temporal provisioning workflow + Admin Studio First-Run Wizard + optional bootstrap script) completes and verifies all configuration points before moving the tenant from `ONBOARDING` -> `ACTIVE`:

1. **Identity, SSO & 4-Role RBAC**: Configure Keycloak OIDC/SAML IdP, map the 4 roles (`Specialist`, `Admin Maker`, `Risk Checker`, `Auditor`), and set Maker-Checker SoD (`ON` by default).
2. **Document Storage Repository (`StoragePort`)**: Either run the **bootstrap script** to auto-create a tenant bucket/prefix with SSE-KMS + Object Lock, **or** register the bank's existing bucket (`repository_name`, `region`, optional `endpoint_url`, vaulted `credential_ref`) and pass `test_connection()`.
3. **AI & Embedding Endpoints**: Register configurable LLM, VLM, and `BAAI/bge-m3` endpoint URLs + vaulted Bearer keys (Modal / Bedrock EU / self-hosted EU vLLM / BYOC) and verify readiness.
4. **GAAP, Schema & Neutral Formula Seeding**: Select primary GAAP (`NL` / `IFRS` / Phase 2 packs) and currency; seed the tenant's 53 core fields (`fin.canonical_fields`) and 21 neutral health ratios (`fin.formula_catalog`).
5. **Prompt Registry Baseline**: Seed immutable v1.0 platform prompts + Country/GAAP disambiguation pack into `fin.prompt_registry`.
6. **Optional Policy Pack (Skip for Positive-Path Default)**: Leave empty to launch immediately in Neutral Health mode, or upload the bank's initial policy bundle + Apache KIE DMN rules for Checker sign-off.
7. **Automated Go-Live Gate**: Verify `FORCE RLS` tenant isolation + 1 Golden-Vector smoke test, then flip tenant status to `ACTIVE` *(live case creation stays blocked until mandatory steps 1–5 pass)*.

---

## 4. Existing Policifer Development Preservation Audit (Zero Work Lost)

| Existing Module / Artifact | Preservation & Retrofit Plan |
| :--- | :--- |
| `src/fin/api/app.py` & `schemas.py` *(21 routes)* | **100% Backwards-Compatible**: Drop Modal wrapper; add Keycloak JWT + OPA + `FORCE RLS`; route `POST /v1/jobs` to Temporal; add additive fields/routes for Row Remap, Carry-Over, Conflicts, Snapshots, Policy Packs, Prompts, Approvals & KPIs. |
| `src/fin/orchestrator/job_runner.py` | Wrap 7 pipeline steps as idempotent **Temporal Activities**; add HMAC-SHA256 webhook signing + egress allow-list + carry-over check. |
| `src/fin/preprocess/` & `src/fin/extraction/` | Keep XLSX/CSV & scale/period logic; upgrade PDF path from `pypdf` regex to **sandboxed Docling + RapidOCR** with bounding boxes & hidden-text injection checks. |
| `src/fin/mapping/` *(6 modules)* | Wire existing `fin.corrections` into Row-Level Remap -> Synonym Lexicon Maker-Checker promotion; add multi-language synonym packs. |
| `src/fin/validation/` & `src/fin/ratios/` | Keep `C-01..C-14` locked in `checks.py`; unify derived + ratio math on upgraded `formula_eval.py` AST + Golden Vectors; wire `CaseAggregator` to 3-Step Precedence, Conflict Cards, Cell Locks & Apache KIE DMN. |
| `src/fin/llm/` & `src/fin/embedding/` | Keep `LLMGateway` (add Admin-Studio-configurable endpoints + `PromptRegistry` + locked schemas); switch `EmbeddingGateway` to HTTP `BAAI/bge-m3` (MIT, 1024-d, no `trust_remote_code`). |
| `src/policifer/` & `001_create_fin_schema.sql` | Containerize Policy RAG on Docling + `BGE-M3` to feed Policy Packs; keep all 17 existing `fin.*` tables intact and apply strictly additive `002_*.sql` after consultation. |

---

## 5. Application Security, Threat Model, Vulnerability Management & EU AI Act Controls

### A. 6 Explicit Trust Boundaries & Data Classification
| Boundary | Crossing Input | Mandatory Security Controls |
| :--- | :--- | :--- |
| **TB1 — Edge / LOS -> API Gateway** | API calls, JWTs, webhook URLs | TLS 1.3, Keycloak OIDC JWT validation, explicit CORS, per-tenant rate & upload-size/page caps, webhook SSRF egress allow-list (block RFC1918/metadata IPs) + HMAC-SHA256 signing. |
| **TB2 — API -> Object Store & Parser Workers** | Untrusted PDF/XLSX/CSV/EML files | Server-derived per-tenant S3 keys (never caller-supplied bucket/key), UUID sanitized filenames (block path traversal), ClamAV scan, MIME sniffing, zip-bomb caps, `defusedxml`, isolated parser container (no egress, read-only FS, seccomp, non-root). |
| **TB3 — Parsed Text -> LLM / VLM** | Attacker-controllable document text/images | AI outputs **row IDs only (never numbers)**; locked JSON schemas + `xgrammar`; hidden/tiny/off-page text detection in Docling; explicit untrusted-content delimiters; confidence cap + Tier 1 routing on injection patterns; Garak/PyRIT red-teaming per prompt version. |
| **TB4 — Policy PDFs -> Policy Pack Compiler** *(Phase 2)* | Policy documents | Compiled DMN rules are **draft proposals only**; Checker reviews clause-to-rule diff; DMN schema validation (no arbitrary code execution); never auto-activated. |
| **TB5 — Workers -> Model & Package Registries** | Weights, Python/npm packages | Remove `trust_remote_code=True`; pin model commits by SHA; safetensors-only (block pickle); internal model mirror; ModelScan + Syft SBOM/AI-BOM + Trivy + Cosign. |
| **TB6 — Tenant A <-> Tenant B** | DB queries, Temporal, traces, S3 | Non-owner DB role + **`FORCE ROW LEVEL SECURITY`** + **`SET LOCAL app.tenant_id`** per transaction + cross-tenant CI tests; Temporal **ID-only encrypted payloads**; Langfuse masked/metadata-only (or omitted in bank deploys); per-tenant S3 prefixes. |

### B. Code Security & Audit Hardening Backlog (First Task of Milestone 0)
- **P0 Credential Hygiene (First Task of Next Dev Cycle)**: Rotate live Postgres password and AWS/API keys; add `.gitignore`, remove `.env` from local git tracking, scrub local history, refresh stale `github-backup/policifer`, and enforce `gitleaks` pre-commit + CI gate. *(GitHub `origin/main` was verified clean.)*
- **Fix Live Code Findings `F-02`–`F-09`**: Fix IDOR on `GET /v1/jobs/{job_id}` (missing tenant filter), remove caller-controlled `s3_bucket`/`s3_key`, sanitize `file_name` path traversal, encrypt/vault `webhook_secret` + add SSRF/HMAC controls, remove `trust_remote_code=True` & CC-BY-NC Jina v3, gate `DELETE ?force=true`/`POST /reset` behind Admin Maker-Checker, remove `CORS *`, and classify/retain `mapping_runs.raw_response`.
- **Audit & Insider Hardening**: Anchor Postgres WORM hash-chain head periodically to **S3 Object Lock / RFC 3161**; enforce materiality dual-control on large specialist overrides before snapshot freeze; require step-up MFA + dual control + SIEM alert on 1-click tenant-wide exit export.

### C. Vulnerability Management, Admin Security Portal & EU/UK Regulatory Program
- **CI/CD & Scheduled Continuous Scanning**: `gitleaks` (MIT) + Semgrep/Bandit (SAST) + **Syft** (CycloneDX SBOM + **AI-BOM** covering Python, Node/React, JVM/KIE DMN, OS layers & pinned model weights) + **Cosign** signing + **OWASP Dependency-Track (Apache-2.0)** & scheduled nightly **Trivy / OSV-Scanner** jobs continuously scanning every deployed package against NVD/OSV/GHSA advisories + OWASP ZAP (DAST) + **Garak/PyRIT** (LLM red-teaming).
- **Admin Portal Vulnerability & SBOM Monitor (`/v1/admin/security/vulnerabilities`, `/v1/admin/security/sbom`)**: Built-in **Security & Supply-Chain** view inside Admin Studio (backed by Dependency-Track REST API, visible to `Admin` and `Auditor`) displaying live severity counts (`Critical/High/Medium/Low`), SLA countdowns, exact affected service/package/CVE/fixed-version, VEX triage status, immediate alert banners + SIEM notifications on newly disclosed CVEs, and **1-click CycloneDX SBOM + VEX export** for EU CRA / DORA bank audits.
- **Acceptance & Compliance Targets**: **OWASP ASVS 5.0 Level 2** (Level 3 for auth, audit, tenant isolation); SLAs (Critical 7d / High 30d / Medium 90d); **DORA** resilience, SIEM, TLPT & exit portability; **EU CRA** ENISA vulnerability reporting readiness for BYOC/on-prem releases; **EBA/GL/2019/04 & 2020/06 + BCBS 239**; **UK PRA SS1/23 & FCA/PRA PS21/3**; **GDPR / UK GDPR**; **NIS2 / eIDAS 2.0**.

### D. EU AI Act Classification Record
- **Corporate-Only Technical Enforcement in MVP**: Enforce `entity_type = CORPORATE` on counterparties; technically block `is_natural_person == true`, personal income tax (`IB`), and private credit bureau (`BKR`) documents until legal opinion + DPIA approves natural-person processing (avoiding Annex III 5(b) and Art. 6(3) profiling triggers).
- **Mandatory Non-High-Risk Obligations**: Maintain written **Art. 6(3)** preparatory-task assessment + **Art. 49(2)** EU database registration; provide **Art. 4** AI literacy training materials; label AI-generated narratives per **Art. 50**; enforce a **narrative guardrail linter** blocking evaluative creditworthiness language (*"creditworthy"*, *"approve/decline"*) and deliver bank model/system cards with per-stratum accuracy metrics.

---

## 6. High-Level API & Additive Schema Preview (Read-Only Consultation)

- **Existing 21 `fin-api` Routes**: 100% preserved for Pega `Financial_1` (additive query params/DTO fields + internal upgrades only).
- **8 New MVP Phase 1 Route Groups**: (1) Row-Level Remap & Mapping Trail (`/rows`, `/remap`, `/promote-synonym`), (2) Exceptions, Conflict Cards & 5-W Audit (`/exceptions`, `/conflicts/{cid}/resolve`, `/waive`, `/audit-trail`), (3) Counterparty Carry-Over (`/counterparties`, `/carry-over/{preview|apply}`), (4) Verified Snapshots & Exit Export (`/snapshots/freeze`, `/export`, `/exit-export`), (5) Admin Formula Studio & DMN Policy Packs (`/formula-catalog/ratios`, `/dry-run`, `/policy-packs`, `/sandbox-test`), (6) Prompt Registry & Eval (`/prompts`, `/evaluate`, `/rollback`), (7) Maker-Checker Approval Inbox (`/approvals/pending`, `/{approve|reject}`), (8) Missing-Doc Chaser, Tenant Onboarding Wizard, Admin Endpoint/Storage/Security Config, Warmup & KPIs (`/missing-documents`, `/admin/onboarding/*`, `/admin/ai-endpoints`, `/admin/ai-endpoints/warmup`, `/admin/ai-endpoints/status`, `/admin/storage-repositories`, `/admin/security/vulnerabilities`, `/admin/security/sbom`, `/admin/metrics/kpis`).
- **Additive Migration `002_*.sql` (Pending Consultation)**:
  - *Extend existing tables*: `fin.jobs` (add `'WARMING_UP'` to `status` `CHECK`), `fin.documents` (`counterparty_id`, `ingestion_source`, `source_trust_tier`, `assurance_type`, `integrity_status`, expanded `doc_class`), `fin.case_financial_state` (`scenario`, `carried_from_snapshot_id`, `is_override_locked`, `override_lock_tier`, `conflict_state`), `fin.mapping_runs` (`prompt_sha256`), `fin.case_chunks` (multi-language FTS), `fin.corrections` (`scope`, `approval_status`).
  - *Add new tables*: `fin.counterparties` (`entity_type`), `fin.cases`, `fin.row_mappings`, `fin.override_audit_log` *(WORM hash-chained)*, `fin.formula_catalog`, `fin.policy_packs`, `fin.policy_pack_documents`, `fin.prompt_registry`, `fin.prompt_eval_runs`, `fin.verified_snapshots` *(WORM SHA-256 sealed)*, `fin.approval_requests`, `fin.case_missing_docs`, `fin.ai_provider_configs`, `fin.storage_repository_configs` *(non-secret metadata + KMS/Secrets Manager credential ref)*, `fin.kpi_events` + **`FORCE ROW LEVEL SECURITY`** on every tenant table.

---

## 7. Phased Build Roadmap & AWS Lean MVP Deployment Profile

### A. 5-Milestone Zero-Disruption Build Plan

```mermaid
flowchart LR
    M0["M0: Security Hardening and AWS Foundation (Rotate Secrets, Fix F-01..F-09, Docker/AWS, Temporal, Keycloak/OPA, BGE-M3 - Pega Green)"]
    M1["M1: Schema 002 and Core Engines (FORCE RLS, Sandboxed Docling, Unified AST + Golden Vectors, KIE DMN 1.5, Prompt Registry, Carry-Over, Remap, 5-W Audit)"]
    M2["M2: Governance and Audit Exit (4-Role RBAC, Temporal Maker-Checker Inbox, Verified Snapshot + S3 Object Lock Anchor, 1-Click Export, KPIs)"]
    M3["M3: FDI Studio UI and Bank Pilot Gate (React Workbench + PDF.js BBoxes + DMN Editor, Public + Synthetic Golden Pack, Self-Hosted vLLM Parity, CRA SBOM/Trivy/Cosign)"]
    M4["M4: Phase 2 Market Expansion (Live SBR/XBRL, PSD2, Accounting/Registry/Bank ERP Connectors, Multi-PDF DMN Compiler, Bulk Portfolio Screening)"]

    M0 --> M1 --> M2 --> M3 --> M4

    style M0 fill:#d6eaf8,stroke:#1f618d,stroke-width:2px,color:#111111
    style M1 fill:#fff3cd,stroke:#d39e00,stroke-width:2px,color:#111111
    style M2 fill:#d4edda,stroke:#2e7d32,stroke-width:2px,color:#111111
    style M3 fill:#e8daef,stroke:#6c3483,stroke-width:2px,color:#111111
    style M4 fill:#f2f3f4,stroke:#566573,stroke-width:2px,color:#111111
```

### B. AWS Ultra-Lean MVP-1 Deployment Profile (`<= €25/month`, Swappable to Enterprise Scale)
- **Ultra-Lean MVP-1 Host (`t4g.medium` — 2 vCPU, 4 GB RAM + 4 GB EBS Swap Safety Net)**:
  - *Why `t4g.medium` (4 GB) over `t4g.small` (2 GB)*: Running Temporal (~600 MB) + JVM Apache KIE DMN (`-Xmx512m`, ~700 MB RSS) + FastAPI/worker (~400 MB) + Postgres 16 (`pgvector`, ~400 MB) + Keycloak/OPA/Caddy (~600 MB) uses ~2.7 GB active RAM; a 2 GB `t4g.small` would continuously thrash swap, whereas a 4 GB `t4g.medium` leaves clean headroom.
  - **Staying Strictly `<= €25/month` in AWS (`eu-central-1` Frankfurt)**:
    - Run **PostgreSQL 16 + `pgvector` inside Docker on the EC2 host** with automated encrypted `pg_dump` backups to S3 (deferring managed RDS ~$17/month until Pilot/Prod).
    - Schedule **auto-stop overnight / start on-demand before demos** on the EC2 host (~10–12 hrs/day active = **~€11–14/month** instead of ~€25/month 24/7; 30 GB gp3 EBS + S3 + Secrets Manager = **~€4–5/month**).
    - Offload **all heavy AI compute (LLM `Mistral-Small-3.2-24B`, VLM `Qwen2.5-VL`, and `BAAI/bge-m3` embeddings)** to **Modal scale-to-zero HTTPS endpoints** (~€2–5/month on sample MVP calls, covered initially by Modal starter credits).
    - Run heavy security scanners (**Trivy / Syft / OSV-Scanner**) via scheduled CI workflows in MVP-1 and promote **RDS, ClamAV, OWASP Dependency-Track, and larger EC2/Kubernetes** with **zero code changes** for Bank Pilot/Prod.
- **Mandatory AWS Cost Guardrail (`€25/month` Best-Practice Budget & Kill-Switch Rules)**:
  - **AWS Budgets** (free tier) capped at **$27 USD (~€25/month)** routing via **Amazon SNS** push/email/SMS notifications at **50% (€12.50 actual)**, **80% (€20.00 actual & forecasted)**, and **100% (€25.00 actual & forecasted)**—plus an optional **AWS Budget Action** at 100% to auto-stop the MVP EC2 instance if spend breaches the cap.
  - **Companion FinOps Best Practices**: Enable free **AWS Cost Anomaly Detection** (daily/immediate spike alerts), **AWS Free Tier 85% usage alerts**, and mandatory **cost-allocation tags** (`Project=FDI`, `Env=mvp1`, `Owner`).
  - **Modal Native Cap *(MVP-Only Safeguard, Not Part of Core Product)***: Configure Modal's built-in **Spend Limit** (hard net out-of-pocket cap that auto-halts workloads) and **Environment Budget** directly in Modal's *Usage & Billing* dashboard—no custom Modal billing watchdog built into the core application.
- **Configurable LLM, VLM & Embedding Endpoints via Thin Python Invoker**:
  - Deploy **3 OpenAI-compatible HTTPS endpoints on Modal** for scale-to-zero MVP economics (zero idle GPU bill): (1) **LLM** (`Mistral-Small-3.2-24B` on GPU via vLLM + `xgrammar`), (2) **VLM** (`Qwen2.5-VL` on GPU via vLLM for complex tables/scanned pages/policy diagrams), and (3) **Embeddings** (`BAAI/bge-m3` on CPU or lightweight GPU).
  - Core AWS services invoke all three through **one lightweight Python adapter function** inside `LLMGateway` / `EmbeddingGateway` that reads `(endpoint_url, api_key, model_id, compute_tier)` from Admin Studio (`fin.ai_provider_configs`) over standard HTTPS—so **zero `modal` SDK imports** live inside your AWS FastAPI/Temporal containers.
  - **Security, Warmup & Parity Guardrails**: Enforce mandatory strong Bearer tokens on every Modal endpoint (eliminating `"dummy_key"`), expose a **strictly on-demand Warmup API (never scheduled)** (`POST /v1/admin/ai-endpoints/warmup` + `GET /v1/admin/ai-endpoints/status` -> `COLD | WARMING | READY`) so you can manually trigger a cold start right before a demo with zero idle GPU spend, **and build automatic cold-start pause & retry into Temporal and `LLMGateway`** (a pre-flight `ensure_endpoints_ready` activity detects `COLD`/`WARMING` or `502/503/504`/timeout responses, marks `fin.jobs` as `WARMING_UP`, pauses non-blockingly via a Temporal timer up to a configurable max wait like 180s, and automatically retries once `READY`; synchronous UI calls return `503 + Retry-After` for graceful client auto-retry). Restrict Modal strictly to **zero-PII public/synthetic MVP data** unless Modal's EU residency & DORA/DPA compliance is verified, and run a 1–2 day Golden-Set parity check on self-hosted EU AWS vLLM (`g6.xlarge`/`g6e.xlarge`, ~$25–50) or bank BYOC before any live bank pilot.

- **Cold-Start Failure Points Identified & Rectified (7 Controls)**:
  1. **`fin.jobs.status` Constraint (`001_create_fin_schema.sql:19`)**: Currently rejects `'WARMING_UP'` -> **Rectified**: add `'WARMING_UP'` to `fin.jobs.status` `CHECK` in Migration `002` and emit live heartbeat timestamps so Pega/UI never mistakes a cold start for a hung job.
  2. **Thundering Herd on Multi-File Upload**: 3 parallel uploads hitting a cold Modal endpoint can spawn 3 redundant GPUs or hit `429` -> **Rectified**: enforce a **single-flight warmup lock** per endpoint ID so one probe wakes the container while sibling workflows wait cleanly for `READY`.
  3. **Transport vs. Schema Retry Bug (`gateway.py:138`, `llm.yaml:10`)**: Currently `timeout_s: 60` + `max_retries: 1` appends timeout errors into LLM `messages` -> **Rectified**: strictly separate transport/cold-start errors (`ConnectTimeout`, `ReadTimeout`, `502/503/504`, handled by Temporal non-blocking pause/backoff) from JSON-repair retries inside `LLMGateway`.
  4. **Silent Degraded Fallbacks (`app.py:922`, `registry.py:170`)**: Cold-start timeouts currently fall back silently to fake `0.88` FTS scores or 1-word synonyms -> **Rectified**: keep **`BAAI/bge-m3` always warm on the EC2 CPU host** (zero search cold starts), and return explicit `503 + Retry-After` (never silent degraded output) on synchronous LLM calls (`/generate-synonyms`, `/validate-formula` NL path) so the UI pauses and retries cleanly.
  5. **Reverse Proxy & Pega 30–60s Sync Timeouts**: Blocking inside a warmup HTTP call would time out gateways -> **Rectified**: make `POST /v1/admin/ai-endpoints/warmup` strictly **async (`202 Accepted`)**; clients poll `GET /v1/admin/ai-endpoints/status` (`COLD | WARMING | READY`).
  6. **Mid-Pipeline Re-Freeze (`scaledown_window=600`) & VLM Cold Lag**: LLM may be warm while VLM is cold, or a container may scale back to zero between long Docling/validation steps -> **Rectified**: warm LLM + VLM **in parallel**, attach cold-start pause/retry to **every** AI-calling Temporal activity (not only Step 1), and enforce strict activity idempotency so retries never duplicate rows.
  7. **Bounded Wait & Clean Failure**: Cap total warmup wait (e.g., 180s configurable) so a genuinely broken provider fails cleanly with `error_code = AI_ENDPOINT_UNAVAILABLE` rather than hanging forever.

---

## 8. Next Step
With the **FDI Architecture Blueprint** consolidated, the next step before writing any code is a line-by-line consultation on **Schema Migration `002_*.sql` and the additive API DTO contracts** (plus executing Milestone 0 credential rotation and security hardening when you kick off development).
