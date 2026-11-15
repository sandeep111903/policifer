import logging
from typing import Any, Optional
from src.fin.mapping.assemble import resolve_field_alias

logger = logging.getLogger(__name__)


def normalize_input_fields(values: dict[str, Any]) -> dict[str, Any]:
    """
    Normalizes input field dictionary by resolving deprecated field aliases
    (e.g. totalLiabilities -> totalEquityAndLiabilities) and logging warnings.
    """
    normalized = dict(values)
    if "totalLiabilities" in normalized and normalized["totalLiabilities"] is not None:
        resolved_key, _ = resolve_field_alias("totalLiabilities")
        if resolved_key not in normalized or normalized[resolved_key] is None:
            tl_val = float(normalized["totalLiabilities"])
            ta_val = normalized.get("totalAssets")
            eq_val = normalized.get("equity")
            # If IFRS "Total liabilities" (excluding equity) was supplied and equity + totalLiabilities == totalAssets
            if (
                ta_val is not None
                and eq_val is not None
                and abs(float(ta_val) - tl_val) > 1.0
                and abs(float(ta_val) - (float(eq_val) + tl_val)) <= max(1.0, 0.005 * abs(float(ta_val)))
            ):
                normalized[resolved_key] = float(eq_val) + tl_val
            else:
                normalized[resolved_key] = tl_val
    return normalized


