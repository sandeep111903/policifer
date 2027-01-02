# Standalone Financial Document Intelligence (FDI) — Product Plan & Roadmap

> **Status**: Active Product Plan (Aligned with `fdi_core` Sprints 0–3.5 & Built-In Curated EU/IFRS/FINREP/Local-GAAP/EBA Baselines)
> **Last Updated**: 2026-12-30
> **Program Context**: Separates **Standalone FDI** (active product focus) from the broader **HyperCred Credit Memo & Advisory** program. See [`RESEARCH_AND_MEMORY_LOG.md`](RESEARCH_AND_MEMORY_LOG.md) for dual-policy cross-verification (`Policy_v1.63.pdf` vs. `TEST-CRP-001`).

---

## 1. Product Identity, Positioning & Hard Boundary

### Positioning Statement
**Standalone FDI** is Europe's **Audit-Grade, Multi-GAAP Financial Spreading & Health Intelligence Layer** for banks, lenders, leasing/factoring firms, credit insurers, and corporate financial specialists. It converts multi-year, multi-format company financial documents into **verified, source-cited financial health figures, deterministic accounting checks, and transparent ratios**—surfacing the actual numbers that drive *any* downstream decision.

### European Competitive Whitespace
| Market Category | Typical Players | Gap Addressed by Standalone FDI |
| :--- | :--- | :--- |
| **Heavy Credit / LOS Suites** | Moody's CreditLens, nCino, OakNorth, Axe Finance | High cost, multi-year lock-in; forces workflow replacement just to get automated spreading. |
| **Generic OCR / IDP Extractors** | Klippa, Prestatech, Docsumo, Inscribe | Stop at raw field extraction; lack accounting identity checks (`C-01..C-14`), multi-year precedence, footnote risk linking, and business-governed ratio engines. |
| **Structured Data Pipes** | SBR Nexus (NL), Validis, Codat, Bizcuit | Cover standardized accounting/XBRL feeds well, but cannot process messy PDF annual reports, management accounts, consolidated groups, forecasts, or qualitative audit notes. |
| **Credit Scoring Fintechs** | Wiserfunding, black-box PD vendors | Trigger heavy **EU AI Act Annex III** high-risk scoring scrutiny and model-risk drag. |

**Core Differentiators**:
1. **Unstructured + Structured Financial Truth**: Handles messy European PDFs/Excel today while complementing (not competing with) SBR/XBRL, accounting software, and Open Banking APIs.
2. **Accounting-Verified Lineage**: Deterministic consistency checks (`C-01..C-14`), cell-to-page provenance, confidence scores, and audited human overrides aligned with **EBA Loan Origination Guidelines (`EBA/GL/2020/06`)**.
3. **Business-Governed Multi-GAAP Schema**: Zero-training custom field, formula, and bilingual synonym governance across fragmented European GAAPs.
4. **Hard Product Boundary (No Black-Box Scoring)**: FDI **informs specialists with factual numbers** and **never** outputs autonomous credit ratings or approve/decline underwriting verdicts—keeping FDI outside EU AI Act high-risk credit-scoring scope.

---

## 2. Packaging Models & European Compliance Posture

### Target Packaging Options (Future Commercial Tiers)
- **Option A — Headless API + Embeddable UI SDK (FDI Engine)**: Plugs directly into existing bank LOS/CRM/case platforms (e.g., Pega, nCino, CreditLens, SAP).
- **Option B — Turnkey Web Workbench (FDI Studio)**: Standalone multi-year spread viewer, side-by-side source PDF verification, exception queue, no-code Schema Studio, and structured export.
- **Option C — Sovereign / Customer-VPC Pack (BYOC)**: Customer-hosted EU deployment keeping 100% of borrower data inside the institution's regulatory perimeter.

### European & UK Regulatory, Security & Governance Requirements (Stage 4 — Locked)
1. **EU & UK Regulatory Alignment & Built-In Curated Baseline Packs**:
   - **Built-In Accounting & Supervisory Baselines (`fdi_platform`, auto-loaded by `country_code` + `primary_gaap`)**: Pre-loaded, Golden-Vector-tested packs aligned with **EU-Endorsed IFRS (`Reg. 2023/1803`)**, **IFRS 18 (`Reg. 2026/338`, eff. Jan 2027) & EBA FINREP (`Sep 2027`)**, **EBA LOM (`EBA/GL/2020/06`)**, **IAASB ISA 570 (Going Concern)**, and **National GAAP / Statutory Audit Law** (e.g. **Dutch Book 2 BW Art. 2:393/2:396** 2-of-3 audit-size rules + mandatory **SBR** from Jan 1, 2026; **UK FRS 102**; **DE HGB**).
   - **Pack Delivery Rule (Locked)**: Baseline packs and statutory updates ship as **versioned platform releases** (never fetched from the web at onboarding). Today only the IFRS Neutral Health pack exists; NL/UK/DE packs arrive in Sprint 5.
   - **Editable Defaults + Bank Policy Overlays (Mandatory Four-Eyes)**: Tenants can edit cloned baseline DMN rules **or** layer proprietary bank credit policies (`Policy_v1.63.pdf` / BCR / UWC bands) on top; every edit creates a `DRAFT` requiring automated FEEL validation, Golden-Vector dry-run, and **Credit Risk Officer** sign-off (mutually exclusive from **Admin**). Locked accounting identities (`C-01..C-14`) remain non-editable.
   - **Hard Regulatory Boundary**: **EU AI Act** (outside Annex III high-risk autonomous credit scoring—informs humans only), **DORA** operational resilience & 1-click exit portability, **GDPR / UK GDPR**, **FCA/PRA Operational Resilience**, and **PRA SS1/23**. CRR III / IFRS 9 ECL belong to downstream bank risk models (RSME 2.0); AML/KYC and CSRD/ISSA 5000 stay outside core financial spreading.
