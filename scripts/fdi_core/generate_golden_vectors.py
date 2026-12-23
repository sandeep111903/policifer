"""Generate and verify the frozen Sprint 2 Golden Test Vectors JSON (22 cases).

Uses exact Python Decimal (ROUND_HALF_EVEN) matching OMG DMN 1.5 FEEL `decimal(x, scale)`
to compute expected outputs for all 11 derived fields and all 21 universal health ratios.
Zero policy thresholds; zero TEST-CRP-001 references.
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any


def d(val: Any) -> Decimal | None:
    if val is None:
        return None
    return Decimal(str(val))


def q4(val: Decimal) -> str:
    return str(val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN))


def q6(val: Decimal) -> str:
    return str(val.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))


def q_plain(val: Decimal) -> str:
    # Normalize trailing zeros only past 4 dp? Better: keep exact 4dp for ratios, exact 2dp/plain for sums.
    # For consistent string comparison against BigDecimal outputs, normalize numeric equality via Decimal.
    s = format(val.normalize(), "f")
    return s


def compute_reference(inp: dict[str, Any]) -> dict[str, Any]:
    """Reference exact BigDecimal implementation of Neutral Health IFRS calculations."""
    # Config parameters (with neutral defaults)
    include_sub = inp.get("include_subordinated_in_debt", True)
    ic_basis = str(inp.get("interest_cover_basis", "EBIT")).upper()
    wc_vat_adj = bool(inp.get("wc_days_vat_adjust", False))
    vat_rate = d(inp.get("vatRate", "0.21"))
    assert vat_rate is not None

    # Inputs
    rev = d(inp.get("revenue"))
    cogs = d(inp.get("cogs"))
    gm = d(inp.get("grossMargin"))
    staff = d(inp.get("staffCosts"))
    ebitda_in = d(inp.get("ebitda"))
    depr = d(inp.get("depreciation"))
    ebit = d(inp.get("ebit"))
    fin_inc = d(inp.get("financialIncome"))
    int_exp = d(inp.get("interestExpense"))
    oth_fin = d(inp.get("otherFinancialResult"))
    rbt = d(inp.get("resultBeforeTax"))
    tax = d(inp.get("tax"))
    net_res = d(inp.get("netResult"))

    intang = d(inp.get("intangibleFixedAssets"))
    inv = d(inp.get("inventory"))
    tr_rec = d(inp.get("tradeReceivables"))
    rec = d(inp.get("receivables"))
    cash = d(inp.get("cash"))
    tca = d(inp.get("totalCurrentAssets"))
    ta = d(inp.get("totalAssets"))

    eq = d(inp.get("equity"))
    lt_debt = d(inp.get("longTermDebt"))
    sub_debt = d(inp.get("subordinatedDebt"))
    sub_to_bank = inp.get("subordinated_to_bank")
    st_bank = d(inp.get("shortTermBankDebt"))
    cp_lt = d(inp.get("currentPortionLongTermDebt"))
    cp_lease = d(inp.get("currentPortionLeaseLiabilities"))
    tr_pay = d(inp.get("tradePayables"))
    tcl = d(inp.get("totalCurrentLiabilities"))
    tel = d(inp.get("totalEquityAndLiabilities"))

    nocf = d(inp.get("netOperatingCashFlow"))
    capex = d(inp.get("capitalExpenditure"))
    divs = d(inp.get("dividends"))
    oth_eq = d(inp.get("otherEquityMovements"))
    non_rec_sum = d(inp.get("nonRecurringAdjustmentsSum"))

    p_days = d(inp.get("periodDays"))
    prior_p_days = d(inp.get("prior_periodDays"))
    prior_rev = d(inp.get("prior_revenue"))
    prior_ebitda = d(inp.get("prior_ebitda"))
    prior_eq = d(inp.get("prior_equity"))
    prior_inv = d(inp.get("prior_inventory"))
    prior_tr_rec = d(inp.get("prior_tradeReceivables"))
    prior_tr_pay = d(inp.get("prior_tradePayables"))
    prior_owc_in = d(inp.get("prior_operatingWorkingCapital"))

    # Effective EBITDA (reported or ebit + depreciation fallback)
    if ebitda_in is not None:
        eff_ebitda: Decimal | None = ebitda_in
    elif ebit is not None and depr is not None:
        eff_ebitda = ebit + depr
    else:
        eff_ebitda = None

    # 1. grossDebt
    if lt_debt is not None and cp_lt is not None and st_bank is not None:
        gd: Decimal | None = lt_debt + cp_lt + (cp_lease if cp_lease is not None else Decimal(0)) + st_bank
        if (include_sub is False) and sub_debt is not None:
            gd = gd - sub_debt
    else:
        gd = None

    # 2. netDebt
    nd: Decimal | None = (gd - cash) if (gd is not None and cash is not None) else None

    # 3. debtService
    ds: Decimal | None = (
        int_exp + cp_lt + (cp_lease if cp_lease is not None else Decimal(0))
        if (int_exp is not None and cp_lt is not None)
        else None
    )

    # 4. operatingWorkingCapital
    owc: Decimal | None = (
        inv + tr_rec - tr_pay
        if (inv is not None and tr_rec is not None and tr_pay is not None)
        else None
    )

    # 5. changeInOperatingWorkingCapital
    if prior_owc_in is not None:
        p_owc: Decimal | None = prior_owc_in
    elif prior_inv is not None and prior_tr_rec is not None and prior_tr_pay is not None:
        p_owc = prior_inv + prior_tr_rec - prior_tr_pay
    else:
        p_owc = None
    chg_owc: Decimal | None = (owc - p_owc) if (owc is not None and p_owc is not None) else None

    # 6. normalisedEbitda
    norm_ebitda: Decimal | None = (
        eff_ebitda + (non_rec_sum if non_rec_sum is not None else Decimal(0))
        if eff_ebitda is not None
        else None
    )

    # 7. tangibleNetWorth
    tnw: Decimal | None = (eq - intang) if (eq is not None and intang is not None) else None

    # 8. guaranteeCapital
    if eq is None:
        gc: Decimal | None = None
    elif sub_debt is None or sub_debt == 0:
        gc = eq
    elif sub_to_bank is True:
        gc = eq + sub_debt
    elif sub_to_bank is False:
        gc = eq
    else:
        gc = None

    # 9. check_pnl_residual
    if rbt is not None and ebit is not None and int_exp is not None:
        pnl_res: Decimal | None = (
            rbt - (ebit + (fin_inc or Decimal(0)) - int_exp + (oth_fin or Decimal(0)))
        ).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    else:
        pnl_res = None

    # 10. check_balance_residual
    if ta is not None and tel is not None:
        bal_res: Decimal | None = (ta - tel).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    else:
        bal_res = None

    # 11. check_equity_rollforward_residual
    if eq is not None and prior_eq is not None and net_res is not None:
        eq_res: Decimal | None = (
            eq - (prior_eq + net_res - (divs or Decimal(0)) + (oth_eq or Decimal(0)))
        ).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    else:
        eq_res = None

    derived = {
        "grossDebt": q_plain(gd) if gd is not None else None,
        "netDebt": q_plain(nd) if nd is not None else None,
        "debtService": q_plain(ds) if ds is not None else None,
        "operatingWorkingCapital": q_plain(owc) if owc is not None else None,
        "changeInOperatingWorkingCapital": q_plain(chg_owc) if chg_owc is not None else None,
        "normalisedEbitda": q_plain(norm_ebitda) if norm_ebitda is not None else None,
        "tangibleNetWorth": q_plain(tnw) if tnw is not None else None,
        "guaranteeCapital": q_plain(gc) if gc is not None else None,
        "check_pnl_residual": q_plain(pnl_res) if pnl_res is not None else None,
        "check_balance_residual": q_plain(bal_res) if bal_res is not None else None,
        "check_equity_rollforward_residual": q_plain(eq_res) if eq_res is not None else None,
    }

    ratios: dict[str, dict[str, Any]] = {}

    def r_entry(val: Decimal | None, status: str) -> dict[str, Any]:
        return {"value": q4(val) if val is not None else None, "status": status}

    # 1. REVENUE_GROWTH
    if rev is None or prior_rev is None:
        ratios["REVENUE_GROWTH"] = r_entry(None, "MISSING_INPUTS")
    elif p_days is not None and prior_p_days is not None and abs(p_days - prior_p_days) > Decimal(5):
        ratios["REVENUE_GROWTH"] = r_entry(None, "NOT_APPLICABLE")
    elif prior_rev <= 0:
        ratios["REVENUE_GROWTH"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        ratios["REVENUE_GROWTH"] = r_entry((rev / prior_rev) - Decimal(1), "OK")

    # 2. EBITDA_GROWTH
    if eff_ebitda is None or prior_ebitda is None:
        ratios["EBITDA_GROWTH"] = r_entry(None, "MISSING_INPUTS")
    elif p_days is not None and prior_p_days is not None and abs(p_days - prior_p_days) > Decimal(5) or prior_ebitda <= 0:
        ratios["EBITDA_GROWTH"] = r_entry(None, "NOT_APPLICABLE")
    else:
        ratios["EBITDA_GROWTH"] = r_entry((eff_ebitda / prior_ebitda) - Decimal(1), "OK")

    # 3. GROSS_MARGIN_PCT
    if gm is None or rev is None:
        ratios["GROSS_MARGIN_PCT"] = r_entry(None, "MISSING_INPUTS")
    elif rev <= 0:
        ratios["GROSS_MARGIN_PCT"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        ratios["GROSS_MARGIN_PCT"] = r_entry(gm / rev, "OK")

    # 4. EBITDA_MARGIN
    if eff_ebitda is None or rev is None:
        ratios["EBITDA_MARGIN"] = r_entry(None, "MISSING_INPUTS")
    elif rev <= 0:
        ratios["EBITDA_MARGIN"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        ratios["EBITDA_MARGIN"] = r_entry(eff_ebitda / rev, "OK")

    # 5. NET_MARGIN
    if net_res is None or rev is None:
        ratios["NET_MARGIN"] = r_entry(None, "MISSING_INPUTS")
    elif rev <= 0:
        ratios["NET_MARGIN"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        ratios["NET_MARGIN"] = r_entry(net_res / rev, "OK")

    # 6. STAFF_COST_RATIO
    if staff is None or rev is None:
        ratios["STAFF_COST_RATIO"] = r_entry(None, "MISSING_INPUTS")
    elif rev <= 0:
        ratios["STAFF_COST_RATIO"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        ratios["STAFF_COST_RATIO"] = r_entry(staff / rev, "OK")

    # 7. CURRENT_RATIO
    if tca is None or tcl is None:
        ratios["CURRENT_RATIO"] = r_entry(None, "MISSING_INPUTS")
    elif tcl == 0:
        ratios["CURRENT_RATIO"] = r_entry(None, "NOT_APPLICABLE")
    elif tcl < 0:
        ratios["CURRENT_RATIO"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        ratios["CURRENT_RATIO"] = r_entry(tca / tcl, "OK")

    # 8. QUICK_RATIO
    if tca is None or inv is None or tcl is None:
        ratios["QUICK_RATIO"] = r_entry(None, "MISSING_INPUTS")
    elif tcl == 0:
        ratios["QUICK_RATIO"] = r_entry(None, "NOT_APPLICABLE")
    elif tcl < 0:
        ratios["QUICK_RATIO"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        ratios["QUICK_RATIO"] = r_entry((tca - inv) / tcl, "OK")

    # 9. WORKING_CAPITAL_DAYS (with DSO / DIO / DPO)
    rec_used = tr_rec if tr_rec is not None else rec
    vat_div = (Decimal(1) + vat_rate) if wc_vat_adj else Decimal(1)
    if p_days is None:
        ratios["WORKING_CAPITAL_DAYS"] = {
            "value": None,
            "status": "MISSING_INPUTS",
            "DSO": {"value": None, "status": "MISSING_INPUTS"},
            "DIO": {"value": None, "status": "MISSING_INPUTS"},
            "DPO": {"value": None, "status": "MISSING_INPUTS"},
        }
    else:
        if rec_used is None or rev is None:
            dso_v, dso_s = None, "MISSING_INPUTS"
        elif rev <= 0:
            dso_v, dso_s = None, "DIVISION_BY_ZERO"
        else:
            dso_v = ((rec_used / vat_div) / rev * p_days).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
            dso_s = "OK"

        if inv is None or cogs is None:
            dio_v, dio_s = None, "MISSING_INPUTS"
        elif cogs <= 0:
            dio_v, dio_s = None, "DIVISION_BY_ZERO"
        else:
            dio_v = ((inv / cogs) * p_days).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
            dio_s = "OK"

        if tr_pay is None or cogs is None:
            dpo_v, dpo_s = None, "MISSING_INPUTS"
        elif cogs <= 0:
            dpo_v, dpo_s = None, "DIVISION_BY_ZERO"
        else:
            dpo_v = (((tr_pay / vat_div) / cogs) * p_days).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
            dpo_s = "OK"

        ok_cnt = sum(1 for s in (dso_s, dio_s, dpo_s) if s == "OK")
        any_div0 = any(s == "DIVISION_BY_ZERO" for s in (dso_s, dio_s, dpo_s))
        if ok_cnt == 3 and dso_v is not None and dio_v is not None and dpo_v is not None:
            ccc_v: Decimal | None = dso_v + dio_v - dpo_v
            ccc_s = "OK"
        elif ok_cnt in (1, 2):
            ccc_v, ccc_s = None, "PARTIAL"
        elif any_div0:
            ccc_v, ccc_s = None, "DIVISION_BY_ZERO"
        else:
            ccc_v, ccc_s = None, "MISSING_INPUTS"

        ratios["WORKING_CAPITAL_DAYS"] = {
            "value": q4(ccc_v) if ccc_v is not None else None,
            "status": ccc_s,
            "DSO": {"value": q4(dso_v) if dso_v is not None else None, "status": dso_s},
            "DIO": {"value": q4(dio_v) if dio_v is not None else None, "status": dio_s},
            "DPO": {"value": q4(dpo_v) if dpo_v is not None else None, "status": dpo_s},
        }

    # 10. EQUITY_RATIO
    if eq is None or ta is None:
        ratios["EQUITY_RATIO"] = r_entry(None, "MISSING_INPUTS")
    elif ta <= 0:
        ratios["EQUITY_RATIO"] = r_entry(None, "DIVISION_BY_ZERO")
    elif eq < 0:
        ratios["EQUITY_RATIO"] = r_entry(eq / ta, "NEGATIVE_EQUITY")
    else:
        ratios["EQUITY_RATIO"] = r_entry(eq / ta, "OK")

    # 11. GUARANTEE_CAPITAL_RATIO
    if gc is None or ta is None:
        ratios["GUARANTEE_CAPITAL_RATIO"] = r_entry(None, "MISSING_INPUTS")
    elif ta <= 0:
        ratios["GUARANTEE_CAPITAL_RATIO"] = r_entry(None, "DIVISION_BY_ZERO")
    elif gc < 0:
        ratios["GUARANTEE_CAPITAL_RATIO"] = r_entry(gc / ta, "NEGATIVE_EQUITY")
    else:
        ratios["GUARANTEE_CAPITAL_RATIO"] = r_entry(gc / ta, "OK")

    # 12. TANGIBLE_SOLVENCY
    if tnw is None or ta is None or intang is None:
        ratios["TANGIBLE_SOLVENCY"] = r_entry(None, "MISSING_INPUTS")
    elif (ta - intang) <= 0:
        ratios["TANGIBLE_SOLVENCY"] = r_entry(None, "DIVISION_BY_ZERO")
    elif tnw < 0:
        ratios["TANGIBLE_SOLVENCY"] = r_entry(tnw / (ta - intang), "NEGATIVE_EQUITY")
    else:
        ratios["TANGIBLE_SOLVENCY"] = r_entry(tnw / (ta - intang), "OK")

    # 13. DEBT_TO_EQUITY
    if gd is None or eq is None:
        ratios["DEBT_TO_EQUITY"] = r_entry(None, "MISSING_INPUTS")
    elif eq <= 0:
        ratios["DEBT_TO_EQUITY"] = r_entry(None, "NEGATIVE_EQUITY")
    else:
        ratios["DEBT_TO_EQUITY"] = r_entry(gd / eq, "OK")

    # 14. DEBT_TO_EBITDA (Neutral IFRS: strictly OK, zero policy/cyclical dependency)
    if gd is None or eff_ebitda is None:
        ratios["DEBT_TO_EBITDA"] = r_entry(None, "MISSING_INPUTS")
    elif eff_ebitda <= 0:
        ratios["DEBT_TO_EBITDA"] = r_entry(None, "NEGATIVE_OR_ZERO_EBITDA")
    else:
        ratios["DEBT_TO_EBITDA"] = r_entry(gd / eff_ebitda, "OK")

    # 15. NET_DEBT_TO_EBITDA
    if nd is None or eff_ebitda is None:
        ratios["NET_DEBT_TO_EBITDA"] = r_entry(None, "MISSING_INPUTS")
    elif eff_ebitda <= 0:
        ratios["NET_DEBT_TO_EBITDA"] = r_entry(None, "NEGATIVE_OR_ZERO_EBITDA")
    elif nd <= 0:
        ratios["NET_DEBT_TO_EBITDA"] = r_entry(None, "NET_CASH")
    else:
        ratios["NET_DEBT_TO_EBITDA"] = r_entry(nd / eff_ebitda, "OK")

    # 16. DSCR
    if eff_ebitda is None or ds is None:
        ratios["DSCR"] = r_entry(None, "MISSING_INPUTS")
    elif ds == 0:
        ratios["DSCR"] = r_entry(None, "NOT_APPLICABLE")
    elif ds < 0:
        ratios["DSCR"] = r_entry(None, "DIVISION_BY_ZERO")
    elif eff_ebitda <= 0:
        ratios["DSCR"] = r_entry(eff_ebitda / ds, "NEGATIVE_NUMERATOR")
    else:
        ratios["DSCR"] = r_entry(eff_ebitda / ds, "OK")

    # 17. DSCR_AFTER_TAX
    if eff_ebitda is None or tax is None or ds is None:
        ratios["DSCR_AFTER_TAX"] = r_entry(None, "MISSING_INPUTS")
    elif ds == 0:
        ratios["DSCR_AFTER_TAX"] = r_entry(None, "NOT_APPLICABLE")
    elif ds < 0:
        ratios["DSCR_AFTER_TAX"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        num = eff_ebitda - (tax if tax > 0 else Decimal(0))
        if num <= 0:
            ratios["DSCR_AFTER_TAX"] = r_entry(num / ds, "NEGATIVE_NUMERATOR")
        else:
            ratios["DSCR_AFTER_TAX"] = r_entry(num / ds, "OK")

    # 18. INTEREST_COVER
    basis_val = eff_ebitda if ic_basis == "EBITDA" else ebit
    if basis_val is None or int_exp is None:
        ratios["INTEREST_COVER"] = r_entry(None, "MISSING_INPUTS")
    elif int_exp == 0:
        ratios["INTEREST_COVER"] = r_entry(None, "NOT_APPLICABLE")
    elif int_exp < 0:
        ratios["INTEREST_COVER"] = r_entry(None, "DIVISION_BY_ZERO")
    elif basis_val < 0:
        ratios["INTEREST_COVER"] = r_entry(basis_val / int_exp, "NEGATIVE_EBIT")
    else:
        ratios["INTEREST_COVER"] = r_entry(basis_val / int_exp, "OK")

    # 19. CASH_CONVERSION
    if nocf is None or eff_ebitda is None:
        ratios["CASH_CONVERSION"] = r_entry(None, "MISSING_INPUTS")
    elif eff_ebitda <= 0:
        ratios["CASH_CONVERSION"] = r_entry(None, "NEGATIVE_OR_ZERO_EBITDA")
    else:
        ratios["CASH_CONVERSION"] = r_entry(nocf / eff_ebitda, "OK")

    # 20. FREE_CASH_FLOW
    if nocf is None or capex is None:
        ratios["FREE_CASH_FLOW"] = r_entry(None, "MISSING_INPUTS")
    else:
        ratios["FREE_CASH_FLOW"] = r_entry(nocf - capex, "OK")

    # 21. CAPEX_TO_DEPRECIATION
    if capex is None or depr is None:
        ratios["CAPEX_TO_DEPRECIATION"] = r_entry(None, "MISSING_INPUTS")
    elif depr == 0:
        ratios["CAPEX_TO_DEPRECIATION"] = r_entry(None, "NOT_APPLICABLE")
    elif depr < 0:
        ratios["CAPEX_TO_DEPRECIATION"] = r_entry(None, "DIVISION_BY_ZERO")
    else:
        ratios["CAPEX_TO_DEPRECIATION"] = r_entry(capex / depr, "OK")

    return {"derived": derived, "ratios": ratios}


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
