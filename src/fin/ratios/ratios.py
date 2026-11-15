from datetime import date, datetime
import logging
from pathlib import Path
from typing import Any, Optional
import yaml

from src.fin.validation.checks import AccountingValidator, compute_derived_fields

logger = logging.getLogger(__name__)

STATUS_PRIORITY: list[str] = [
    "MISSING_INPUTS",
    "INPUT_CHECK_FAILED",
    "DIVISION_BY_ZERO",
    "NOT_APPLICABLE",
    "NEGATIVE_OR_ZERO_EBITDA",
    "NET_CASH",
    "NEGATIVE_EQUITY",
    "NEGATIVE_EBIT",
    "NEGATIVE_NUMERATOR",
    "POLICY_UNDEFINED",
    "PARTIAL",
    "OK",
]

DERIVED_DEPENDENCIES: dict[str, list[str]] = {
    "grossDebt": [
        "longTermDebt",
        "shortTermBankDebt",
        "currentPortionLongTermDebt",
        "leaseLiabilitiesNonCurrent",
        "currentPortionLeaseLiabilities",
    ],
    "netDebt": [
        "grossDebt",
        "longTermDebt",
        "shortTermBankDebt",
        "currentPortionLongTermDebt",
        "leaseLiabilitiesNonCurrent",
        "currentPortionLeaseLiabilities",
        "cash",
    ],
    "debtService": [
        "interestExpense",
        "currentPortionLongTermDebt",
        "currentPortionLeaseLiabilities",
    ],
    "tangibleNetWorth": ["equity", "intangibleFixedAssets"],
    "guaranteeCapital": ["equity", "subordinatedDebt"],
    "operatingWorkingCapital": ["tradeReceivables", "inventory", "tradePayables"],
}


def _parse_iso_date(val: Any) -> Optional[date]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _months_between(start_dt: date, end_dt: date) -> float:
    days = (end_dt - start_dt).days
    return round(days / 30.4375, 2)


