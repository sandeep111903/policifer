# Standalone FDI (`fdi_core`) — Sprint Development Playbook & 8-Sprint Breakdown

> **Status**: **LOCKED OPERATING MODEL** *(Approved 2026-12-22 — Zero implementation code written until Data Model, API Contracts, and Terraform drafts are reviewed and signed off)*
> **Development Branch**: `fdi-core/development` *(Legacy `v1` frozen on `origin/main` @ tag `v1.0-baseline`)*
> **Live Tracker**: [`docs/SPRINT_TRACKER.md`](SPRINT_TRACKER.md)

---

## 1. The 6-Step Repeatable Sprint Loop (Mandatory for Every Sprint)

Every sprint delivers **one vertical, concrete, testable slice** so we never build new layers on shaky ground:

1. **Step 1 — Sprint Kickoff & Spec Lock**:
   - Confirm the exact Sprint Goal, ticket list, and any DB schema / OpenAPI DTO changes.
   - Cut a dedicated branch off `fdi-core/development` (e.g., `fdi-core/sprint-01-onboarding`).
2. **Step 2 — Contract-First Build Order**:
   - Always build strictly top-down: **Alembic migration** *(if approved)* → **Pydantic v2 DTOs & `contracts/openapi-fdi-core.yaml`** → **Hexagonal Port Protocol** → **Adapter / Apache KIE DMN model** → **FastAPI route / Temporal workflow** → **UI screen** *(when in scope)*.
3. **Step 3 — Automated Exit Gate (Definition of Done)**:
   - **Minor / Every Sprint Gate**:
     - `pytest` unit tests: **100% pass**, `>= 80%` line coverage on new `src/fdi_core/` code.
     - **Apache KIE DMN unit & Golden-Vector tests** (`SCESIM` / automated test vectors) on any formula/rule change.
     - OpenAPI contract check (`oasdiff` — zero unapproved breaking changes).
     - Static & secret checks: `ruff`, `mypy`, `gitleaks`, license guardrail check (blocks `trust_remote_code=True`, `jina-embeddings-v3`, non-Apache `Qwen2.5-VL`).
     - **ARM64 (`linux/arm64`) Docker build check** (ensures `t4g.medium` compatibility).
   - **Major / Milestone-End Gate** *(Sprints 3, 5, 7)*:
     - Golden Filing end-to-end regression suite.
     - **Temporal workflow replay tests** (proves in-flight workflows never break across deploys).
     - Cross-tenant **`FORCE RLS` negative isolation tests** (Tenant A token attempting to read Tenant B UUID returns 0 rows / 404).
     - Load/stress test (`k6`/`Locust`) + PostgreSQL S3 restore drill + Syft SBOM/Trivy scan (Sprint 7).
4. **Step 4 — Sprint Proof Report & Human Sign-Off**:
   - Agent presents a concise **Sprint Proof Report** (commands run, test pass counts, demoable curl/UI proof, diff summary, open risks).
   - **Human reviews and approves** before merge.
5. **Step 5 — Merge, Tag & Push**:
   - Merge into `fdi-core/development`, tag the concrete checkpoint (`sprint-00-done`, `sprint-01-done`, ...), update `docs/SPRINT_TRACKER.md` and `docs/RESEARCH_AND_MEMORY_LOG.md`, and push to `origin/fdi-core/development`.
6. **Step 6 — Short Retro & Pull Next Sprint**:
   - Capture any gotchas or durable rules (via `/learn` or `GEMINI.md`), then open the next sprint branch.

---

## 2. Detailed 8-Sprint MVP-1 Implementation Breakdown (Milestone 0 → Milestone 3)