2. **Data Sovereignty & Zero-Training Commitment**: Regional data residency (**EU or UK**), **zero retention or training** on customer documents by third-party AI providers, and an enterprise **Customer-Hosted (BYOC)** deployment option.
3. **Accounting & Language Launch Order (Global-Ready)**:
   - **MVP**: **Dutch GAAP (`NL`)** + **IFRS / English (`EN`)** *(baseline built)*.
   - **Phase 2**: **UK FRS 102**, **DE HGB**, **FR PCG**, **BE-GAAP**, plus **SBR / XBRL / ESEF**.
   - **Global Readiness**: Language-agnostic ingestion, accounting synonym packs, and full UI/narrative localization.
4. **4-Role RBAC, Maker-Checker Segregation of Duties & Immutable Audit** *(Reconciled 2027-01-02 with Blueprint & Playbook locked roles)*:
   - **Financial Specialist (`FINANCIAL_SPECIALIST`, incl. Peer-FS 4-Eyes)**: Case intake/connector pulls, exception & conflict resolution, 5-W cell overrides, Neutral vs. Active Policy Overlay toggle, Verified Snapshot freeze & export; a **second peer Financial Specialist** (same portfolio, step-up MFA, `checker != maker`) approves material overrides, Tier-1 waivers, and conflict/remap overrides. *(Blocked from editing formulas/policies or deleting logs.)*
   - **Schema & Policy Admin (`ADMIN`, *Maker*)**: Custom fields & standard formulas (defaults always visible), multi-policy upload, Golden Test-Vector dry-runs, draft Policy Packs. *(Mutually exclusive from `CREDIT_RISK_OFFICER`; blocked from self-activating and blocked from editing live case numbers.)*
   - **Credit Risk Officer (`CREDIT_RISK_OFFICER`, *Checker / 2nd-Line Approver*)**: Reviews Golden Test-Vector numeric diffs & policy clause diffs; promotes DMN formulas, Policy Packs, Prompts, Synonyms, post-go-live Config Changes, and DORA Exit Exports to **`ACTIVE`** *(Maker-Checker toggleable for small non-bank tenants in Sprint 6)*.
   - **Auditor / Compliance (`AUDITOR`, *Read-Only*)**: Read-only visibility across frozen Verified Snapshots, citations, 5-W override logs, Policy Pack history, and **1-click full compliance export** (JSON in Sprint 5; Excel/PDF in Sprint 6). *(Zero write rights.)*
   - *(Phase 2 External Role)*: **External Client / Accountant Uploader** scoped strictly to uploading requested files into a single case link with zero internal visibility.
   - **Enterprise Access Guardrails**: Strict `tenant_id` isolation + optional portfolio/case-team access walls, enterprise SSO (OIDC/SAML) with default-deny least privilege, write-once immutable audit logs (no role can alter frozen snapshots), and 1-click full exit export for DORA/PRA portability.

---

## 3. Full-Fledged Target Data Architecture (5 Categories + 3-Channel Dual Intake)

### A. Policy-Verified 5 Document Categories
Cross-verified against `Policy/Policy_v1.63.pdf` (authoritative reference policy) and `TEST-CRP-001` (functional proxy for external annexes):

| # | Document Category | Target Source Documents & Data | Policy Alignment (`Policy_v1.63.pdf`) |
| :--- | :--- | :--- | :--- |
| **1** | **Historical Statutory Accounts** *(2–3+ yrs)* | Consolidated & standalone Annual Accounts (Balance Sheet, P&L, Cash Flow, Footnotes) + Auditor/Accountant Report | **100%** — Final/draft accounts (max 24m old), independent accountant (`> €250k`), SBR Nexus combined reports *(pp. 20, 100–104)* |
| **2** | **Current & Forward Performance** | Interim / YTD Management Accounts, Trial Balance, Latest Estimate (`LE`), 1–3 Year Forecasts & Liquidity Budgets, Business Plans | **100%** — Forecasts & post-investment balance sheets (max 6m old), liquidity forecasts, business plans, Lease starter P&L *(pp. 20–22, 44–45, 63, 102)* |
| **3** | **Cash Flow, Debt & Working Capital** | 12–13m Business Bank Statements / Transactions (`TRX`), Debt & Lease Schedules, AR/AP Aging, Debtor Concentration, Factoring Statements | **100%** — 12–13m TRX via PSD2/MT940 (excluding non-operating accounts), debt/lease obligations, WC cycles *(pp. 20–21, 26–27, 45, 64)*; proxy policy adds AR/factoring |
| **4** | **Tax, Entity Registry & Credit Bureau Proof** | Corporate / Personal Income Tax Returns (`IB`/`VPB`), VAT Returns, Commercial Registry Extracts (KvK, Handelsregister, Companies House), **Credit Bureau Checks (BKR / Schufa)** | **100% (with BKR)** — IB tax returns + partner income, VAT support, KvK/SBI age & sector, BKR private debt *(pp. 23–26, 45, 85, 100)* |
| **5** | **Situational Risk Context** *(Optional)* | Collateral / Real-Estate Valuations (`WOZ`/market value), Rental Agreements, Non-Life Insurance, **ESG / Energy Labels & Sector Permits** | **100% (with ESG/Permits)** — Valuations, rental agreements, insurance, 2030 CRE energy labels & nature permits *(pp. 23, 31–37, 56–57, 66–76)* |

