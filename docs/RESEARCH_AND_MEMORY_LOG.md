# Policifer / HyperCred — Research & Project Memory Log

> **Purpose**: Living knowledge base and research log tracking product concepts, workstream architectures, design decisions, dual-policy cross-verifications (`Policy_v1.63.pdf` vs. `TEST-CRP-001/002`), codebase reconciliations, and open verification points across **Policifer** and **HyperCred**.
> **Last Updated**: 2026-12-21
> **Primary Memory Anchor**: Summarized rules and key invariants are also synced into [`GEMINI.md`](../GEMINI.md) so every Antigravity session loads them automatically.

---

## 1. Two-Workstream Framing & Policy Authority

### A. Strict Separation of the Two Active Mental Models
1. **Workstream A — Standalone Financial Document Intelligence (FDI — `src/fin/`, Active Focus)**:
   - **Mission**: Provide financial specialists with an accurate, traceable, **year-by-year (multi-period) view of company financial health** across extracted line items, deterministic derived metrics, consistency checks (`C-01..C-14`), and transparent financial ratios (`26 ratios`) — surfacing the actual numbers that drive **any** downstream decision.
   - **Boundary**: Standalone and bank-agnostic. FDI must remain decoupled from credit-memo underwriting verdicts so it can integrate into Pega, web portals, CRMs, or other banking solutions.
2. **Workstream B — HyperCred Credit Memo & Advisory Program (Broader Downstream Ecosystem)**:
   - **Mission**: Orchestrate the end-to-end credit-memo and advisory workflow in Pega by combining FDI's multi-year financial health outputs with Policy Document RAG, Specialist AI Assistant, Competitor Intelligence Agent, and future RSME 2.0 risk modeling — always keeping human specialists in control of decisions (EU AI Act high-risk boundary).

### B. Policy Authority & How Both Policies Are Used Together
- **Authoritative Actual Policy**: `Policy/Policy_v1.63.pdf` (*Rabobank Group Organization — Retail Financing Policy and Instructions, Version 1.63, 18-05-2026*, English machine-translated copy in repo).
- **Sample Test Policies Only**: `Policy/TEST-CRP-001_Credit-Risk-Policy.pdf` (`v1.4`), `TEST-CRP-002`, and **any policy prefixed with `TEST-`** are synthetic sample policies — never authoritative bank policy.
- **Generic Dual-Policy Usage**:
  - **`Policy_v1.63.pdf`** provides the **real-world banking blueprint** for what financial specialists and credit workflows actually require (multi-year annual figures up to 24 months old, assurance/accountant independence rules, consolidated vs. standalone reporting, P&L-anchored repayment capacity, sector-specific triggers, RSME 2.0 PD/RRR & LGD/EAD separation, CRC states, One-Obligor/SFG, and FR&R handover).
  - **`TEST-CRP-001/002`** provides a **self-contained numeric prototype ruleset** (`UWC-01..08`, ratio thresholds, LGD/CCF/EAD tables, factoring criteria) covering the external bank annexes (`Business Rules Underwriting Criteria Financing`, `Factoring Policy`) referenced by but not contained in `Policy_v1.63.pdf`. Because bank-specific formulas and thresholds live in the versioned `config/fin/ratio_registry.yaml`, FDI stays generic while allowing any bank's real policy registry to be plugged in later.

### C. Core Architectural Principles
1. **Reusable Workflow vs. Bank-Specific Policy**: Separate common financial analysis and workflow mechanics from bank-specific policy citations, formulas, thresholds, and integrations.
2. **Deterministic, Policy-Versioned Financial Logic**: Extracted values, accounting consistency checks, and financial ratios are computed deterministically outside AI prose using a versioned registry (`config/fin/ratio_registry.yaml`), returning values, statuses, and provenance — never autonomous underwriting verdicts.
3. **Human-Reviewed Assistance (EU AI Act Boundary)**: All AI outputs inform specialists; human specialists approve case-changing or customer-facing actions. Bounded initial AI report drafting covers **Introduction**, **Business Analysis**, and **historical Financial Analysis** using code-supplied numbers and source citations.
4. **Risk Recalculation & Overrides Separated**: Changing an RSME input requires a new versioned risk snapshot; a final-RRR override is a separately documented and independently approved workflow.
5. **Repeatable Synthetic Test Data**: Configurable generator (`docs/fin/test_data/FDI-Synthetic-Test-Data-Generator-Prompt.md`) varying company/sector, financial profiles, document coverage, formats, and seeded defects with fixed seeds.

