# Policifer Project Instructions, Memory & Rules

> **Living Research & Understanding Log**: See [`docs/RESEARCH_AND_MEMORY_LOG.md`](docs/RESEARCH_AND_MEMORY_LOG.md) for the full, continuously updated synthesis of workstreams, domain concepts, architectural decisions, dual-policy cross-verification (`Policy_v1.63.pdf` vs. `TEST-CRP-001`), and open verification points. Update that log whenever research findings, designs, or implementation states change.
> **Development Incidents & Lessons Memory Log**: See [`docs/DEV_INCIDENTS_AND_LESSONS_LOG.md`](docs/DEV_INCIDENTS_AND_LESSONS_LOG.md) for every build, CI/CD, AWS, DB, DMN, and Temporal incident (`INC-01..INC-23`) with root causes and preventive rules. Append new incidents whenever unexpected failures occur.

### Mandatory Local Compilation & Pre-Push Gate (`INC-23` — Zero CI-Only Surprises)
- **NEVER commit or push** until `python scripts/fdi_core/pre_push_check.py` passes `100%` locally (runs Ruff across `src/`, `tests/`, `scripts/`, `db/alembic/versions/`; Mypy across `src/fdi_core` **and** all `*_live_integration.py` tests; full `pytest tests/fdi_core/` **without `--ignore`**; executable static incident guards in `tests/fdi_core/test_static_guards.py`; and OpenAPI 3.1 contract export).
- **NEVER pass `--ignore` on `tests/fdi_core/test_*_live_integration.py`**: rely on `@pytest.mark.skipif` so every live integration test module is always imported, collected, and type-checked locally before pushing.
- **Codify every incident class as a static test**: whenever a new CI or live-DB incident occurs (`INC-20` Alembic `<= 32` chars, `INC-21` `OPERATOR(extensions.<=>)`, `INC-23` live test imports), add an executable guard to `tests/fdi_core/test_static_guards.py` immediately.

### Independent Counter-Verification of External Sprint Validation Reports (`docs/reviews/`)
- After every sprint, an independent external AI validation agent writes its solution validation report into **`docs/reviews/`** (e.g., `docs/reviews/SPRINT_5_SOLUTION_ARCHITECT_VALIDATION.md`).
- **NEVER blindly accept external validation findings as-is**, and NEVER start changing code immediately upon reading them.
- Before acting on any report in `docs/reviews/`, ALWAYS perform your own independent research against the actual codebase, tests, CI pipelines, `docs/FDI_STANDALONE_PRODUCT_PLAN.md`, `docs/FDI_ARCHITECTURE_BLUEPRINT.md`, `docs/SPRINT_PLAYBOOK.md`, and locked user decisions:
  1. Verify every cited file, line number, and runtime path directly in code.
  2. Determine **why** each flagged deviation occurred (implementation bug, spec conflict between Product Plan vs. Blueprint/Playbook, missed sprint commitment, unscheduled core gap, or intentional approved deferral).
  3. Classify every finding objectively as **Confirmed Real Gap**, **Partially Valid / Overstated**, **Spec Conflict / Approved Evolution**, or **Validator Misinterpretation / False Positive**.
  4. Present the evidence-backed counter-audit to the user first; only execute fixes on findings confirmed and approved by the user.

---

## 1. Critical Governance Rules

### Schema Stability (CRITICAL RULE)
> **Never change any database schema, API request/response schema, or DTO contract without prior consultation.**
> Services are implemented and integrated into the active Pega case management application. Any uncoordinated changes to API fields, table structures, or response formats will break the Pega case integration.

### Pega Rule Creation & Class Inheritance Governance (CRITICAL RULES)
1. **Prior Confirmation Required**: Always ask for user confirmation before creating any Pega rules, specifying the exact **Class Name** and **Ruleset / Branch Ruleset**.
2. **CTS Core Model Class Inheritance**:
   - Work classes (`OZQGVU-Financial_1-Work-*`) remain under the application work hierarchy.
   - Any new Integration (`Int-`) or Data (`Data-`) classes should preferably inherit from the embedded **CTS Core Model** classes: **`CTS-Int`** (for integration classes) and **`CTS-Data`** (for data classes), unless explicitly instructed otherwise (e.g., when `OZQGVU-Financial_1-Int-*` is explicitly approved).
3. **Zero Redundant or Duplicate Rules**:
   - Never create redundant or overlapping rules across rulesets or branch rulesets.
   - Strictly validate that multiple rules with the **same name** or **same label** are NEVER generated within the same ruleset or branch ruleset, as duplicate names/labels break Pega Constellation UI loading. Always audit existing rules before creating a new rule.

### Policy Authority & Generic Design Guardrails
- **Authoritative vs. Sample Policy**:
  - **`Policy/Policy_v1.63.pdf`** (Rabobank Retail Financing Policy & Instructions v1.63, English-translated copy in repo) is the **actual authoritative reference policy**.
  - **`TEST-CRP-001` (`Policy/TEST-CRP-001_Credit-Risk-Policy.pdf`), `TEST-CRP-002`, and any policy prefixed with `TEST-`** are **sample test policies only** — never present them as authoritative bank policy.
  - Both policies serve a **generic, bank-reusable design**: `Policy_v1.63.pdf` grounds real-world banking workflow/data requirements, while `TEST-CRP-001/002` provides a self-contained numeric test ruleset for prototyping external bank annexes (such as numeric UWC tables and factoring rules) via the pluggable, versioned `ratio_registry.yaml`.