### B. Dual-Intake & 3-Channel Acquisition Architecture
Specialists must **never** be locked into one intake method. Throughout the **entire case lifecycle** (initial intake, review, and recalculation), the platform supports both:
1. **Manual Document Upload (Always Available Anytime)**: Specialists or clients can upload files initially, or download a document from another system and upload it as an optional action at any later point in the case lifecycle.
2. **Contextual Missing-Doc Chaser & On-Demand Live Connectors**: When missing or stale inputs are detected during analysis or recalculation, the platform prompts targeted uploads **and** enables one-click connector pulls across standard channels:
   - **Channel 1 — Specialist / Client Upload Portal**: Period-slotted upload requests (separating document category from period metadata), email dropbox, bulk ZIP, and upstream API.
   - **Channel 2 — Standard European External APIs**: **SBR Nexus / XBRL / ESEF** (statutory accounts), **Open Banking PSD2 / MT940 / CAMT.053** (12–13m bank TRX), **Accounting Software Sync** (Exact, AFAS, Twinfield, DATEV, Xero, Sage), **Commercial Registries & Credit Bureaus** (KvK, Handelsregister, Companies House, Orbis/Graydon, BKR/Schufa).
   - **Channel 3 — Internal Bank / Enterprise APIs**: Core banking loan/lease facility schedules (e.g., BBS/Llexs), internal bank account TRX, bank-held factoring ledgers, prior spread stores (CreditLens/Siebel), internal KYC/One-Obligor group data, and collateral registries.

### C. Core Platform Intake & Verification Features
- **Strict Decoupling of Document Class vs. Period Metadata (Locked Design Rule)**:
  - **Document Class** identifies *what* the document is (`Annual Accounts`, `Interim Figures`, `Latest Estimate`, `Financial Forecast`, `Business Plan`, `Transaction Data`, `Tax Return`, `Supporting Document`) and must **never** encode fiscal year, slot (`Current`/`Previous`/`Next`), or scenario.
  - **Period & Reporting Metadata** (`fiscalYear`, `periodStart`/`periodEnd`, `periodType`, `scenario`, `consolidated`, `assuranceType`, `auditOpinion`, `submissionDate`) is tracked independently per extracted period—supporting arbitrary multi-year history (e.g., 3–5+ historical years) and multiple forecast scenarios for the same future year cleanly.
  - Note: While the existing database tracks `fiscal_year` and `period_start`/`period_end` on `fin.documents` and `period` on `fin.case_financial_state`, full decoupling of document class from multi-period/multi-scenario metadata is locked as an explicit product requirement for future schema alignment.
- **Multi-Document Packet Splitting**: Split combined multi-document PDF bundles into distinct classified records.
- **Source Trust Tagging & Integrity Signals**: Label every figure's provenance tier (*Official Registry/SBR* vs. *Audited Statement* vs. *Client-Prepared / External Factor*) and flag PDF tampering or cross-source anomalies.
- **Exception-First Specialist Review**: Highlight only validation failures, low-confidence extractions, or missing required inputs with click-to-source verification and audited manual overrides.

### D. Multi-Document Policy Ingestion & Immutable Rule Versioning (Locked Design Rule)
Real European bank policies span multiple interconnected documents (e.g., Core Financing Policy + *Business Rules UWC* + *Factoring Policy* + *Lease Policy* + Country/Sector Annexes). To support optional bank policy overlays cleanly without breaking standalone FDI neutrality:
1. **Policy Hierarchy & Scope Metadata**: Tag every uploaded policy by layer (*Group/Base Policy -> Country/Segment Override -> Product Policy -> Companion Annex/Rules*), version, effective dates, and status (`ACTIVE`, `DRAFT`, `SUPERSEDED`, `TEST_PROXY`).
2. **Cross-Document Linking & Precedence**: Resolve references across uploaded policy documents with explicit override hierarchy (*Country/Product Policy overrides Base Policy*) and surface `POLICY_CONFLICT` if two active documents contradict each other.
3. **Dangling-Reference Gap Detection**: Detect referenced companion documents not yet uploaded and surface `POLICY_UNDEFINED` (prompting policy upload or an explicitly labeled proxy rule).
4. **Immutable Policy Pack Versioning & Full Auditability**: Every approved policy bundle compiles into an **immutable, versioned Policy Pack** (`policy_pack_id`, `version`, `effective_from`/`effective_to`) through human Policy Owner approval, with a full clause/page diff log on every update. Every case snapshot pins the exact Policy Pack version used at calculation time for 100% audit reproducibility.

### E. Document Precedence, Conflict Resolution & Conditional Override Lock (Stage 2 Decision #1 — Locked)
1. **Automatic Default Proposal (Statement Quality Hierarchy)**: Raw source values from every document are **always preserved (never deleted)**. Default precedence follows the European banking assurance hierarchy:
   - `Tier 1`: **Audited Final Annual Accounts / Official SBR-XBRL** *(Reasonable Assurance — Highest)*
   - `Tier 2`: **Reviewed Annual Accounts** *(Limited Assurance)*
   - `Tier 3`: **Compiled Annual Accounts** *(Independent Accountant, No Assurance)*
   - `Tier 4`: **Draft / Concept Annual Accounts**
   - `Tier 5`: **Latest Estimate (`LE`) / Interim Management Accounts** *(Self-Certified — Lowest)*
   - *Same-Tier Tie-Breaker*: Most recent reporting date (e.g., an **As-Restated** prior-year comparative column proposes the restated value while archiving the **Originally Reported** value).
