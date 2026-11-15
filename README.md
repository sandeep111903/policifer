# Policifer — Policy RAG & HyperCred Financial Ingestion Platform

Policifer is a dual-pipeline platform deployed on [Modal](https://modal.com/) and backed by PostgreSQL 16 + `pgvector` and AWS S3:

1. **HyperCred Financial Document Ingestion & Ratio Engine (`src/fin/`)**: Multi-tenant, case-scoped extraction of financial statements (Annual Reports, Interim Statements, Management Accounts, Trading Updates) under **Dutch GAAP** and **IFRS**, deterministic accounting consistency checks (`C-01`..`C-14`), derived metric synthesis, a configurable & versioned 26-ratio credit engine aligned with **TEST-CRP-001 v1.4** and **TEST-CRP-002 v1.4**, and concise (`< 100 words`) field/ratio/report narratives.
2. **Structure-Aware Policy RAG (`src/policifer/`)**: Layout-aware parsing (Docling GPU), clause-level chunking, bilingual Dutch/English provenance, and hybrid retrieval (`pgvector` + BM25/FTS) over banking credit policies.

---

## Architecture & End-to-End Code Flow (`src/fin/`)

```mermaid
flowchart TD
    A["Pega Case / Client submits POST /v1/jobs"] --> B["fin-api (src/fin/api/app.py)"]
    B -->|Spawns async worker| C["fin-orchestrator (src/fin/orchestrator/job_runner.py)"]
    C --> D["Step 1: DocumentDetector (src/fin/ingestion/detector.py)<br/>Download PDF from S3 (supports Pega <case_id>_<stem>_<ts>.<ext>) or Google Drive"]
    D --> E["Step 2: StatementPageFinder (src/fin/extraction/page_finder.py)<br/>Classify Balance Sheet, P&L, Cash Flow, Notes pages"]
    E --> F["Step 3 & 4: FinancialTableExtractor (src/fin/extraction/table_extractor.py)<br/>Extract rows, detect scale/currency/periods, match via SynonymMatcher + SLM"]
    F --> G["ValueAssembler (src/fin/mapping/assemble.py)<br/>Apply scale, sign conventions, resolve deprecated aliases -> fin.field_values"]
    G --> H["Step 5: CaseAggregator (src/fin/ratios/case_aggregator.py)"]
    H --> I["compute_derived_fields (src/fin/validation/checks.py)<br/>Compute 11 read-only DERIVED fields (grossDebt, netDebt, debtService, etc.)"]
    I --> J["AccountingValidator.run_all_checks (src/fin/validation/checks.py)<br/>Run C-01..C-14 consistency checks -> fin.validation_results"]
    J --> K["RatioCalculator (src/fin/ratios/ratios.py)<br/>Evaluate 26 versioned ratios from config/fin/ratio_registry.yaml -> fin.case_ratios"]
    K --> L["Narrative Generator (src/fin/narrative/field_narrative.py)<br/>Generate <100-word narratives for fields, ratios, and overall report"]
    L --> M["Step 6: NarrativeIndexer (src/fin/narrative/indexer.py)<br/>Chunk & embed report narrative via Jina v3 (fin-embedder) -> fin.case_chunks"]
    M --> N["GET /v1/cases/{case_id}/financials & GET /v1/cases/{case_id}/ratios"]
```

### Understanding the Codebase Flow (Module by Module)

If you want to trace how a financial document is processed from upload to API response, follow these modules in order:

1. **API Entrypoint (`src/fin/api/app.py` & `src/fin/api/schemas.py`)**:
   - Exposes REST endpoints for Pega and downstream consumers (`POST /v1/jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/cases/{case_id}/financials`, `GET /v1/cases/{case_id}/ratios`, `PUT /v1/cases/{case_id}/inputs`, `GET/POST /v1/cases/{case_id}/search`).
   - When `POST /v1/jobs` is called, a row is created in `fin.jobs` (`status='QUEUED'`) and `JobRunnerService.run_job.spawn()` is triggered asynchronously on Modal (`fin-orchestrator`).

2. **Job Orchestration & Download (`src/fin/orchestrator/job_runner.py` & `src/fin/ingestion/detector.py`)**:
   - `DocumentDetector.download_from_s3()` resolves files uploaded by Pega to `s3://policifer-rag-processing-dev/tenants/<tenant_id>/documents/fin_docs/` (matching exact keys, `<case_id>_<file_name>`, or timestamped `<case_id>_<stem>_<YYYYMMDDHHMMSS>.<ext>` keys) or downloads from Google Drive via `download_from_drive()`.
   - Inspects PDF metadata (SHA-256, page count, text layer presence, Dutch vs English language detection) and registers the document in `fin.documents`.

3. **Statement Page Finder (`src/fin/extraction/page_finder.py`)**:
   - Scans the PDF pages to locate `BALANCE_SHEET`, `INCOME_STATEMENT`, `CASH_FLOW`, and `NOTES` pages using bilingual keyword density and numeric line heuristics, storing page classifications in `fin.pages`.

4. **Table Extraction, Synonym Pre-Matching & LLM Disambiguation (`src/fin/extraction/table_extractor.py`, `src/fin/mapping/prematch.py`, `src/fin/mapping/assemble.py`)**:
   - Detects reporting scale (`units`, `thousands`, `millions`) and period headers (`src/fin/extraction/scale_period.py`).
   - Cleans row labels and matches them deterministically against versioned synonym dictionaries (`config/fin/synonyms/nl_dutchgaap.yaml` and `config/fin/synonyms/en_ifrs.yaml`).
   - If a non-subtotal row is unmatched, falls back to the LLM semantic matcher (`prompts/fin/map-v1.0.txt` and `prompts/fin/semantic-match-v1.0.txt`).
   - `ValueAssembler.assemble_value()` applies scale multipliers, sign conventions (`positive_expense` vs `signed_expense` for `tax`, `otherFinancialResult`, `otherEquityMovements`), and `resolve_field_alias()` (mapping deprecated `totalLiabilities` -> `totalEquityAndLiabilities` with a warning).
   - Stores extracted rows in `fin.fin_tables`, `fin.fin_table_rows`, and `fin.field_values`.

5. **Derived Fields & Consistency Checks (`src/fin/validation/checks.py`)**:
   - `compute_derived_fields()` computes all 11 read-only `DERIVED` fields (`grossDebt`, `netDebt`, `debtService`, `operatingWorkingCapital`, `changeInOperatingWorkingCapital`, `normalisedEbitda`, `tangibleNetWorth`, `guaranteeCapital`, `check_pnl_residual`, `check_balance_residual`, `check_equity_rollforward_residual`) and derives `ebitda = ebit + depreciation` (`ebitda_source = DERIVED`) only when `ebitda` is not reported on the face of the P&L.
   - `AccountingValidator.run_all_checks()` executes checks **C-01 through C-14** before any ratio calculation using configurable tolerance `abs(residual) <= max(1 * scale_unit, 0.5% of larger operand)`. Any field flagged by a failed blocking check (`C-01`..`C-12`) marks dependent ratios with `INPUT_CHECK_FAILED`.

6. **Configurable & Versioned Ratio Engine (`src/fin/ratios/ratios.py` & `config/fin/ratio_registry.yaml`)**:
   - `RatioCalculator` loads formulas, policy parameters, thresholds, policy gap tags (`G-1`..`G-7`), and deprecated aliases (`LEVERAGE` -> `NET_DEBT_TO_EBITDA`, `SOLVENCY` -> `EQUITY_RATIO`) from `config/fin/ratio_registry.yaml` (`registry_version: "2026-10-28.1"`).
   - Evaluates all 26 ratios across 12 prioritized statuses without ever hard-coding `365`, defaulting missing inputs to `0`, or returning pass/fail underwriting verdicts.
   - Supports running with older registry versions (e.g. `config/fin/ratio_registry_v1.yaml`, `registry_version: "2026-10-01.0"`) to reproduce historical outputs on stored inputs.

7. **Case Aggregation & `<100-Word` Contextual Narratives (`src/fin/ratios/case_aggregator.py` & `src/fin/narrative/field_narrative.py`)**:
   - `CaseAggregator.aggregate_case()` merges fields across all documents in a case by document-class precedence (`ANNUAL_REPORT` > `LE` > `MGMT_ACCOUNTS`), persists state into `fin.case_financial_state`, `fin.validation_results`, and `fin.case_ratios`, and generates concise narratives strictly **under 100 words** for every field, every ratio, and the overall case report (`report_narrative`).

---

## HyperCred Field Dictionary (v2.0 — `config/fin/canonical_fields.yaml`)

Every field has a single category (`EXTRACTED`, `DERIVED`, `CONTEXT`, or `CASE_INPUT`):

### 1. `EXTRACTED` Canonical Fields (42 Fields)
- **P&L (14 fields)**: `revenue`, `cogs`, `grossMargin`, `staffCosts`, `otherOperatingExpenses`, `ebitda` (with attribute `ebitda_source: REPORTED | DERIVED`), `depreciation`, `ebit`, `financialIncome`, `interestExpense`, `otherFinancialResult`, `resultBeforeTax`, `tax` (`signed_expense`: positive = tax charge, negative = tax credit), `netResult`.
- **Balance Sheet — Assets (10 fields)**: `intangibleFixedAssets`, `tangibleFixedAssets` (includes IFRS 16 ROU assets), `financialFixedAssets`, `inventory`, `tradeReceivables`, `otherReceivables`, `receivables`, `cash`, `totalCurrentAssets`, `totalAssets`.
- **Balance Sheet — Equity & Liabilities (13 fields)**: `equity`, `provisions`, `subordinatedDebt` (with attribute `subordinated_to_bank`), `leaseLiabilitiesNonCurrent`, `longTermDebt` (total non-current interest-bearing debt `> 1yr`, including `subordinatedDebt` and `leaseLiabilitiesNonCurrent`), `otherNonCurrentLiabilities`, `shortTermBankDebt` (bank overdraft / RCF `< 1yr` **excluding** current portion of LT debt), `currentPortionLongTermDebt`, `currentPortionLeaseLiabilities`, `tradePayables`, `otherCurrentLiabilities`, `totalCurrentLiabilities`, `totalEquityAndLiabilities` (deprecated alias: `totalLiabilities`).
- **Cash Flow, Notes & Headcount (5 fields)**: `dividends` (with attribute `dividend_basis`), `otherEquityMovements`, `netOperatingCashFlow`, `capitalExpenditure`, `employeesFte`.

### 2. `DERIVED` Fields (11 Read-Only Fields)
- `grossDebt` = `longTermDebt + currentPortionLongTermDebt + currentPortionLeaseLiabilities + shortTermBankDebt` (minus `subordinatedDebt` if `include_subordinated_in_debt = false`)
- `netDebt` = `grossDebt - cash` (any printed net debt in a report is stored only as `netDebt.reported_value` for check `C-14`)
- `debtService` = `interestExpense + currentPortionLongTermDebt + currentPortionLeaseLiabilities`
- `operatingWorkingCapital` = `inventory + tradeReceivables - tradePayables`
- `changeInOperatingWorkingCapital` = `operatingWorkingCapital(t) - operatingWorkingCapital(t-1)`
- `normalisedEbitda` = `ebitda + sum(nonRecurringAdjustments)`
- `tangibleNetWorth` = `equity - intangibleFixedAssets`
- `guaranteeCapital` = `equity + subordinatedDebt` (where `subordinated_to_bank == true`)
- `check_pnl_residual`, `check_balance_residual`, `check_equity_rollforward_residual`

### 3. `CONTEXT` & `CASE_INPUT` Fields
- **Context (16 fields)**: `currency`, `reportingScale`, `periodStart`, `periodEnd`, `periodDays`, `periodType`, `isConsolidated`, `assuranceType`, `auditOpinion`, `goingConcernParagraph`, `fiscalYearEnd`, `figuresSubmissionDate`, `legalForm`, `kvkRegistrationDate`, `naceCode`, `isCyclicalSector`.
- **Case Inputs (18 fields)**: `facilities[]`, `factoringAdvanceOutstanding`, `debtorBookTotal`, `largestDebtorExposure`, `guaranteeCoveragePct`, `nonRecurringAdjustments[]`, `bcr_netOperatingCashflow`, `bcr_assetSaleProceedsCommitted`, `bcr_reservesReleased`, `bcr_headroomBuffer`, `bcr_payouts`, `bcr_capitalInjectionCommitted`, `bcr_requiredRepayments`, `bcr_assetLeaseRepayments`, `bcr_otherObligations`, `assessmentDate`, `crcCurrent`, `crcProposed`.

---

## Consistency Checks (`C-01` .. `C-14`)

Executed in `src/fin/validation/checks.py` prior to ratio calculation with configurable tolerance `abs(residual) <= max(1 * reportingScale_unit, 0.5% of larger operand)`:

| Check ID | Check | Identity / Rule | Action on Failure |
|---|---|---|---|
| `C-01` | Gross margin | `grossMargin == revenue - cogs` | Flags `grossMargin`, `revenue`, `cogs` |
| `C-02` | EBITDA | `ebitda == grossMargin - staffCosts - otherOperatingExpenses` (skipped if `ebitda_source == DERIVED`) | Flags P&L operating fields |
| `C-03` | EBIT | `ebit == ebitda - depreciation` | Flags `ebit`, `ebitda`, `depreciation` |
| `C-04` | Result before tax | `check_pnl_residual ≈ 0` | Flags pre-tax lines; proposes `otherFinancialResult` |
| `C-05` | Net result | `netResult == resultBeforeTax - tax` | Flags `netResult`, `resultBeforeTax`, `tax` |
| `C-06` | Receivables split | `receivables == tradeReceivables + otherReceivables` | Flags receivables fields |
| `C-07` | Current assets | `totalCurrentAssets >= inventory + receivables + cash` | Flags current asset fields |
| `C-08` | Total assets | `totalAssets == intangibleFixedAssets + tangibleFixedAssets + financialFixedAssets + totalCurrentAssets` | Flags asset fields |
| `C-09` | Current liabilities | `totalCurrentLiabilities == shortTermBankDebt + currentPortionLongTermDebt + currentPortionLeaseLiabilities + tradePayables + otherCurrentLiabilities` | Flags `shortTermBankDebt`, `grossDebt`, `netDebt`, `totalCurrentLiabilities` |
| `C-10` | Balance sheet | `totalAssets == totalEquityAndLiabilities` and `totalEquityAndLiabilities == equity + provisions + longTermDebt + otherNonCurrentLiabilities + totalCurrentLiabilities` | Flags balance sheet totals; proposes `otherNonCurrentLiabilities` |
| `C-11` | Equity roll-forward | `check_equity_rollforward_residual ≈ 0` | Flags `dividends`, `otherEquityMovements` |
| `C-12` | Debt sub-fields | `subordinatedDebt + leaseLiabilitiesNonCurrent <= longTermDebt` | Flags `subordinatedDebt`, `leaseLiabilitiesNonCurrent`, `longTermDebt` |
| `C-13` | Factoring reconciliation | `shortTermBankDebt >= factoringAdvanceOutstanding` (recourse factoring) | Warning only |
| `C-14` | Reported net debt | `netDebt.reported_value == netDebt` | Warning only |

---

## Configurable & Versioned Ratio Registry (`config/fin/ratio_registry.yaml`)

All 26 ratios are defined in `config/fin/ratio_registry.yaml` (`registry_version: "2026-10-28.1"`):
- **Core Credit & Liquidity Ratios (8)**: `DSCR` (v2), `DSCR_AFTER_TAX` (v1), `DEBT_TO_EBITDA` (v1), `NET_DEBT_TO_EBITDA` (v2, alias `LEVERAGE`), `INTEREST_COVER` (v1), `EQUITY_RATIO` (v1, alias `SOLVENCY`), `CURRENT_RATIO` (v1), `WORKING_CAPITAL_DAYS` (v2, with sub-metrics `DSO`, `DIO`, `DPO`, `CCC`).
- **Policy-Required Ratios (5)**: `BCR_HISTORICAL`, `BCR_PROJECTED`, `DEBTOR_CONCENTRATION`, `OPERATING_HISTORY_YEARS`, `FIGURES_TIMELINESS_MONTHS`.
- **Financial Analysis Ratios (13)**: `REVENUE_GROWTH`, `EBITDA_GROWTH`, `GROSS_MARGIN_PCT`, `EBITDA_MARGIN`, `NET_MARGIN`, `STAFF_COST_RATIO`, `QUICK_RATIO`, `GUARANTEE_CAPITAL_RATIO`, `TANGIBLE_SOLVENCY`, `DEBT_TO_EQUITY`, `CASH_CONVERSION`, `FREE_CASH_FLOW`, `CAPEX_TO_DEPRECIATION`.

### Status Priority Ordering
Only one primary `status` is returned per ratio-period using the strict priority order:
`MISSING_INPUTS` > `INPUT_CHECK_FAILED` > `DIVISION_BY_ZERO` > `NOT_APPLICABLE` > `NEGATIVE_OR_ZERO_EBITDA` > `NET_CASH` > `NEGATIVE_EQUITY` > `NEGATIVE_EBIT` > `NEGATIVE_NUMERATOR` > `POLICY_UNDEFINED` > `PARTIAL` > `OK`. Any additional statuses or flags (`DEPRECATED_ALIAS`, `DSO_ON_TOTAL_RECEIVABLES`, `DSO_DISTORTED_BY_FACTORING`, `NOT_SUBMITTED`) are returned in `secondary_flags[]`.

---

## Changelog — Formula Rectification & Test Vector T1 Regression (v1 vs v2)

Comparison of legacy v1 (`registry_version: "2026-10-01.0"`, `config/fin/ratio_registry_v1.yaml`) vs rectified v2 (`registry_version: "2026-10-28.1"`, `config/fin/ratio_registry.yaml`) on Test Vector T1 (`ebitda=1500, tax=250, interestExpense=200, currentPortionLongTermDebt=300, longTermDebt=2000, shortTermBankDebt=400, cash=500, equity=2400, totalAssets=6600, tradeReceivables=1400, receivables=1600, revenue=10000, periodDays=365`):

| Ratio ID (v1 -> v2) | Old v1 Formula (`2026-10-01.0`) | Old T1 Result | New v2 Formula (`2026-10-28.1`) | New T1 Result | Reason for Change |
|---|---|---|---|---|---|
| `DSCR` | `(ebitda - tax) / (interestExpense + currentPortionLongTermDebt)` | `2.5` | `ebitda / debtService` (`debtService = interestExpense + currentPortionLongTermDebt + currentPortionLeaseLiabilities`) | `3.0` | Aligned with TEST-CRP-001 §10.1 ("EBITDA / debt service"). Old formula retained as `DSCR_AFTER_TAX` (`2.5`). |
| `DSCR_AFTER_TAX` | *(was `DSCR` v1)* | `2.5` | `(ebitda - max(tax, 0)) / debtService` | `2.5` | Preserved for financial analysis; never used by UWC. |
| `DEBT_TO_EBITDA` | *(was `LEVERAGE` v1)* | `1.2667` | `grossDebt / ebitda` | `1.8` | UWC-02 specifies gross debt-to-EBITDA (`2700 / 1500 = 1.8`), including `currentPortionLongTermDebt`. |
| `NET_DEBT_TO_EBITDA` (alias `LEVERAGE`) | `(longTermDebt + shortTermBankDebt - cash) / ebitda` | `1.2667` | `netDebt / ebitda` (`netDebt = grossDebt - cash`) | `1.4667` | Old formula omitted `currentPortionLongTermDebt` (`300`) from `netDebt` (`1900 / 1500 = 1.2667` vs `2200 / 1500 = 1.4667`). |
| `EQUITY_RATIO` (alias `SOLVENCY`) | `equity / totalAssets` | `0.3636` | `equity / totalAssets` | `0.3636` | Renamed from `SOLVENCY` to `EQUITY_RATIO` to match UWC-05; `SOLVENCY` kept as deprecated alias. |
| `WORKING_CAPITAL_DAYS` | `(receivables / revenue * 365) + ...` | `DSO = 58.4`, `CCC = 76.65` | `DSO = tradeReceivables / revenue * periodDays` | `DSO = 51.1`, `CCC = 69.35` | Uses `tradeReceivables` (`1400` instead of total `receivables` `1600`) and dynamic `periodDays` (e.g. `182` for H1). |

---

## Deployed Modal Services & API Endpoints

### Live Modal Deployments
- **`fin-api`**: `https://sandeep-111903--fin-api-fastapi-app.modal.run`
- **`fin-orchestrator`**: `JobRunnerService` on Modal (`fin-orchestrator`)
- **`fin-embedder`**: `https://sandeep-111903--fin-embedder-fastapi-app.modal.run`

### Deployment Commands
```powershell
$env:PYTHONIOENCODING="utf-8"
uv run modal deploy src/fin/embedding/serve_jina.py
uv run modal deploy src/fin/orchestrator/job_runner.py
uv run modal deploy src/fin/api/app.py
```

### Key REST Endpoints (`fin-api`)

| Endpoint | Method | Description |
|---|---|---|
| `/health` | `GET` | Service health and version check (`v2.0.0`) |
| `/v1/jobs` | `POST` | Submit a financial document for ingestion from S3 or Google Drive |
| `/v1/jobs/{job_id}` | `GET` | Poll job execution status, progress percentage, and step log |
| `/v1/cases/{case_id}/financials` | `GET` | Retrieve all 42 extracted + 11 derived fields, C-01..C-14 checks, per-field `<100-word` `narrative`, and `<100-word` `report_narrative` |
| `/v1/cases/{case_id}/ratios` | `GET` | Retrieve all 26 ratios (supports `?ratio_id=LEVERAGE` alias & `?registry_version=2026-10-01.0`), per-ratio `<100-word` `narrative`, and `<100-word` `report_narrative` |
| `/v1/cases/{case_id}/inputs` | `PUT` / `GET` | Upsert or fetch specialist `CASE_INPUT` and `CONTEXT` overrides and trigger immediate case re-aggregation |
| `/v1/cases/{case_id}/search` | `GET` / `POST` | Hybrid vector + FTS search across narrative chunks for a case |

### Running Tests Locally
```powershell
uv run pytest tests/ -v
```

---

## Project Setup & Migration Guide

For full cold-start environment stand-up or cloud migration instructions, see [`docs/MIGRATION_RUNBOOK.md`](docs/MIGRATION_RUNBOOK.md). Summary steps:

1. **Install dependencies (`uv` + Python 3.12+)**:
   ```powershell
   uv sync
   ```
2. **Configure environment variables**:
   ```powershell
   Copy-Item .env.example .env
   ```
   Fill in `DATABASE_URL`, `AWS_*`, `S3_PROCESSING_BUCKET`, `OPENAI_API_KEY`, `HF_TOKEN`, and optional provider / Google Drive keys in `.env` (never commit `.env` or `secrets/`).
3. **Start PostgreSQL + `pgvector` and apply schemas**:
   - Local Docker option: `docker compose up -d` (applies `db/init.sql` on first start).
   - Apply financial ingestion schema (`fin.*`):
     ```powershell
     uv run python -m src.fin.migrate
     uv run python scripts/test_db_conn.py
     ```
4. **Backup / restore live database state (including existing processed cases & embeddings)**:
   ```powershell
   .\scripts\backup_db.ps1 -UploadToS3
   .\scripts\restore_db.ps1 -BackupFile .\backups\ragdb_<timestamp>.dump -Clean
   ```
5. **Provision Modal secrets & deploy all 11 Modal services**:
   Create the 5 Modal secrets (`postgres-secret`, `openai-secret`, `aws-s3-credentials`, `huggingface-secret`, `google-drive-sa`) and run:
   ```powershell
   .\scripts\deploy_modal_all.ps1
   ```
6. **Connect Pega Frontend (`hypercred-pega-fdi`)**:
   Configure Pega Infinity REST connectors & `infinity-rules/infinity-mcp-config.json` with your deployed `fin-api` URL, and follow the companion [`hypercred-pega-fdi`](https://github.com/sandeep111903/hypercred-pega-fdi) repository instructions to publish Constellation DX components.

