"""Generate and verify the frozen Sprint 2 Golden Test Vectors JSON (22 cases).

Uses exact Python Decimal (ROUND_HALF_EVEN) matching OMG DMN 1.5 FEEL `decimal(x, scale)`
to compute expected outputs for all 11 derived fields and all 21 universal health ratios.
Zero policy thresholds; zero TEST-CRP-001 references.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.fdi_core.validation.neutral_reference import (
    compute_neutral_health_reference as compute_reference,
)


def build_vectors() -> list[dict[str, Any]]:
    # Base healthy corporate SME filing (all 42 fields balanced)
    base = {
        "revenue": "10000000",
        "cogs": "6000000",
        "grossMargin": "4000000",
        "staffCosts": "1800000",
        "otherOperatingExpenses": "900000",
        "ebitda": "1300000",
        "depreciation": "300000",
        "ebit": "1000000",
        "financialIncome": "20000",
        "interestExpense": "120000",
        "otherFinancialResult": "0",
        "resultBeforeTax": "900000",
        "tax": "225000",
        "netResult": "675000",
        "intangibleFixedAssets": "400000",
        "tangibleFixedAssets": "3600000",
        "financialFixedAssets": "200000",
        "inventory": "1200000",
        "tradeReceivables": "1500000",
        "otherReceivables": "300000",
        "receivables": "1800000",
        "cash": "800000",
        "totalCurrentAssets": "3800000",
        "totalAssets": "8000000",
        "equity": "3200000",
        "provisions": "200000",
        "longTermDebt": "2000000",
        "subordinatedDebt": "0",
        "leaseLiabilitiesNonCurrent": "300000",
        "otherNonCurrentLiabilities": "100000",
        "shortTermBankDebt": "400000",
        "currentPortionLongTermDebt": "250000",
        "currentPortionLeaseLiabilities": "50000",
        "tradePayables": "1100000",
        "otherCurrentLiabilities": "700000",
        "totalCurrentLiabilities": "2500000",
        "totalEquityAndLiabilities": "8000000",
        "netOperatingCashFlow": "1100000",
        "capitalExpenditure": "450000",
        "dividends": "200000",
        "otherEquityMovements": "0",
        "periodDays": "365",
        "prior_periodDays": "365",
        "prior_revenue": "9000000",
        "prior_ebitda": "1100000",
        "prior_equity": "2725000",
        "prior_inventory": "1000000",
        "prior_tradeReceivables": "1350000",
        "prior_tradePayables": "950000",
    }

    # GV-01: Real synthetic corporate filing from HC-TD-0008 (De Groot Kaashandel B.V., FY2025 vs FY2024)
    degroot = {
        "revenue": "545000000",
        "cogs": "343350000",
        "grossMargin": "201650000",
        "staffCosts": "103550000",
        "otherOperatingExpenses": "41400000",
        "ebitda": "56700000",
        "depreciation": "19800000",
        "ebit": "36900000",
        "financialIncome": "1800000",
        "interestExpense": "7200000",
        "otherFinancialResult": "-500000",
        "resultBeforeTax": "31000000",
        "tax": "8060000",
        "netResult": "22940000",
        "intangibleFixedAssets": "32500000",
        "tangibleFixedAssets": "115200000",
        "financialFixedAssets": "14800000",
        "inventory": "88400000",
        "tradeReceivables": "92600000",
        "otherReceivables": "18500000",
        "receivables": "111100000",
        "cash": "26000000",
        "totalCurrentAssets": "225500000",
        "totalAssets": "388000000",
        "equity": "168000000",
        "provisions": "14200000",
        "longTermDebt": "65000000",
        "subordinatedDebt": "15000000",
        "subordinated_to_bank": True,
        "leaseLiabilitiesNonCurrent": "12000000",
        "otherNonCurrentLiabilities": "8800000",
        "shortTermBankDebt": "18500000",
        "currentPortionLongTermDebt": "8000000",
        "currentPortionLeaseLiabilities": "3500000",
        "tradePayables": "64800000",
        "otherCurrentLiabilities": "37200000",
        "totalCurrentLiabilities": "132000000",
        "totalEquityAndLiabilities": "388000000",
        "netOperatingCashFlow": "46200000",
        "capitalExpenditure": "24500000",
        "dividends": "7000000",
        "otherEquityMovements": "0",
        "periodDays": "365",
        "prior_periodDays": "365",
        "prior_revenue": "504500000",
        "prior_ebitda": "44900000",
        "prior_equity": "152060000",
        "prior_inventory": "82000000",
        "prior_tradeReceivables": "86000000",
        "prior_tradePayables": "60000000",
    }

    specs: list[tuple[str, str, dict[str, Any]]] = [
        ("GV-01_degroot_fy2025_full", "Synthetic HC-TD-0008 De Groot Kaashandel B.V. FY2025 full balanced filing with bank-subordinated debt", degroot),
        ("GV-02_clean_sme_no_subdebt", "Clean balanced SME with zero subordinated debt and full YoY history", dict(base)),
        ("GV-03_subdebt_not_subordinated", "Subordinated debt present but subordinated_to_bank=false (excluded from guaranteeCapital)", {**base, "subordinatedDebt": "500000", "subordinated_to_bank": False}),
        ("GV-04_subdebt_flag_missing", "Subordinated debt present with subordinated_to_bank omitted -> guaranteeCapital null & MISSING_INPUTS", {**base, "subordinatedDebt": "500000", "subordinated_to_bank": None}),
        ("GV-05_subdebt_excluded_from_gross_debt", "Config flag include_subordinated_in_debt=false subtracts subordinatedDebt from grossDebt", {**base, "subordinatedDebt": "500000", "subordinated_to_bank": True, "include_subordinated_in_debt": False}),
        ("GV-06_ebitda_derived_fallback", "EBITDA omitted -> derived deterministically as ebit + depreciation", {**base, "ebitda": None}),
        ("GV-07_normalised_ebitda_adjustments", "Specialist non-recurring adjustments (+150000 net) applied to normalisedEbitda", {**base, "nonRecurringAdjustmentsSum": "150000"}),
        ("GV-08_zero_ebitda", "Zero EBITDA edge case -> NEGATIVE_OR_ZERO_EBITDA for leverage/cash-conversion, NEGATIVE_NUMERATOR for DSCR", {**base, "ebitda": "0", "ebit": "-300000", "netResult": "-350000"}),
        ("GV-09_negative_ebitda_ebit_tax_benefit", "Negative EBITDA, negative EBIT, and negative tax (tax benefit -> max(tax,0)=0 in DSCR_AFTER_TAX)", {**base, "ebitda": "-250000", "ebit": "-550000", "tax": "-60000", "netResult": "-610000"}),
        ("GV-10_negative_equity", "Negative equity -> EQUITY_RATIO & TANGIBLE_SOLVENCY retain negative value with NEGATIVE_EQUITY; DEBT_TO_EQUITY value=null", {**base, "equity": "-400000", "totalEquityAndLiabilities": "4400000"}),
        ("GV-11_net_cash_company", "Cash exceeds grossDebt -> negative netDebt and NET_DEBT_TO_EBITDA returns NET_CASH (value=null)", {**base, "cash": "3500000"}),
        ("GV-12_zero_debt_service_and_interest", "Debt-free company with zero interestExpense and zero principal repayments -> NOT_APPLICABLE", {**base, "interestExpense": "0", "currentPortionLongTermDebt": "0", "currentPortionLeaseLiabilities": "0"}),
        ("GV-13_zero_current_liabilities", "Zero current liabilities -> CURRENT_RATIO and QUICK_RATIO return NOT_APPLICABLE", {**base, "totalCurrentLiabilities": "0"}),
        ("GV-14_zero_revenue_and_cogs", "Zero revenue & COGS -> margins and working capital days return DIVISION_BY_ZERO", {**base, "revenue": "0", "cogs": "0", "grossMargin": "0"}),
        ("GV-15_zero_depreciation", "Zero depreciation -> CAPEX_TO_DEPRECIATION returns NOT_APPLICABLE", {**base, "depreciation": "0"}),
        ("GV-16_yoy_period_mismatch", "Interim 182-day period vs 365-day prior period -> REVENUE_GROWTH & EBITDA_GROWTH return NOT_APPLICABLE", {**base, "periodDays": "182", "prior_periodDays": "365"}),
        ("GV-17_yoy_negative_prior_ebitda_and_zero_prior_rev", "Negative prior EBITDA -> NOT_APPLICABLE; zero prior revenue -> DIVISION_BY_ZERO", {**base, "prior_ebitda": "-100000", "prior_revenue": "0"}),
        ("GV-18_wc_days_partial_and_fallback_receivables", "tradeReceivables omitted (falls back to receivables) and inventory omitted -> WORKING_CAPITAL_DAYS=PARTIAL", {**base, "tradeReceivables": None, "inventory": None}),
        ("GV-19_wc_days_vat_adjusted", "wc_days_vat_adjust=true with 21% VAT rate adjusts DSO and DPO", {**base, "wc_days_vat_adjust": True, "vatRate": "0.21"}),
        ("GV-20_interest_cover_ebitda_basis", "interest_cover_basis=EBITDA switches INTEREST_COVER numerator from EBIT to EBITDA", {**base, "interest_cover_basis": "EBITDA"}),
        ("GV-21_all_inputs_missing", "Empty input payload -> all 11 derived null, all 21 ratios MISSING_INPUTS (never defaults to 0)", {}),
        ("GV-22_bankers_rounding_and_residuals", "Exact BigDecimal HALF_EVEN banker's rounding ties + non-zero P&L/Balance/Equity residuals + neutral DEBT_TO_EBITDA OK", {
            **base,
            "revenue": "100000",
            "grossMargin": "12345",     # 0.12345 -> HALF_EVEN 0.1234? Wait: 12345/100000 = 0.12345 -> 0.1234!
            "ebitda": "12355",          # 12355/100000 = 0.12355 -> HALF_EVEN 0.1236!
            "netResult": "675000",
            "resultBeforeTax": "905000",          # +5000 P&L residual
            "totalEquityAndLiabilities": "7990000",  # +10000 balance residual
            "prior_equity": "2700000",            # +25000 equity roll-forward residual
            "currentPortionLeaseLiabilities": None,  # omitted optional lease principal -> 0
        }),
    ]

    vectors: list[dict[str, Any]] = []
    for vid, desc, inputs in specs:
        expected = compute_reference(inputs)
        vectors.append({
            "vector_id": vid,
            "description": desc,
            "inputs": inputs,
            "expected": expected,
        })
    return vectors


def main() -> None:
    vectors = build_vectors()
    out = {
        "schema_version": "1.0.0",
        "model_key": "neutral-health-ifrs",
        "rounding_mode": "HALF_EVEN",
        "ratio_scale": 4,
        "derived_count": 11,
        "ratio_count": 21,
        "vector_count": len(vectors),
        "vectors": vectors,
    }
    out_path = Path("tests/fdi_core/golden_vectors/neutral_health_vectors.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"GENERATED {out_path} vectors={len(vectors)}")
    # Spot check GV-22 banker's rounding
    gv22 = next(v for v in vectors if v["vector_id"] == "GV-22_bankers_rounding_and_residuals")
    print("GV-22 GROSS_MARGIN_PCT (0.12345 -> HALF_EVEN):", gv22["expected"]["ratios"]["GROSS_MARGIN_PCT"])
    print("GV-22 EBITDA_MARGIN    (0.12355 -> HALF_EVEN):", gv22["expected"]["ratios"]["EBITDA_MARGIN"])
    print("GV-22 residuals:", {k: gv22["expected"]["derived"][k] for k in ("check_pnl_residual", "check_balance_residual", "check_equity_rollforward_residual")})


if __name__ == "__main__":
    main()
