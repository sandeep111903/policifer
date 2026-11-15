# NeoBank HyperCred FDI – Synthetic Test Data Generator Prompt

Version 1.1 · 10 Nov 2026 · Aligned to Policifer Schema v2.0 (`config/fin/canonical_fields.yaml`, `config/fin/ratio_registry.yaml`) and the 7 Policifer Document Categories (`Annual accounts`, `Interim figures`, `Latest estimate`, `Business plan`, `Transaction data`, `FinancialForecast`, `Supporting document`).

## How to use
1. Copy the **parameter block** (section 2) and change the values for the data set you want. Keep `seed` unique per data set.
2. Paste section 3 (the prompt) into an LLM that can run code and create files (PDF, XLSX, CSV, EML, ZIP). Paste your filled parameter block below it.
3. Attach `config/fin/canonical_fields.yaml` and `config/fin/ratio_registry.yaml` when you can. The model then uses the exact field IDs and formulas.
4. Run `uv run python scripts/fin/run_synthetic_dataset.py --dataset <path_to_zip_or_dir>` to upload the generated files to `s3://policifer-rag-processing-dev/tenants/default/documents/fin_docs/` with Pega's `<case_id>_<stem>_<timestamp>.<ext>` naming convention, trigger `POST /v1/jobs`, poll `GET /v1/jobs/{job_id}` every 5 seconds, and evaluate against `answer_key.json`.

---

## 1. Policifer Document Category Mapping (`policifer_category`)

Every generated document in `answer_key.json` must include its target `policifer_category`:

| Generator Category | File Format | `policifer_category` | Pega Slot |
| :--- | :--- | :--- | :--- |
| `AnnualAccountsFinal` / `AnnualAccountsDraft` / `AuditorReport` | PDF | `"Annual accounts"` | `CAT-01` / `CAT-02` |
| `InterimFigures` | XLSX / PDF | `"Interim figures"` | `CAT-02` |
| `LatestEstimate` | PDF / XLSX | `"Latest estimate"` | `CAT-03` |
| `FinancialForecast` | XLSX / PDF | `"FinancialForecast"` | `CAT-03` |
| `BankTransactionData` | CSV / PDF | `"Transaction data"` | `CAT-04` |
| `BusinessPlan` | PDF | `"Business plan"` | `CAT-05` |
| `DebtSchedule` / `DebtorAgeingList` / `WaiverEvidence` / `MeetingTranscript` / `EmailThread` / `OtherSupporting` | XLSX / PDF / EML | `"Supporting document"` | `CAT-05` / `CAT-06` |

---

## 2. Parameter block (default: Full Material NeoBank demo company)

