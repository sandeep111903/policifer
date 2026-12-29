# Policifer Project Instructions, Memory & Rules

> **Living Research & Understanding Log**: See [`docs/RESEARCH_AND_MEMORY_LOG.md`](docs/RESEARCH_AND_MEMORY_LOG.md) for the full, continuously updated synthesis of workstreams, domain concepts, architectural decisions, dual-policy cross-verification (`Policy_v1.63.pdf` vs. `TEST-CRP-001`), and open verification points. Update that log whenever research findings, designs, or implementation states change.
> **Development Incidents & Lessons Memory Log**: See [`docs/DEV_INCIDENTS_AND_LESSONS_LOG.md`](docs/DEV_INCIDENTS_AND_LESSONS_LOG.md) for every build, CI/CD, AWS, DB, DMN, and Temporal incident (`INC-01..INC-15`) with root causes and preventive rules. Append new incidents whenever unexpected failures occur.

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
- **Policy-versioned logic**: Keep bank-specific formulas and thresholds in a versioned registry; surface `POLICY_UNDEFINED` rather than silently guessing a formula or threshold.

---

## 2. Two-Workstream Framing & Program Memory

Always maintain a clean separation between **Standalone FDI** (active focus in this project) and the broader **HyperCred Credit Memo** program:

1. **Standalone Financial Document Intelligence (FDI — `src/fin/`, Active Focus)**:
   - **Goal**: Give a financial specialist a **year-by-year (multi-period) view of a company's financial health** — accurate extracted figures, derived metrics, deterministic accounting checks, and transparent ratios showing the actual numbers that drive **any** downstream decision (not coupled to credit-memo verdicts).
   - **Status**: **Implemented & Deployed** (Modal `fin-api`, `fin-orchestrator`, `fin-embedder` + Postgres 16/`pgvector` + AWS S3 + Pega `Financial_1` `BP-25`).
   - **Core Scope**: Multi-tenant (`tenant_id`, `case_id`); S3 naming `<case_id>_<stem>_<timestamp>.<ext>`; Canonical dictionary v2.0 (`config/fin/canonical_fields.yaml`: **42 `EXTRACTED` + 11 `DERIVED` = 53 financial-analysis fields**, plus **16 `CONTEXT`**, **18 `CASE_INPUT`**, and dynamic tenant custom fields via `CanonicalFieldRegistry`); checks `C-01..C-14`; **26 versioned ratios** (`config/fin/ratio_registry.yaml`, currently parameterized with sample test policy `TEST-CRP-001/002 v1.4`); `<100-word` contextual narratives.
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
