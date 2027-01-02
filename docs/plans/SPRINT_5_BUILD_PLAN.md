# Sprint 5 — Governance, Jurisdiction Baselines, Async Policy Overlay & Policy RAG Build Plan

**Branch**: `fdi-core/sprint-05-governance` *(branched off `origin/fdi-core/development` @ `f144909`, tags `sprint-04-done` + `sprint-04.5-done`)*
**Gate Level**: **Major** (Standing real Postgres 16 `fdi_app_rw` + real Keycloak 26 CI Gate + Temporal Replayer + `>= 90%` coverage target / `85%` CI floor + **Live AWS EC2 verification** deferred from Sprint 4.5)
**Schema Scope**: Approved Alembic **`0003_baseline_pack_cols`** (`<= 32` chars per `INC-20`). All other Sprint 5 tables (`policy_packs`, `policy_rag_chunks`, `prompt_registry`, `prompt_eval_runs`, `case_ratios`, `approval_requests`, `kpi_events`, `jobs`) already exist in Alembic `0001`.

---

## 1. Complete Sprint 5 Scope & Pending / Carried-Forward Audit

Every planned Sprint 5 deliverable PLUS every carried-forward item from Sprints 0–4.5 is accounted for below:

### A. Core Planned Sprint 5 Deliverables (`SPRINT_PLAYBOOK.md` & `SPRINT_TRACKER.md`)
| ID | Workstream | Scope & Exit Criteria |
|---|---|---|
| **S5-1** | **Regulatory-to-DMN Translation** | Author [`docs/design/REGULATORY_TO_DMN_MAPPING.md`](file:///C:/Users/sande/.gemini/antigravity/worktrees/Policifer/solar_flux_surges_20h42/docs/design/REGULATORY_TO_DMN_MAPPING.md) translating **EU-Endorsed IFRS (`Reg. 2023/1803`)**, **IFRS 18 (`Reg. 2026/338`) / EBA FINREP (`Sep 2027`)**, **EBA/GL/2020/06**, **IAASB ISA 570**, and National GAAP/Audit Law (**NL → UK → DE**) clause-by-clause into deterministic DMN decision tables & synonym packs before coding the `.dmn` files. |
| **S5-2** | **Alembic `0003_baseline_pack_cols` & Curated Packs (`NL → UK → DE`)** | Add approved structured columns (`country_code`, `primary_gaap`, `effective_from`, `effective_to`, `source_references`, `release_tag`, `synonym_pack`) on `fdi_platform.default_dmn_templates` and source-template lineage (`platform_template_version`, `platform_release_tag`) on `fdi_core.dmn_models`. Ship Golden-Vector-tested `neutral-health-ifrs.dmn`, `nl-bw2-sbr.dmn`, `uk-frs102.dmn`, `de-hgb.dmn` as versioned platform releases (never web-fetched at onboarding). Wire Tab 1+4 automatic pack resolution and `/admin/baseline-packs` (`list`, `get`, `active`, `clone`, `upgrade` with XML/decision diff + CRO 4-eyes approval preserving tenant edits & flagging conflicts). |
| **S5-3** | **Configurable Benchmark Test Cases & Champion-vs-Challenger (`§9D`)** | Tab 4 captures `target_segments` (`SME_GENERAL`, `FOOD_AGRI`, `COMMERCIAL_REAL_ESTATE`, `STARTER`, `FACTORING`) and `dry_run_tolerance_pct` to auto-assign matching Golden Test Vectors. Admin Studio supports custom reference company profiles, **LLM-synthesized zero-PII candidate profiles** strictly gated by locked `C-01..C-14` double-entry reconciliation + deterministic KIE DMN math (never LLM math), and pinning frozen **Verified Snapshots** for real Champion-vs-Challenger impact diffs on every DMN/pack dry-run. |
| **S5-4** | **Multilingual Policy RAG (`Policy_v1.63.pdf`) & `<= 250 MB` Upload (`P1-8`)** | 2-step Direct-to-S3 Presigned POST (`<= 250 MiB`, `document_language`, `pack_code`, `effective_from`) via `/admin/policy-packs/upload-intent` + `/confirm` → durable Temporal `PolicyRagIngestionWorkflow` (`job_type='POLICY_RAG'`) chunking 150+ page PDFs (validated on golden **`Policy/Policy_v1.63.pdf`**) → `BAAI/bge-m3` `1024-d` into `fdi_core.policy_rag_chunks` (HNSW + FTS) + optional read-only Regulatory Reference RAG + `/policy-packs/search` hybrid retrieval with clickable page/section citations. |
| **S5-5** | **Async Policy Overlay DMN (`PATCH /cases/{id}/overlay`)** | `202 Accepted` (`If-Match` + `Idempotency-Key`) → durable Temporal `OverlayRecalcWorkflow` (`job_type='OVERLAY_RECALC'`) executing tenant's active `POLICY_OVERLAY` DMN in Apache KIE DMN 1.5 (`BCR_HISTORICAL`/`BCR_PROJECTED` using authoritative `Policy_v1.63` `(NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)`, `DEBT_TO_EBITDA` cyclical band, `DEBTOR_CONCENTRATION`, `OPERATING_HISTORY_YEARS`, `FIGURES_TIMELINESS_MONTHS`, `EXEMPT_IF` factoring BCR exemption, `threshold_verdict`, `uwc_clause`) → persists `case_ratios(layer='POLICY_OVERLAY')` & surfaces on `GET /cases/{id}/financials`. |
| **S5-6** | **Immutable DB Prompt Registry & Eval Gate** | `/admin/prompts` (`list`, `draft`, `evaluate`, `submit`, `rollback`) backed by `fdi_platform.locked_prompts` + `fdi_core.prompt_registry` + `fdi_core.prompt_eval_runs`. Automated evaluation runs linter (blocks evaluative verdicts/number generation, checks locked placeholders), Golden-Filing precision/recall regression, and prompt-injection red-team checks before CRO promotion. |
| **S5-7** | **Unified CRO 4-Eyes Governance Inbox** | Complete activation side-effects in `POST /approvals/{id}/decide` for all 5 CRO governance types (`DMN_NEUTRAL_EDIT`, `POLICY_PACK_PROMOTE`, `PROMPT_PROMOTE`, `SYNONYM_PROMOTE`, `CONFIG_CHANGE`) + `EXIT_EXPORT` with mutually exclusive `ADMIN` vs `CREDIT_RISK_OFFICER` in OPA, `checker != maker` in DB, step-up MFA, Keycloak active-user check, atomic ACID UoW, WORM audit, and `fdi.config.activated` CloudEvents. |
| **S5-8** | **Security/SBOM Monitor, KPIs, Audited Export & DORA Exit Export** | `GET /admin/security/vulnerabilities`, `GET /admin/security/sbom` (CycloneDX SBOM + AI-BOM + SLA countdowns `Critical 7d / High 30d / Medium 90d`), `GET /admin/metrics/kpis` (backed by `fdi_core.kpi_events`), `GET /audit/export?from=&to=` (`AUDITOR`, WORM-audited hash-chain export), and `POST /admin/exit-export` (CRO 4-eyes + step-up MFA + durable `ExitExportWorkflow` producing DORA portability bundle). |

### B. Carried-Forward & Pending Items Folded into Sprint 5 (Audit Verified)
| Source | Item | Sprint 5 Resolution |
|---|---|---|
| **Sprint 4.5 (Q1/A1)** | **Tenant-configurable peer-review materiality threshold** in governed Policy Overlay DMN | `routes_sprint4.py` reads `materiality_threshold_pct` from active `POLICY_OVERLAY` DMN (fixed `5.0%` fallback when no overlay active; **fail-closed** to material if active overlay DMN is unavailable). |
| **Sprint 4.5 (M5)** | **Dynamic BCR-sensitive field list** from Policy Overlay DMN / registry | Active Policy Overlay DMN exports `bcr_sensitive_fields` (incl. `Policy_v1.63` `R_N`, `AL_N`, `O`, `PO` inputs) merged with platform baseline set. |
| **Sprint 4.5 (Q3/A2)** | **`SYNONYM_PROMOTE` Governance Inbox effect** | CRO `APPROVE` in `/approvals/{id}/decide` retires prior active `canonical_fields` version and activates the `DRAFT` row (replaces Sprint 4.5 `409`). |
| **Sprint 4.5 (Q4/R5a)** | **Bank-client `jwks_url` key source** with SSRF validation | Re-enable optional `jwks_url` (mutually exclusive with `public_key_pem`) strictly gated by resolve-all-IPs HTTPS SSRF validator (blocking RFC1918/IMDS/NAT64/IPv4-mapped IPv6) + Keycloak `use.jwks.url=true`. |
| **Sprint 4.5 (Item 5)** | **`CONFIG_CHANGE` 4-eyes** covering post-go-live Storage, AI Endpoints, **Webhooks**, and **Bank-System Clients** | Once `tenant.status == 'ACTIVE'`, mutating Storage, AI Endpoints, Webhooks (`POST/DELETE/rotate-secret`), or Machine Clients (`POST/disable`) stages a `PENDING` `CONFIG_CHANGE` approval routed to CRO (`202 Accepted`), applied atomically on CRO approval. |
| **Sprint 0–3 (`P1-5`)** | **Platform Tenant Offboard, 4-Eyes Create/Suspend, Compensating Saga & Break-Glass** | Compensating rollback saga on `POST /fdi-platform/v1/tenants` (no orphan rows on Keycloak/Temporal failure), `POST /fdi-platform/v1/tenants/{id}/offboard` (retention gate + Keycloak disable + `OFFBOARDED`), 4-eyes approval support, and `POST /fdi-platform/v1/break-glass` (time-boxed dual-authorized read-only emergency access alerting tenant `AUDITOR`). |
| **Sprint 0–3 (`P1-6`)** | **Temporal Tab 6 Go-Live Workflow & Tab 2 `AUTO_CREATE`** | Durable `OnboardingGoLiveWorkflow` executing the 4 verification probes asynchronously + `StoragePort.ensure_bucket_and_prefix()` for `provision_mode="AUTO_CREATE"`. |
| **Sprint 4.5 (Deferred AWS)** | **Comprehensive Live AWS EC2 Verification** | Start `i-0d9e40c8b116334aa` once Sprint 5 CI is 100% green, apply Alembic `0003`, deploy updated ARM64 `dmn-service` + `fdi-api`, run full Sprint 4–5 live probes (incl. real `Policy_v1.63.pdf` Policy RAG + live KIE DMN NL/UK/DE + Overlay + CRO 4-eyes + S3 Object Lock), then stop EC2 immediately to preserve `<= €25/mo`. |

---

## 2. Six-Phase Contract-First Build Order

1. **Phase 1 — Regulatory Translation, Curated DMN Packs (`NL → UK → DE` + Policy Overlay) & Alembic `0003`**:
   - Author `docs/design/REGULATORY_TO_DMN_MAPPING.md`.
   - Author `nl-bw2-sbr.dmn`, `uk-frs102.dmn`, `de-hgb.dmn`, `policy-overlay-template.dmn`, and extend `DmnServiceApplication.java` + `LocalReferenceDmnAdapter` + `KieDmnHttpAdapter` to evaluate both `NEUTRAL_HEALTH` packs and `POLICY_OVERLAY` DMNs.
   - Author Alembic `0003_baseline_pack_cols.py` (approved columns on `fdi_platform.default_dmn_templates` & `fdi_core.dmn_models`, plus optional `fdi_core.benchmark_test_cases` table once confirmed).
2. **Phase 2 — Contracts, Pydantic v2 DTOs & Hexagonal Ports**:
   - Create `src/fdi_core/schemas/governance.py` (`extra="forbid"`), `src/fdi_core/ports/governance_ports.py`, and update `contracts/openapi-fdi-core.yaml` (`0` breaking diffs, `100%` `x-fdi-permission`).
3. **Phase 3 — Postgres (`FORCE RLS`) & In-Memory Governance Repositories + Baseline-Pack / Benchmark Engines**:
   - Implement `PostgresGovernanceRepository` & `InMemoryGovernanceRepository` covering baseline packs, benchmark profiles (built-in + custom + LLM-synthesized with `C-01..C-14` + DMN determinism gate + pinned Verified Snapshots), policy packs, `policy_rag_chunks` HNSW+FTS search, `prompt_registry`/`prompt_eval_runs`, `kpi_events`, and `CONFIG_CHANGE` staging.
4. **Phase 4 — Temporal Workflows (`PolicyRagIngestionWorkflow`, `OverlayRecalcWorkflow`, `OnboardingGoLiveWorkflow`, `ExitExportWorkflow`) & Worker Registration**:
   - Sync `ThreadPoolExecutor` activities + deterministic Temporal `Replayer` tests for all 4 new workflows.
5. **Phase 5 — FastAPI Governance Routes, Unified CRO Inbox, OPA Policies & Platform Saga (`P1-5`/`P1-6`/`P1-8`)**:
   - Add `src/fdi_core/routes_sprint5.py`, wire `SYNONYM_PROMOTE`/`DMN_NEUTRAL_EDIT`/`POLICY_PACK_PROMOTE`/`PROMPT_PROMOTE`/`CONFIG_CHANGE`/`EXIT_EXPORT` into `/approvals/{id}/decide`, wire overlay-driven materiality & BCR fields, re-enable SSRF-validated `jwks_url` on machine clients, update `infra/local/opa/policy.rego` + `policy_test.rego` + `auth.py`, and harden platform create/suspend/offboard/break-glass.
6. **Phase 6 — Major Gate Verification (`>= 90%` Coverage, Real Postgres 16 + Keycloak 26 CI, Temporal Replayer & Live AWS EC2 Verification)**:
   - Unit + negative + Golden `Policy_v1.63.pdf` RAG + Temporal Replayer + real Postgres 16 (`fdi_app_rw`) & Keycloak 26 CI tests → user sign-off → merge PR into `fdi-core/development` → live AWS verification & EC2 stop → tag `sprint-05-done`.

---

## 3. Single Small Schema Confirmation (Before Adding Optional Table)
Alembic `0003_baseline_pack_cols` is already pre-approved for the structured columns on `fdi_platform.default_dmn_templates` and lineage columns on `fdi_core.dmn_models`.
- **Optional check**: For **Configurable Benchmark Test Cases (§9D)** (custom profiles, LLM-synthesized profiles, and pinned Verified Snapshots), do you approve adding one dedicated `FORCE RLS` table **`fdi_core.benchmark_test_cases`** inside Alembic `0003` (recommended — clean composite FK to `verified_snapshots`), or should we store them inside a JSONB column on existing tables? *(Phase 1 work proceeds cleanly either way; no unapproved DDL will be applied before you confirm.)*
