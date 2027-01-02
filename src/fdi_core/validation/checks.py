"""Locked double-entry accounting integrity checks (C-01 through C-14).

Immutable pure-Decimal accounting identities inherited from legacy v1 checks
(`src/fin/validation/checks.py`), hardened for Standalone FDI (`fdi_core`) with:
- Exact `decimal.Decimal` arithmetic (zero float drift)
- Deterministic severity tiers (`TIER1_BLOCKER`, `TIER2_WARNING`, `TIER3_INFO`)
- Explicit `PASSED` / `FAILED` / `WARNING` / `SKIPPED` statuses
- Zero silent defaulting of required inputs to 0
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any, Literal

SeverityTier = Literal["TIER1_BLOCKER", "TIER2_WARNING", "TIER3_INFO"]
CheckStatus = Literal["PASSED", "FAILED", "WARNING", "SKIPPED"]

CHECK_SEVERITY: MappingProxyType[str, SeverityTier] = MappingProxyType({
    # Tier 1 Blockers: hard double-entry / statement identities requiring peer-FS 4-eyes waiver
    "C-01": "TIER1_BLOCKER",
    "C-03": "TIER1_BLOCKER",
    "C-04": "TIER1_BLOCKER",
    "C-05": "TIER1_BLOCKER",
    "C-08": "TIER1_BLOCKER",
    "C-10": "TIER1_BLOCKER",
    "C-12": "TIER1_BLOCKER",
    # Tier 2 Warnings: sub-line reconciliations, equity roll-forward & external cross-checks (Product Plan §3G)
    "C-02": "TIER2_WARNING",
    "C-06": "TIER2_WARNING",
    "C-07": "TIER2_WARNING",
    "C-09": "TIER2_WARNING",
    "C-11": "TIER2_WARNING",
    "C-13": "TIER2_WARNING",
    "C-14": "TIER2_WARNING",
})

ZERO = Decimal(0)


def _to_dec(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _fmt(val: Decimal | None) -> str | None:
    if val is None:
        return None
    q = val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
    norm = q.normalize()
    return format(norm, "f")


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    name: str
    severity: SeverityTier
    status: CheckStatus
    expected: str | None = None
    actual: str | None = None
    residual: str | None = None
    abs_diff: str | None = None
    tolerance: str | None = None
    affected_fields: tuple[str, ...] = ()
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "check_id": self.check_id,
            "check": self.name,
            "severity": self.severity,
            "status": self.status,
            "expected": self.expected,
            "actual": self.actual,
            "residual": self.residual,
            "diff": self.abs_diff,
            "tolerance": self.tolerance,
            "affected_fields": list(self.affected_fields),
        }
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass
class CheckReport:
    checks: list[CheckResult] = field(default_factory=list)
    tier1_blockers: list[str] = field(default_factory=list)
    tier2_warnings: list[str] = field(default_factory=list)
    tier3_infos: list[str] = field(default_factory=list)
    failed_check_ids: list[str] = field(default_factory=list)
    flagged_fields: set[str] = field(default_factory=set)
    field_to_failed_checks: dict[str, list[str]] = field(default_factory=dict)
    proposals: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checks": [c.to_dict() for c in self.checks],
            "tier1_blockers": list(self.tier1_blockers),
            "tier2_warnings": list(self.tier2_warnings),
            "tier3_infos": list(self.tier3_infos),
            "failed_check_ids": list(self.failed_check_ids),
            "flagged_fields": sorted(self.flagged_fields),
            "field_to_failed_checks": {k: list(v) for k, v in self.field_to_failed_checks.items()},
            "proposals": dict(self.proposals),
        }


def normalize_input_fields(values: dict[str, Any]) -> dict[str, Any]:
    """Resolve deprecated `totalLiabilities` alias to `totalEquityAndLiabilities`."""
    normalized = dict(values)
    if (
        "totalLiabilities" in normalized
        and normalized["totalLiabilities"] is not None
        and normalized.get("totalEquityAndLiabilities") is None
    ):
        tl = _to_dec(normalized["totalLiabilities"])
        ta = _to_dec(normalized.get("totalAssets"))
        eq = _to_dec(normalized.get("equity"))
        if tl is not None:
            if (
                ta is not None
                and eq is not None
                and abs(ta - tl) > Decimal(1)
                and abs(ta - (eq + tl)) <= max(Decimal(1), Decimal("0.005") * abs(ta))
            ):
                normalized["totalEquityAndLiabilities"] = eq + tl
            else:
                normalized["totalEquityAndLiabilities"] = tl
    return normalized


class LockedAccountingValidator:
    """Locked pure-Decimal double-entry validator for C-01 through C-14.

    Tolerance rule: `abs(residual) <= max(tolerance, tolerance_pct * max(abs(expected), abs(actual)))`.
    """

    def __init__(
        self,
        *,
        tolerance: Decimal | str | int = Decimal(1),
        tolerance_pct: Decimal | str = Decimal("0.005"),
    ) -> None:
        self.tolerance = Decimal(str(tolerance))
        self.tolerance_pct = Decimal(str(tolerance_pct))

    def _tol(self, a: Decimal, b: Decimal) -> Decimal:
        larger = max(abs(a), abs(b))
        return max(self.tolerance, self.tolerance_pct * larger)

    def run_all_checks(
        self,
        values: dict[str, Any],
        *,
        prior_values: dict[str, Any] | None = None,
        case_inputs: dict[str, Any] | None = None,
        derived_values: dict[str, Any] | None = None,
    ) -> CheckReport:
        vals = normalize_input_fields(values)
        prior = normalize_input_fields(prior_values) if prior_values else {}
        c_in = case_inputs or {}
        der = derived_values or {}
        report = CheckReport()

        def g(k: str) -> Decimal | None:
            return _to_dec(vals.get(k))

        def record(
            check_id: str,
            name: str,
            status: CheckStatus,
            *,
            expected: Decimal | None = None,
            actual: Decimal | None = None,
            residual: Decimal | None = None,
            tol: Decimal | None = None,
            affected: list[str] | None = None,
            flag_on_fail: list[str] | None = None,
            reason: str | None = None,
        ) -> None:
            sev = CHECK_SEVERITY[check_id]
            aff = tuple(affected or [])
            res_obj = CheckResult(
                check_id=check_id,
                name=name,
                severity=sev,
                status=status,
                expected=_fmt(expected),
                actual=_fmt(actual),
                residual=_fmt(residual),
                abs_diff=_fmt(abs(residual)) if residual is not None else None,
                tolerance=_fmt(tol),
                affected_fields=aff,
                reason=reason,
            )
            report.checks.append(res_obj)

            if status == "FAILED":
                report.failed_check_ids.append(check_id)
                if sev == "TIER1_BLOCKER":
                    report.tier1_blockers.append(check_id)
                elif sev == "TIER2_WARNING":
                    report.tier2_warnings.append(check_id)
                to_flag = flag_on_fail if flag_on_fail is not None else list(aff)
                for f in to_flag:
                    report.flagged_fields.add(f)
                    report.field_to_failed_checks.setdefault(f, [])
                    if check_id not in report.field_to_failed_checks[f]:
                        report.field_to_failed_checks[f].append(check_id)
            elif status == "WARNING":
                if sev == "TIER3_INFO":
                    report.tier3_infos.append(check_id)
                else:
                    report.tier2_warnings.append(check_id)

        # C-01: Gross margin: grossMargin == revenue - cogs
        rev, cogs, gm = g("revenue"), g("cogs"), g("grossMargin")
        if gm is not None and rev is not None and cogs is not None:
            exp = rev - cogs
            res = gm - exp
            tol = self._tol(gm, exp)
            record(
                "C-01", "gross_margin", "PASSED" if abs(res) <= tol else "FAILED",
                expected=exp, actual=gm, residual=res, tol=tol,
                affected=["grossMargin", "revenue", "cogs"],
            )
        else:
            record("C-01", "gross_margin", "SKIPPED", affected=["grossMargin", "revenue", "cogs"], reason="Inputs missing")

        # C-02: EBITDA: ebitda == grossMargin - staffCosts - otherOperatingExpenses (skip if DERIVED)
        ebitda = g("ebitda")
        staff = g("staffCosts")
        other_op = g("otherOperatingExpenses")
        ebitda_src = str(vals.get("ebitda_source", "REPORTED")).upper()
        if ebitda_src == "DERIVED":
            record("C-02", "ebitda_reconciliation", "SKIPPED", affected=["ebitda"], reason="ebitda_source is DERIVED")
        elif ebitda is not None and gm is not None and staff is not None and other_op is not None:
            exp = gm - staff - other_op
            res = ebitda - exp
            tol = self._tol(ebitda, exp)
            record(
                "C-02", "ebitda_reconciliation", "PASSED" if abs(res) <= tol else "FAILED",
                expected=exp, actual=ebitda, residual=res, tol=tol,
                affected=["ebitda", "grossMargin", "staffCosts", "otherOperatingExpenses"],
            )
        else:
            record(
                "C-02", "ebitda_reconciliation", "SKIPPED",
                affected=["ebitda", "grossMargin", "staffCosts", "otherOperatingExpenses"],
                reason="Inputs missing",
            )

        # C-03: EBIT: ebit == ebitda - depreciation
        ebit, depr = g("ebit"), g("depreciation")
        if ebit is not None and ebitda is not None and depr is not None:
            exp = ebitda - depr
            res = ebit - exp
            tol = self._tol(ebit, exp)
            record(
                "C-03", "ebit_reconciliation", "PASSED" if abs(res) <= tol else "FAILED",
                expected=exp, actual=ebit, residual=res, tol=tol,
                affected=["ebit", "ebitda", "depreciation"],
            )
        else:
            record("C-03", "ebit_reconciliation", "SKIPPED", affected=["ebit", "ebitda", "depreciation"], reason="Inputs missing")

        # C-04: Result before tax: resultBeforeTax == ebit + financialIncome - interestExpense + otherFinancialResult
        rbt, fin_inc, int_exp, other_fin = g("resultBeforeTax"), g("financialIncome"), g("interestExpense"), g("otherFinancialResult")
        if rbt is not None and ebit is not None and int_exp is not None:
            exp = ebit + (fin_inc or ZERO) - int_exp + (other_fin or ZERO)
            res = rbt - exp
            tol = self._tol(rbt, exp)
            st: CheckStatus = "PASSED" if abs(res) <= tol else "FAILED"
            if st == "FAILED" and other_fin is None:
                prop = _fmt(res)
                if prop is not None:
                    report.proposals["otherFinancialResult"] = prop
            record(
                "C-04", "result_before_tax", st,
                expected=exp, actual=rbt, residual=res, tol=tol,
                affected=["resultBeforeTax", "ebit", "financialIncome", "interestExpense", "otherFinancialResult"],
            )
        else:
            record("C-04", "result_before_tax", "SKIPPED", affected=["resultBeforeTax", "ebit", "interestExpense"], reason="Inputs missing")

        # C-05: Net result: netResult == resultBeforeTax - tax
        net_res, tax = g("netResult"), g("tax")
        if net_res is not None and rbt is not None and tax is not None:
            exp = rbt - tax
            res = net_res - exp
            tol = self._tol(net_res, exp)
            record(
                "C-05", "net_result_reconciliation", "PASSED" if abs(res) <= tol else "FAILED",
                expected=exp, actual=net_res, residual=res, tol=tol,
                affected=["netResult", "resultBeforeTax", "tax"],
            )
        else:
            record("C-05", "net_result_reconciliation", "SKIPPED", affected=["netResult", "resultBeforeTax", "tax"], reason="Inputs missing")

        # C-06: Receivables split: receivables == tradeReceivables + otherReceivables
        rec, tr_rec, oth_rec = g("receivables"), g("tradeReceivables"), g("otherReceivables")
        if rec is not None and (tr_rec is not None or oth_rec is not None):
            exp = (tr_rec or ZERO) + (oth_rec or ZERO)
            res = rec - exp
            tol = self._tol(rec, exp)
            record(
                "C-06", "receivables_split", "PASSED" if abs(res) <= tol else "FAILED",
                expected=exp, actual=rec, residual=res, tol=tol,
                affected=["receivables", "tradeReceivables", "otherReceivables"],
            )
        else:
            record("C-06", "receivables_split", "SKIPPED", affected=["receivables", "tradeReceivables", "otherReceivables"], reason="Inputs missing")

        # C-07: Current assets floor: totalCurrentAssets >= inventory + receivables + cash
        tca, inv, cash = g("totalCurrentAssets"), g("inventory"), g("cash")
        eff_rec = rec if rec is not None else (((tr_rec or ZERO) + (oth_rec or ZERO)) if (tr_rec is not None or oth_rec is not None) else None)
        if tca is not None and (inv is not None or eff_rec is not None or cash is not None):
            min_sum = (inv or ZERO) + (eff_rec or ZERO) + (cash or ZERO)
            res = tca - min_sum
            tol = self._tol(tca, min_sum)
            record(
                "C-07", "current_assets_floor", "PASSED" if res >= -tol else "FAILED",
                expected=min_sum, actual=tca, residual=res, tol=tol,
                affected=["totalCurrentAssets", "inventory", "receivables", "cash"],
            )
        else:
            record("C-07", "current_assets_floor", "SKIPPED", affected=["totalCurrentAssets", "inventory", "receivables", "cash"], reason="Inputs missing")

        # C-08: Total assets sum: totalAssets == intangible + tangible + financialFixed + totalCurrentAssets
        ta, intang, tang, fin_fa = g("totalAssets"), g("intangibleFixedAssets"), g("tangibleFixedAssets"), g("financialFixedAssets")
        if ta is not None and tca is not None and (intang is not None or tang is not None or fin_fa is not None):
            exp = (intang or ZERO) + (tang or ZERO) + (fin_fa or ZERO) + tca
            res = ta - exp
            tol = self._tol(ta, exp)
            record(
                "C-08", "total_assets_sum", "PASSED" if abs(res) <= tol else "FAILED",
                expected=exp, actual=ta, residual=res, tol=tol,
                affected=["totalAssets", "intangibleFixedAssets", "tangibleFixedAssets", "financialFixedAssets", "totalCurrentAssets"],
            )
        else:
            record("C-08", "total_assets_sum", "SKIPPED", affected=["totalAssets", "totalCurrentAssets"], reason="Inputs missing")

        # C-09: Current liabilities sum
        tcl = g("totalCurrentLiabilities")
        st_bank = g("shortTermBankDebt")
        cp_lt = g("currentPortionLongTermDebt")
        cp_lease = g("currentPortionLeaseLiabilities")
        tr_pay = g("tradePayables")
        oth_cl = g("otherCurrentLiabilities")
        if tcl is not None and (st_bank is not None or oth_cl is not None):
            exp = (st_bank or ZERO) + (cp_lt or ZERO) + (cp_lease or ZERO) + (tr_pay or ZERO) + (oth_cl or ZERO)
            res = tcl - exp
            tol = self._tol(tcl, exp)
            record(
                "C-09", "current_liabilities_sum", "PASSED" if abs(res) <= tol else "FAILED",
                expected=exp, actual=tcl, residual=res, tol=tol,
                affected=["totalCurrentLiabilities", "shortTermBankDebt", "currentPortionLongTermDebt", "currentPortionLeaseLiabilities", "tradePayables", "otherCurrentLiabilities"],
                flag_on_fail=["shortTermBankDebt", "grossDebt", "netDebt", "totalCurrentLiabilities"],
            )
        else:
            record("C-09", "current_liabilities_sum", "SKIPPED", affected=["totalCurrentLiabilities"], reason="Inputs missing")

        # C-10: Balance sheet equation
        tel, eq, prov, lt_debt, oth_ncl = (
            g("totalEquityAndLiabilities"), g("equity"), g("provisions"), g("longTermDebt"), g("otherNonCurrentLiabilities")
        )
        if ta is not None and (tel is not None or (eq is not None and lt_debt is not None and tcl is not None)):
            if tel is not None:
                res1 = ta - tel
                tol1 = self._tol(ta, tel)
                ok1 = abs(res1) <= tol1
            else:
                res1 = ZERO
                tol1 = self._tol(ta, ta)
                ok1 = True

            passiva_sum: Decimal | None = None
            if eq is not None and lt_debt is not None and tcl is not None:
                passiva_sum = eq + (prov or ZERO) + lt_debt + (oth_ncl or ZERO) + tcl
                target_total = tel if tel is not None else ta
                res2 = target_total - passiva_sum
                tol2 = self._tol(target_total, passiva_sum)
                if oth_ncl is None and ok1 and res2 > tol2:
                    prop = _fmt(res2)
                    if prop is not None:
                        report.proposals["otherNonCurrentLiabilities"] = prop
                    ok2 = True
                else:
                    ok2 = abs(res2) <= tol2
            else:
                res2 = ZERO
                tol2 = tol1
                ok2 = tel is not None

            final_res = res1 if not ok1 else res2
            final_exp = tel if (not ok1 and tel is not None) else (passiva_sum if passiva_sum is not None else ta)
            record(
                "C-10", "balance_sheet_equation", "PASSED" if (ok1 and ok2) else "FAILED",
                expected=final_exp, actual=ta, residual=final_res, tol=max(tol1, tol2),
                affected=["totalAssets", "totalEquityAndLiabilities", "equity", "provisions", "longTermDebt", "otherNonCurrentLiabilities", "totalCurrentLiabilities"],
            )
        else:
            record("C-10", "balance_sheet_equation", "SKIPPED", affected=["totalAssets", "totalEquityAndLiabilities"], reason="Inputs missing")

        # C-11: Equity roll-forward
        p_eq = _to_dec(prior.get("equity"))
        div_v, oth_eq = g("dividends"), g("otherEquityMovements")
        if eq is not None and p_eq is not None and net_res is not None:
            exp = p_eq + net_res - (div_v or ZERO) + (oth_eq or ZERO)
            res = eq - exp
            tol = self._tol(eq, exp)
            record(
                "C-11", "equity_rollforward", "PASSED" if abs(res) <= tol else "FAILED",
                expected=exp, actual=eq, residual=res, tol=tol,
                affected=["dividends", "otherEquityMovements"],
            )
        else:
            record("C-11", "equity_rollforward", "SKIPPED", affected=["dividends", "otherEquityMovements"], reason="Prior period equity missing")

        # C-12: Sub-fields within long-term debt total
        sub_d, lease_nc = g("subordinatedDebt"), g("leaseLiabilitiesNonCurrent")
        if lt_debt is not None and (sub_d is not None or lease_nc is not None):
            sub_sum = (sub_d or ZERO) + (lease_nc or ZERO)
            res = lt_debt - sub_sum
            tol = self._tol(lt_debt, sub_sum)
            record(
                "C-12", "debt_subfields_within_total", "PASSED" if res >= -tol else "FAILED",
                expected=lt_debt, actual=sub_sum, residual=res, tol=tol,
                affected=["subordinatedDebt", "leaseLiabilitiesNonCurrent", "longTermDebt"],
            )
        else:
            record("C-12", "debt_subfields_within_total", "SKIPPED", affected=["subordinatedDebt", "leaseLiabilitiesNonCurrent", "longTermDebt"], reason="Sub-fields not present")

        # C-13: Factoring reconciliation (TIER3_INFO warning only)
        fact_adv = _to_dec(c_in.get("factoringAdvanceOutstanding")) or g("factoringAdvanceOutstanding")
        facilities = c_in.get("facilities") or vals.get("facilities") or []
        has_recourse_factoring = any(
            isinstance(f, dict) and str(f.get("product_type", "")).upper() == "FACTORING" and f.get("recourse", True) is True
            for f in facilities
        ) or (fact_adv is not None and not facilities)
        if fact_adv is not None and st_bank is not None and has_recourse_factoring:
            res = st_bank - fact_adv
            tol = self._tol(st_bank, fact_adv)
            record(
                "C-13", "factoring_reconciliation", "PASSED" if res >= -tol else "WARNING",
                expected=fact_adv, actual=st_bank, residual=res, tol=tol,
                affected=["shortTermBankDebt", "factoringAdvanceOutstanding"],
                flag_on_fail=[],
            )
        else:
            record("C-13", "factoring_reconciliation", "SKIPPED", affected=["shortTermBankDebt", "factoringAdvanceOutstanding"], reason="No recourse factoring advance")

        # C-14: Reported net debt comparison (TIER3_INFO warning only)
        rep_nd = _to_dec(vals.get("netDebt.reported_value"))
        der_nd = _to_dec(der.get("netDebt")) or g("netDebt")
        if rep_nd is not None and der_nd is not None:
            res = der_nd - rep_nd
            tol = self._tol(der_nd, rep_nd)
            record(
                "C-14", "reported_net_debt_comparison", "PASSED" if abs(res) <= tol else "WARNING",
                expected=der_nd, actual=rep_nd, residual=res, tol=tol,
                affected=["netDebt"],
                flag_on_fail=[],
            )
        else:
            record("C-14", "reported_net_debt_comparison", "SKIPPED", affected=["netDebt"], reason="No reported netDebt")

        return report