- **AI informs, human decides**: No agent or pipeline (FDI, Policy RAG, Specialist Assistant, or Competitor Intelligence Agent) outputs autonomous credit scores, ratings, or approve/decline underwriting verdicts (EU AI Act high-risk credit-scoring boundary).
- **Strict separation of concerns**: Keep evidence-backed extracted values distinct from derived calculations, policy lookups, and AI-drafted narratives. Never generate numbers in LLM prompts; preserve document/page provenance, source labels, and confidence end to end.
- **Persistent Field Provenance & Override-Lock Integrity (`fdi_core.financial_states`)**: Every financial cell written to PostgreSQL MUST explicitly persist its true lineage in the schema columns — never hardcode `field_type = 'EXTRACTED'` / `provenance_type = 'DOCUMENT'` on mutations:
  - **Specialist overrides** (direct override, material remap, or conflict resolution) MUST persist `status = 'OVERRIDDEN'`, `provenance_type = 'SPECIALIST_OVERRIDE'`, `is_override_locked = TRUE`, `override_lock_tier` (`SPECIALIST` or `PEER_DUAL_CONTROL`), and `pending_approval_id` while awaiting peer sign-off.
  - **Carry-over historical periods** MUST persist `field_type = 'CARRIED_OVER'`, `provenance_type = 'CARRIED_SNAPSHOT'`, and `carried_from_snapshot_id`.
  - **Re-extraction protection**: Subsequent document extraction or ingestion runs MUST NEVER silently overwrite any cell with `is_override_locked = TRUE`.
- **Policy-versioned logic**: Keep bank-specific formulas and thresholds in a versioned registry; surface `POLICY_UNDEFINED` rather than silently guessing a formula or threshold.
- **Built-in Curated Regulatory & GAAP Baselines (`fdi_core`)**: `fdi_platform` holds curated, Golden-Vector-tested `(country_code, primary_gaap)` baseline packs (**today only `neutral-health-ifrs.dmn` exists; NL/UK/DE packs + structured pack columns via Alembic `0003` land in Sprint 5**). Packs and their statutory updates are **shipped as versioned platform releases — never fetched from the web at onboarding** (locked 2026-12-30). Packs are anchored to **EU-Endorsed IFRS (`Reg. 2023/1803`)**, **IFRS 18 (`Reg. 2026/338`, eff. Jan 2027) / EBA FINREP (`Sep 2027`)**, **EBA/GL/2020/06** + **IAASB ISA 570**, and **National GAAP / Audit Law** (e.g., Dutch Book 2 BW Art. 2:393/2:396 + mandatory SBR Jan 2026, UK FRS 102, DE HGB). Auto-loaded during onboarding (never LLM-generated from raw EUR-Lex PDFs at onboarding). Tenants may edit cloned baseline DMN rules **or** layer bank-specific Policy Overlays (`Policy_v1.63.pdf` / BCR) on top—every edit creates a `DRAFT` requiring FEEL validation, Golden-Vector dry-run, and **Admin → Credit Risk Officer** four-eyes approval (`C-01..C-14` stay locked). CRR III / IFRS 9 ECL remain in downstream risk engines; AML/CSRD remain outside core financial spreading.

---

## 2. Two-Workstream Framing & Program Memory

Always maintain a clean separation between **Standalone FDI** (active focus in this project) and the broader **HyperCred Credit Memo** program:

1. **Standalone Financial Document Intelligence (FDI — `src/fdi_core/` active product; legacy `src/fin/` frozen at `v1.0-baseline`)**:
   - **Goal**: Give a financial specialist a **year-by-year (multi-period) view of a company's financial health** — accurate extracted figures, derived metrics, deterministic accounting checks, and transparent ratios showing the actual numbers that drive **any** downstream decision (not coupled to credit-memo verdicts).
   - **Status**: **`fdi_core` Sprints 0–4.5 Verified & Merged to `fdi-core/development`** (Sprints 0–3.5 verified live on AWS; Sprint 4 + 4.5 Analyst Trust & Hardening verified on standing GitHub Actions real Postgres 16 `fdi_app_rw` + real Keycloak 26 CI gate with `90.20%` coverage, `0` DDL changes, `57` OpenAPI 3.1 paths; AWS EC2 kept stopped until Sprint 5 live verification; legacy `v1` frozen untouched on `origin/main`).
   - **Core Scope**: Multi-tenant (`tenant_id`, `tenant_slug`, `case_id`); Canonical dictionary v2.0 seeded via Alembic `0002_seed_canonical_v2` (**53 core financial fields** = `42 EXTRACTED + 11 DERIVED`, plus **16 `CONTEXT`** + **24 `CASE_INPUT`** = **93 platform seed fields**, 100% superset of `neutral-health-ifrs.dmn`); locked checks `C-01..C-14`; **21 Neutral Health DMN ratios** (pre-loaded EU/IFRS/FINREP/Local-GAAP/EBA baseline) + optional CRO-approved Bank Policy Overlay DMN; `<100-word` non-advisory narratives.