2. **Smart Conflict Routing**:
   - *Clean Upgrade* (strictly higher assurance tier arrives, e.g., Audited FY24 replaces Draft FY24): Auto-promotes with a non-blocking *"Upgraded: Draft -> Audited"* indicator while retaining the Draft in source history.
   - *True Conflict, Restatement, or Low Confidence* (same-tier disagreement, restated comparative, or low extraction confidence): **Never silently overwrites.** Surfaces a **Conflict Card** displaying **every source document, exact page/cell location, extraction confidence score, assurance tier, and variance**, highlighting the recommended default for **specialist confirmation**.
3. **Cell-Level Conditional Override Lock & 5-W Audit Trail (BCBS 239 / EBA LOM)**:
   - Locks apply at the **cell level** (never freezing an entire period).
   - If a **lower- or equal-tier** document arrives later, the specialist's lock holds automatically (logged in source history).
   - If a **strictly higher-tier** document arrives later (e.g., Audited arrives after a specialist overrode a Draft), the system neither silently breaks the lock nor ignores the audit—it raises a **"Higher-Trust Source Available"** prompt for specialist choice.
   - Every confirmation/override logs an immutable **5-W audit trail** (*Who*, *When*, *From -> To + source citations*, *Why*, and *Snapshot Version*).

### F. Universal Health Ratios, Admin Formula Governance & Policy Overlay Model (Stage 2 Decision #2 — Locked)
1. **Two-Layer Ratio Architecture (21 Universal + 5 Policy-Only)**:
   - **Default Neutral Financial Health (21 Standard Ratios — Always Computed)**: Profitability & Growth (6: `REVENUE_GROWTH`, `EBITDA_GROWTH`, `GROSS_MARGIN_PCT`, `EBITDA_MARGIN`, `NET_MARGIN`, `STAFF_COST_RATIO`), Liquidity & Working Capital (3: `CURRENT_RATIO`, `QUICK_RATIO`, `WORKING_CAPITAL_DAYS`), Solvency & Capital Structure (4: `EQUITY_RATIO`, `GUARANTEE_CAPITAL_RATIO`, `TANGIBLE_SOLVENCY`, `DEBT_TO_EQUITY`), Leverage & Coverage (5: `DEBT_TO_EBITDA`, `NET_DEBT_TO_EBITDA`, `INTEREST_COVER`, `DSCR`, `DSCR_AFTER_TAX`), Cash Flow & CapEx (3: `CASH_CONVERSION`, `FREE_CASH_FLOW`, `CAPEX_TO_DEPRECIATION`).
   - **Policy-Pack-Only Metrics (5 Metrics — Activated Only When a Policy Pack Is Attached)**: `BCR_HISTORICAL`, `BCR_PROJECTED`, `DEBTOR_CONCENTRATION`, `OPERATING_HISTORY_YEARS`, `FIGURES_TIMELINESS_MONTHS`.
2. **Schema-Driven Admin Formula Configurability**:
   - All ratio formulas live in the governed **Tenant Schema & Formula Catalog** (never hidden in code).
   - Every ratio is classified as either **Standard (Schema-Governed)** or **Policy-Defined**.
   - Standard ratios ship with IFRS/industry default formulas **kept visible alongside any custom edits or policy overrides** in the Admin Formula Studio, so Admins can freely inspect, customize to their banking/industry standards, or revert without prematurely locking standard definitions.
   - Policy documents are translated into executable, versioned **Decision Rules**; when an `ACTIVE` Policy Pack defines a ratio formula or threshold, it overlays the standard catalog cleanly (tagged with `Policy Pack + Version + Clause`), while any ratio not governed by the policy falls back to the Admin-configured standard formula.