### Sprint 0 — Security Hygiene, AWS Terraform Foundation & Local Stack *(Milestone 0)*
- **Goal**: Establish a clean, secret-free repo, IaC-managed AWS MVP-1 infrastructure (`<= €25/mo`), and a working local Docker Compose dev stack.
- **Concrete Deliverables**:
  1. Complete rotation of the 6 locally exposed credentials (`docs/runbooks/M0_CREDENTIAL_ROTATION_AND_CLEANUP.md`), switch local main workspace cleanly to `fdi-core/development`, purge stale local `master` and `github-backup/policifer`.
  2. Build Terraform modules (`infra/terraform/mvp1/`): VPC/SG (port `443` only via Caddy + SSM access), `t4g.medium` ARM64 + 30 GB gp3 + 4 GB swap + EventBridge overnight auto-stop, S3 document & backup buckets (SSE-KMS + Object Lock), AWS Secrets Manager slots, IAM least-privilege instance profile, and **`$27 (~€25/mo)` AWS Budgets + SNS 50%/80%/100% alerts + Cost Anomaly Detection**.
  3. Stand up local `docker-compose.fdi-core.yml` running Postgres 16 (`pgvector`), Temporal (`auto-setup`), Keycloak, OPA, and Apache KIE DMN 1.5 REST container.
  4. Configure GitHub Actions Minor Gate workflow (`pytest`, `ruff`, `gitleaks`, `linux/arm64` Docker build).
- **Exit Gate Proof**: `terraform validate` & `plan` clean; all 5 local containers healthy; AWS Budget SNS test email received; `gitleaks` CI green.

### Sprint 1 — `fdi_core` Alembic Schema, 4-Role Auth & 6-Tab Tenant Onboarding *(Milestone 1A)*
- **Goal**: Lock the database foundation (`fdi_core`), tenant isolation (`FORCE RLS`), Keycloak/OPA RBAC, and the complete 6-Tab Tenant Onboarding API flow.
- **Concrete Deliverables**:
  1. Alembic `0001_create_fdi_core_schema.py` creating all approved `fdi_core` tables, non-owner runtime DB role (`fdi_app_rw`), **`FORCE ROW LEVEL SECURITY`** policies on every tenant table, WORM immutability triggers (`override_audit_log`, `verified_snapshots`), and DB constraints (`entity_type = 'CORPORATE'`, `checker_actor_id <> maker_actor_id`).
  2. FastAPI `/fdi-core` app scaffold (`src/fdi_core/`): Keycloak JWT verification, OPA 4-role middleware (`Financial Specialist`, `Admin`, `Credit Risk Officer`, `Auditor`), `Idempotency-Key` middleware, RFC 9457 error handler, W3C `traceparent` / `X-Correlation-ID` middleware, and auto-exported `contracts/openapi-fdi-core.yaml` + `oasdiff` CI gate.
  3. **Group 1 APIs (6-Tab Onboarding)** + Temporal `TenantOnboardingWorkflow`: unique `tenant_slug` provisioning dedicated Keycloak Realm, Temporal Namespace, `StoragePort` (`test_connection()`), 4 AI endpoint configs (with egress & Apache-2.0 license validation), GAAP/53-field seeding, and Tab 6 Automated Go-Live Gate (`ONBOARDING → ACTIVE`).
- **Exit Gate Proof**: Automated cross-tenant `FORCE RLS` negative test passes; WORM `UPDATE/DELETE` blocked test passes; all 6 Onboarding tab unit/integration tests pass; `oasdiff` green.

### Sprint 2 — Unified Apache KIE DMN 1.5 Neutral Health Engine & Locked `C-01..C-14` *(Milestone 1B)*
- **Goal**: Deliver the zero-policy positive-path financial calculation engine in OMG Apache KIE DMN 1.5 (`BigDecimal`) + locked double-entry integrity checks.
- **Concrete Deliverables**:
  1. Author `neutral-health-ifrs.dmn` (Apache KIE DMN 1.5 FEEL `BigDecimal`) containing all **11 derived fields + 21 universal health ratios** with explicit null/missing status handling (`INSUFFICIENT_DATA`, `DIV_BY_ZERO`) and zero policy thresholds.
  2. Implement `DecisionAndFormulaPort` + `ApacheKieDmnAdapter` (calling local KIE DMN over private network in ~5–15 ms, capturing `dmn_model_id`, `xml_sha256`, and `input_trace`).
  3. Wire reused `src/fin/validation/checks.py` (`C-01..C-14` locked accounting identities) + exception tiering (`TIER1_BLOCKER`, `TIER2_WARNING`, `TIER3_INFO`).
  4. Group 7 Neutral DMN read/draft/dry-run APIs (preserving immutable `default_ifrs_xml` alongside Admin edits).
- **Exit Gate Proof**: **100% Golden Test-Vector parity** across all 11 derived fields and 21 universal health ratios (verified against legacy v1 reference outputs); DMN unit suite green; `C-01..C-14` unit tests green.