2. **HyperCred Credit Memo & Advisory Workstreams (Broader Program / Downstream Consumers)**:
   - **Policy Document RAG (`src/policifer/`)** — **Implemented (Ingestion, Enrichment & Retrieval)**: Structure-aware Docling GPU parsing into relational Postgres tables (`sections`, `blocks`, `figures`, `annotations`, `chunks`) + `pgvector`/FTS hybrid retrieval + 2-stage VLM figure enrichment (`classify-v1.0` -> `enrich-v1.0`). Authoritative target corpus: **`Policy/Policy_v1.63.pdf`** (keep `TEST-*` docs segregated as test fixtures). Coverage-led evaluation ongoing.
   - **Specialist AI Assistant** — **Planned (Design Stage)**: Pega case-aware chat using active case context + approved policy evidence for answers, follow-up questions, and bounded report drafts (Introduction, Business Analysis, historical Financial Analysis) behind explicit specialist approval, RBAC, masking, and audit trail.
   - **Competitor Intelligence Agent** — **Planned (v1.0 Design Written; API Schema Unconfirmed)**: Azure AI agent (GPT-4.1/GPT-5 + GA Web Search forced tool use) receiving **public applicant identifiers only**. Specialist controls confirmed peer set; no web-sourced financial benchmarks (use Orbis/Graydon/CBS for Dutch SMEs); 3-tier verification (negative events require 1 Tier-1 or 2 independent sources, else `unverified_signals`); strict JSON schema (`additionalProperties: false`, all keys in `required`); 8 go-live test cases targeting zero hallucinations.
   - **Risk Modeling & Underwriting** — **Not Yet Built (Phase 1 Design)**: RSME 2.0 owns PD and RRR; LGD and EAD derived separately; changed RSME inputs create a new versioned risk snapshot; final-RRR override is a separate documented approval flow.

---

## 3. Domain Concept Memory & Cross-Verification Caveats

- **BCR vs. DSCR & Dual-Policy Discrepancies (`Policy_v1.63.pdf` vs. `TEST-CRP-001`)**:
  - **BCR** (Banking Capacity Ratio) is a formal repayment-capacity test; **DSCR** (`EBITDA / debtService`) is a separate financial-health indicator — never conflate them.
  - **⚠️ Critical BCR Formula Divergence**: In **`Policy/Policy_v1.63.pdf`** (pp. 20–21, 63–64), Historical BCR is `(NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)` using Dutch symbols (`NW` = annual net profit, `AS_H` = annual depreciation, `R_H` = existing annual interest, `PO` = private withdrawals, `C_H` = profit normalization correction, `R_N` = post-financing interest, `AL_N` = post-financing principal repayments, `O` = other 12m obligations — no `- H` term). In sample policy `TEST-CRP-001 §8.1` and current `config/fin/ratio_registry.yaml`, those symbols were mis-expanded into different English inputs (`bcr_netOperatingCashflow`, `bcr_assetSaleProceedsCommitted`, `bcr_reservesReleased`, phantom `bcr_headroomBuffer`, `bcr_capitalInjectionCommitted`, etc.).
  - **⚠️ BCR Threshold & UWC Gap**: `config/fin/ratio_registry.yaml` (`2026-10-28.1`) still applies DSCR thresholds (`>= 1.25` / `>= 1.20`) to `BCR_HISTORICAL` and `BCR_PROJECTED`, matching neither `Policy_v1.63.pdf` (forecast triggers `< 1.1 / 1.15 / 1.2 / 1.3`, formal UWC delegated to external *Business Rules UWC*) nor `TEST-CRP-001 §8.2` (`1.10 / 1.20 / 1.30`). **Do not rely on BCR threshold verdicts in reports until explicitly aligned.**
  - **External PDFBox Utility**: Tested outside Pega; do not assume it is integrated into the Pega runtime.
- **Factoring Data Capture**:
  - Under `Policy/Policy_v1.63.pdf` (pp. 44, 76), Factoring is **not permitted for Retail customers** and is governed by a separate *Factoring Policy*; `TEST-CRP-001` models Factoring inside Retail SME as a prototype fixture.
  - Current FDI codebase supports basic factoring inputs (`facilities[].product_type = FACTORING`, `recourse`, `factoringAdvanceOutstanding`, `debtorBookTotal`, `largestDebtorExposure`), check `C-13`, `DEBTOR_CONCENTRATION` (`UWC-06 <= 25%`), `DSO_DISTORTED_BY_FACTORING`, and BCR exemption. Extended factoring details and receivables/debtor ledger inputs remain **design-exploration proposals**.
  - Always distinguish **bank-held factoring** (internal systems) from **external-factor data** (customer disclosure/statements — verify source and reliability before use).