class RatioCalculator:
    """
    HyperCred v2 Configurable & Versioned Ratio Engine.
    Loads ratio definitions, parameters, thresholds, and aliases from config/fin/ratio_registry.yaml.
    Never returns pass/fail verdicts and never defaults missing inputs to 0.
    """

    def __init__(
        self,
        registry_path: Optional[str | Path] = None,
        registry_version: Optional[str] = None,
    ) -> None:
        base_dir = Path(__file__).resolve().parents[3] / "config" / "fin"
        if registry_path is not None:
            path = Path(registry_path)
        elif registry_version == "2026-10-01.0" or registry_version == "v1":
            path = base_dir / "ratio_registry_v1.yaml"
        else:
            path = base_dir / "ratio_registry.yaml"

        with open(path, "r", encoding="utf-8") as f:
            self.registry: dict[str, Any] = yaml.safe_load(f)

        self.policy_id: str = self.registry.get("policy_id", "TEST-CRP-001")
        self.policy_version: str = str(self.registry.get("policy_version", "1.4"))
        self.registry_version: str = str(self.registry.get("registry_version", "2026-10-28.1"))
        self.parameters: dict[str, Any] = self.registry.get("parameters", {})
        self.ratios_cfg: dict[str, dict[str, Any]] = self.registry.get("ratios", {})

        # Build alias lookup map: alias_id -> canonical_ratio_id
        self.alias_map: dict[str, str] = {}
        for r_id, cfg in self.ratios_cfg.items():
            for alias in cfg.get("aliases", []) or []:
                self.alias_map[alias] = r_id

    def resolve_ratio_id(self, requested_id: str) -> tuple[str, bool]:
        """Returns (canonical_ratio_id, is_deprecated_alias)."""
        if requested_id in self.ratios_cfg:
            return requested_id, False
        if requested_id in self.alias_map:
            canonical = self.alias_map[requested_id]
            logger.warning(
                "Ratio ID '%s' is a deprecated alias; mapped to '%s'.",
                requested_id,
                canonical,
            )
            return canonical, True
        return requested_id, False

    def _build_formula_id(self, ratio_id: str) -> str:
        cfg = self.ratios_cfg.get(ratio_id, {})
        ver = cfg.get("formula_version", 1)
        return f"{ratio_id}@{self.policy_id}:{self.policy_version}:v{ver}"

    def _resolve_threshold(
        self,
        ratio_id: str,
        context: dict[str, Any],
        case_inputs: dict[str, Any],
    ) -> tuple[Optional[dict[str, Any]], bool]:
        """
        Evaluates threshold selection rules from the registry.
        Returns (policy_threshold_dict, is_policy_undefined).
        """
        cfg = self.ratios_cfg.get(ratio_id, {})
        thresholds = cfg.get("thresholds") or []
        if not thresholds:
            return None, False

        uwc_id = cfg.get("uwc_id", ratio_id)
        clause = cfg.get("clause") or cfg.get("policy_ref") or f"{self.policy_id} §7"

        # Calculate total facility commitment if facilities provided
        facilities = case_inputs.get("facilities") or []
        facility_total = sum(
            float(f.get("committed_amount") or f.get("drawn") or 0.0)
            for f in facilities
            if isinstance(f, dict)
        )
        if "facility_total" in case_inputs and case_inputs["facility_total"] is not None:
            facility_total = float(case_inputs["facility_total"])

        is_cyclical = context.get("isCyclicalSector")
        if is_cyclical is None and "isCyclicalSector" in case_inputs:
            is_cyclical = case_inputs.get("isCyclicalSector")

        for rule in thresholds:
            cond = rule.get("when", "else")
            if cond == "else":
                return {
                    "uwc_id": uwc_id,
                    "operator": rule["operator"],
                    "value": rule["value"],
                    "clause": clause,
                }, False
            if cond == "facility_total > 2500000":
                if facility_total > 2500000:
                    return {
                        "uwc_id": uwc_id,
                        "operator": rule["operator"],
                        "value": rule["value"],
                        "clause": clause,
                    }, False
            elif cond == "isCyclicalSector == true":
                if is_cyclical is True:
                    return {
                        "uwc_id": uwc_id,
                        "operator": rule["operator"],
                        "value": rule["value"],
                        "clause": clause,
                    }, False
            elif cond == "isCyclicalSector == false":
                if is_cyclical is False:
                    return {
                        "uwc_id": uwc_id,
                        "operator": rule["operator"],
                        "value": rule["value"],
                        "clause": clause,
                    }, False

        # If a ratio depends on isCyclicalSector and neither branch matched (isCyclicalSector is None)
        if ratio_id == "DEBT_TO_EBITDA" and is_cyclical is None:
            return None, True

        return None, False

    def _collect_failed_checks(
        self,
        input_fields: list[str],
        field_to_failed_checks: dict[str, list[str]],
    ) -> list[str]:
        expanded: set[str] = set()
        for f in input_fields:
            expanded.add(f)
            for dep in DERIVED_DEPENDENCIES.get(f, []):
                expanded.add(dep)
        failed: set[str] = set()
        for f in expanded:
            for cid in field_to_failed_checks.get(f, []):
                failed.add(cid)
        return sorted(failed)

    def _select_status(
        self,
        candidates: list[str],
        extra_flags: Optional[list[str]] = None,
    ) -> tuple[str, list[str]]:
        if not candidates:
            candidates = ["OK"]
        unique_candidates = []
        for c in STATUS_PRIORITY:
            if c in candidates and c not in unique_candidates:
                unique_candidates.append(c)
        for c in candidates:
            if c not in unique_candidates:
                unique_candidates.append(c)

        primary = unique_candidates[0]
        secondary = [c for c in unique_candidates[1:] if c != "OK"]
        if extra_flags:
            for fl in extra_flags:
                if fl not in secondary and fl != primary:
                    secondary.append(fl)
        return primary, secondary

    def _build_contract(
        self,
        ratio_id: str,
        period_id: str,
        period_type: str,
        value: Optional[float],
        candidates: list[str],
        missing_inputs: list[str],
        computed_inputs: dict[str, Any],
        input_fields: list[str],
        field_to_failed_checks: dict[str, list[str]],
        provenance_map: dict[str, str],
        context: dict[str, Any],
        case_inputs: dict[str, Any],
        period_basis: Optional[str] = None,
        sub_metrics: Optional[dict[str, Any]] = None,
        extra_flags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        cfg = self.ratios_cfg.get(ratio_id, {})
        failed_checks = self._collect_failed_checks(input_fields, field_to_failed_checks)
        if failed_checks and "INPUT_CHECK_FAILED" not in candidates:
            candidates.append("INPUT_CHECK_FAILED")

        threshold, is_policy_undef = self._resolve_threshold(ratio_id, context, case_inputs)
        if is_policy_undef and "POLICY_UNDEFINED" not in candidates:
            candidates.append("POLICY_UNDEFINED")

        primary_status, secondary_flags = self._select_status(candidates, extra_flags)

        # Enforce value nullability rules per Section 6.1
        if primary_status in (
            "MISSING_INPUTS",
            "DIVISION_BY_ZERO",
            "NOT_APPLICABLE",
            "NEGATIVE_OR_ZERO_EBITDA",
            "NET_CASH",
        ):
            value = None
        elif primary_status == "NEGATIVE_EQUITY" and ratio_id == "DEBT_TO_EQUITY":
            value = None

        # Filter input provenance to inputs relevant to this ratio
        expanded_inputs: set[str] = set(input_fields)
        for f in input_fields:
            for dep in DERIVED_DEPENDENCIES.get(f, []):
                expanded_inputs.add(dep)
        ratio_prov = {
            k: v for k, v in provenance_map.items() if k in expanded_inputs and v is not None
        }

        return {
            "ratio_id": ratio_id,
            "formula_id": self._build_formula_id(ratio_id),
            "registry_version": self.registry_version,
            "period_id": period_id,
            "period_type": period_type,
            "value": value,
            "unit": cfg.get("unit", "x"),
            "status": primary_status,
            "secondary_flags": secondary_flags,
            "missing_inputs": missing_inputs,
            "computed_inputs": computed_inputs,
            "input_provenance": ratio_prov,
            "failed_checks": failed_checks,
            "policy_threshold": threshold,
            "policy_gap": list(cfg.get("policy_gap") or []),
            "period_basis": period_basis,
            "sub_metrics": sub_metrics,
        }

    def compute_all_ratios(
        self,
        values: dict[str, Optional[float]],
        *,
        prior_values: Optional[dict[str, Optional[float]]] = None,
        context: Optional[dict[str, Any]] = None,
        prior_context: Optional[dict[str, Any]] = None,
        case_inputs: Optional[dict[str, Any]] = None,
        attributes: Optional[dict[str, dict[str, Any]]] = None,
        input_provenance: Optional[dict[str, str]] = None,
        check_results: Optional[list[dict[str, Any]]] = None,
        period_id: str = "FY2025",
        period_type: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """
        Computes all ratios configured in the active registry for a period.
        Automatically computes derived fields and runs Section 3 consistency checks
        before evaluating ratios.
        """
        ctx = dict(context or {})
        c_inputs = dict(case_inputs or {})
        attrs = dict(attributes or {})
        prov = dict(input_provenance or {})
        p_type = period_type or ctx.get("periodType") or "FINAL"

        # Default periodDays from registry parameter if periodType is FINAL and periodDays not explicitly set
        if ctx.get("periodDays") is None and values.get("periodDays") is None:
            if p_type in ("FINAL", "LTM", "CONCEPT", "INTERNAL") and "periodDays" not in ctx:
                ctx["periodDays"] = self.parameters.get("annual_period_days_default")

        # 1. Compute derived fields if not already computed
        enriched, computed_prov, derived_missing = compute_derived_fields(
            values,
            prior_values=prior_values,
            attributes=attrs,
            context=ctx,
            case_inputs=c_inputs,
            include_subordinated_in_debt=bool(
                self.parameters.get("include_subordinated_in_debt", True)
            ),
        )
        for k, v_prov in computed_prov.items():
            prov.setdefault(k, v_prov)

        # 2. Run consistency checks C-01..C-14 if not already supplied
        field_to_failed_checks: dict[str, list[str]] = {}
        if check_results is None:
            validator = AccountingValidator(
                tolerance_pct=float(self.parameters.get("check_tolerance_pct", 0.005))
            )
            chk_report = validator.run_all_checks(
                enriched,
                prior_values=prior_values,
                attributes=attrs,
                context=ctx,
                case_inputs=c_inputs,
                include_subordinated_in_debt=bool(
                    self.parameters.get("include_subordinated_in_debt", True)
                ),
            )
            field_to_failed_checks = chk_report.get("field_to_failed_checks", {})
        elif isinstance(check_results, dict):
            field_to_failed_checks = check_results.get("field_to_failed_checks", {})
        elif isinstance(check_results, list):
            for chk in check_results:
                if chk.get("status") == "FAILED":
                    cid = chk["check_id"]
                    for fl_field in chk.get("affected_fields", []):
                        field_to_failed_checks.setdefault(fl_field, [])
                        if cid not in field_to_failed_checks[fl_field]:
                            field_to_failed_checks[fl_field].append(cid)

        # If running in v1 legacy mode, evaluate the 6 v1 ratios
        if self.parameters.get("legacy_v1_mode"):
            return self._compute_v1_ratios(
                enriched,
                field_to_failed_checks=field_to_failed_checks,
                prov=prov,
                ctx=ctx,
                c_inputs=c_inputs,
                period_id=period_id,
                period_type=p_type,
            )

        results: list[dict[str, Any]] = []
        for ratio_id in self.ratios_cfg:
            res = self.compute_single_ratio(
                ratio_id,
                enriched,
                derived_missing=derived_missing,
                prior_values=prior_values,
                context=ctx,
                prior_context=prior_context,
                case_inputs=c_inputs,
                attributes=attrs,
                input_provenance=prov,
                field_to_failed_checks=field_to_failed_checks,
                period_id=period_id,
                period_type=p_type,
            )
            results.append(res)
        return results

    def compute_ratio(
        self,
        requested_ratio_id: str,
        values: dict[str, Optional[float]],
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Computes a single ratio by ID (supporting deprecated aliases LEVERAGE and SOLVENCY).
        """
        canonical_id, is_alias = self.resolve_ratio_id(requested_ratio_id)
        all_res = self.compute_all_ratios(values, **kwargs)
        for r in all_res:
            if r["ratio_id"] == canonical_id:
                if is_alias:
                    r = dict(r)
                    flags = list(r.get("secondary_flags") or [])
                    if "DEPRECATED_ALIAS" not in flags:
                        flags.append("DEPRECATED_ALIAS")
                    r["secondary_flags"] = flags
                    r["requested_alias"] = requested_ratio_id
                return r
        raise KeyError(f"Unknown ratio_id: {requested_ratio_id}")

    def compute_single_ratio(
        self,
        ratio_id: str,
        v: dict[str, Optional[float]],
        *,
        derived_missing: dict[str, list[str]],
        prior_values: Optional[dict[str, Optional[float]]],
        context: dict[str, Any],
        prior_context: Optional[dict[str, Any]],
        case_inputs: dict[str, Any],
        attributes: dict[str, dict[str, Any]],
        input_provenance: dict[str, str],
        field_to_failed_checks: dict[str, list[str]],
        period_id: str,
        period_type: str,
    ) -> dict[str, Any]:
        common = dict(
            period_id=period_id,
            period_type=period_type,
            field_to_failed_checks=field_to_failed_checks,
            provenance_map=input_provenance,
            context=context,
            case_inputs=case_inputs,
        )

        # 1. DSCR
        if ratio_id == "DSCR":
            ebitda = v.get("ebitda")
            ds = v.get("debtService")
            missing: list[str] = []
            if ebitda is None:
                missing.append("ebitda")
            if ds is None:
                for m in derived_missing.get("debtService", ["debtService"]):
                    if m not in missing:
                        missing.append(m)
            comp = {
                "ebitda": ebitda,
                "debtService": ds,
                "interestExpense": v.get("interestExpense"),
                "currentPortionLongTermDebt": v.get("currentPortionLongTermDebt"),
                "currentPortionLeaseLiabilities": v.get("currentPortionLeaseLiabilities") or 0.0
                if ds is not None
                else v.get("currentPortionLeaseLiabilities"),
            }
            candidates: list[str] = []
            val: Optional[float] = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif ds == 0:
                candidates.append("NOT_APPLICABLE")
            else:
                val = round(float(ebitda) / float(ds), 4)
                if float(ebitda) <= 0:
                    candidates.append("NEGATIVE_NUMERATOR")
                else:
                    candidates.append("OK")
            return self._build_contract(
                ratio_id="DSCR",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["ebitda", "debtService"],
                period_basis=f"EBITDA {period_id} / debt service due next 12M",
                **common,
            )

        # 2. DSCR_AFTER_TAX
        if ratio_id == "DSCR_AFTER_TAX":
            ebitda = v.get("ebitda")
            tax = v.get("tax")
            ds = v.get("debtService")
            missing = []
            if ebitda is None:
                missing.append("ebitda")
            if tax is None:
                missing.append("tax")
            if ds is None:
                for m in derived_missing.get("debtService", ["debtService"]):
                    if m not in missing:
                        missing.append(m)
            comp = {
                "ebitda": ebitda,
                "tax": tax,
                "debtService": ds,
                "interestExpense": v.get("interestExpense"),
                "currentPortionLongTermDebt": v.get("currentPortionLongTermDebt"),
                "currentPortionLeaseLiabilities": v.get("currentPortionLeaseLiabilities") or 0.0
                if ds is not None
                else v.get("currentPortionLeaseLiabilities"),
            }
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif ds == 0:
                candidates.append("NOT_APPLICABLE")
            else:
                num = float(ebitda) - max(float(tax), 0.0)
                val = round(num / float(ds), 4)
                if num <= 0:
                    candidates.append("NEGATIVE_NUMERATOR")
                else:
                    candidates.append("OK")
            return self._build_contract(
                ratio_id="DSCR_AFTER_TAX",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["ebitda", "tax", "debtService"],
                period_basis=f"(EBITDA - max(tax, 0)) {period_id} / debt service due next 12M",
                **common,
            )

        # 3. DEBT_TO_EBITDA
        if ratio_id == "DEBT_TO_EBITDA":
            gd = v.get("grossDebt")
            ebitda = v.get("ebitda")
            missing = []
            if gd is None:
                for m in derived_missing.get("grossDebt", ["grossDebt"]):
                    if m not in missing:
                        missing.append(m)
            if ebitda is None:
                missing.append("ebitda")
            comp = {"grossDebt": gd, "ebitda": ebitda}
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(ebitda) <= 0:
                candidates.append("NEGATIVE_OR_ZERO_EBITDA")
            else:
                val = round(float(gd) / float(ebitda), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="DEBT_TO_EBITDA",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["grossDebt", "ebitda"],
                **common,
            )

        # 4. NET_DEBT_TO_EBITDA
        if ratio_id == "NET_DEBT_TO_EBITDA":
            nd = v.get("netDebt")
            ebitda = v.get("ebitda")
            missing = []
            if nd is None:
                for m in derived_missing.get("netDebt", ["netDebt"]):
                    if m not in missing:
                        missing.append(m)
            if ebitda is None:
                missing.append("ebitda")
            comp = {"netDebt": nd, "grossDebt": v.get("grossDebt"), "cash": v.get("cash"), "ebitda": ebitda}
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(ebitda) <= 0:
                candidates.append("NEGATIVE_OR_ZERO_EBITDA")
            elif float(nd) <= 0:
                candidates.append("NET_CASH")
            else:
                val = round(float(nd) / float(ebitda), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="NET_DEBT_TO_EBITDA",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["netDebt", "ebitda"],
                **common,
            )

        # 5. INTEREST_COVER
        if ratio_id == "INTEREST_COVER":
            basis_Param = str(self.parameters.get("interest_cover_basis", "EBIT")).upper()
            basis_field = "ebit" if basis_Param == "EBIT" else "ebitda"
            b_val = v.get(basis_field)
            interest = v.get("interestExpense")
            missing = []
            if b_val is None:
                missing.append(basis_field)
            if interest is None:
                missing.append("interestExpense")
            comp = {basis_field: b_val, "interestExpense": interest, "basis": basis_Param}
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(interest) == 0:
                candidates.append("NOT_APPLICABLE")
            else:
                val = round(float(b_val) / float(interest), 4)
                if float(b_val) < 0:
                    candidates.append("NEGATIVE_EBIT")
                else:
                    candidates.append("OK")
            return self._build_contract(
                ratio_id="INTEREST_COVER",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=[basis_field, "interestExpense"],
                **common,
            )

        # 6. EQUITY_RATIO
        if ratio_id == "EQUITY_RATIO":
            eq = v.get("equity")
            ta = v.get("totalAssets")
            missing = []
            if eq is None:
                missing.append("equity")
            if ta is None:
                missing.append("totalAssets")
            comp = {"equity": eq, "totalAssets": ta}
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(ta) <= 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(eq) / float(ta), 4)
                if float(eq) < 0:
                    candidates.append("NEGATIVE_EQUITY")
                else:
                    candidates.append("OK")
            return self._build_contract(
                ratio_id="EQUITY_RATIO",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["equity", "totalAssets"],
                **common,
            )

        # 7. CURRENT_RATIO
        if ratio_id == "CURRENT_RATIO":
            tca = v.get("totalCurrentAssets")
            tcl = v.get("totalCurrentLiabilities")
            missing = []
            if tca is None:
                missing.append("totalCurrentAssets")
            if tcl is None:
                missing.append("totalCurrentLiabilities")
            comp = {"totalCurrentAssets": tca, "totalCurrentLiabilities": tcl}
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(tcl) == 0:
                candidates.append("NOT_APPLICABLE")
            elif float(tcl) < 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(tca) / float(tcl), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="CURRENT_RATIO",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["totalCurrentAssets", "totalCurrentLiabilities"],
                **common,
            )

        # 8. WORKING_CAPITAL_DAYS
        if ratio_id == "WORKING_CAPITAL_DAYS":
            return self._compute_wc_days_v2(
                v,
                context=context,
                case_inputs=case_inputs,
                field_to_failed_checks=field_to_failed_checks,
                input_provenance=input_provenance,
                period_id=period_id,
                period_type=period_type,
            )

        # 9. BCR_HISTORICAL & 10. BCR_PROJECTED
        if ratio_id in ("BCR_HISTORICAL", "BCR_PROJECTED"):
            return self._compute_bcr(
                ratio_id,
                v,
                context=context,
                case_inputs=case_inputs,
                field_to_failed_checks=field_to_failed_checks,
                input_provenance=input_provenance,
                period_id=period_id,
                period_type=period_type,
            )

        # 11. DEBTOR_CONCENTRATION
        if ratio_id == "DEBTOR_CONCENTRATION":
            facilities = case_inputs.get("facilities") or []
            has_factoring = any(
                isinstance(f, dict) and str(f.get("product_type", "")).upper() == "FACTORING"
                for f in facilities
            )
            largest = case_inputs.get("largestDebtorExposure")
            if largest is None:
                largest = v.get("largestDebtorExposure")
            total_book = case_inputs.get("debtorBookTotal")
            if total_book is None:
                total_book = v.get("debtorBookTotal")
            comp = {"largestDebtorExposure": largest, "debtorBookTotal": total_book}
            candidates = []
            missing = []
            val = None
            if not has_factoring:
                candidates.append("NOT_APPLICABLE")
            else:
                if largest is None:
                    missing.append("largestDebtorExposure")
                if total_book is None:
                    missing.append("debtorBookTotal")
                if missing:
                    candidates.append("MISSING_INPUTS")
                elif float(total_book) <= 0:
                    candidates.append("DIVISION_BY_ZERO")
                else:
                    val = round(float(largest) / float(total_book), 4)
                    candidates.append("OK")
            return self._build_contract(
                ratio_id="DEBTOR_CONCENTRATION",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["largestDebtorExposure", "debtorBookTotal"],
                **common,
            )

        # 12. OPERATING_HISTORY_YEARS
        if ratio_id == "OPERATING_HISTORY_YEARS":
            assess_raw = case_inputs.get("assessmentDate") or context.get("assessmentDate")
            kvk_raw = context.get("kvkRegistrationDate") or case_inputs.get("kvkRegistrationDate")
            assess_dt = _parse_iso_date(assess_raw)
            kvk_dt = _parse_iso_date(kvk_raw)
            missing = []
            if assess_dt is None:
                missing.append("assessmentDate")
            if kvk_dt is None:
                missing.append("kvkRegistrationDate")
            comp = {"assessmentDate": str(assess_raw) if assess_raw else None, "kvkRegistrationDate": str(kvk_raw) if kvk_raw else None}
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            else:
                days = (assess_dt - kvk_dt).days
                divisor = float(self.parameters.get("operating_history_days_divisor", 1.0))
                val = round(days / divisor, 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="OPERATING_HISTORY_YEARS",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["assessmentDate", "kvkRegistrationDate"],
                **common,
            )

        # 13. FIGURES_TIMELINESS_MONTHS
        if ratio_id == "FIGURES_TIMELINESS_MONTHS":
            fye_raw = context.get("fiscalYearEnd") or context.get("periodEnd")
            sub_raw = context.get("figuresSubmissionDate")
            assess_raw = case_inputs.get("assessmentDate") or context.get("assessmentDate")
            fye_dt = _parse_iso_date(fye_raw)
            sub_dt = _parse_iso_date(sub_raw)
            assess_dt = _parse_iso_date(assess_raw)
            end_dt = sub_dt or assess_dt
            not_submitted = sub_dt is None and assess_dt is not None
            missing = []
            if fye_dt is None:
                missing.append("fiscalYearEnd")
            if end_dt is None:
                missing.append("figuresSubmissionDate")
            comp = {
                "fiscalYearEnd": str(fye_raw) if fye_raw else None,
                "figuresSubmissionDate": str(sub_raw) if sub_raw else None,
                "assessmentDate": str(assess_raw) if assess_raw else None,
                "assuranceType": context.get("assuranceType"),
                "not_submitted": not_submitted,
            }
            candidates = []
            extra_flags: list[str] = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            else:
                val = _months_between(fye_dt, end_dt)
                candidates.append("OK")
                if not_submitted:
                    extra_flags.append("NOT_SUBMITTED")
            return self._build_contract(
                ratio_id="FIGURES_TIMELINESS_MONTHS",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["fiscalYearEnd", "figuresSubmissionDate"],
                extra_flags=extra_flags,
                **common,
            )

        # 14. REVENUE_GROWTH
        if ratio_id == "REVENUE_GROWTH":
            rev_t = v.get("revenue")
            rev_prev = prior_values.get("revenue") if prior_values else None
            days_t = v.get("periodDays") or context.get("periodDays")
            days_prev = (
                (prior_values.get("periodDays") if prior_values else None)
                or (prior_context.get("periodDays") if prior_context else None)
            )
            missing = []
            if rev_t is None:
                missing.append("revenue")
            if rev_prev is None:
                missing.append("revenue(t-1)")
            comp = {"revenue_t": rev_t, "revenue_t_minus_1": rev_prev, "periodDays_t": days_t, "periodDays_t_minus_1": days_prev}
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif days_t is not None and days_prev is not None and abs(float(days_t) - float(days_prev)) > 5:
                candidates.append("NOT_APPLICABLE")
            elif float(rev_prev) <= 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(rev_t) / float(rev_prev) - 1.0, 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="REVENUE_GROWTH",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["revenue"],
                **common,
            )

        # 15. EBITDA_GROWTH
        if ratio_id == "EBITDA_GROWTH":
            eb_t = v.get("ebitda")
            eb_prev = prior_values.get("ebitda") if prior_values else None
            days_t = v.get("periodDays") or context.get("periodDays")
            days_prev = (
                (prior_values.get("periodDays") if prior_values else None)
                or (prior_context.get("periodDays") if prior_context else None)
            )
            missing = []
            if eb_t is None:
                missing.append("ebitda")
            if eb_prev is None:
                missing.append("ebitda(t-1)")
            comp = {"ebitda_t": eb_t, "ebitda_t_minus_1": eb_prev}
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif days_t is not None and days_prev is not None and abs(float(days_t) - float(days_prev)) > 5:
                candidates.append("NOT_APPLICABLE")
            elif float(eb_prev) <= 0:
                candidates.append("NOT_APPLICABLE")
            else:
                val = round(float(eb_t) / float(eb_prev) - 1.0, 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="EBITDA_GROWTH",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs=comp,
                input_fields=["ebitda"],
                **common,
            )

        # 16. GROSS_MARGIN_PCT
        if ratio_id == "GROSS_MARGIN_PCT":
            gm = v.get("grossMargin")
            rev = v.get("revenue")
            missing = [f for f, x in (("grossMargin", gm), ("revenue", rev)) if x is None]
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(rev) <= 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(gm) / float(rev), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="GROSS_MARGIN_PCT",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={"grossMargin": gm, "revenue": rev},
                input_fields=["grossMargin", "revenue"],
                **common,
            )

        # 17. EBITDA_MARGIN
        if ratio_id == "EBITDA_MARGIN":
            eb = v.get("ebitda")
            rev = v.get("revenue")
            missing = [f for f, x in (("ebitda", eb), ("revenue", rev)) if x is None]
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(rev) <= 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(eb) / float(rev), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="EBITDA_MARGIN",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={"ebitda": eb, "revenue": rev},
                input_fields=["ebitda", "revenue"],
                **common,
            )

        # 18. NET_MARGIN
        if ratio_id == "NET_MARGIN":
            nr = v.get("netResult")
            rev = v.get("revenue")
            missing = [f for f, x in (("netResult", nr), ("revenue", rev)) if x is None]
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(rev) <= 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(nr) / float(rev), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="NET_MARGIN",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={"netResult": nr, "revenue": rev},
                input_fields=["netResult", "revenue"],
                **common,
            )

        # 19. STAFF_COST_RATIO
        if ratio_id == "STAFF_COST_RATIO":
            sc = v.get("staffCosts")
            rev = v.get("revenue")
            missing = [f for f, x in (("staffCosts", sc), ("revenue", rev)) if x is None]
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(rev) <= 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(sc) / float(rev), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="STAFF_COST_RATIO",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={"staffCosts": sc, "revenue": rev},
                input_fields=["staffCosts", "revenue"],
                **common,
            )

        # 20. QUICK_RATIO
        if ratio_id == "QUICK_RATIO":
            tca = v.get("totalCurrentAssets")
            inv = v.get("inventory")
            tcl = v.get("totalCurrentLiabilities")
            missing = [
                f
                for f, x in (
                    ("totalCurrentAssets", tca),
                    ("inventory", inv),
                    ("totalCurrentLiabilities", tcl),
                )
                if x is None
            ]
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(tcl) == 0:
                candidates.append("NOT_APPLICABLE")
            elif float(tcl) < 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round((float(tca) - float(inv)) / float(tcl), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="QUICK_RATIO",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={
                    "totalCurrentAssets": tca,
                    "inventory": inv,
                    "totalCurrentLiabilities": tcl,
                },
                input_fields=["totalCurrentAssets", "inventory", "totalCurrentLiabilities"],
                **common,
            )

        # 21. GUARANTEE_CAPITAL_RATIO
        if ratio_id == "GUARANTEE_CAPITAL_RATIO":
            gc = v.get("guaranteeCapital")
            ta = v.get("totalAssets")
            missing = []
            if gc is None:
                for m in derived_missing.get("guaranteeCapital", ["guaranteeCapital"]):
                    if m not in missing:
                        missing.append(m)
            if ta is None:
                missing.append("totalAssets")
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(ta) <= 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(gc) / float(ta), 4)
                if float(gc) < 0:
                    candidates.append("NEGATIVE_EQUITY")
                else:
                    candidates.append("OK")
            return self._build_contract(
                ratio_id="GUARANTEE_CAPITAL_RATIO",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={
                    "guaranteeCapital": gc,
                    "equity": v.get("equity"),
                    "subordinatedDebt": v.get("subordinatedDebt"),
                    "totalAssets": ta,
                },
                input_fields=["guaranteeCapital", "totalAssets"],
                **common,
            )

        # 22. TANGIBLE_SOLVENCY
        if ratio_id == "TANGIBLE_SOLVENCY":
            tnw = v.get("tangibleNetWorth")
            ta = v.get("totalAssets")
            intang = v.get("intangibleFixedAssets")
            missing = []
            if tnw is None:
                for m in derived_missing.get("tangibleNetWorth", ["tangibleNetWorth"]):
                    if m not in missing:
                        missing.append(m)
            if ta is None:
                missing.append("totalAssets")
            if intang is None and "intangibleFixedAssets" not in missing:
                missing.append("intangibleFixedAssets")
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            else:
                denom = float(ta) - float(intang)
                if denom <= 0:
                    candidates.append("DIVISION_BY_ZERO")
                else:
                    val = round(float(tnw) / denom, 4)
                    if float(tnw) < 0:
                        candidates.append("NEGATIVE_EQUITY")
                    else:
                        candidates.append("OK")
            return self._build_contract(
                ratio_id="TANGIBLE_SOLVENCY",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={
                    "tangibleNetWorth": tnw,
                    "totalAssets": ta,
                    "intangibleFixedAssets": intang,
                },
                input_fields=["tangibleNetWorth", "totalAssets", "intangibleFixedAssets"],
                **common,
            )

        # 23. DEBT_TO_EQUITY
        if ratio_id == "DEBT_TO_EQUITY":
            gd = v.get("grossDebt")
            eq = v.get("equity")
            missing = []
            if gd is None:
                for m in derived_missing.get("grossDebt", ["grossDebt"]):
                    if m not in missing:
                        missing.append(m)
            if eq is None:
                missing.append("equity")
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(eq) <= 0:
                candidates.append("NEGATIVE_EQUITY")
            else:
                val = round(float(gd) / float(eq), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="DEBT_TO_EQUITY",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={"grossDebt": gd, "equity": eq},
                input_fields=["grossDebt", "equity"],
                **common,
            )

        # 24. CASH_CONVERSION
        if ratio_id == "CASH_CONVERSION":
            nocf = v.get("netOperatingCashFlow")
            eb = v.get("ebitda")
            missing = [f for f, x in (("netOperatingCashFlow", nocf), ("ebitda", eb)) if x is None]
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(eb) <= 0:
                candidates.append("NEGATIVE_OR_ZERO_EBITDA")
            else:
                val = round(float(nocf) / float(eb), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="CASH_CONVERSION",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={"netOperatingCashFlow": nocf, "ebitda": eb},
                input_fields=["netOperatingCashFlow", "ebitda"],
                **common,
            )

        # 25. FREE_CASH_FLOW
        if ratio_id == "FREE_CASH_FLOW":
            nocf = v.get("netOperatingCashFlow")
            capex = v.get("capitalExpenditure")
            missing = [
                f
                for f, x in (("netOperatingCashFlow", nocf), ("capitalExpenditure", capex))
                if x is None
            ]
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            else:
                val = round(float(nocf) - float(capex), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="FREE_CASH_FLOW",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={"netOperatingCashFlow": nocf, "capitalExpenditure": capex},
                input_fields=["netOperatingCashFlow", "capitalExpenditure"],
                **common,
            )

        # 26. CAPEX_TO_DEPRECIATION
        if ratio_id == "CAPEX_TO_DEPRECIATION":
            capex = v.get("capitalExpenditure")
            dep = v.get("depreciation")
            missing = [
                f for f, x in (("capitalExpenditure", capex), ("depreciation", dep)) if x is None
            ]
            candidates = []
            val = None
            if missing:
                candidates.append("MISSING_INPUTS")
            elif float(dep) == 0:
                candidates.append("NOT_APPLICABLE")
            elif float(dep) < 0:
                candidates.append("DIVISION_BY_ZERO")
            else:
                val = round(float(capex) / float(dep), 4)
                candidates.append("OK")
            return self._build_contract(
                ratio_id="CAPEX_TO_DEPRECIATION",
                value=val,
                candidates=candidates,
                missing_inputs=missing,
                computed_inputs={"capitalExpenditure": capex, "depreciation": dep},
                input_fields=["capitalExpenditure", "depreciation"],
                **common,
            )

        raise KeyError(f"Unsupported ratio_id in registry: {ratio_id}")

    def _compute_wc_days_v2(
        self,
        v: dict[str, Optional[float]],
        *,
        context: dict[str, Any],
        case_inputs: dict[str, Any],
        field_to_failed_checks: dict[str, list[str]],
        input_provenance: dict[str, str],
        period_id: str,
        period_type: str,
    ) -> dict[str, Any]:
        period_days = v.get("periodDays")
        if period_days is None:
            period_days = context.get("periodDays")

        vat_adjust = bool(self.parameters.get("wc_days_vat_adjust", False))
        vat_rate = float(self.parameters.get("vat_rate_default", 0.21))
        vat_divisor = (1.0 + vat_rate) if vat_adjust else 1.0

        extra_flags: list[str] = []
        facilities = case_inputs.get("facilities") or []
        if any(
            isinstance(f, dict)
            and str(f.get("product_type", "")).upper() == "FACTORING"
            and f.get("recourse") is False
            for f in facilities
        ):
            extra_flags.append("DSO_DISTORTED_BY_FACTORING")

        rev = v.get("revenue")
        cogs = v.get("cogs")
        trade_rec = v.get("tradeReceivables")
        total_rec = v.get("receivables")
        inv = v.get("inventory")
        pay = v.get("tradePayables")

        rec_used = trade_rec
        rec_field_used = "tradeReceivables"
        if trade_rec is None and total_rec is not None:
            rec_used = total_rec
            rec_field_used = "receivables"
            extra_flags.append("DSO_ON_TOTAL_RECEIVABLES")

        if period_days is None:
            return self._build_contract(
                ratio_id="WORKING_CAPITAL_DAYS",
                period_id=period_id,
                period_type=period_type,
                value=None,
                candidates=["MISSING_INPUTS"],
                missing_inputs=["periodDays"],
                computed_inputs={"periodDays": None, "vat_adjusted": vat_adjust},
                input_fields=[rec_field_used, "revenue", "inventory", "cogs", "tradePayables"],
                field_to_failed_checks=field_to_failed_checks,
                provenance_map=input_provenance,
                context=context,
                case_inputs=case_inputs,
                extra_flags=extra_flags,
            )

        p_days = float(period_days)
        missing: list[str] = []
        sub_metrics: dict[str, Any] = {}

        # DSO
        if rec_used is None or rev is None:
            if rec_used is None:
                missing.append("tradeReceivables")
            if rev is None and "revenue" not in missing:
                missing.append("revenue")
            sub_metrics["DSO"] = {"value": None, "status": "MISSING_INPUTS"}
        elif float(rev) <= 0:
            sub_metrics["DSO"] = {"value": None, "status": "DIVISION_BY_ZERO"}
        else:
            adj_rec = float(rec_used) / vat_divisor
            sub_metrics["DSO"] = {"value": round((adj_rec / float(rev)) * p_days, 4), "status": "OK"}

        # DIO
        if inv is None or cogs is None:
            if inv is None:
                missing.append("inventory")
            if cogs is None and "cogs" not in missing:
                missing.append("cogs")
            sub_metrics["DIO"] = {"value": None, "status": "MISSING_INPUTS"}
        elif float(cogs) <= 0:
            sub_metrics["DIO"] = {"value": None, "status": "DIVISION_BY_ZERO"}
        else:
            sub_metrics["DIO"] = {
                "value": round((float(inv) / float(cogs)) * p_days, 4),
                "status": "OK",
            }

        # DPO
        if pay is None or cogs is None:
            if pay is None:
                missing.append("tradePayables")
            if cogs is None and "cogs" not in missing:
                missing.append("cogs")
            sub_metrics["DPO"] = {"value": None, "status": "MISSING_INPUTS"}
        elif float(cogs) <= 0:
            sub_metrics["DPO"] = {"value": None, "status": "DIVISION_BY_ZERO"}
        else:
            adj_pay = float(pay) / vat_divisor
            sub_metrics["DPO"] = {
                "value": round((adj_pay / float(cogs)) * p_days, 4),
                "status": "OK",
            }

        ok_count = sum(1 for k in ("DSO", "DIO", "DPO") if sub_metrics[k]["status"] == "OK")
        div_zero = any(sub_metrics[k]["status"] == "DIVISION_BY_ZERO" for k in ("DSO", "DIO", "DPO"))

        candidates: list[str] = []
        ccc_val: Optional[float] = None
        if ok_count == 3:
            ccc_val = round(
                sub_metrics["DSO"]["value"] + sub_metrics["DIO"]["value"] - sub_metrics["DPO"]["value"],
                4,
            )
            sub_metrics["CCC"] = {"value": ccc_val, "status": "OK"}
            candidates.append("OK")
            missing = []
        elif ok_count in (1, 2):
            sub_metrics["CCC"] = {"value": None, "status": "PARTIAL"}
            candidates.append("PARTIAL")
        else:
            sub_metrics["CCC"] = {"value": None, "status": "DIVISION_BY_ZERO" if div_zero else "MISSING_INPUTS"}
            candidates.append("DIVISION_BY_ZERO" if div_zero else "MISSING_INPUTS")

        comp = {
            "DSO": sub_metrics["DSO"]["value"],
            "DIO": sub_metrics["DIO"]["value"],
            "DPO": sub_metrics["DPO"]["value"],
            "CCC": ccc_val,
            "periodDays": p_days,
            "vat_adjusted": vat_adjust,
        }
        return self._build_contract(
            ratio_id="WORKING_CAPITAL_DAYS",
            period_id=period_id,
            period_type=period_type,
            value=ccc_val,
            candidates=candidates,
            missing_inputs=missing,
            computed_inputs=comp,
            input_fields=[rec_field_used, "revenue", "inventory", "cogs", "tradePayables"],
            field_to_failed_checks=field_to_failed_checks,
            provenance_map=input_provenance,
            context=context,
            case_inputs=case_inputs,
            sub_metrics=sub_metrics,
            extra_flags=extra_flags,
        )

    def _compute_bcr(
        self,
        ratio_id: str,
        v: dict[str, Optional[float]],
        *,
        context: dict[str, Any],
        case_inputs: dict[str, Any],
        field_to_failed_checks: dict[str, list[str]],
        input_provenance: dict[str, str],
        period_id: str,
        period_type: str,
    ) -> dict[str, Any]:
        facilities = case_inputs.get("facilities") or []
        if facilities:
            all_factoring = all(
                isinstance(f, dict) and str(f.get("product_type", "")).upper() == "FACTORING"
                for f in facilities
            )
            if all_factoring:
                return self._build_contract(
                    ratio_id=ratio_id,
                    period_id=period_id,
                    period_type=period_type,
                    value=None,
                    candidates=["NOT_APPLICABLE"],
                    missing_inputs=[],
                    computed_inputs={"reason": "Factoring-only facility (asset-based)"},
                    input_fields=[],
                    field_to_failed_checks=field_to_failed_checks,
                    provenance_map=input_provenance,
                    context=context,
                    case_inputs=case_inputs,
                )

        is_forecast = str(period_type).upper().startswith("FORECAST")
        if ratio_id == "BCR_HISTORICAL" and is_forecast:
            return self._build_contract(
                ratio_id=ratio_id,
                period_id=period_id,
                period_type=period_type,
                value=None,
                candidates=["NOT_APPLICABLE"],
                missing_inputs=[],
                computed_inputs={"periodType": period_type},
                input_fields=[],
                field_to_failed_checks=field_to_failed_checks,
                provenance_map=input_provenance,
                context=context,
                case_inputs=case_inputs,
            )

        bcr_keys = [
            "bcr_netOperatingCashflow",
            "bcr_assetSaleProceedsCommitted",
            "bcr_reservesReleased",
            "bcr_headroomBuffer",
            "bcr_payouts",
            "bcr_capitalInjectionCommitted",
            "bcr_requiredRepayments",
            "bcr_assetLeaseRepayments",
            "bcr_otherObligations",
        ]

        # For BCR_PROJECTED, check if forecast scenario dict or direct case_inputs are supplied
        source_map: dict[str, Any] = {}
        if ratio_id == "BCR_PROJECTED" and not is_forecast and "bcr_forecast_years" not in case_inputs:
            # If period is actual and no forecast inputs exist, mark NOT_APPLICABLE or MISSING_INPUTS
            return self._build_contract(
                ratio_id=ratio_id,
                period_id=period_id,
                period_type=period_type,
                value=None,
                candidates=["MISSING_INPUTS"],
                missing_inputs=bcr_keys,
                computed_inputs={"scenario": period_type},
                input_fields=bcr_keys,
                field_to_failed_checks=field_to_failed_checks,
                provenance_map=input_provenance,
                context=context,
                case_inputs=case_inputs,
            )

        missing: list[str] = []
        for k in bcr_keys:
            val_k = case_inputs.get(k)
            if val_k is None:
                val_k = v.get(k)
            if val_k is None:
                missing.append(k)
            else:
                source_map[k] = float(val_k)

        if missing:
            return self._build_contract(
                ratio_id=ratio_id,
                period_id=period_id,
                period_type=period_type,
                value=None,
                candidates=["MISSING_INPUTS"],
                missing_inputs=missing,
                computed_inputs=source_map,
                input_fields=bcr_keys,
                field_to_failed_checks=field_to_failed_checks,
                provenance_map=input_provenance,
                context=context,
                case_inputs=case_inputs,
            )

        num = (
            source_map["bcr_netOperatingCashflow"]
            + source_map["bcr_assetSaleProceedsCommitted"]
            + source_map["bcr_reservesReleased"]
            - source_map["bcr_headroomBuffer"]
            - source_map["bcr_payouts"]
            + source_map["bcr_capitalInjectionCommitted"]
        )
        denom = (
            source_map["bcr_requiredRepayments"]
            + source_map["bcr_assetLeaseRepayments"]
            + source_map["bcr_otherObligations"]
        )
        comp = dict(source_map)
        comp["numerator"] = num
        comp["denominator"] = denom
        if ratio_id == "BCR_PROJECTED":
            comp["scenario"] = period_type

        if denom == 0:
            return self._build_contract(
                ratio_id=ratio_id,
                period_id=period_id,
                period_type=period_type,
                value=None,
                candidates=["NOT_APPLICABLE"],
                missing_inputs=[],
                computed_inputs=comp,
                input_fields=bcr_keys,
                field_to_failed_checks=field_to_failed_checks,
                provenance_map=input_provenance,
                context=context,
                case_inputs=case_inputs,
            )

        val = round(num / denom, 4)
        candidates = ["NEGATIVE_NUMERATOR"] if num <= 0 else ["OK"]
        return self._build_contract(
            ratio_id=ratio_id,
            period_id=period_id,
            period_type=period_type,
            value=val,
            candidates=candidates,
            missing_inputs=[],
            computed_inputs=comp,
            input_fields=bcr_keys,
            field_to_failed_checks=field_to_failed_checks,
            provenance_map=input_provenance,
            context=context,
            case_inputs=case_inputs,
        )

    def _compute_v1_ratios(
        self,
        v: dict[str, Optional[float]],
        *,
        field_to_failed_checks: dict[str, list[str]],
        prov: dict[str, str],
        ctx: dict[str, Any],
        c_inputs: dict[str, Any],
        period_id: str,
        period_type: str,
    ) -> list[dict[str, Any]]:
        """Reproduces legacy v1 registry outputs (Acceptance Criterion #7)."""
        common = dict(
            period_id=period_id,
            period_type=period_type,
            field_to_failed_checks=field_to_failed_checks,
            provenance_map=prov,
            context=ctx,
            case_inputs=c_inputs,
        )
        out: list[dict[str, Any]] = []

        # 1. DSCR v1: (ebitda - tax) / (interestExpense + currentPortionLongTermDebt)
        ebitda = v.get("ebitda")
        tax = v.get("tax")
        interest = v.get("interestExpense")
        cpltd = v.get("currentPortionLongTermDebt")
        missing = [f for f, x in (("ebitda", ebitda), ("interestExpense", interest)) if x is None]
        if missing:
            out.append(
                self._build_contract(
                    ratio_id="DSCR",
                    value=None,
                    candidates=["MISSING_INPUTS"],
                    missing_inputs=missing,
                    computed_inputs={"ebitda": ebitda, "tax": tax, "interestExpense": interest, "currentPortionLongTermDebt": cpltd},
                    input_fields=["ebitda", "tax", "interestExpense", "currentPortionLongTermDebt"],
                    **common,
                )
            )
        else:
            ds_v1 = float(interest) + float(cpltd or 0.0)
            val = round((float(ebitda) - float(tax or 0.0)) / ds_v1, 4) if ds_v1 != 0 else None
            out.append(
                self._build_contract(
                    ratio_id="DSCR",
                    value=val,
                    candidates=["DIVISION_BY_ZERO"] if ds_v1 == 0 else ["OK"],
                    missing_inputs=[],
                    computed_inputs={"ebitda": ebitda, "tax": tax, "interestExpense": interest, "currentPortionLongTermDebt": cpltd},
                    input_fields=["ebitda", "tax", "interestExpense", "currentPortionLongTermDebt"],
                    **common,
                )
            )

        # 2. LEVERAGE v1: (longTermDebt + shortTermBankDebt - cash) / ebitda
        ltd = v.get("longTermDebt")
        stbd = v.get("shortTermBankDebt")
        cash = v.get("cash")
        if ebitda is None:
            out.append(
                self._build_contract(
                    ratio_id="LEVERAGE",
                    value=None,
                    candidates=["MISSING_INPUTS"],
                    missing_inputs=["ebitda"],
                    computed_inputs={"longTermDebt": ltd, "shortTermBankDebt": stbd, "cash": cash, "ebitda": ebitda},
                    input_fields=["longTermDebt", "shortTermBankDebt", "cash", "ebitda"],
                    **common,
                )
            )
        else:
            nd_v1 = float(ltd or 0.0) + float(stbd or 0.0) - float(cash or 0.0)
            val = round(nd_v1 / float(ebitda), 4) if float(ebitda) > 0 else None
            out.append(
                self._build_contract(
                    ratio_id="LEVERAGE",
                    value=val,
                    candidates=["NEGATIVE_OR_ZERO_EBITDA"] if float(ebitda) <= 0 else ["OK"],
                    missing_inputs=[],
                    computed_inputs={"netDebt": nd_v1, "ebitda": ebitda},
                    input_fields=["longTermDebt", "shortTermBankDebt", "cash", "ebitda"],
                    **common,
                )
            )

        # 3. INTEREST_COVER v1
        ebit = v.get("ebit")
        missing_ic = [f for f, x in (("ebit", ebit), ("interestExpense", interest)) if x is None]
        if missing_ic:
            out.append(
                self._build_contract(
                    ratio_id="INTEREST_COVER",
                    value=None,
                    candidates=["MISSING_INPUTS"],
                    missing_inputs=missing_ic,
                    computed_inputs={"ebit": ebit, "interestExpense": interest},
                    input_fields=["ebit", "interestExpense"],
                    **common,
                )
            )
        else:
            val = round(float(ebit) / float(interest), 4) if float(interest) != 0 else None
            out.append(
                self._build_contract(
                    ratio_id="INTEREST_COVER",
                    value=val,
                    candidates=["DIVISION_BY_ZERO"] if float(interest) == 0 else ["OK"],
                    missing_inputs=[],
                    computed_inputs={"ebit": ebit, "interestExpense": interest},
                    input_fields=["ebit", "interestExpense"],
                    **common,
                )
            )

        # 4. SOLVENCY v1
        eq = v.get("equity")
        ta = v.get("totalAssets")
        missing_sol = [f for f, x in (("equity", eq), ("totalAssets", ta)) if x is None]
        if missing_sol:
            out.append(
                self._build_contract(
                    ratio_id="SOLVENCY",
                    value=None,
                    candidates=["MISSING_INPUTS"],
                    missing_inputs=missing_sol,
                    computed_inputs={"equity": eq, "totalAssets": ta},
                    input_fields=["equity", "totalAssets"],
                    **common,
                )
            )
        else:
            val = round(float(eq) / float(ta), 4) if float(ta) > 0 else None
            out.append(
                self._build_contract(
                    ratio_id="SOLVENCY",
                    value=val,
                    candidates=["DIVISION_BY_ZERO"] if float(ta) <= 0 else ["OK"],
                    missing_inputs=[],
                    computed_inputs={"equity": eq, "totalAssets": ta},
                    input_fields=["equity", "totalAssets"],
                    **common,
                )
            )

        # 5. CURRENT_RATIO v1
        tca = v.get("totalCurrentAssets")
        tcl = v.get("totalCurrentLiabilities")
        missing_cr = [f for f, x in (("totalCurrentAssets", tca), ("totalCurrentLiabilities", tcl)) if x is None]
        if missing_cr:
            out.append(
                self._build_contract(
                    ratio_id="CURRENT_RATIO",
                    value=None,
                    candidates=["MISSING_INPUTS"],
                    missing_inputs=missing_cr,
                    computed_inputs={"totalCurrentAssets": tca, "totalCurrentLiabilities": tcl},
                    input_fields=["totalCurrentAssets", "totalCurrentLiabilities"],
                    **common,
                )
            )
        else:
            val = round(float(tca) / float(tcl), 4) if float(tcl) > 0 else None
            out.append(
                self._build_contract(
                    ratio_id="CURRENT_RATIO",
                    value=val,
                    candidates=["DIVISION_BY_ZERO"] if float(tcl) <= 0 else ["OK"],
                    missing_inputs=[],
                    computed_inputs={"totalCurrentAssets": tca, "totalCurrentLiabilities": tcl},
                    input_fields=["totalCurrentAssets", "totalCurrentLiabilities"],
                    **common,
                )
            )

        # 6. WORKING_CAPITAL_DAYS v1
        rev = v.get("revenue")
        cogs = v.get("cogs")
        rec = v.get("receivables")
        inv = v.get("inventory")
        pay = v.get("tradePayables")
        v1_days = float(ctx.get("periodDays") or self.parameters.get("annual_period_days_default"))
        comp_wc: dict[str, Any] = {}
        if rev and rec is not None:
            comp_wc["DSO"] = round((float(rec) / float(rev)) * v1_days, 1)
        if cogs and inv is not None:
            comp_wc["DIO"] = round((float(inv) / float(cogs)) * v1_days, 1)
        if cogs and pay is not None:
            comp_wc["DPO"] = round((float(pay) / float(cogs)) * v1_days, 1)
        if "DSO" in comp_wc and "DIO" in comp_wc and "DPO" in comp_wc:
            comp_wc["CCC"] = round(comp_wc["DSO"] + comp_wc["DIO"] - comp_wc["DPO"], 1)
            val_wc: Optional[float] = comp_wc["CCC"]
            cand_wc = ["OK"]
            miss_wc: list[str] = []
        elif "DSO" in comp_wc or "DIO" in comp_wc:
            val_wc = comp_wc.get("DSO")
            cand_wc = ["PARTIAL"]
            miss_wc = []
        else:
            val_wc = None
            cand_wc = ["MISSING_INPUTS"]
            miss_wc = ["revenue", "receivables", "cogs"]
        out.append(
            self._build_contract(
                ratio_id="WORKING_CAPITAL_DAYS",
                value=val_wc,
                candidates=cand_wc,
                missing_inputs=miss_wc,
                computed_inputs=comp_wc,
                input_fields=["receivables", "revenue", "inventory", "cogs", "tradePayables"],
                **common,
            )
        )

        return out
