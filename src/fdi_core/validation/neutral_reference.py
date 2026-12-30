"""Pure-Decimal reference evaluator matching `neutral-health-ifrs.dmn` FEEL BigDecimal math.

Used by:
  - `LocalReferenceDmnAdapter` for fast offline unit tests without a running JVM
  - `scripts/fdi_core/generate_golden_vectors.py` to generate frozen Golden Test Vectors
Contains zero policy thresholds, zero TEST-CRP-001 references, and zero test-override hooks.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any


def _d(val: Any) -> Decimal | None:
    if val is None:
        return None
    return Decimal(str(val))


def _q4(val: Decimal) -> str:
    return str(val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN))


def _q_plain(val: Decimal) -> str:
    return format(val.normalize(), "f")


def compute_neutral_health_reference(inp: dict[str, Any]) -> dict[str, Any]:
    """Exact Decimal (ROUND_HALF_EVEN) implementation of the 11 derived fields and 21 universal health ratios."""
    include_sub = inp.get("include_subordinated_in_debt", True)
    ic_basis = str(inp.get("interest_cover_basis", "EBIT")).upper()
    wc_vat_adj = bool(inp.get("wc_days_vat_adjust", False))
    vat_rate = _d(inp.get("vatRate", "0.21"))
    assert vat_rate is not None

    rev = _d(inp.get("revenue"))
    cogs = _d(inp.get("cogs"))
    gm = _d(inp.get("grossMargin"))
    staff = _d(inp.get("staffCosts"))
    ebitda_in = _d(inp.get("ebitda"))
    depr = _d(inp.get("depreciation"))
    ebit = _d(inp.get("ebit"))
    fin_inc = _d(inp.get("financialIncome"))
    int_exp = _d(inp.get("interestExpense"))
    oth_fin = _d(inp.get("otherFinancialResult"))
    rbt = _d(inp.get("resultBeforeTax"))
    tax = _d(inp.get("tax"))
    net_res = _d(inp.get("netResult"))

    intang = _d(inp.get("intangibleFixedAssets"))
    inv = _d(inp.get("inventory"))
    tr_rec = _d(inp.get("tradeReceivables"))
    rec = _d(inp.get("receivables"))
    cash = _d(inp.get("cash"))
    tca = _d(inp.get("totalCurrentAssets"))
    ta = _d(inp.get("totalAssets"))

    eq = _d(inp.get("equity"))
    lt_debt = _d(inp.get("longTermDebt"))
    sub_debt = _d(inp.get("subordinatedDebt"))
    sub_to_bank = inp.get("subordinated_to_bank")
    st_bank = _d(inp.get("shortTermBankDebt"))
    cp_lt = _d(inp.get("currentPortionLongTermDebt"))
    cp_lease = _d(inp.get("currentPortionLeaseLiabilities"))
    tr_pay = _d(inp.get("tradePayables"))
    tcl = _d(inp.get("totalCurrentLiabilities"))
    tel = _d(inp.get("totalEquityAndLiabilities"))

    nocf = _d(inp.get("netOperatingCashFlow"))
    capex = _d(inp.get("capitalExpenditure"))
    divs = _d(inp.get("dividends"))
    oth_eq = _d(inp.get("otherEquityMovements"))
    non_rec_sum = _d(inp.get("nonRecurringAdjustmentsSum"))

    p_days = _d(inp.get("periodDays"))
    prior_p_days = _d(inp.get("prior_periodDays"))
    prior_rev = _d(inp.get("prior_revenue"))
    prior_ebitda = _d(inp.get("prior_ebitda"))
    prior_eq = _d(inp.get("prior_equity"))
    prior_inv = _d(inp.get("prior_inventory"))
    prior_tr_rec = _d(inp.get("prior_tradeReceivables"))
    prior_tr_pay = _d(inp.get("prior_tradePayables"))
    prior_owc_in = _d(inp.get("prior_operatingWorkingCapital"))

    if ebitda_in is not None:
        eff_ebitda: Decimal | None = ebitda_in
    elif ebit is not None and depr is not None:
        eff_ebitda = ebit + depr
    else:
        eff_ebitda = None

    # 1. grossDebt
    gd: Decimal | None
    if lt_debt is not None and cp_lt is not None and st_bank is not None:
        gd_val = lt_debt + cp_lt + (cp_lease if cp_lease is not None else Decimal(0)) + st_bank
        if (include_sub is False) and sub_debt is not None:
            gd_val = gd_val - sub_debt
        gd = gd_val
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
        "grossDebt": _q_plain(gd) if gd is not None else None,
        "netDebt": _q_plain(nd) if nd is not None else None,
        "debtService": _q_plain(ds) if ds is not None else None,
        "operatingWorkingCapital": _q_plain(owc) if owc is not None else None,
        "changeInOperatingWorkingCapital": _q_plain(chg_owc) if chg_owc is not None else None,
        "normalisedEbitda": _q_plain(norm_ebitda) if norm_ebitda is not None else None,
        "tangibleNetWorth": _q_plain(tnw) if tnw is not None else None,
        "guaranteeCapital": _q_plain(gc) if gc is not None else None,
        "check_pnl_residual": _q_plain(pnl_res) if pnl_res is not None else None,
        "check_balance_residual": _q_plain(bal_res) if bal_res is not None else None,
        "check_equity_rollforward_residual": _q_plain(eq_res) if eq_res is not None else None,
    }

    ratios: dict[str, dict[str, Any]] = {}

    def r_entry(val: Decimal | None, status: str) -> dict[str, Any]:
        return {"value": _q4(val) if val is not None else None, "status": status}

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
    elif (p_days is not None and prior_p_days is not None and abs(p_days - prior_p_days) > Decimal(5)) or prior_ebitda <= 0:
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
            "value": _q4(ccc_v) if ccc_v is not None else None,
            "status": ccc_s,
            "DSO": {"value": _q4(dso_v) if dso_v is not None else None, "status": dso_s},
            "DIO": {"value": _q4(dio_v) if dio_v is not None else None, "status": dio_s},
            "DPO": {"value": _q4(dpo_v) if dpo_v is not None else None, "status": dpo_s},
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

    # 14. DEBT_TO_EBITDA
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