def compute_derived_fields(
    values: dict[str, Any],
    prior_values: Optional[dict[str, Any]] = None,
    context: Optional[dict[str, Any]] = None,
    case_inputs: Optional[dict[str, Any]] = None,
    parameters: Optional[dict[str, Any]] = None,
    attributes: Optional[dict[str, Any]] = None,
    include_subordinated_in_debt: Optional[bool] = None,
    custom_derived_fields: Optional[list[dict[str, Any]]] = None,
) -> tuple[dict[str, Any], dict[str, str], dict[str, list[str]]]:
    """
    Computes all Section 2.5 derived fields from extracted values, context, and case inputs.
    Never defaults a missing required input to 0.
    Returns:
      - enriched_values: dict containing original + derived values
      - provenance: dict mapping field_id -> provenance ('EXTRACTED', 'DERIVED', etc.)
      - missing_by_derived: dict mapping derived_field_id -> list of missing input field_ids
    """
    vals = normalize_input_fields(values)
    prior = normalize_input_fields(prior_values) if prior_values else {}
    ctx = context or {}
    c_in = case_inputs or {}
    params = parameters or {}
    attrs = attributes or {}

    if include_subordinated_in_debt is not None:
        include_sub_in_debt = include_subordinated_in_debt
    else:
        include_sub_in_debt = params.get("include_subordinated_in_debt", True)

    provenance: dict[str, str] = {}
    for k, v in vals.items():
        if v is not None:
            provenance[k] = "EXTRACTED"

    # If caller stored reported netDebt from document extraction, move to netDebt.reported_value
    if "netDebt" in vals and vals.get("netDebt.reported_value") is None and provenance.get("netDebt") == "EXTRACTED":
        # Preserve only as reported_value for C-14 check; netDebt itself is always DERIVED
        vals["netDebt.reported_value"] = vals.pop("netDebt")
        provenance.pop("netDebt", None)

    missing_by_derived: dict[str, list[str]] = {}

    # 0. EBITDA fallback derivation: if ebitda is None, derive from ebit + depreciation
    if vals.get("ebitda") is not None:
        vals.setdefault("ebitda_source", "REPORTED")
    else:
        ebit = vals.get("ebit")
        depr = vals.get("depreciation")
        if ebit is not None and depr is not None:
            vals["ebitda"] = float(ebit) + float(depr)
            vals["ebitda_source"] = "DERIVED"
            provenance["ebitda"] = "DERIVED"
        else:
            missing_ebitda = []
            if ebit is None:
                missing_ebitda.append("ebit")
            if depr is None:
                missing_ebitda.append("depreciation")
            missing_by_derived["ebitda"] = ["ebitda"]

    # 1. grossDebt = longTermDebt + currentPortionLongTermDebt + currentPortionLeaseLiabilities + shortTermBankDebt
    lt_debt = vals.get("longTermDebt")
    cp_lt_debt = vals.get("currentPortionLongTermDebt")
    cp_lease = vals.get("currentPortionLeaseLiabilities")
    st_bank = vals.get("shortTermBankDebt")
    sub_debt = vals.get("subordinatedDebt")

    gross_debt_missing = []
    if lt_debt is None:
        gross_debt_missing.append("longTermDebt")
    if cp_lt_debt is None:
        gross_debt_missing.append("currentPortionLongTermDebt")
    if st_bank is None:
        gross_debt_missing.append("shortTermBankDebt")

    if not gross_debt_missing:
        lease_curr_val = float(cp_lease) if cp_lease is not None else 0.0
        gd = float(lt_debt) + float(cp_lt_debt) + lease_curr_val + float(st_bank)
        if not include_sub_in_debt and sub_debt is not None:
            gd -= float(sub_debt)
        vals["grossDebt"] = gd
        provenance["grossDebt"] = "DERIVED"
    else:
        vals["grossDebt"] = None
        missing_by_derived["grossDebt"] = gross_debt_missing

    # 2. netDebt = grossDebt - cash
    cash = vals.get("cash")
    net_debt_missing = list(gross_debt_missing)
    if cash is None:
        net_debt_missing.append("cash")
    if not net_debt_missing and vals.get("grossDebt") is not None:
        vals["netDebt"] = float(vals["grossDebt"]) - float(cash)
        provenance["netDebt"] = "DERIVED"
    else:
        vals["netDebt"] = None
        missing_by_derived["netDebt"] = net_debt_missing

    # 3. debtService = interestExpense + currentPortionLongTermDebt + currentPortionLeaseLiabilities
    interest = vals.get("interestExpense")
    ds_missing = []
    if interest is None:
        ds_missing.append("interestExpense")
    if cp_lt_debt is None:
        ds_missing.append("currentPortionLongTermDebt")

    if not ds_missing:
        lease_curr_val = float(cp_lease) if cp_lease is not None else 0.0
        vals["debtService"] = float(interest) + float(cp_lt_debt) + lease_curr_val
        provenance["debtService"] = "DERIVED"
    else:
        vals["debtService"] = None
        missing_by_derived["debtService"] = ds_missing

    # 4. operatingWorkingCapital = inventory + tradeReceivables - tradePayables
    inv = vals.get("inventory")
    tr_rec = vals.get("tradeReceivables")
    tr_pay = vals.get("tradePayables")
    owc_missing = []
    if inv is None:
        owc_missing.append("inventory")
    if tr_rec is None:
        owc_missing.append("tradeReceivables")
    if tr_pay is None:
        owc_missing.append("tradePayables")

    if not owc_missing:
        vals["operatingWorkingCapital"] = float(inv) + float(tr_rec) - float(tr_pay)
        provenance["operatingWorkingCapital"] = "DERIVED"
    else:
        vals["operatingWorkingCapital"] = None
        missing_by_derived["operatingWorkingCapital"] = owc_missing

    # 5. changeInOperatingWorkingCapital = operatingWorkingCapital(t) - operatingWorkingCapital(t-1)
    if vals.get("operatingWorkingCapital") is not None and prior:
        p_inv = prior.get("inventory")
        p_tr_rec = prior.get("tradeReceivables")
        p_tr_pay = prior.get("tradePayables")
        p_owc = prior.get("operatingWorkingCapital")
        if p_owc is None and p_inv is not None and p_tr_rec is not None and p_tr_pay is not None:
            p_owc = float(p_inv) + float(p_tr_rec) - float(p_tr_pay)
        if p_owc is not None:
            vals["changeInOperatingWorkingCapital"] = float(vals["operatingWorkingCapital"]) - float(p_owc)
            provenance["changeInOperatingWorkingCapital"] = "DERIVED"
        else:
            vals["changeInOperatingWorkingCapital"] = None
            missing_by_derived["changeInOperatingWorkingCapital"] = ["operatingWorkingCapital(t-1)"]
    else:
        vals["changeInOperatingWorkingCapital"] = None
        missing_by_derived["changeInOperatingWorkingCapital"] = ["operatingWorkingCapital(t-1)"]

    # 6. normalisedEbitda = ebitda + sum(nonRecurringAdjustments)
    adjs = c_in.get("nonRecurringAdjustments") or vals.get("nonRecurringAdjustments")
    if vals.get("ebitda") is not None:
        adj_sum = 0.0
        if isinstance(adjs, list):
            for item in adjs:
                if isinstance(item, dict) and item.get("amount") is not None:
                    sign_mult = -1.0 if item.get("sign") == "-" else 1.0
                    adj_sum += sign_mult * float(item["amount"])
                elif isinstance(item, (int, float)):
                    adj_sum += float(item)
        vals["normalisedEbitda"] = float(vals["ebitda"]) + adj_sum
        provenance["normalisedEbitda"] = "DERIVED"
    else:
        vals["normalisedEbitda"] = None
        missing_by_derived["normalisedEbitda"] = ["ebitda"]

    # 7. tangibleNetWorth = equity - intangibleFixedAssets
    eq = vals.get("equity")
    intang = vals.get("intangibleFixedAssets")
    tnw_missing = []
    if eq is None:
        tnw_missing.append("equity")
    if intang is None:
        tnw_missing.append("intangibleFixedAssets")
    if not tnw_missing:
        vals["tangibleNetWorth"] = float(eq) - float(intang)
        provenance["tangibleNetWorth"] = "DERIVED"
    else:
        vals["tangibleNetWorth"] = None
        missing_by_derived["tangibleNetWorth"] = tnw_missing

    # 8. guaranteeCapital = equity + subordinatedDebt (only where subordinated_to_bank == true)
    sub_to_bank = vals.get("subordinated_to_bank")
    if sub_to_bank is None and isinstance(attrs.get("subordinatedDebt"), dict):
        sub_to_bank = attrs["subordinatedDebt"].get("subordinated_to_bank")
    if sub_to_bank is None and isinstance(c_in.get("subordinated_to_bank"), bool):
        sub_to_bank = c_in["subordinated_to_bank"]
    if eq is None:
        vals["guaranteeCapital"] = None
        missing_by_derived["guaranteeCapital"] = ["equity"]
    else:
        if sub_debt is None or float(sub_debt) == 0.0:
            vals["guaranteeCapital"] = float(eq)
            provenance["guaranteeCapital"] = "DERIVED"
        else:
            if sub_to_bank is True:
                vals["guaranteeCapital"] = float(eq) + float(sub_debt)
                provenance["guaranteeCapital"] = "DERIVED"
            elif sub_to_bank is False:
                vals["guaranteeCapital"] = float(eq)
                provenance["guaranteeCapital"] = "DERIVED"
            else:
                vals["guaranteeCapital"] = None
                missing_by_derived["guaranteeCapital"] = ["subordinated_to_bank"]

    # 9. check_pnl_residual = resultBeforeTax - (ebit + financialIncome - interestExpense + otherFinancialResult)
    rbt = vals.get("resultBeforeTax")
    ebit_v = vals.get("ebit")
    fin_inc = vals.get("financialIncome")
    int_exp = vals.get("interestExpense")
    other_fin = vals.get("otherFinancialResult")
    if rbt is not None and ebit_v is not None and int_exp is not None:
        expected_rbt = float(ebit_v) + float(fin_inc or 0.0) - float(int_exp) + float(other_fin or 0.0)
        vals["check_pnl_residual"] = round(float(rbt) - expected_rbt, 6)
        provenance["check_pnl_residual"] = "DERIVED"
    else:
        vals["check_pnl_residual"] = None

    # 10. check_balance_residual = totalAssets - totalEquityAndLiabilities
    tot_a = vals.get("totalAssets")
    tot_el = vals.get("totalEquityAndLiabilities")
    if tot_a is not None and tot_el is not None:
        vals["check_balance_residual"] = round(float(tot_a) - float(tot_el), 6)
        provenance["check_balance_residual"] = "DERIVED"
    else:
        vals["check_balance_residual"] = None

    # 11. check_equity_rollforward_residual = equity(t) - (equity(t-1) + netResult(t) - dividends(t) + otherEquityMovements(t))
    net_res = vals.get("netResult")
    div_v = vals.get("dividends")
    other_eq = vals.get("otherEquityMovements")
    p_eq = prior.get("equity") if prior else None
    if eq is not None and p_eq is not None and net_res is not None:
        expected_eq = float(p_eq) + float(net_res) - float(div_v or 0.0) + float(other_eq or 0.0)
        vals["check_equity_rollforward_residual"] = round(float(eq) - expected_eq, 6)
        provenance["check_equity_rollforward_residual"] = "DERIVED"
    else:
        vals["check_equity_rollforward_residual"] = None

    # Context derived: periodDays = periodEnd - periodStart + 1
    if ctx.get("periodDays") is not None:
        vals["periodDays"] = float(ctx["periodDays"])
    elif vals.get("periodDays") is None:
        p_start = ctx.get("periodStart") or vals.get("periodStart")
        p_end = ctx.get("periodEnd") or vals.get("periodEnd")
        if p_start and p_end:
            from datetime import date
            try:
                d1 = date.fromisoformat(str(p_start)[:10])
                d2 = date.fromisoformat(str(p_end)[:10])
                vals["periodDays"] = float((d2 - d1).days + 1)
            except Exception:
                vals["periodDays"] = 365.0
        else:
            vals["periodDays"] = 365.0

    # 12. Evaluate custom (or user-defined) DERIVED fields via safe AST formula evaluator
    if custom_derived_fields:
        from src.fin.validation.formula_eval import evaluate_formula

        baseline_derived_ids = {
            "grossDebt",
            "netDebt",
            "debtService",
            "operatingWorkingCapital",
            "changeInOperatingWorkingCapital",
            "normalisedEbitda",
            "tangibleNetWorth",
            "guaranteeCapital",
            "check_pnl_residual",
            "check_balance_residual",
            "check_equity_rollforward_residual",
        }
        to_eval = [
            df
            for df in custom_derived_fields
            if df.get("formula")
            and (not df.get("is_system", False) or df.get("field_id") not in baseline_derived_ids)
        ]
        # Multi-pass evaluation so custom derived fields can depend on one another
        for _pass in range(min(len(to_eval), 3)):
            progressed = False
            for df in to_eval:
                dfid = df["field_id"]
                formula_str = str(df.get("formula") or "").strip()
                if not formula_str:
                    continue
                val_res, miss_list = evaluate_formula(
                    formula_str, current_values=vals, prior_values=prior
                )
                if val_res is not None:
                    if vals.get(dfid) != val_res:
                        progressed = True
                    vals[dfid] = val_res
                    provenance[dfid] = "DERIVED"
                    missing_by_derived.pop(dfid, None)
                else:
                    vals[dfid] = None
                    missing_by_derived[dfid] = miss_list
            if not progressed:
                break

    return vals, provenance, missing_by_derived