---

## 2. Workstream Landscape & Implementation Reconciliation

| Workstream | Design Intent (`exported_memory/workstreams/`) | Current Codebase Reality (`Policifer`) | Maturity |
| :--- | :--- | :--- | :--- |
| **1. Standalone FDI (`src/fin/`)** *(Active Focus)* | Multi-channel document ingestion, 50+ extracted/derived financial fields across financial years, ratio calculation showing company health, extraction confidence, and document summaries. | Deployed on Modal (`fin-api`, `fin-orchestrator`, `fin-embedder`), Postgres 16 + `pgvector`, AWS S3. Supports dynamic schema governance (`CanonicalFieldRegistry`) and Pega `Financial_1` (`BP-25`) `FieldManagement` publish wiring (`PEGA_RULE_CONFIG_PROGRESS.md`). Note: while earlier research preferred Pega-native DocAI/GenAI Connect and tested a standalone PDFBox splitter outside Pega, the live pipeline runs in Modal Python/FastAPI integrated with Pega via REST + S3 (PDFBox utility is **not** part of the Pega runtime). Current `ratio_registry.yaml` uses sample test policy `TEST-CRP-001/002 v1.4` for testing. | **Implemented & Deployed** (FDI core) |
| **2. Policy Document RAG (`src/policifer/`)** | Normalize complex bank policy PDFs into relational records (`sections`, `blocks`, `figures`, `annotations`, `chunks`) in Postgres + `pgvector`. Section headers define hierarchy; Markdown is a derived view; diagram enrichment is separate and reviewable; small section-bounded chunks with page/clause provenance; coverage-led evaluation. | Implemented across `src/policifer/` (`document_summarizer_service.py`, `parse_docling_to_postgres.py`, `parse_s3_to_postgres_service.py`, `figure_enrichment_service.py`, `chunking_and_embedding_service.py`, `retrieval_service.py`, `pipeline_service.py`) using Docling GPU + 2-stage VLM figure enrichment (`classify-v1.0` -> `enrich-v1.0`) + Postgres/`pgvector` hybrid retrieval. **Authoritative corpus**: `Policy/Policy_v1.63.pdf` (keep `TEST-*` files segregated as test fixtures). Formal golden-set evaluation ongoing. | **Implemented** (Pipeline & Retrieval); **Ongoing** (Evaluation) |
| **3. Specialist AI Assistant** | Pega case-aware chat interface combining active case context + approved policy evidence for cited answers, missing-information detection, guided follow-ups, and reviewable drafts. Governed by RBAC, sensitive-data masking, source-vs-AI separation, explicit approval gates, and full audit trails. | Architectural design documented; underlying policy retrieval and financial narratives exist in Policifer, but the governed Pega conversational assistant UI/orchestration and approval/audit wrapper are not yet built. | **Planned (Design Stage)** |
| **4. Competitor Intelligence Agent** | Azure AI agent (GPT-4.1/GPT-5 + GA Web Search with forced tool use; Bing Custom Search domain restriction later) called by Pega with **public applicant identifiers only** (no financials, limits, internal ratings, or notes). Returns structured brief (profile, market position, 12-month events, financial-health signals, legal/ESG, `unverified_signals`, search log) for Pega deterministic checks and specialist accept/reject. | v1.0 design written; **not yet built or integrated in Policifer**. Corrected strict JSON schema (`additionalProperties: false`, every key in `required`, fixing the `invalid_json_schema` error from omitted `suggestion_reason`) is **not yet confirmed against the live Azure API**. | **Planned (v1.0 Design; API Unconfirmed)** |
| **5. Risk Modeling & Underwriting** | RSME 2.0 PD/RRR calculation, separate LGD/EAD derivation, versioned risk snapshots on input change, separate final-RRR override approval flow. | Not yet built; remains Phase 1 design outside current FDI scope. | **Not Started (Phase 1 Design)** |