### Sprint 3 — 4-Endpoint HTTPS AI Plane, Cold-Start Controls & Temporal Ingestion *(Milestone 1C — Major Gate)*
- **Goal**: Connect all 4 configurable Modal HTTPS endpoints (`PARSER`/Docling, `LLM`, `VLM` `Qwen2.5-VL-7B/32B`, `EMBEDDING`/`BAAI/bge-m3`), ship the 7 cold-start controls, and parse a full corporate filing end-to-end into `fdi_core`.
- **Concrete Deliverables**:
  1. Implement `DocumentParserPort` (HTTPS Docling wrapper reusing existing Modal Docling + local `openpyxl`/`defusedxml`), `LLMProviderPort` / `VLMProviderPort` (`LLMGateway` with locked JSON schema + `xgrammar` + separated transport vs. JSON-repair retries), and `EmbeddingProviderPort` (`BAAI/bge-m3` `1024-d`). Zero `modal` SDK imports inside AWS containers.
  2. Implement manual on-demand **`POST /fdi-core/admin/ai-endpoints/warmup`** (`202 Accepted` parallel warmup of all 4 roles) + **`GET /status`**, single-flight warmup lock, and Temporal `WARMING_UP` non-blocking pause/retry (`<= 180s` bounded wait → `AI_ENDPOINT_UNAVAILABLE`).
  3. Group 2/3/4 Core Intake & Spread APIs: Corporate Counterparty creation (blocking natural persons), Case creation, Document upload (server-derived `<tenant_slug>/...` S3 key, UUID filename), Temporal `DocumentIngestionWorkflow` (7 idempotent activities), multi-period `financial_states` population, `GET /financials` (Neutral Health View), and `POST /search` (hybrid `BGE-M3` + FTS).
- **Exit Gate Proof (Major Gate)**: Cold-start `503`/timeout simulation & single-flight lock test pass; **Temporal workflow replay test** passes; synthetic filing (`HC-TD-0008` / Dutch GAAP SME) ingested end-to-end with verified bounding boxes and neutral ratios.

### Sprint 4 — Analyst Trust Loop: Row Remap, Conflicts, Carry-Over & Verified Snapshots *(Milestone 1D–2A)*
- **Goal**: Give Financial Specialists complete human-in-the-loop control, multi-year carry-over, immutable 5-W auditability, and sealed snapshots with CloudEvents delivery.
- **Concrete Deliverables**:
  1. Group 5 APIs: Raw table row viewer + `POST /rows/remap` (Map / Split by `%` / Combine / Exclude + unmapped residual + optional `DRAFT` synonym promotion), multi-doc **Conflict Cards** resolution, and **5-W Override Lock** with materiality check & hash-chained `override_audit_log`.
  2. Group 2 Counterparty **Carry-Over** (`/carry-over/preview` & `/apply`: fill order `Verified Snapshot → Attached Doc → Missing Doc Chaser`) + `GET/PATCH /missing-documents`.
  3. Group 6 **Verified Snapshot Freeze** (`POST /snapshots/freeze` blocked on `TIER1_BLOCKERS_OPEN`, SHA-256 seal + S3 Object Lock anchor) + Snapshot Export (`JSON` + `XLSX` bundle).
  4. `EventDeliveryPort`: Transactional `outbox_events` + Temporal **HMAC-SHA256 signed CloudEvents v1.0** webhook delivery with SSRF allow-list enforcement.
- **Exit Gate Proof**: WORM hash-chain verification & immutability test pass; 3-year carry-over test passes; Tier-1 blocker freeze-rejection test passes; signed CloudEvent + SSRF block test pass.