class AccountingValidator:
    """
    Implements Section 3 Consistency Checks (C-01 through C-14)
    plus legacy helper methods for backward compatibility.
    Tolerance: abs(residual) <= max(1 * scale_unit, tolerance_pct * max(abs(expected), abs(actual)))
    """

    def __init__(self, tolerance: float = 1.0, tolerance_pct: float = 0.005):
        self.tolerance = tolerance
        self.tolerance_pct = tolerance_pct

    def _compute_tol(self, a: float, b: float) -> float:
        larger = max(abs(float(a)), abs(float(b)))
        return max(float(self.tolerance), float(self.tolerance_pct) * larger)

    def run_all_checks(
        self,
        values: dict[str, Any],
        prior_values: Optional[dict[str, Any]] = None,
        case_inputs: Optional[dict[str, Any]] = None,
        attributes: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
        include_subordinated_in_debt: Optional[bool] = None,
    ) -> dict[str, Any]:
        """
        Executes checks C-01 through C-14 on the given period values.
        Returns:
          {
            "checks": list[dict],
            "failed_check_ids": list[str],
            "flagged_fields": set[str],
            "field_to_failed_checks": dict[str, list[str]],
            "proposals": dict[str, float],
          }
        """
        vals = normalize_input_fields(values)
        prior = normalize_input_fields(prior_values) if prior_values else {}
        c_in = case_inputs or {}

        checks: list[dict[str, Any]] = []
        flagged_fields: set[str] = set()
        field_to_failed_checks: dict[str, list[str]] = {}
        proposals: dict[str, float] = {}

        def record_check(
            check_id: str,
            name: str,
            status: str,
            expected: Optional[float] = None,
            actual: Optional[float] = None,
            residual: Optional[float] = None,
            tol: Optional[float] = None,
            affected: Optional[list[str]] = None,
            flag_on_fail: Optional[list[str]] = None,
            reason: Optional[str] = None,
        ):
            aff = affected or []
            entry = {
                "check_id": check_id,
                "check": name,
                "status": status,
                "expected": expected,
                "actual": actual,
                "diff": abs(residual) if residual is not None else None,
                "residual": residual,
                "tolerance": tol,
                "affected_fields": aff,
            }
            if reason:
                entry["reason"] = reason
            checks.append(entry)

            if status == "FAILED":
                to_flag = flag_on_fail if flag_on_fail is not None else aff
                for f in to_flag:
                    flagged_fields.add(f)
                    field_to_failed_checks.setdefault(f, [])
                    if check_id not in field_to_failed_checks[f]:
                        field_to_failed_checks[f].append(check_id)

        # C-01: Gross margin: grossMargin == revenue - cogs
        rev = vals.get("revenue")
        cogs = vals.get("cogs")
        gm = vals.get("grossMargin")
        if gm is not None and rev is not None and cogs is not None:
            exp = float(rev) - float(cogs)
            res = float(gm) - exp
            tol = self._compute_tol(gm, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            record_check("C-01", "gross_margin", st, exp, float(gm), res, tol, ["grossMargin", "revenue", "cogs"])
        else:
            record_check("C-01", "gross_margin", "SKIPPED", affected=["grossMargin", "revenue", "cogs"], reason="Inputs missing")

        # C-02: EBITDA: ebitda == grossMargin - staffCosts - otherOperatingExpenses (skip if ebitda_source == DERIVED)
        ebitda = vals.get("ebitda")
        staff = vals.get("staffCosts")
        other_op = vals.get("otherOperatingExpenses")
        ebitda_src = vals.get("ebitda_source", "REPORTED")
        if ebitda_src == "DERIVED":
            record_check("C-02", "ebitda_reconciliation", "SKIPPED", affected=["ebitda"], reason="ebitda_source is DERIVED")
        elif ebitda is not None and gm is not None and staff is not None and other_op is not None:
            exp = float(gm) - float(staff) - float(other_op)
            res = float(ebitda) - exp
            tol = self._compute_tol(ebitda, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            record_check("C-02", "ebitda_reconciliation", st, exp, float(ebitda), res, tol, ["ebitda", "grossMargin", "staffCosts", "otherOperatingExpenses"])
        else:
            record_check("C-02", "ebitda_reconciliation", "SKIPPED", affected=["ebitda", "grossMargin", "staffCosts", "otherOperatingExpenses"], reason="Inputs missing")

        # C-03: EBIT: ebit == ebitda - depreciation
        ebit = vals.get("ebit")
        depr = vals.get("depreciation")
        if ebit is not None and ebitda is not None and depr is not None:
            exp = float(ebitda) - float(depr)
            res = float(ebit) - exp
            tol = self._compute_tol(ebit, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            record_check("C-03", "ebit_reconciliation", st, exp, float(ebit), res, tol, ["ebit", "ebitda", "depreciation"])
        else:
            record_check("C-03", "ebit_reconciliation", "SKIPPED", affected=["ebit", "ebitda", "depreciation"], reason="Inputs missing")

        # C-04: Result before tax: check_pnl_residual ≈ 0
        rbt = vals.get("resultBeforeTax")
        fin_inc = vals.get("financialIncome")
        int_exp = vals.get("interestExpense")
        other_fin = vals.get("otherFinancialResult")
        if rbt is not None and ebit is not None and int_exp is not None:
            exp = float(ebit) + float(fin_inc or 0.0) - float(int_exp) + float(other_fin or 0.0)
            res = float(rbt) - exp
            tol = self._compute_tol(rbt, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            if st == "FAILED" and other_fin is None:
                proposals["otherFinancialResult"] = round(res, 4)
            record_check("C-04", "result_before_tax", st, exp, float(rbt), res, tol, ["resultBeforeTax", "ebit", "financialIncome", "interestExpense", "otherFinancialResult"])
        else:
            record_check("C-04", "result_before_tax", "SKIPPED", affected=["resultBeforeTax", "ebit", "interestExpense"], reason="Inputs missing")

        # C-05: Net result: netResult == resultBeforeTax - tax
        net_res = vals.get("netResult")
        tax = vals.get("tax")
        if net_res is not None and rbt is not None and tax is not None:
            exp = float(rbt) - float(tax)
            res = float(net_res) - exp
            tol = self._compute_tol(net_res, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            record_check("C-05", "net_result_reconciliation", st, exp, float(net_res), res, tol, ["netResult", "resultBeforeTax", "tax"])
        else:
            record_check("C-05", "net_result_reconciliation", "SKIPPED", affected=["netResult", "resultBeforeTax", "tax"], reason="Inputs missing")

        # C-06: Receivables split: receivables == tradeReceivables + otherReceivables
        rec = vals.get("receivables")
        tr_rec = vals.get("tradeReceivables")
        oth_rec = vals.get("otherReceivables")
        if rec is not None and (tr_rec is not None or oth_rec is not None):
            exp = float(tr_rec or 0.0) + float(oth_rec or 0.0)
            res = float(rec) - exp
            tol = self._compute_tol(rec, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            record_check("C-06", "receivables_split", st, exp, float(rec), res, tol, ["receivables", "tradeReceivables", "otherReceivables"])
        else:
            record_check("C-06", "receivables_split", "SKIPPED", affected=["receivables", "tradeReceivables", "otherReceivables"], reason="Inputs missing")

        # C-07: Current assets: totalCurrentAssets >= inventory + receivables + cash
        tca = vals.get("totalCurrentAssets")
        inv = vals.get("inventory")
        cash = vals.get("cash")
        eff_rec = float(rec) if rec is not None else (float(tr_rec or 0.0) + float(oth_rec or 0.0) if (tr_rec is not None or oth_rec is not None) else None)
        if tca is not None and (inv is not None or eff_rec is not None or cash is not None):
            min_sum = float(inv or 0.0) + float(eff_rec or 0.0) + float(cash or 0.0)
            res = float(tca) - min_sum
            tol = self._compute_tol(tca, min_sum)
            st = "PASSED" if res >= -tol else "FAILED"
            record_check("C-07", "current_assets_floor", st, min_sum, float(tca), res, tol, ["totalCurrentAssets", "inventory", "receivables", "cash"])
        else:
            record_check("C-07", "current_assets_floor", "SKIPPED", affected=["totalCurrentAssets", "inventory", "receivables", "cash"], reason="Inputs missing")

        # C-08: Total assets: totalAssets == intangibleFixedAssets + tangibleFixedAssets + financialFixedAssets + totalCurrentAssets
        ta = vals.get("totalAssets")
        intang = vals.get("intangibleFixedAssets")
        tang = vals.get("tangibleFixedAssets")
        fin_fa = vals.get("financialFixedAssets")
        if ta is not None and tca is not None and (intang is not None or tang is not None or fin_fa is not None):
            exp = float(intang or 0.0) + float(tang or 0.0) + float(fin_fa or 0.0) + float(tca)
            res = float(ta) - exp
            tol = self._compute_tol(ta, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            record_check("C-08", "total_assets_sum", st, exp, float(ta), res, tol, ["totalAssets", "intangibleFixedAssets", "tangibleFixedAssets", "financialFixedAssets", "totalCurrentAssets"])
        else:
            record_check("C-08", "total_assets_sum", "SKIPPED", affected=["totalAssets", "totalCurrentAssets"], reason="Inputs missing")

        # C-09: Current liabilities: totalCurrentLiabilities == shortTermBankDebt + currentPortionLongTermDebt + currentPortionLeaseLiabilities + tradePayables + otherCurrentLiabilities
        tcl = vals.get("totalCurrentLiabilities")
        st_bank = vals.get("shortTermBankDebt")
        cp_lt = vals.get("currentPortionLongTermDebt")
        cp_lease = vals.get("currentPortionLeaseLiabilities")
        tr_pay = vals.get("tradePayables")
        oth_cl = vals.get("otherCurrentLiabilities")
        if tcl is not None and (st_bank is not None or oth_cl is not None):
            exp = float(st_bank or 0.0) + float(cp_lt or 0.0) + float(cp_lease or 0.0) + float(tr_pay or 0.0) + float(oth_cl or 0.0)
            res = float(tcl) - exp
            tol = self._compute_tol(tcl, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            record_check(
                "C-09",
                "current_liabilities_sum",
                st,
                exp,
                float(tcl),
                res,
                tol,
                ["totalCurrentLiabilities", "shortTermBankDebt", "currentPortionLongTermDebt", "currentPortionLeaseLiabilities", "tradePayables", "otherCurrentLiabilities"],
                flag_on_fail=["shortTermBankDebt", "grossDebt", "netDebt", "totalCurrentLiabilities"],
            )
        else:
            record_check("C-09", "current_liabilities_sum", "SKIPPED", affected=["totalCurrentLiabilities"], reason="Inputs missing")

        # C-10: Balance: totalAssets == totalEquityAndLiabilities and totalEquityAndLiabilities == equity + provisions + longTermDebt + otherNonCurrentLiabilities + totalCurrentLiabilities
        tel = vals.get("totalEquityAndLiabilities")
        eq = vals.get("equity")
        prov = vals.get("provisions")
        lt_debt = vals.get("longTermDebt")
        oth_ncl = vals.get("otherNonCurrentLiabilities")
        if ta is not None and (tel is not None or (eq is not None and lt_debt is not None and tcl is not None)):
            if tel is not None:
                res1 = float(ta) - float(tel)
                tol1 = self._compute_tol(ta, tel)
                ok1 = abs(res1) <= tol1
            else:
                res1 = 0.0
                tol1 = self._compute_tol(ta, ta)
                ok1 = True

            if eq is not None and lt_debt is not None and tcl is not None:
                passiva_sum = float(eq) + float(prov or 0.0) + float(lt_debt) + float(oth_ncl or 0.0) + float(tcl)
                target_total = float(tel) if tel is not None else float(ta)
                res2 = target_total - passiva_sum
                tol2 = self._compute_tol(target_total, passiva_sum)
                if oth_ncl is None and ok1 and res2 > tol2:
                    proposals["otherNonCurrentLiabilities"] = round(res2, 4)
                    ok2 = True
                else:
                    ok2 = abs(res2) <= tol2
            else:
                res2 = 0.0
                tol2 = tol1
                ok2 = tel is not None

            st = "PASSED" if (ok1 and ok2) else "FAILED"
            final_res = res1 if not ok1 else res2
            final_exp = float(tel) if (not ok1 and tel is not None) else (passiva_sum if (eq is not None and lt_debt is not None and tcl is not None) else float(ta))
            record_check(
                "C-10",
                "balance_sheet_equation",
                st,
                final_exp,
                float(ta),
                final_res,
                max(tol1, tol2),
                ["totalAssets", "totalEquityAndLiabilities", "equity", "provisions", "longTermDebt", "otherNonCurrentLiabilities", "totalCurrentLiabilities"],
            )
        else:
            record_check("C-10", "balance_sheet_equation", "SKIPPED", affected=["totalAssets", "totalEquityAndLiabilities"], reason="Inputs missing")

        # C-11: Equity roll-forward: equity(t) - (equity(t-1) + netResult(t) - dividends(t) + otherEquityMovements(t)) ≈ 0
        p_eq = prior.get("equity") if prior else None
        div_v = vals.get("dividends")
        oth_eq = vals.get("otherEquityMovements")
        if eq is not None and p_eq is not None and net_res is not None:
            exp = float(p_eq) + float(net_res) - float(div_v or 0.0) + float(oth_eq or 0.0)
            res = float(eq) - exp
            tol = self._compute_tol(eq, exp)
            st = "PASSED" if abs(res) <= tol else "FAILED"
            record_check("C-11", "equity_rollforward", st, exp, float(eq), res, tol, ["dividends", "otherEquityMovements"])
        else:
            record_check("C-11", "equity_rollforward", "SKIPPED", affected=["dividends", "otherEquityMovements"], reason="Prior period equity missing")

        # C-12: Sub-fields within totals: subordinatedDebt + leaseLiabilitiesNonCurrent <= longTermDebt
        sub_d = vals.get("subordinatedDebt")
        lease_nc = vals.get("leaseLiabilitiesNonCurrent")
        if lt_debt is not None and (sub_d is not None or lease_nc is not None):
            sub_sum = float(sub_d or 0.0) + float(lease_nc or 0.0)
            res = float(lt_debt) - sub_sum
            tol = self._compute_tol(lt_debt, sub_sum)
            st = "PASSED" if res >= -tol else "FAILED"
            record_check("C-12", "debt_subfields_within_total", st, float(lt_debt), sub_sum, res, tol, ["subordinatedDebt", "leaseLiabilitiesNonCurrent", "longTermDebt"])
        else:
            record_check("C-12", "debt_subfields_within_total", "SKIPPED", affected=["subordinatedDebt", "leaseLiabilitiesNonCurrent", "longTermDebt"], reason="Sub-fields not present")

        # C-13: Factoring reconciliation (Warning only)
        fact_adv = c_in.get("factoringAdvanceOutstanding")
        if fact_adv is None:
            fact_adv = vals.get("factoringAdvanceOutstanding")
        facilities = c_in.get("facilities") or vals.get("facilities") or []
        has_recourse_factoring = any(
            isinstance(f, dict) and f.get("product_type") == "FACTORING" and f.get("recourse", True) is True
            for f in facilities
        ) or (fact_adv is not None and not facilities)
        if fact_adv is not None and st_bank is not None and has_recourse_factoring:
            res = float(st_bank) - float(fact_adv)
            tol = self._compute_tol(st_bank, fact_adv)
            st = "PASSED" if res >= -tol else "WARNING"
            record_check("C-13", "factoring_reconciliation", st, float(fact_adv), float(st_bank), res, tol, ["shortTermBankDebt", "factoringAdvanceOutstanding"], flag_on_fail=[])
        else:
            record_check("C-13", "factoring_reconciliation", "SKIPPED", affected=["shortTermBankDebt", "factoringAdvanceOutstanding"], reason="No recourse factoring advance")

        # C-14: Reported net debt comparison (Warning only)
        rep_nd = vals.get("netDebt.reported_value")
        der_nd = vals.get("netDebt")
        if rep_nd is not None and der_nd is not None:
            res = float(der_nd) - float(rep_nd)
            tol = self._compute_tol(der_nd, rep_nd)
            st = "PASSED" if abs(res) <= tol else "WARNING"
            record_check("C-14", "reported_net_debt_comparison", st, float(der_nd), float(rep_nd), res, tol, ["netDebt"], flag_on_fail=[])
        else:
            record_check("C-14", "reported_net_debt_comparison", "SKIPPED", affected=["netDebt"], reason="No reported netDebt")

        failed_ids = [c["check_id"] for c in checks if c["status"] == "FAILED"]
        return {
            "checks": checks,
            "failed_check_ids": failed_ids,
            "flagged_fields": flagged_fields,
            "field_to_failed_checks": field_to_failed_checks,
            "proposals": proposals,
        }

    # Legacy methods preserved for existing callers / unit tests
    def validate_balance_sheet(self, values: dict[str, float]) -> dict[str, Any]:
        vals = normalize_input_fields(values)
        assets = vals.get("totalAssets")
        liabilities = vals.get("totalEquityAndLiabilities")
        equity = vals.get("equity")
        provisions = vals.get("provisions", 0.0)
        lt_debt = vals.get("longTermDebt", 0.0)
        curr_liab = vals.get("totalCurrentLiabilities", 0.0)

        if assets is None:
            return {"check": "balance", "status": "SKIPPED", "reason": "totalAssets missing"}

        if liabilities is not None and abs(assets - liabilities) <= self.tolerance:
            return {
                "check": "balance_direct",
                "status": "PASSED",
                "expected": assets,
                "actual": liabilities,
                "diff": abs(assets - liabilities),
                "tolerance": self.tolerance,
                "affected_fields": ["totalAssets", "totalEquityAndLiabilities"],
            }

        if equity is not None and liabilities is not None and abs(assets - (equity + liabilities)) <= self.tolerance:
            return {
                "check": "balance_equity_plus_liabilities",
                "status": "PASSED",
                "expected": assets,
                "actual": equity + liabilities,
                "diff": abs(assets - (equity + liabilities)),
                "tolerance": self.tolerance,
                "affected_fields": ["totalAssets", "equity", "totalEquityAndLiabilities"],
            }

        if equity is not None:
            calc_passiva = equity + (provisions or 0.0) + (lt_debt or 0.0) + (curr_liab or 0.0)
            diff = abs(assets - calc_passiva)
            passed = diff <= (self.tolerance * 5)
            return {
                "check": "balance_sum",
                "status": "PASSED" if passed else "FAILED",
                "expected": assets,
                "actual": calc_passiva,
                "diff": diff,
                "tolerance": self.tolerance * 5,
                "affected_fields": ["totalAssets", "equity", "provisions", "longTermDebt", "totalCurrentLiabilities"],
            }

        if liabilities is not None:
            return {
                "check": "balance_direct",
                "status": "FAILED",
                "expected": assets,
                "actual": liabilities,
                "diff": abs(assets - liabilities),
                "tolerance": self.tolerance,
                "affected_fields": ["totalAssets", "totalEquityAndLiabilities"],
            }

        return {"check": "balance", "status": "SKIPPED", "reason": "Neither totalEquityAndLiabilities nor equity available"}

    def validate_pnl_chain(self, values: dict[str, float]) -> list[dict[str, Any]]:
        results = []
        rev = values.get("revenue")
        cogs = values.get("cogs")
        gm = values.get("grossMargin")
        if rev is not None and cogs is not None and gm is not None:
            diff = abs((rev - cogs) - gm)
            results.append({
                "check": "gross_margin",
                "status": "PASSED" if diff <= self.tolerance else "FAILED",
                "expected": rev - cogs,
                "actual": gm,
                "diff": diff,
                "affected_fields": ["revenue", "cogs", "grossMargin"],
            })

        ebitda = values.get("ebitda")
        depr = values.get("depreciation")
        ebit = values.get("ebit")
        if ebitda is not None and depr is not None and ebit is not None:
            diff = abs((ebitda - depr) - ebit)
            results.append({
                "check": "ebit_reconciliation",
                "status": "PASSED" if diff <= self.tolerance else "FAILED",
                "expected": ebitda - depr,
                "actual": ebit,
                "diff": diff,
                "affected_fields": ["ebitda", "depreciation", "ebit"],
            })

        rbt = values.get("resultBeforeTax")
        tax = values.get("tax")
        net = values.get("netResult")
        if rbt is not None and tax is not None and net is not None:
            diff = abs((rbt - tax) - net)
            results.append({
                "check": "net_result_reconciliation",
                "status": "PASSED" if diff <= self.tolerance else "FAILED",
                "expected": rbt - tax,
                "actual": net,
                "diff": diff,
                "affected_fields": ["resultBeforeTax", "tax", "netResult"],
            })

        return results