### Key Design Constraints for Planned Agents
- **Competitor Intelligence Agent**:
  - *Specialist controls peer set*: Model-suggested peers remain flagged `suggested` and separate from confirmed competitors.
  - *No web-sourced benchmarks*: Return peer figures only as published (with period and source); Dutch SMEs file abbreviated accounts, so benchmark ratios must come from licensed data (Orbis, Graydon, CBS).
  - *Separate from sector news*: Keep 12-month competitor profiles/events separate from a 30-day sector-headline brief.
  - *Verification tiers*: **Tier 1** (filings, official registers, company releases, regulators, rating agencies); **Tier 2** (established press, bank sector research); **Tier 3** (pointer only to Tier 1/2). Negative events require **1 Tier-1 source or 2 independent sources**, else routed to `unverified_signals`.
  - *Go-live gate*: 8 test cases (identity ambiguity, recent insolvency, unverified rumour, embedded prompt injection, run stability) targeting **zero hallucinated facts** with specialist-sampled citation precision.

---

## 3. Dual-Policy Cross-Verification (`Policy_v1.63.pdf` vs. `TEST-CRP-001` vs. `config/fin/`)

On **2026-12-21**, all 138 pages of `Policy/Policy_v1.63.pdf` were cross-verified against `Policy/TEST-CRP-001_Credit-Risk-Policy.pdf` (10 pages) and `config/fin/ratio_registry.yaml` (`2026-10-28.1`).

### A. What Aligns (High-Level Credit & Financial Concepts)
- Retail SME framing, RSME 2.0 (PD / RRR R1–R20 / D-rating), Starter fixed PD = `3.20%` (`R16`, applies in `Policy_v1.63` p. 26 when `< 3` months TRX is available), 365-day KvK registration threshold, Dutch State guarantee LGD reduction, CRC classifications (`Good` / `Early Warning` / `Financial Difficulty` / `Default`), One-Obligor / SFG, FR&R forbearance handover, and the concept of Historical & Projected BCR plus UWC checks.

### B. Critical BCR Formula Divergence (`Policy_v1.63.pdf` pp. 20–21, 63–64 vs. `TEST-CRP-001 §8.1`)
`Policy_v1.63.pdf` defines Historical BCR with Dutch accounting abbreviations:
`(NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)` *(plus `+ OP` new operational lease obligations for Lease BCR, p. 64)*.
When `TEST-CRP-001` was generated—and encoded into `config/fin/canonical_fields.yaml` and `config/fin/ratio_registry.yaml`—almost every Dutch symbol was re-expanded into a different English concept:

| Symbol | Actual `Policy_v1.63.pdf` Definition (pp. 20–21, 63–64) | Sample `TEST-CRP-001 §8.1` & `config/fin/` | Alignment |
| :--- | :--- | :--- | :--- |
| `NW` | Annual net profit (*Nettowinst*: after interest & tax for legal entities; before private withdrawal for IB businesses) | `bcr_netOperatingCashflow` ("Net operating cashflow") | **Mismatch** |
| `AS_H` | Annual depreciation on intangible & tangible assets (*Afschrijvingen Historisch*) | `bcr_assetSaleProceedsCommitted` ("Committed asset sale proceeds") | **Mismatch** |
| `R_H` | Annual interest obligations on all existing debt (*Rente Historisch*) | `bcr_reservesReleased` ("Reserves released") | **Mismatch** |
| `- H` | **Does not exist** — `H` is the subscript (*Historisch*) on `AS_H`, `R_H`, `C_H` | `bcr_headroomBuffer` ("Headroom buffer required") | **Phantom field** |
| `PO` | Balance of private withdrawals/deposits (*Privé-opnamen*, incl. income tax; min €24k Retail 1-yr, €0 Retail F&A 3-yr) | `bcr_payouts` ("Payouts to shareholders") | **Partial** |
| `C_H` | Correction to determine stable net profit (*Correctie*: extraordinary gains negative, exceptional charges positive) | `bcr_capitalInjectionCommitted` ("Committed capital injection") | **Mismatch** |
| `R_N` | Annual interest obligations after financing (*Rente Nieuw*) | `bcr_requiredRepayments` ("Required repayments") | **Swapped** |
| `AL_N` | Annual principal repayment obligations after financing (*Aflossingen Nieuw*) | `bcr_assetLeaseRepayments` ("Asset-lease repayments") | **Mismatch** |
| `O` | Other payment obligations due in next 12 months not covered by liquid funds | `bcr_otherObligations` ("Other contractual obligations") | **Match** |