### Sprint 5 — Governance, Policy Overlay DMN, Prompt Registry & 4-Eyes Inbox *(Milestone 2B — Major Gate)*
- **Goal**: Enable toggleable bank Policy Overlays, Policy RAG onboarding, immutable DB Prompt Registry, mandatory 4-Eyes `Admin → Credit Risk Officer` approvals, and the Admin Security/SBOM Portal.
- **Concrete Deliverables**:
  1. Policy Overlay `.dmn` support (`PATCH /fdi-core/cases/{id}/overlay` toggling Neutral Health vs. Active Policy Pack in ~5–15 ms, supporting BCR, thresholds, `EXEMPT_IF`, UWC clause citations) + post-onboarding Policy Pack APIs (`GET/POST /admin/policy-packs`) + Tab 5 Policy RAG ingestion (`Policy_v1.63.pdf` chunked & embedded via `BAAI/bge-m3`).
  2. Group 7 Immutable DB **Prompt Registry** (`/admin/prompts/draft`, `/evaluate`, `/submit`, `/rollback`) with 3-tier prompt composition & 1-click rollback.
  3. Group 8 **4-Eyes Approval Inbox** (`GET /approvals/pending`, `POST /approvals/{id}/decide`) powered by Temporal Signals + OPA + Postgres `maker != checker` enforcement (`Admin` → `Credit Risk Officer`).
  4. Group 9 **Security/SBOM Vulnerability API** (`/admin/security/vulnerabilities`, `/sbom`) + **KPI Telemetry API** (`/admin/metrics/kpis`) + DORA 1-click Exit Export workflow.
- **Exit Gate Proof (Major Gate)**: Mandatory 4-Eyes SoD test (`Admin` self-approval rejected by both OPA and Postgres) passes; Policy Overlay toggle & BCR exemption test pass; Prompt rollback & Temporal replay tests pass.

### Sprint 6 — FDI Studio Workbench UI *(Milestone 3A)*
- **Goal**: Deliver the turnkey React 19 + TypeScript **FDI Studio** workbench with auto-generated types from `contracts/openapi-fdi-core.yaml`.
- **Concrete Deliverables**:
  1. React 19 + Vite + TypeScript + TanStack Table scaffold with auto-generated OpenAPI client + Keycloak OIDC login (role-aware navigation for all 4 roles).
  2. **Admin Studio Views**: 6-Tab Tenant Onboarding Wizard, 4-Endpoint AI Config + Manual Warmup button (`COLD | WARMING | READY`), Simple Formula Form + embedded **`@kie-tools/dmn-editor`**, Prompt Registry Studio, Security/SBOM Vulnerability Monitor, and KPI dashboard.
  3. **Financial Specialist Workbench**: Counterparty Carry-Over banner, Multi-Year Financial Spread Grid, side-by-side **PDF.js bounding-box highlighter** (clicking any cell jumps to source page/box), Row Remap/Split drawer, Conflict Cards, 5-W Override Lock modal, Neutral vs. Policy Overlay toggle, and Freeze Snapshot flow.
  4. **Credit Risk Officer & Auditor Views**: 4-Eyes Approval Inbox with visual DMN & numeric diffs; read-only Auditor Workspace with WORM chain verifier & export buttons.
- **Exit Gate Proof**: TypeScript zero-error build against `openapi-fdi-core.yaml`; Playwright/UI smoke walkthrough passing across all 4 roles.

### Sprint 7 — ARM64 AWS Deploy, Major Regression & Bank Demo Readiness Gate *(Milestone 3B — Final MVP-1 Gate)*
- **Goal**: Deploy the full stack to AWS `t4g.medium` (`<= €25/mo`), pass the full Major Regression & Resilience Gate, and certify the Zero-PII Synthetic Demo Pack.
- **Concrete Deliverables**:
  1. Deploy via Terraform + GitHub Actions to `eu-central-1` `t4g.medium` (ARM64) with Caddy TLS 1.3, overnight auto-stop, and AWS Budgets active.
  2. Run **1 live PostgreSQL S3 encrypted `pg_dump` restore drill** into a clean container + WORM hash-chain integrity check.
  3. Execute full **Major Regression Suite**: Golden Synthetic Demo Pack (Dutch GAAP SME, UK engineering restatement, cyclical group Policy Overlay), Temporal replay suite, cross-tenant `FORCE RLS` suite, `k6`/`Locust` concurrency + cold-start stress test, Syft CycloneDX SBOM/AI-BOM + Trivy + OWASP ZAP baseline scan.
  4. Publish operational runbooks (`docs/runbooks/`: Cold-Start Recovery, Postgres Restore Drill, CVE Incident Response) and Demo Walkthrough script.
- **Exit Gate Proof**: Zero Critical/High unmitigated CVEs, zero Tier-1 defects, verified restore proof logged, monthly AWS run-rate verified `<= €25/mo`.