```yaml
run:
  dataset_id: HC-TD-0001
  seed: 4711
  difficulty: MEDIUM
  pdf_only: false                       # set true to render XLSX/CSV tables as PDF if testing PDF-only mode
company:
  company_name: "SolarNova BV"
  sector_description: "Wholesale of solar panels, inverters and home batteries to installers in NL, BE, DE and Nordics"
  nace_code: "46.69"
  is_cyclical_sector: true
  legal_form: BV
  founded_year: 2011
  city: Utrecht
  country: NL
  group_structure: HOLDING_OPCO
  consolidated: true
case:
  case_type: REVISION
  crc_current: GOOD
  crc_proposed: FINANCIAL_DIFFICULTY
  lane: AUTO                            # expected: FULL_MATERIAL
  application_date: 2027-08-30
  fiscal_year_end: "12-31"
  facilities:
    - {type: FACTORING, amount: 5000000, existing_or_new: EXISTING, tenor_months: 36, rate_pct: 6.5}
    - {type: TERM_LOAN, amount: 1500000, existing_or_new: EXISTING, tenor_months: 60, rate_pct: 5.8}
financials:
  currency: EUR
  revenue_base_y_minus_3: 94000000
  trajectory: BOOM_BUST
  revenue_growth_pct: {Y-2: 77, Y-1: -6, Y0: -36, Y+1: -10, Y+2: 8, Y+3: 10}
  gross_margin_pct: {Y-3: 12.5, Y-2: 12.7, Y-1: 11.5, Y0: 9.4, Y+1: 9.5, Y+2: 10.0, Y+3: 10.5}
  staff_cost_pct: 3.5
  other_opex_pct: 2.5
  ebitda_target: {Y0: negative}
  depreciation_pct_of_fixed_assets: 15
  tax_rate_pct: 25.8
  capex_pct_revenue: 0.6
  dividend_policy: BLOCKED_BY_COVENANT
  equity_ratio_target_pct: {Y-3: 30, Y-2: 32, Y-1: 26, Y0: 18}
  debt_profile:
    term_loans: 1500000
    overdraft_drawn: {Y-1: 6500000, Y0: 7300000}
    subordinated_debt: {Y-3: 3000000, Y-2: 2800000, Y-1: 2550000, Y0: 2300000}
    lease_liabilities: 400000
    factoring_advance: 3200000
  interest_rate_pct: 7.5
  working_capital_days: {dso: 35, dio: 110, dpo: 40}
  cash_level: LOW
  employees_fte: {Y-3: 52, Y-2: 61, Y-1: 58, Y0: 45}
  non_recurring_items:
    - {year: Y0, amount: -2000000, description: "Inventory write-down (obsolete stock)"}
  target_ratio_profile:
    DSCR: {Y-1: NEAR_THRESHOLD, Y0: FAIL}
    DEBT_TO_EBITDA: {Y-1: FAIL, Y0: NOT_MEANINGFUL}
    INTEREST_COVER: {Y-1: FAIL}
    EQUITY_RATIO: {Y0: FAIL}
    CURRENT_RATIO: {Y-1: PASS}
factoring:
  debtor_book_total: 6800000
  number_of_debtors: 140
  largest_debtor_pct: 18
  credit_insured: true
forecast:
  forecast_horizon_years: 3
  scenarios: {Y+1: [BC, MC, BE, WC], Y+2: [BC], Y+3: [BC]}
  scenario_spread_pct: {MC: 5, BE: -8, WC: -15}
documents:
  year_status: {Y-3: FINAL, Y-2: FINAL, Y-1: INTERNAL, Y0: INTERNAL}
  assurance_type: {Y-3: AUDIT, Y-2: AUDIT, Y-1: NONE}
  audit_opinion: {Y-3: UNQUALIFIED, Y-2: UNQUALIFIED, Y-1: NOT_APPLICABLE}
  going_concern_paragraph: {Y-3: false, Y-2: false, Y-1: false}
  figures_submission_delay_days: 300
  y0_interim_granularity: QUARTERLY
  include_documents: [AnnualAccountsFinal, AuditorReport, InterimFigures, LatestEstimate,
                      FinancialForecast, BusinessPlan, DebtSchedule, BankTransactionData,
                      DebtorAgeingList, WaiverEvidence, EmailThread]
format:
  document_language: MIXED
  reporting_scale: {annual_accounts: 1000, interim: 1, forecast: 1000}
  pnl_format: CATEGORICAL
  column_order: NEWEST_FIRST
  sign_presentation: BRACKETS
  document_format: {AnnualAccountsFinal: [SCANNED_PDF, DIGITAL_PDF], InterimFigures: XLSX,
                    FinancialForecast: XLSX, BusinessPlan: DIGITAL_PDF, DebtSchedule: XLSX,
                    BankTransactionData: CSV, DebtorAgeingList: XLSX, EmailThread: DIGITAL_PDF}
  scan_quality: SLIGHT_SKEW
  line_item_granularity: DETAILED
defects:
  - {id: D-LOWCONF, target: "Y-1 shortTermBankDebt", detail: "stamp partly covers the number"}
  - {id: D-MISSING, target: "Y-1 currentPortionLongTermDebt", detail: "only disclosed in a note, not on the face"}
  - {id: D-RECON, target: "Y-1 totalCurrentLiabilities", detail: "subtotal off by 300 (kEUR)"}
  - {id: D-RESTATE, target: "Y-2 tradeReceivables", detail: "comparative in Y-1 document differs by 150"}
  - {id: D-NEG-EBITDA, target: "Y+1 WC scenario"}
```

---

## 3. Generator Rules Summary
- **NeoBank Branding Only**: Use **NeoBank** in all narratives, headers, and footers (`SYNTHETIC TEST DATA – NeoBank FDI – <dataset_id>`). Never use real bank names.
- **File Naming**: `<dataset_id>_<Category>_<Year or Scenario>_<Entity>.<ext>` (e.g. `HC-TD-0001_AnnualAccountsFinal_2025_SolarNovaHoldingBV.pdf`, `HC-TD-0001_EmailThread_2027_SolarNovaBV.pdf`).
- **Answer Key**: Include `"policifer_category"` on every entry in `documents[]` in `answer_key.json`.