3. **Strict Role Separation (Admin Governance vs. Specialist Simplicity)**:
   - **Admin / Policy Owner**: Manages uploaded policy versions, tests impact in a **Policy Sandbox**, configures standard formulas, and promotes **one official Policy Pack to `ACTIVE`** per segment/country/tenant (in-flight cases stay pinned to the version active at case creation).
   - **Financial Specialist (In-Case UI)**: Sees **no multi-version picker** (preventing policy shopping and UI clutter). Sees only a **single clean toggle**: **`Neutral Health View`** *(pure multi-year numbers, trends, formulas, and factual narratives—zero pass/fail colors)* vs. **`Policy Overlay ON`** *(applies the single pinned `ACTIVE` Policy Pack's decision rules, neutral reference bands `Within / Outside Reference`, and policy-only metrics—never `"Approve/Reject"` verdicts)*.
4. **Multi-Policy Bundle & BCR Handling**: Hide BCR in default Neutral Health View; activate BCR strictly under the Policy Overlay compiled from uploading **`Policy_v1.63` (*Retail Financing Policy & Instructions*)** together with its **`Credit Risk Assessment & UWC Companion Policy`** (currently file `TEST-CRP-001`), resolving the BCR formula/threshold conflict via Policy Owner sign-off during rule-pack publication.

### G. Exception Queue & "Verified Snapshot" Exit Criteria (Stage 2 Decision #3 — Locked)
1. **3-Tier Exception Queue**:
   - **Tier 1 — Blocking Exceptions** *(must resolve before Verified Snapshot)*: Failed hard double-entry accounting identities (**`C-01, C-03, C-04, C-05, C-08, C-10, C-12`**), unresolved document conflicts / restatements / Higher-Trust Source alerts, or low extraction confidence (`< 0.70`) on required fields. Specialist resolves via source confirmation, audited override, dual-intake missing-doc upload/connector pull, or a peer-approved 5-W waiver.
   - **Tier 2 — Advisory Warnings** *(visible & exported, non-blocking)*: Medium confidence (`0.70–0.89`, pre-filled for quick review), sub-line reconciliation checks (**`C-02, C-06, C-07, C-09, C-11`**), non-blocking external cross-checks (`C-13` factoring, `C-14` reported net debt), plausibility bounds, statement staleness (`> 24m` annual / `> 6m` forecast), and Going Concern / Qualified Audit Opinion flags.
   - **Tier 3 — Auto-Accepted** *(silent, zero queue noise)*: High confidence (`>= 0.90`), checks passed, no conflicts—cell-to-page provenance remains one click away.
2. **Verified Snapshot Exit Rule**: Once zero unresolved Blocking Exceptions remain, the specialist approves and freezes an immutable, versioned **Verified Financial Health Snapshot** pinning exact source document versions, the 5-W override audit trail, Schema/Formula version, and active Policy Pack version (if attached) for clean export or downstream handoff.

### H. Generic Rule Engine, Formula Consistency Gate, Exemptions & Global/Multi-Language Readiness (Locked)
1. **Policy-Agnostic Dynamic Rule Architecture (Never Hard-Coded to One Policy)**:
   - Uploaded policy sets (such as `Policy_v1.63` + `Credit Risk Assessment & UWC Companion Policy`) are treated strictly as **illustrative real-world examples**, never static templates or hard-coded bank logic.
   - All governance and evaluation logic—**override/waiver rules**, **exemption rules (`EXEMPT_IF`)**, **formula rules**, **input floors**, **threshold bands**, and **staleness rules**—runs on **one generic, declarative rule framework**.
   - Every rule type can be either a **Generic Platform/Admin-Configured Rule** (active out of the box with no policy PDFs uploaded) **or** **Dynamically Derived from Any Bank's Uploaded Policy Bundle**—using the exact same versioned, auditable engine.
2. **Declarative Policy Exemptions (`EXEMPT_IF`) vs. Manual Waivers (Positive-Path Default)**:
   - **Positive-Path Default (No Policy Attached)**: When no Policy Pack is present, **zero policy exemptions apply**—all standard universal health metrics and `C-01..C-14` accounting checks run along the clean standard path (only mathematical non-applicability like zero debt service returns `NOT_APPLICABLE`).
   - **Policy-Active Path**: Once a bank uploads its policy documents and activates a versioned Policy Pack, its declarative `EXEMPT_IF` rules (e.g., Starters, Factoring-only, Lease thresholds, independent-accountant limits) activate dynamically and display **`NOT_APPLICABLE (Exempt)`** with exact reason and source citation—distinct from manual **5-W Waivers/Deviations** when an applicable rule fails.
3. **4-Layer Formula Consistency & Golden-Vector Verification Gate**:
   - *Layer 1 — Syntax & DAG Safety*: Safe AST validation plus full multi-hop circular-dependency (`A -> B -> A`) detection across fields and ratios.
   - *Layer 2 — Financial Meaning*: Unit/dimension checks (blocking invalid math like `EUR + FTE`) and visible field sign conventions in the Admin Formula Studio.
   - *Layer 3 — Automated Golden Test-Vector Dry-Run*: Every formula edit or Policy Pack publish runs against a built-in Golden Test Suite (healthy SME, negative EBITDA, net-cash, negative equity, interim period, missing inputs) requiring Admin review of a Before/After numeric diff prior to activation.
   - *Layer 4 — Single Shared Execution Engine*: Derived fields, Admin-configured standard ratios, and Policy Pack ratios execute through one unified AST + status-priority engine pinned to the immutable version snapshot.
4. **Europe & UK Launch / Global Multi-Language Readiness**:
   - Target initial commercial rollout across **Europe & the UK**, architected from day one so **language is never a constraint**—supporting multi-language financial document ingestion, pluggable country accounting synonym packs, and full UI/narrative localization for global expansion.

### I. Row-Level Remap, Split & Mapping Trail (Locked — Added 2026-12-21)
The most frequent spreading correction is not a wrong number but a **wrong mapping** (a source row assigned to the wrong canonical field). Value overrides alone do not solve this, so row-level mapping correction is a first-class specialist capability.
1. **Visible Mapping Trail per Source Row**: For every extracted table row, show the original label (e.g., *Overige bedrijfskosten*), source page with highlighted cell, mapped canonical field, mapping method (`SYNONYM` / `LLM` / `MANUAL`), and confidence.
2. **Specialist Mapping Actions**:
   - **Remap**: Reassign a row to a different canonical field (e.g., `cogs` -> `otherOperatingExpenses`).
   - **Split**: Allocate one row across several fields by amount or percentage (e.g., a combined *Lonen en afschrijvingen* row split into `staffCosts` and `depreciation`).
   - **Combine**: Map several source rows into one canonical field.
   - **Exclude / Mark as Subtotal**: Remove a row from mapping (e.g., duplicate subtotal) so it is not double-counted.
   - By default a mapping action applies to **all periods (columns)** of that row, with an option to restrict it to one period.
3. **Unmapped Residual Line**: Every statement shows any unmapped amount explicitly so totals always reconcile; material unmapped amounts that break `C-01..C-12` checks surface as Tier 1 Blocking Exceptions, smaller ones as Tier 2 Advisory Warnings.
4. **Automatic Recalculation**: Any remap, split, combine, or exclude immediately recomputes derived fields, consistency checks, and ratios for affected periods.
5. **Remap vs. Value Override (Distinct, Both Audited)**:
   - A **remap** changes *where* a source amount belongs; a **value override** changes *what* the amount is. Both log a full 5-W audit entry.
   - If a row is remapped while a target cell holds a locked value override, the specialist is prompted to keep or release the lock (no silent changes).
6. **Learning Scope (Correction Memory)**:
   - *This case only* (default), or
   - *Save as tenant mapping rule* (adds the label as a governed synonym for future documents)—routed through Maker-Checker approval before it affects other cases.
   - Company-level mapping memory (same company, same layout next year) applies once the Counterparty Profile (§3J) is in place.
7. **Build Status**: `Partial` — extracted rows with original/normalized labels, bounding boxes, mapping method, a synonym registry, and a `fin.corrections` table already exist; the remap/split/combine actions, residual line, and correction-memory workflow are new. Any schema/API changes require prior consultation.

### J. Counterparty Profile & Verified Snapshot Carry-Over Across Cases (Locked — Added 2026-12-21)
An annual review or new application for a known company must **never** start from scratch when verified figures already exist.
1. **Counterparty / Company Profile**: A persistent, tenant-scoped company record keyed by a stable identifier (e.g., KvK number, Companies House number, LEI, or the bank's internal customer ID) that holds the company's full multi-year verified spread history across all cases.
2. **Automatic Carry-Over of Verified Periods**: When a new case opens for a known counterparty, every period that already has a frozen **Verified Financial Health Snapshot** is pre-filled automatically—extracted values, mapping/remap decisions, overrides, source document links, and audit history—clearly labeled *"Carried from Snapshot vX (Case Y, verified by Z on date)"*.
3. **Period-by-Period Fill Order for a Multi-Year Case**: When the specialist selects the periods to analyse (e.g., FY2022–FY2025), each period is filled in this order:
   - **(a) Verified snapshot exists** for that period -> carried over automatically.
   - **(b) No snapshot, but the period appears in the newly attached documents** (including prior-year comparative columns inside the current annual report) -> extracted from those documents.
   - **(c) Neither** -> flagged as missing; the missing-document chaser asks only for these periods (upload or connector pull).
   - If a carried period *also* appears as a comparative column in a new document, the new figures act as a cross-check; any difference raises a Conflict Card per §3E rather than silently replacing the carried value.
4. **Override Within the New Case (Prior Snapshot Stays Immutable)**: The specialist may override, remap, or replace a carried value inside the new case with a 5-W audit entry; this creates a new version for that period in the new case and **never alters** the original frozen snapshot.
5. **New Documents Covering Carried Periods**: Standard precedence and conflict rules (§3E) apply—e.g., a restated prior-year comparative in the new annual report raises a Conflict Card against the carried value; an Audited version arriving for a previously Draft-verified year raises a clean-upgrade / Higher-Trust Source prompt.
6. **Recalculation Under the Current Rule Version**: Carried periods are recalculated under the new case's pinned formula and Policy Pack versions so year-to-year comparisons stay consistent; if a recalculated value differs from the original snapshot because rules changed, the difference is flagged with both versions shown.
7. **Controls**: Carry-over respects tenant isolation, RBAC, and case/portfolio access walls; carried periods remain subject to staleness warnings; a specialist may choose *"start clean"* for a period with a recorded reason.
8. **Build Status**: `New` — no counterparty entity exists today (all data is case-scoped). Requires schema consultation before implementation.

### K. Segment Rollout Phasing (Locked — Added 2026-12-21)
- **MVP Phase 1 — Banking Workflows**: Deep-review case flow for commercial & SME banks (including bank leasing/factoring units), covering everything in Stages 2–4.
- **MVP Phase 2 — Trade Credit Insurers & Corporate Procurement/Treasury**: Adds a **Portfolio Screening** operating mode (bulk intake, auto-accept on high confidence, exception-only queue, change alerts on new filings) on the same engine.
- *(To be assigned: Private Equity / M&A advisors and independent specialty-finance lenders.)*

---

## 4. Strict MVP Scope vs. Phased Expansion Roadmap

> **Scope Rule**: Keep the **field inventory and build scope strictly locked to Demoable MVP** first so we reach a polished, demoable standalone product quickly—then expand fields, connectors, and sub-ledgers incrementally in Phases 2 and 3.

| Capability Area | Phase 1 — Demoable MVP *(Locked Scope Now)* | Phase 2 — European Market Expansion | Phase 3 — Full Enterprise & Sovereign Scale |
| :--- | :--- | :--- | :--- |
| **Financial Field Scope** | Existing **53 core financial-analysis fields (`42 EXTRACTED + 11 DERIVED`)** + **16 `CONTEXT`** + business-governed custom fields. | Add VAT turnover cross-check, IB private withdrawal / BKR fields, structured TRX summary metrics, and multi-scenario forecast keys. | Full AR/AP aging & debtor sub-ledgers, multi-year debt/lease amortization schedules, collateral/LTV & ESG structured records. |
| **Document Categories** | **Categories 1 & 2** (Multi-year Annual Accounts, Interims, LE, Forecasts, Business Plans) + lightweight supporting docs (Cat 3–5 as narrative/context). | Full **Category 3 & 4** structured extraction (bank statements/TRX, tax returns, registry extracts, credit bureau hooks). | Full **Category 5** structured extraction (valuations, leases, insurance, energy labels, permits). |
| **Data Acquisition & Connectors** | **Manual multi-format upload** (PDF/Excel/CSV) available throughout lifecycle + **Period-Slotted Request UX** + Missing-Input Prompts + mock/pluggable connector trigger UX for demo. | Live **EU Registry (KvK/Orbis)**, **SBR / XBRL** ingestion, **Accounting Sync**, and **PSD2 / MT940** connectors + Multi-Doc Packet Splitting. | **Internal Bank / Enterprise APIs** (core banking, internal TRX, bank-held factoring, KYC/SFG, collateral systems). |
| **Ratios & Policy Layer** | Clear separation of **Universal Financial Health Ratios** (year-by-year performance) from **Toggleable Bank Policy Overlays** (sample `TEST-CRP-001` proxy clearly labeled; BCR threshold gap resolved before demoing BCR). | Multi-bank **Policy Registry Profiles** (including optional `Policy_v1.63`-aligned P&L-anchored BCR profile). | Full multi-country **Accounting Packs** (DE HGB, FR PCG, BE-GAAP, UK FRS 102) + client-managed policy studio. |
| **Trust, Audit & Integrity** | Cell-to-page provenance, confidence badges, `C-01..C-14` checks, audited manual overrides, `<100-word` summaries. | Source Trust Tier badges (`Official` vs. `Audited` vs. `Client/External`) + PDF tampering & cross-source anomaly flags. | Full DORA compliance pack, Sovereign BYOC EU deployment, ISO 27001 / SOC 2 Type II controls. |

---

## 5. Core Schema Gap Map (Reference Only — Zero Code/DB Changes Applied)

> **CRITICAL GOVERNANCE NOTE**: Per `GEMINI.md` Schema Stability rules, **no database schema, API contract, or DTO has been modified**. The items below are documented from our 2026-12-21 read-only audit for future consultation before any schema work begins.

| Area | Current State (`001_create_fin_schema.sql`, `detect.py`, `canonical_fields.yaml`) | Identified Future Alignment Items | Target Phase |
| :--- | :--- | :--- | :--- |
| **Document Class Consistency** | `detect.py` classifies `TRANSACTION_DATA` and `BUSINESS_PLAN`, which are missing from `fin.documents.doc_class` SQL `CHECK`; `TAX_RETURN` currently maps to `"Annual accounts"`. | Align `doc_class` enum/constraints and separate `TAX_RETURN` display category (upon approval). | Phase 1 / Pre-Demo Cleanup |
| **Dual-Intake & Trust Metadata** | `fin.documents` tracks `s3_uris`, `drive_file_id`, `sha256`, `country`, `gaap`, `consolidated`. | Add `ingestion_source` (upload vs. connector type), `source_trust_tier`, `integrity_status`, and case-level missing-doc request tracking. | Phase 1–2 |
| **Multi-Scenario Forecasts** | `fin.case_financial_state` keys on `(tenant_id, case_id, period, field_id)`. | Support storing multiple forecast scenarios (`FORECAST_MC` vs. `FORECAST_BC` vs. `FORECAST_WC`) cleanly for the same future fiscal year. | Phase 2 |
| **BCR & Policy Separation** | `ratio_registry.yaml` (`2026-10-28.1`) still assigns DSCR thresholds (`1.20/1.25`) to `BCR_HISTORICAL`/`BCR_PROJECTED` and uses sample `TEST-CRP-001` BCR inputs. | Visually separate universal financial-health ratios from optional policy overlays; align BCR thresholds/profiles before showing BCR verdicts in demos. | Phase 1 / Pre-Demo Cleanup |
| **Category 3–5 Extensions** | Summary BS/CF + JSONB `case_inputs` + narrative chunks (`fin.case_chunks`). | Structured TRX metrics, AR/AP aging & debtor ledger, debt amortization schedules, IB/VAT/BKR fields, One-Obligor group metadata, collateral/ESG fields. | Phase 2–3 |

---

## 6. 5-Stage Execution Plan & 10-Minute Demo Journey

### Execution Stages to Demoable MVP
1. **Stage 1 — Lock Product Boundary & Messaging (`COMPLETE`)**: Finalized standalone FDI positioning as Europe/UK's Audit-Grade Multi-GAAP Financial Spreading & Health Intelligence Layer (neutral positive-path financial health vs. optional dynamic Policy Packs).
2. **Stage 2 — Lock MVP Functional Spec (`COMPLETE`)**:
   - **All Items Locked**: MVP field scope (53 core + 16 context + custom fields), 5 policy-verified document categories, strict decoupling of document classes from period/scenario metadata, dual-intake lifecycle model (upload anytime + connector triggers), multi-document policy ingestion (`Policy_v1.63` + `Credit Risk Assessment & UWC Companion Policy`) & immutable Policy Pack versioning (§3D), **Decision #1: 3-Step Hybrid Document Precedence, Conflict Resolution & Conditional Override Lock** (§3E), **Decision #2: 21/5 Ratio Split, Admin Formula Studio (defaults always visible) & Single Active Policy Pack Overlay** (§3F), **Decision #3: 3-Tier Exception Queue & Verified Snapshot Exit Criteria** (§3G), generic rule engine / 4-layer formula consistency gate / positive-path exemptions / multi-language readiness (§3H), **row-level remap, split & mapping trail** (§3I), **Counterparty Profile & Verified Snapshot carry-over** (§3J), and **banking-first segment phasing** (§3K).
3. **Stage 3 — Policy-Agnostic Consistency Engine & 5-Step Specialist Demo Flow (`COMPLETE`)**:
   - **Core Stage 3 Design Rule**: Keep universal accounting consistency checks (`C-01..C-14`) anchored to double-entry math, while all **policy checks, exemptions, overrides, staleness limits, and threshold bands** are driven by **generic, declarative rule definitions**—positive-path default with zero exemptions when no policy is attached, and dynamically compiled from *any* bank's uploaded policy bundle when provided (keeping automated multi-PDF compilation cleanly scoped to Phase 2 so MVP demo ships fast with a pre-compiled toggleable Policy Pack).
   - *Step 1 (Intake)*: Upload 2–3 years of European/UK SME statements (multi-language, annual + interim/forecast) into period-decoupled slots, with optional upload or live connector trigger available throughout the case lifecycle.
   - *Step 2 (Exception-First Review & Consistency Checks)*: Run universal `C-01..C-14` checks and generic/policy-derived exemption & conflict rules; surface only Tier 1 Blocking Exceptions, verify against source page, apply cell-level conditional override with 5-W audit trail, or trigger missing-doc upload/connector pull.
   - *Step 3 (Multi-Year Health Dashboard & Dynamic Policy Overlay)*: Show comparative year-by-year spread, 21 universal health ratios, and `<100-word` narratives—with the single Specialist toggle applying whatever `ACTIVE` Policy Pack was compiled from the bank's uploaded policy documents (displaying neutral `Within / Outside Reference` bands and `NOT_APPLICABLE (Exempt)` citations).
   - *Step 4 (Zero-Training Extensibility & Formula Verification)*: Demonstrate configuring a custom field or formula in the Admin Formula Studio (with defaults visible), running the automated Golden Test-Vector dry-run diff, and approving cleanly without ML retraining.
   - *Step 5 (Verified Snapshot & Clean Handoff)*: Freeze an immutable, version-pinned **Verified Financial Health Snapshot** ready for export or any downstream system.
4. **Stage 4 — European & UK Readiness, Security & RBAC Checklist (`COMPLETE`)**: Locked EU AI Act / EBA LOM / DORA / GDPR + UK GDPR / FCA-PRA / SS1/23 alignment, regional data sovereignty & zero-training commitment, NL + IFRS/EN MVP -> UK/EU Phase 2 accounting launch order, and 4-role RBAC + Maker-Checker Segregation of Duties + tenant/case walls + SSO + immutable 5-W audit & 1-click exit export (§2).
5. **Stage 5 — Testing Strategy, Demo Pack & Readiness Gate (`LOCKED — Customer Journeys to Be Refined Later`)**:
   - **Target Buyer Audiences (EU & UK — 5 Segments)**: (1) Commercial & SME Banks, (2) Trade Credit Insurers & B2B Risk Teams, (3) Private Equity, M&A & Corporate Finance Advisors, (4) Specialty Finance (Leasing, Factoring, Asset-Based Lenders), and (5) Large Enterprise Procurement & Corporate Treasury.
   - **Segment Phasing (§3K)**: MVP Phase 1 = banking workflows only; MVP Phase 2 = trade credit insurers and corporate procurement/treasury (Portfolio Screening mode). PE/M&A and independent specialty finance not yet assigned.
   - **Draft 4 Cross-Industry Demo Journeys *(deferred for deeper customer-journey session)***:
     1. *Supplier / Counterparty Health Check* (Corporate Procurement / Trade Credit Insurer — Positive-Path Default, zero policy pack).
     2. *M&A / PE Quality-of-Earnings & Custom Metric* (UK/IFRS — Restatement Conflict Card, 5-W Override, Admin Formula Studio + Golden Test-Vector dry-run).
     3. *Bank & Specialty Finance Multi-Product Review* (Consolidated cyclical group — Dynamic Policy Overlay, `NOT_APPLICABLE (Exempt)` citations, Tier 1 Blocking Exceptions, Dual-Intake upload/connector trigger).
     4. *Enterprise Governance & Audit Handoff* (4-Role RBAC Maker -> Checker -> Read-Only Auditor + 1-click Verified Snapshot export).
   - **Two-Tier Testing & Demo Data Strategy (Locked)**:
     - **First Choice — Real Public-Domain Filings**: Prioritize publicly available European & UK company annual reports / statutory filings (zero private PII) to test against authentic layouts, footnotes, multi-year comparatives, and auditor reports.
     - **Supplementary — Flexible Synthetic Generation**: Use adaptable synthetic generation (reusing or modifying [`docs/fin/test_data/FDI-Synthetic-Test-Data-Generator-Prompt.md`](fin/test_data/FDI-Synthetic-Test-Data-Generator-Prompt.md) as a flexible approach, not a hard rule) to cover private-SME scenarios not available publicly (e.g., YTD management accounts, 3-year forecasts, seeded `C-01..C-12` errors, restatement conflicts, and deterministic `answer_key.json` Golden Test Vectors).
   - **4-Point Pre-Demo Readiness Gate**:
     1. *Zero-Hallucination Accuracy*: `100%` deterministic match on `C-01..C-14`, derived fields, and Golden Test Vectors.
     2. *Neutral-vs-Policy Boundary*: Zero bank pass/fail badges in default view; clean reference bands when Policy Overlay is toggled on (BCR mismatch resolved before showing BCR).
     3. *RBAC & Auditability Proof*: Live 5-W override trail, 4-role boundaries (Specialist / Maker / Checker / Auditor), and 1-click JSON/Excel/PDF snapshot export.
     4. *Reproducibility & Zero Private PII*: Public filings + fixed-seed synthetic edge cases only.
   - **Final Demo Kit Deliverables**: 10-Minute Executive & Specialist Demo Script (extending [`docs/FDI_DEMO_VIDEO_SCRIPT_AND_SEQUENCE.md`](FDI_DEMO_VIDEO_SCRIPT_AND_SEQUENCE.md)) + 1-Page EU/UK Standalone FDI Product Brief.