> **FDI Insight**: Under `Policy_v1.63.pdf`, Historical BCR's numerator (`netResult + depreciation + interestExpense - PO + C_H`) is directly anchored to **extracted P&L fields** rather than opaque case-only cash-flow inputs, making FDI's multi-year P&L extraction even more valuable for real-world affordability analysis.

### C. Thresholds, UWC Ratios, Statement Aging & Factoring Scope Differences
- **BCR Thresholds**: `Policy_v1.63.pdf` defines forecast-assessment trigger thresholds of `< 1.1` (general), `< 1.15` (Retail F&A 3-yr animal sectors), `< 1.20` (Retail F&A 3-yr plant-based sectors), and `< 1.3` (high-risk sector & maritime shipping minimum, pp. 21–22, 54), while delegating formal UWC BCR standards to the separate *Business Rules Underwriting Criteria Financing* document. Neither `TEST-CRP-001 §8.2`'s loan-size tiers (`1.10 / 1.20 / 1.30`) nor `config/fin/ratio_registry.yaml`'s DSCR thresholds (`1.20 / 1.25`) match `Policy_v1.63.pdf`.
- **Numeric UWC Rules (`UWC-01..UWC-08`)**: None of `UWC-01..08`, solvency/equity ratio, interest cover, current ratio, Debt-to-EBITDA, or single-debtor concentration appear in `Policy_v1.63.pdf` (p. 29 delegates numeric rules to *Business Rules Underwriting Criteria Financing*). `DSCR` appears only once (p. 56, Commercial Real Estate object level, no threshold); `EBITDA` appears only twice (p. 46 foreign-entity 25% liability rule, p. 115 forbearance).
- **Annual Figures Aging & Assurance**: `Policy_v1.63.pdf` (pp. 100–101) allows annual financial statements up to **24 months** old (versus `TEST-CRP-001` `UWC-08`'s 9-month timeliness rule) and requires preparation by an independent accountant/administration office when total business liability `> €250k` (client-prepared suffices `<= €250k`).
- **Factoring Scope**: `Policy_v1.63.pdf` (p. 44) explicitly states **Factoring is not permitted for Retail customers**, and p. 76 defers factoring collateral valuation to a separate *Factoring Policy* — whereas `TEST-CRP-001` models Factoring inside Retail SME (`7%` LGD, `25%` debtor concentration cap, BCR N/A).

---

## 4. Domain Concepts & Codebase Reconciliation

### A. Financial Data Capture & Multi-Year Health Analysis (`exported_memory/concepts/Financial Data Capture and Risk Review.md`)
*(Note: `TEST-CRP-001 v1.4` citations in `exported_memory/` originated from the sample test policy.)*

| Verification Point | Status | Current Evidence & Guidance |
| :--- | :--- | :--- |
| **1. Reconcile 42-field initial design vs. 50+ field reported build** | **✅ Resolved** | `config/fin/canonical_fields.yaml` (v2.0) defines **42 `EXTRACTED`** + **11 `DERIVED`** = **53 financial-analysis fields** (plus **16 `CONTEXT`**, **18 `CASE_INPUT`** = 87 total, plus dynamic tenant custom fields via `CanonicalFieldRegistry`). |
| **2. Recover omitted field names & structural refinements** | **✅ Resolved** | Confirmed in v2.0 dictionary: `shortTermBankDebt` narrowed to overdrafts/RCF `< 1yr`; `currentPortionLongTermDebt` & `currentPortionLeaseLiabilities` separated; `netDebt` derived (printed value checked via `C-14`); `tradeReceivables` split from `otherReceivables`; `subordinatedDebt` added (`subordinated_to_bank`); `totalLiabilities` -> `totalEquityAndLiabilities` deprecated alias. |
| **3. Reconcile BCR formula & 9 inputs across both policies** | **⚠️ OPEN (Dual-Policy Divergence)** | Current `config/fin/ratio_registry.yaml` implements the **sample policy (`TEST-CRP-001`)** 9-input BCR formula. `Policy_v1.63.pdf` uses a P&L-anchored formula `(NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)` (see §3B). Keep current schema/API stable until any bank-specific registry profile is explicitly approved. |
| **4. Verify BCR thresholds** | **⚠️ OPEN (Live Discrepancy)** | `config/fin/ratio_registry.yaml` (lines 145–170) still assigns DSCR thresholds (`>= 1.25` / `>= 1.20`) to `BCR_HISTORICAL` and `BCR_PROJECTED` — matching neither `Policy_v1.63.pdf` nor `TEST-CRP-001 §8.2`. **Guardrail**: Do not rely on BCR threshold verdicts in reports until aligned. |
| **5. Period metadata & multi-year slots in UI** | **⚠️ OPEN (Verify in Pega)** | Backend `canonical_fields.yaml` separates document category from period metadata (`periodStart`, `periodEnd`, `periodType`, `assuranceType`, `auditOpinion`, `fiscalYearEnd`, `figuresSubmissionDate`). Verify Constellation UI & exception-first queue cleanly present arbitrary historical years and multi-year forecasts for specialist health review. |
| **6. RSME 2.0 risk snapshots & final-RRR override flow** | **⚠️ OPEN (Out of FDI Scope / Not Built)** | Belongs to the downstream HyperCred credit-memo/risk workstream; not built yet. |

### B. Factoring Data Capture (`exported_memory/concepts/Factoring Data Capture.md`)
- **Domain & Trust Boundary**: Factoring is receivables-based financing where recourse terms, debtor quality, invoice aging, and disputes govern risk and recovery. Always separate **bank-held factoring** (internal systems) from **external-factor data** (customer disclosure/statements — verify source & reliability before relying on it).
- **Implemented Today (FDI Generic Support)**: `facilities[]` (`product_type: FACTORING`, `recourse`), `factoringAdvanceOutstanding`, `debtorBookTotal`, `largestDebtorExposure`, check `C-13`, `DEBTOR_CONCENTRATION` (`UWC-06 <= 25%`), `DSO_DISTORTED_BY_FACTORING`, and BCR exemption (`NOT_APPLICABLE`).
- **Design-Exploration Proposals (Not Implemented Schemas)**: Dedicated factoring-specific attributes (provider type, recourse/disclosure terms, advance rates, credit insurance, pledge registration, policy references) and receivables/debtor ledger inputs (AR aging, debtor/invoice IDs, due dates, dispute flags, payment status).

---

## 5. Research & Understanding Changelog

| Date | Source / Activity | Summary of Updates |
| :--- | :--- | :--- |
| **2026-12-20** | Imported `exported_memory/` (2 concept notes + 4 workstream notes) and reconciled against live Policifer repo | Created `docs/RESEARCH_AND_MEMORY_LOG.md` and updated `GEMINI.md` (v2.0 42 extracted + 11 derived = 53 financial-analysis fields, workstreams, open BCR threshold mismatch, factoring proposals). |
| **2026-12-21** | User clarification + full 138-page cross-verification of `Policy/Policy_v1.63.pdf` vs. `Policy/TEST-CRP-001_Credit-Risk-Policy.pdf` and `config/fin/ratio_registry.yaml` | Established `Policy/Policy_v1.63.pdf` as authoritative reference policy and `TEST-*` policies as sample prototype fixtures. Sharpened the two-workstream boundary: **Standalone FDI** (active focus — multi-year company financial health metrics/ratios driving any specialist decision) vs. **HyperCred Credit Memo** (broader downstream workflow). Documented the full BCR Dutch-symbol divergence, UWC external-annex delegation, 24-month statement aging rule, and Retail factoring prohibition in `Policy_v1.63.pdf`. |
| **2026-12-21** | European market research, 5-category policy alignment, and read-only core schema audit (`001_create_fin_schema.sql`, `detect.py`, `canonical_fields.yaml`) | Created [`docs/FDI_STANDALONE_PRODUCT_PLAN.md`](FDI_STANDALONE_PRODUCT_PLAN.md) defining Standalone FDI as Europe's Audit-Grade Multi-GAAP Financial Spreading & Health Intelligence Layer, capturing the full-fledged 5-category / 3-channel dual-intake target architecture while strictly locking execution scope to the Demoable MVP (existing 53 core fields + 16 context, zero DB/API/code changes applied). |
| **2026-12-21** | Completed Stage 2 functional governance & updated Stage 3 dynamic policy design in [`docs/FDI_STANDALONE_PRODUCT_PLAN.md`](FDI_STANDALONE_PRODUCT_PLAN.md) | Locked document-period decoupling, multi-policy ingestion & immutable Policy Pack versioning, 3-step Hybrid Document Precedence & Conditional Override Lock (5-W audit), 21/5 ratio split with Admin Formula Studio (defaults always visible) & single Active Policy Pack toggle, 3-tier Exception Queue & Verified Snapshot exit rule, 4-layer Formula Consistency & Golden-Vector Verification Gate, declarative generic/policy-derived `EXEMPT_IF` & override rules, Europe/UK launch with global multi-language readiness, and policy-agnostic Stage 3 demo design. |
| **2026-12-21** | Completed Stages 3, 4 & 5 of [`docs/FDI_STANDALONE_PRODUCT_PLAN.md`](FDI_STANDALONE_PRODUCT_PLAN.md) | Locked Stage 3 positive-path default & MVP demo scope, Stage 4 EU/UK regulatory alignment (EU AI Act, EBA LOM, DORA, GDPR, UK GDPR, FCA/PRA, SS1/23), regional data sovereignty & zero-training promise, NL+IFRS -> UK/EU accounting rollout, 4-role RBAC + Maker-Checker + immutable audit/exit portability, and Stage 5 public-domain-first testing strategy (real EU/UK public filings first, flexible synthetic generation as supplement) with 5 EU/UK target buyer segments (detailed customer journeys deferred for dedicated follow-up). |
| **2026-12-21** | Independent gap review of the product plan (end-user lens) + user decisions | Added to the plan: §3I row-level remap/split/combine/exclude with mapping trail, unmapped residual line, and governed correction memory; §3J Counterparty Profile with verified-snapshot carry-over and period-by-period fill order (snapshot -> attached documents incl. comparatives -> missing-doc chaser); §3K segment phasing (MVP Phase 1 = banking workflows; MVP Phase 2 = insurers & procurement with bulk Portfolio Screening). No code/schema changes. |
| **2026-12-22** | Finalized all 10 Enterprise Architecture decisions & kicked off Milestone 0 | Locked all 10 architecture decisions into `docs/FDI_ARCHITECTURE_BLUEPRINT.md`: (1) frozen `v1` (`v1.0-baseline`) + clean `/fdi-core` APIs inheriting/retrofitting `src/fin/`, 4 roles (`Financial Specialist`, `Admin`, `Credit Risk Officer`, `Auditor`), 6-tab Tenant Onboarding matrix; (2) `t4g.medium` (`<= €25/mo` auto-stop) control plane + 4 configurable HTTPS AI/ML endpoints (`PARSER`/Docling, `LLM`, `VLM` pinned to Apache-2.0 `Qwen2.5-VL-7B/32B`, `EMBEDDING`/`BAAI/bge-m3`); (3) clean `fdi_core` schema + 6-level backbone + fresh Policy RAG onboarding; (4) DORA NFRs (`RPO <= 24h -> <= 5m`, `RTO <= 4h -> <= 1h`, tested restores); (5) unique `tenant_slug` multi-tenancy (Keycloak Realm, Temporal Namespace, `FORCE RLS`, per-tenant S3/KMS); (6) 5-pillar contracts (OpenAPI 3.1 `contracts/openapi-fdi-core.yaml`, `Idempotency-Key`, CloudEvents v1.0, RFC 9457, `oasdiff`); (7) **Apache KIE DMN 1.5 (FEEL `BigDecimal`)** unified as single visual non-Python calculation + policy engine (`neutral-health-ifrs.dmn` + optional `bank-policy-vX.dmn`, keeping `C-01..C-14` locked); (8) Terraform + GitHub Actions + Alembic + W3C tracing + runbooks; (9) private Docker -> strict mTLS, Modal Bearer+HMAC (Class 1 synthetic only) -> EU VPC/BYOC; (10) Minor (Unit/DMN/ARM64) vs. Major (E2E/Replay/RLS/Load) tiered test gates. Drafted `docs/design/FDI_CORE_DATA_MODEL_DRAFT.md` (26 `fdi_core` tables) and `docs/design/FDI_CORE_API_CONTRACTS_DRAFT.md` (9 `/fdi-core` route groups) for user sign-off. Legacy `v1` (`fin.*`) remains frozen; new product standardized on **`fdi_core`**. No app code or DB migrations executed yet. |
