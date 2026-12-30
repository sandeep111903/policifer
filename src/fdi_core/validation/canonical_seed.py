"""Authoritative Canonical Financial Field Dictionary Seed (v2.0) for `fdi_platform.seed_canonical_fields`.

Derived directly from `config/fin/canonical_fields.yaml` (v2.0):
  - 42 EXTRACTED financial-statement fields (Income Statement, Balance Sheet, Cash Flow & Notes)
  - 11 DERIVED calculated fields
  - 16 CONTEXT per-document / per-period metadata fields
  - 24 CASE_INPUT specialist, external-system & neutral-DMN parameter inputs
Total: 93 platform seed fields (100% superset of every `<inputData>` in `neutral-health-ifrs.dmn`).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CanonicalFieldSeed:
    field_id: str
    field_class: str  # EXTRACTED | DERIVED | CONTEXT | CASE_INPUT
    statement_type: str | None
    display_name: str
    unit: str = "EUR"
    default_synonyms: tuple[str, ...] = ()


# 42 EXTRACTED + 11 DERIVED = 53 Core Financial Analysis Fields (exact v2.0 IDs)
CORE_FINANCIAL_FIELDS: tuple[CanonicalFieldSeed, ...] = (
    # --- Income Statement (14 Extracted) ---
    CanonicalFieldSeed("revenue", "EXTRACTED", "INCOME_STATEMENT", "Revenue / Net Turnover", "EUR", ("netto-omzet", "omzet", "turnover", "sales")),
    CanonicalFieldSeed("cogs", "EXTRACTED", "INCOME_STATEMENT", "Cost of Goods Sold", "EUR", ("kostprijs van de omzet", "inkoopwaarde", "cost of sales")),
    CanonicalFieldSeed("grossMargin", "EXTRACTED", "INCOME_STATEMENT", "Gross Margin / Gross Profit", "EUR", ("brutomarge", "brutowinst", "gross profit")),
    CanonicalFieldSeed("staffCosts", "EXTRACTED", "INCOME_STATEMENT", "Staff Costs", "EUR", ("personeelskosten", "lonen en salarissen", "personnel expenses")),
    CanonicalFieldSeed("otherOperatingExpenses", "EXTRACTED", "INCOME_STATEMENT", "Other Operating Expenses", "EUR", ("overige bedrijfskosten", "operating overheads")),
    CanonicalFieldSeed("ebitda", "EXTRACTED", "INCOME_STATEMENT", "EBITDA", "EUR", ("bedrijfsresultaat voor afschrijvingen",)),
    CanonicalFieldSeed("depreciation", "EXTRACTED", "INCOME_STATEMENT", "Depreciation, Amortisation & Impairments", "EUR", ("afschrijvingen", "d&a", "amortisation")),
    CanonicalFieldSeed("ebit", "EXTRACTED", "INCOME_STATEMENT", "Operating Profit (EBIT)", "EUR", ("bedrijfsresultaat", "operating result")),
    CanonicalFieldSeed("financialIncome", "EXTRACTED", "INCOME_STATEMENT", "Financial Income", "EUR", ("financiële baten", "rentebaten", "interest income")),
    CanonicalFieldSeed("interestExpense", "EXTRACTED", "INCOME_STATEMENT", "Interest Expense", "EUR", ("rentelasten", "financiële lasten", "finance costs")),
    CanonicalFieldSeed("otherFinancialResult", "EXTRACTED", "INCOME_STATEMENT", "Other Financial Result", "EUR", ("resultaat deelnemingen", "overige financiële resultaten")),
    CanonicalFieldSeed("resultBeforeTax", "EXTRACTED", "INCOME_STATEMENT", "Result Before Tax", "EUR", ("resultaat voor belastingen", "profit before tax", "pbt")),
    CanonicalFieldSeed("tax", "EXTRACTED", "INCOME_STATEMENT", "Corporate Income Tax", "EUR", ("belastingen", "vennootschapsbelasting", "income tax")),
    CanonicalFieldSeed("netResult", "EXTRACTED", "INCOME_STATEMENT", "Net Profit / Loss", "EUR", ("nettoresultaat", "resultaat na belastingen", "net profit")),
    # --- Balance Sheet: Assets (10 Extracted) ---
    CanonicalFieldSeed("intangibleFixedAssets", "EXTRACTED", "BALANCE_SHEET", "Intangible Fixed Assets", "EUR", ("immateriële vaste activa", "goodwill", "intangible assets")),
    CanonicalFieldSeed("tangibleFixedAssets", "EXTRACTED", "BALANCE_SHEET", "Tangible Fixed Assets", "EUR", ("materiële vaste activa", "property plant and equipment", "ppe")),
    CanonicalFieldSeed("financialFixedAssets", "EXTRACTED", "BALANCE_SHEET", "Financial Fixed Assets", "EUR", ("financiële vaste activa", "deelnemingen")),
    CanonicalFieldSeed("inventory", "EXTRACTED", "BALANCE_SHEET", "Inventories", "EUR", ("voorraden", "stocks")),
    CanonicalFieldSeed("tradeReceivables", "EXTRACTED", "BALANCE_SHEET", "Trade Receivables", "EUR", ("handelsdebiteuren", "vorderingen op handelsdebiteuren")),
    CanonicalFieldSeed("otherReceivables", "EXTRACTED", "BALANCE_SHEET", "Other Receivables & Prepayments", "EUR", ("overige vorderingen", "overlopende activa")),
    CanonicalFieldSeed("receivables", "EXTRACTED", "BALANCE_SHEET", "Total Receivables", "EUR", ("vorderingen", "vorderingen en overlopende activa")),
    CanonicalFieldSeed("cash", "EXTRACTED", "BALANCE_SHEET", "Cash and Cash Equivalents", "EUR", ("liquide middelen", "kasmiddelen", "cash and bank")),
    CanonicalFieldSeed("totalCurrentAssets", "EXTRACTED", "BALANCE_SHEET", "Total Current Assets", "EUR", ("vlottende activa", "totaal vlottende activa")),
    CanonicalFieldSeed("totalAssets", "EXTRACTED", "BALANCE_SHEET", "Total Assets", "EUR", ("totaal activa", "balanstotaal activa")),
    # --- Balance Sheet: Equity & Liabilities (13 Extracted) ---
    CanonicalFieldSeed("equity", "EXTRACTED", "BALANCE_SHEET", "Total Shareholders Equity", "EUR", ("eigen vermogen", "total equity")),
    CanonicalFieldSeed("provisions", "EXTRACTED", "BALANCE_SHEET", "Provisions", "EUR", ("voorzieningen",)),
    CanonicalFieldSeed("longTermDebt", "EXTRACTED", "BALANCE_SHEET", "Long-Term Interest-Bearing Debt", "EUR", ("langlopende schulden", "non-current borrowings")),
    CanonicalFieldSeed("subordinatedDebt", "EXTRACTED", "BALANCE_SHEET", "Subordinated Debt", "EUR", ("achtergestelde leningen", "achtergestelde schulden")),
    CanonicalFieldSeed("leaseLiabilitiesNonCurrent", "EXTRACTED", "BALANCE_SHEET", "Non-Current Lease Liabilities", "EUR", ("langlopende leaseverplichtingen",)),
    CanonicalFieldSeed("otherNonCurrentLiabilities", "EXTRACTED", "BALANCE_SHEET", "Other Non-Current Liabilities", "EUR", ("overige langlopende schulden", "uitgestelde belastingverplichtingen")),
    CanonicalFieldSeed("shortTermBankDebt", "EXTRACTED", "BALANCE_SHEET", "Short-Term Bank Debt / Overdraft", "EUR", ("schulden aan kredietinstellingen", "rekening-courant", "bank overdraft")),
    CanonicalFieldSeed("currentPortionLongTermDebt", "EXTRACTED", "BALANCE_SHEET", "Current Portion of Long-Term Debt", "EUR", ("aflossingsverplichting langlopende schulden",)),
    CanonicalFieldSeed("currentPortionLeaseLiabilities", "EXTRACTED", "BALANCE_SHEET", "Current Portion of Lease Liabilities", "EUR", ("kortlopende leaseverplichtingen",)),
    CanonicalFieldSeed("tradePayables", "EXTRACTED", "BALANCE_SHEET", "Trade Payables", "EUR", ("handelscrediteuren", "schulden aan leveranciers")),
    CanonicalFieldSeed("otherCurrentLiabilities", "EXTRACTED", "BALANCE_SHEET", "Other Current Liabilities", "EUR", ("overige kortlopende schulden", "belastingen en premies")),
    CanonicalFieldSeed("totalCurrentLiabilities", "EXTRACTED", "BALANCE_SHEET", "Total Current Liabilities", "EUR", ("kortlopende schulden", "totaal kortlopende schulden")),
    CanonicalFieldSeed("totalEquityAndLiabilities", "EXTRACTED", "BALANCE_SHEET", "Total Equity and Liabilities", "EUR", ("totaal passiva", "balanstotaal passiva", "totalLiabilities")),
    # --- Cash Flow, Workforce & Equity Notes (5 Extracted) ---
    CanonicalFieldSeed("netOperatingCashFlow", "EXTRACTED", "CASH_FLOW", "Net Operating Cash Flow", "EUR", ("kasstroom uit operationele activiteiten", "operating cash flow")),
    CanonicalFieldSeed("capitalExpenditure", "EXTRACTED", "CASH_FLOW", "Capital Expenditure (CapEx)", "EUR", ("investeringen materiële vaste activa", "capex")),
    CanonicalFieldSeed("dividends", "EXTRACTED", "NOTES_TABLE", "Dividends Paid", "EUR", ("uitgekeerd dividend", "dividends paid")),
    CanonicalFieldSeed("otherEquityMovements", "EXTRACTED", "NOTES_TABLE", "Other Equity Movements", "EUR", ("overige mutaties eigen vermogen",)),
    CanonicalFieldSeed("employeesFte", "EXTRACTED", "NOTES_TABLE", "Employees (Average FTE)", "FTE", ("gemiddeld aantal werknemers", "fte")),
    # --- Derived Fields (11 Read-Only Calculated Fields) ---
    CanonicalFieldSeed("grossDebt", "DERIVED", "BALANCE_SHEET", "Gross Interest-Bearing Debt", "EUR"),
    CanonicalFieldSeed("netDebt", "DERIVED", "BALANCE_SHEET", "Net Debt", "EUR"),
    CanonicalFieldSeed("debtService", "DERIVED", "CASH_FLOW", "Annual Debt Service", "EUR"),
    CanonicalFieldSeed("operatingWorkingCapital", "DERIVED", "BALANCE_SHEET", "Operating Working Capital", "EUR"),
    CanonicalFieldSeed("changeInOperatingWorkingCapital", "DERIVED", "BALANCE_SHEET", "Change in Operating Working Capital", "EUR"),
    CanonicalFieldSeed("normalisedEbitda", "DERIVED", "INCOME_STATEMENT", "Normalised EBITDA", "EUR"),
    CanonicalFieldSeed("tangibleNetWorth", "DERIVED", "BALANCE_SHEET", "Tangible Net Worth", "EUR"),
    CanonicalFieldSeed("guaranteeCapital", "DERIVED", "BALANCE_SHEET", "Guarantee Capital (Garantievermogen)", "EUR"),
    CanonicalFieldSeed("check_pnl_residual", "DERIVED", "INCOME_STATEMENT", "P&L Reconciliation Residual (C-04)", "EUR"),
    CanonicalFieldSeed("check_balance_residual", "DERIVED", "BALANCE_SHEET", "Balance Equation Residual (C-10)", "EUR"),
    CanonicalFieldSeed("check_equity_rollforward_residual", "DERIVED", "BALANCE_SHEET", "Equity Roll-Forward Residual (C-11)", "EUR"),
)

# 16 CONTEXT Per-Document / Per-Period Metadata Fields
CONTEXT_FIELDS: tuple[CanonicalFieldSeed, ...] = (
    CanonicalFieldSeed("currency", "CONTEXT", None, "Reporting Currency (ISO 4217)", "CODE", ("reportingCurrency",)),
    CanonicalFieldSeed("reportingScale", "CONTEXT", None, "Reporting Unit Scale (1/1000/1000000)", "SCALE", ("scale",)),
    CanonicalFieldSeed("periodStart", "CONTEXT", None, "Period Start Date", "DATE"),
    CanonicalFieldSeed("periodEnd", "CONTEXT", None, "Period End Date", "DATE"),
    CanonicalFieldSeed("periodDays", "CONTEXT", None, "Days in Reporting Period", "DAYS"),
    CanonicalFieldSeed("periodType", "CONTEXT", None, "Period Classification", "ENUM"),
    CanonicalFieldSeed("isConsolidated", "CONTEXT", None, "Consolidated Statements Flag", "BOOL", ("consolidated",)),
    CanonicalFieldSeed("assuranceType", "CONTEXT", None, "External Assurance Type", "ENUM"),
    CanonicalFieldSeed("auditOpinion", "CONTEXT", None, "Auditor Opinion Category", "ENUM"),
    CanonicalFieldSeed("goingConcernParagraph", "CONTEXT", None, "Going Concern Uncertainty Flag", "BOOL"),
    CanonicalFieldSeed("fiscalYearEnd", "CONTEXT", None, "Fiscal Year-End Date", "DATE"),
    CanonicalFieldSeed("figuresSubmissionDate", "CONTEXT", None, "Figures Submission Date", "DATE"),
    CanonicalFieldSeed("legalForm", "CONTEXT", None, "Corporate Legal Form", "TEXT"),
    CanonicalFieldSeed("kvkRegistrationDate", "CONTEXT", None, "Chamber of Commerce Registration Date", "DATE"),
    CanonicalFieldSeed("naceCode", "CONTEXT", None, "NACE Rev. 2 Industry Code", "CODE"),
    CanonicalFieldSeed("isCyclicalSector", "CONTEXT", None, "Cyclical Sector Flag", "BOOL"),
)

# 18 v2.0 Case Inputs + 6 Neutral DMN Configuration Parameters = 24 CASE_INPUT Fields
CASE_INPUT_FIELDS: tuple[CanonicalFieldSeed, ...] = (
    CanonicalFieldSeed("facilities", "CASE_INPUT", None, "Credit Facilities Schedule", "JSON"),
    CanonicalFieldSeed("factoringAdvanceOutstanding", "CASE_INPUT", None, "Drawn Factoring Advance", "EUR"),
    CanonicalFieldSeed("debtorBookTotal", "CASE_INPUT", None, "Total Debtor Book", "EUR"),
    CanonicalFieldSeed("largestDebtorExposure", "CASE_INPUT", None, "Largest Single Debtor Exposure", "EUR"),
    CanonicalFieldSeed("guaranteeCoveragePct", "CASE_INPUT", None, "State Guarantee Coverage Ratio", "RATIO"),
    CanonicalFieldSeed("nonRecurringAdjustments", "CASE_INPUT", None, "EBITDA Normalisation Adjustments", "JSON"),
    CanonicalFieldSeed("nonRecurringAdjustmentsSum", "CASE_INPUT", None, "Sum of Non-Recurring Adjustments", "EUR"),
    CanonicalFieldSeed("bcr_netOperatingCashflow", "CASE_INPUT", None, "BCR Net Operating Cashflow", "EUR"),
    CanonicalFieldSeed("bcr_assetSaleProceedsCommitted", "CASE_INPUT", None, "BCR Committed Asset Sale Proceeds", "EUR"),
    CanonicalFieldSeed("bcr_reservesReleased", "CASE_INPUT", None, "BCR Reserves Released", "EUR"),
    CanonicalFieldSeed("bcr_headroomBuffer", "CASE_INPUT", None, "BCR Headroom Buffer", "EUR"),
    CanonicalFieldSeed("bcr_payouts", "CASE_INPUT", None, "BCR Shareholder Payouts", "EUR"),
    CanonicalFieldSeed("bcr_capitalInjectionCommitted", "CASE_INPUT", None, "BCR Committed Capital Injection", "EUR"),
    CanonicalFieldSeed("bcr_requiredRepayments", "CASE_INPUT", None, "BCR Required Repayments", "EUR"),
    CanonicalFieldSeed("bcr_assetLeaseRepayments", "CASE_INPUT", None, "BCR Asset Lease Repayments", "EUR"),
    CanonicalFieldSeed("bcr_otherObligations", "CASE_INPUT", None, "BCR Other Obligations", "EUR"),
    CanonicalFieldSeed("assessmentDate", "CASE_INPUT", None, "Credit Assessment Date", "DATE"),
    CanonicalFieldSeed("crcCurrent", "CASE_INPUT", None, "Current Customer Risk Classification", "ENUM"),
    CanonicalFieldSeed("crcProposed", "CASE_INPUT", None, "Proposed Customer Risk Classification", "ENUM"),
    # Neutral Health DMN 1.5 configuration parameters
    CanonicalFieldSeed("include_subordinated_in_debt", "CASE_INPUT", None, "Include Subordinated Debt in Gross Debt", "BOOL"),
    CanonicalFieldSeed("subordinated_to_bank", "CASE_INPUT", None, "Subordinated Debt Subordinated to Bank", "BOOL"),
    CanonicalFieldSeed("interest_cover_basis", "CASE_INPUT", None, "Interest Cover Basis (EBIT/EBITDA)", "ENUM"),
    CanonicalFieldSeed("wc_days_vat_adjust", "CASE_INPUT", None, "Working Capital Days VAT Adjustment Flag", "BOOL"),
    CanonicalFieldSeed("vatRate", "CASE_INPUT", None, "Applicable VAT Rate", "RATIO"),
)

PLATFORM_CANONICAL_FIELDS: tuple[CanonicalFieldSeed, ...] = (
    *CORE_FINANCIAL_FIELDS,
    *CONTEXT_FIELDS,
    *CASE_INPUT_FIELDS,
)

ALL_CANONICAL_FIELD_IDS: frozenset[str] = frozenset(f.field_id for f in PLATFORM_CANONICAL_FIELDS)
