import logging
from pathlib import Path
import pytest
import yaml

from src.fin.mapping.assemble import resolve_field_alias
from src.fin.narrative import (
    generate_field_narrative,
    generate_ratio_narrative,
    generate_report_narrative,
)
from src.fin.ratios.ratios import RatioCalculator
from src.fin.validation.checks import AccountingValidator, compute_derived_fields


def _t1_inputs() -> tuple[dict[str, float], dict[str, dict], dict[str, object]]:
    """Section 8.1 Test Vector T1 — healthy company (EUR thousands, 12-month FINAL, periodDays=365)."""
    values = {
        "revenue": 10000.0,
        "cogs": 6000.0,
        "grossMargin": 4000.0,
        "staffCosts": 1500.0,
        "otherOperatingExpenses": 1000.0,
        "ebitda": 1500.0,
        "depreciation": 300.0,
        "ebit": 1200.0,
        "financialIncome": 10.0,
        "interestExpense": 200.0,
        "resultBeforeTax": 1010.0,
        "tax": 250.0,
        "netResult": 760.0,
        "intangibleFixedAssets": 200.0,
        "tangibleFixedAssets": 3000.0,
        "financialFixedAssets": 100.0,
        "inventory": 1200.0,
        "tradeReceivables": 1400.0,
        "otherReceivables": 200.0,
        "receivables": 1600.0,
        "cash": 500.0,
        "totalCurrentAssets": 3300.0,
        "totalAssets": 6600.0,
        "equity": 2400.0,
        "provisions": 200.0,
        "longTermDebt": 2000.0,
        "subordinatedDebt": 500.0,
        "leaseLiabilitiesNonCurrent": 0.0,
        "otherNonCurrentLiabilities": 0.0,
        "shortTermBankDebt": 400.0,
        "currentPortionLongTermDebt": 300.0,
        "currentPortionLeaseLiabilities": 0.0,
        "tradePayables": 900.0,
        "otherCurrentLiabilities": 400.0,
        "totalCurrentLiabilities": 2000.0,
        "totalEquityAndLiabilities": 6600.0,
        "netOperatingCashFlow": 1100.0,
        "capitalExpenditure": 350.0,
    }
    attributes = {
        "subordinatedDebt": {"subordinated_to_bank": True},
        "ebitda": {"ebitda_source": "REPORTED"},
    }
    context = {
        "currency": "EUR",
        "reportingScale": "thousands",
        "periodDays": 365,
        "periodType": "FINAL",
        "isCyclicalSector": False,
    }
    return values, attributes, context


def test_t1_healthy_company_checks_derived_and_all_ratios():
    """Section 8.1: Test vector T1 — healthy company."""
    values, attributes, context = _t1_inputs()
    enriched, _, derived_missing = compute_derived_fields(
        values, attributes=attributes, context=context
    )
    assert "grossDebt" not in derived_missing
    assert enriched["grossDebt"] == 2700.0
    assert enriched["netDebt"] == 2200.0
    assert enriched["debtService"] == 500.0

    validator = AccountingValidator()
    chk_report = validator.run_all_checks(
        enriched, attributes=attributes, context=context
    )
    checks = chk_report["checks"]
    flagged = chk_report["flagged_fields"]
    chk_map = {c["check_id"]: c for c in checks}
    for cid in ["C-01", "C-02", "C-03", "C-04", "C-05", "C-06", "C-07", "C-08", "C-09", "C-10", "C-12"]:
        assert chk_map[cid]["status"] == "PASSED", f"{cid} failed: {chk_map[cid]}"
    assert flagged == set()

    calc = RatioCalculator()
    ratios = calc.compute_all_ratios(
        values, attributes=attributes, context=context, period_id="FY2025"
    )
    rmap = {r["ratio_id"]: r for r in ratios}

    assert rmap["DSCR"]["value"] == 3.0
    assert rmap["DSCR"]["status"] == "OK"
    assert rmap["DSCR_AFTER_TAX"]["value"] == 2.5
    assert rmap["DEBT_TO_EBITDA"]["value"] == 1.8
    assert rmap["NET_DEBT_TO_EBITDA"]["value"] == 1.4667
    assert rmap["INTEREST_COVER"]["value"] == 6.0
    assert rmap["EQUITY_RATIO"]["value"] == 0.3636
    assert rmap["CURRENT_RATIO"]["value"] == 1.65

    wc = rmap["WORKING_CAPITAL_DAYS"]
    assert wc["status"] == "OK"
    assert wc["sub_metrics"]["DSO"]["value"] == 51.1
    assert wc["sub_metrics"]["DIO"]["value"] == 73.0
    assert wc["sub_metrics"]["DPO"]["value"] == 54.75
    assert wc["sub_metrics"]["CCC"]["value"] == 69.35
    assert wc["value"] == 69.35

    assert rmap["QUICK_RATIO"]["value"] == 1.05
    assert rmap["GROSS_MARGIN_PCT"]["value"] == 0.4
    assert rmap["EBITDA_MARGIN"]["value"] == 0.15
    assert rmap["NET_MARGIN"]["value"] == 0.076
    assert rmap["STAFF_COST_RATIO"]["value"] == 0.15
    assert rmap["GUARANTEE_CAPITAL_RATIO"]["value"] == 0.4394
    assert rmap["TANGIBLE_SOLVENCY"]["value"] == 0.3438
    assert rmap["DEBT_TO_EQUITY"]["value"] == 1.125
    assert rmap["CASH_CONVERSION"]["value"] == 0.7333
    assert rmap["FREE_CASH_FLOW"]["value"] == 750.0
    assert rmap["CAPEX_TO_DEPRECIATION"]["value"] == 1.1667


def test_t1_regression_old_registry_version_reproduction():
    """Section 8.1 & 9.7: Re-running engine with older registry_version reproduces old outputs."""
    values, attributes, context = _t1_inputs()
    calc_v1 = RatioCalculator(registry_version="2026-10-01.0")
    ratios_v1 = {
        r["ratio_id"]: r
        for r in calc_v1.compute_all_ratios(values, attributes=attributes, context=context)
    }
    assert ratios_v1["DSCR"]["value"] == 2.5
    assert ratios_v1["LEVERAGE"]["value"] == 1.2667
    assert ratios_v1["SOLVENCY"]["value"] == 0.3636


def test_t2_h1_period_uses_period_days():
    """Section 8.2: Test vector T2 — H1 period (periodDays = 182)."""
    values, attributes, context = _t1_inputs()
    values["revenue"] = 5000.0
    values["cogs"] = 3000.0
    values["grossMargin"] = 2000.0
    values["staffCosts"] = 750.0
    values["otherOperatingExpenses"] = 500.0
    values["ebitda"] = 750.0
    values["depreciation"] = 150.0
    values["ebit"] = 600.0
    values["resultBeforeTax"] = 410.0
    values["tax"] = 100.0
    values["netResult"] = 310.0
    context["periodDays"] = 182
    context["periodType"] = "INTERIM_H1"

    calc = RatioCalculator()
    wc = calc.compute_ratio(
        "WORKING_CAPITAL_DAYS", values, attributes=attributes, context=context
    )
    assert wc["status"] == "OK"
    assert wc["sub_metrics"]["DSO"]["value"] == 50.96


def test_t3_negative_ebitda_restructuring_case():
    """Section 8.3: Test vector T3 — negative EBITDA (restructuring case)."""
    values, attributes, context = _t1_inputs()
    # Adjust P&L to stay consistent with ebitda = -1316, depreciation = 300, ebit = -1616
    values["staffCosts"] = 4316.0
    values["ebitda"] = -1316.0
    values["depreciation"] = 300.0
    values["ebit"] = -1616.0
    values["resultBeforeTax"] = -1806.0
    values["tax"] = 0.0
    values["netResult"] = -1806.0

    calc = RatioCalculator()
    rmap = {
        r["ratio_id"]: r
        for r in calc.compute_all_ratios(values, attributes=attributes, context=context)
    }

    assert rmap["DEBT_TO_EBITDA"]["status"] == "NEGATIVE_OR_ZERO_EBITDA"
    assert rmap["DEBT_TO_EBITDA"]["value"] is None
    assert rmap["NET_DEBT_TO_EBITDA"]["status"] == "NEGATIVE_OR_ZERO_EBITDA"
    assert rmap["NET_DEBT_TO_EBITDA"]["value"] is None
    assert rmap["DSCR"]["value"] == -2.632
    assert rmap["DSCR"]["status"] == "NEGATIVE_NUMERATOR"
    assert rmap["INTEREST_COVER"]["value"] == -8.08
    assert rmap["INTEREST_COVER"]["status"] == "NEGATIVE_EBIT"
    assert rmap["CASH_CONVERSION"]["status"] == "NEGATIVE_OR_ZERO_EBITDA"
    assert rmap["CASH_CONVERSION"]["value"] is None
    assert rmap["DEBT_TO_EQUITY"]["status"] == "OK"
    assert rmap["DEBT_TO_EQUITY"]["value"] == 1.125


def test_t4_net_cash():
    """Section 8.4: Test vector T4 — net cash."""
    values, attributes, context = _t1_inputs()
    values["cash"] = 3000.0
    values["totalCurrentAssets"] = 5800.0
    values["tangibleFixedAssets"] = 500.0

    enriched, _, _ = compute_derived_fields(values, attributes=attributes, context=context)
    assert enriched["netDebt"] == -300.0

    calc = RatioCalculator()
    rmap = {
        r["ratio_id"]: r
        for r in calc.compute_all_ratios(values, attributes=attributes, context=context)
    }
    assert rmap["NET_DEBT_TO_EBITDA"]["status"] == "NET_CASH"
    assert rmap["NET_DEBT_TO_EBITDA"]["value"] is None
    assert rmap["DEBT_TO_EBITDA"]["status"] == "OK"
    assert rmap["DEBT_TO_EBITDA"]["value"] == 1.8


def test_t5_missing_current_portion():
    """Section 8.5: Test vector T5 — missing currentPortionLongTermDebt."""
    values, attributes, context = _t1_inputs()
    del values["currentPortionLongTermDebt"]

    validator = AccountingValidator()
    chk_report = validator.run_all_checks(values, attributes=attributes, context=context)
    c09 = next(c for c in chk_report["checks"] if c["check_id"] == "C-09")
    assert c09["status"] == "FAILED"

    calc = RatioCalculator()
    rmap = {
        r["ratio_id"]: r
        for r in calc.compute_all_ratios(values, attributes=attributes, context=context)
    }
    for rid in ["DSCR", "DSCR_AFTER_TAX", "DEBT_TO_EBITDA", "NET_DEBT_TO_EBITDA"]:
        assert rmap[rid]["status"] == "MISSING_INPUTS", f"{rid} got {rmap[rid]}"
        assert "currentPortionLongTermDebt" in rmap[rid]["missing_inputs"]
        assert rmap[rid]["value"] is None


def test_t6_double_count_old_definition():
    """Section 8.6: Test vector T6 — double count in shortTermBankDebt."""
    values, attributes, context = _t1_inputs()
    values["shortTermBankDebt"] = 700.0  # overdraft 400 + current portion 300 double-counted
    values["totalCurrentLiabilities"] = 2000.0

    validator = AccountingValidator()
    chk_report = validator.run_all_checks(values, attributes=attributes, context=context)
    c09 = next(c for c in chk_report["checks"] if c["check_id"] == "C-09")
    assert c09["status"] == "FAILED"
    assert abs(c09["residual"]) == 300.0

    calc = RatioCalculator()
    rmap = {
        r["ratio_id"]: r
        for r in calc.compute_all_ratios(values, attributes=attributes, context=context)
    }
    for rid in ["DEBT_TO_EBITDA", "NET_DEBT_TO_EBITDA", "CURRENT_RATIO", "QUICK_RATIO", "DEBT_TO_EQUITY"]:
        assert rmap[rid]["status"] == "INPUT_CHECK_FAILED", f"{rid} got {rmap[rid]}"
        assert "C-09" in rmap[rid]["failed_checks"]


def test_t7_bcr_worked_example():
    """Section 8.7: Test vector T7 — BCR worked example (TEST-CRP-002 §A.7)."""
    values, attributes, context = _t1_inputs()
    case_inputs = {
        "facilities": [
            {"facility_id": "F1", "product_type": "TERM_LOAN", "committed_amount": 1_500_000.0}
        ],
        "bcr_netOperatingCashflow": 320_000.0,
        "bcr_assetSaleProceedsCommitted": 0.0,
        "bcr_reservesReleased": 0.0,
        "bcr_headroomBuffer": 50_000.0,
        "bcr_payouts": 0.0,
        "bcr_capitalInjectionCommitted": 0.0,
        "bcr_requiredRepayments": 345_000.0,
        "bcr_assetLeaseRepayments": 0.0,
        "bcr_otherObligations": 25_000.0,
    }
    calc = RatioCalculator()
    bcr = calc.compute_ratio(
        "BCR_HISTORICAL",
        values,
        attributes=attributes,
        context=context,
        case_inputs=case_inputs,
    )
    assert bcr["status"] == "OK"
    assert bcr["value"] == 0.7297
    assert bcr["policy_threshold"]["operator"] == ">="
    assert bcr["policy_threshold"]["value"] == 1.20


def test_t8_factoring_only():
    """Section 8.8: Test vector T8 — factoring only."""
    values, attributes, context = _t1_inputs()
    case_inputs = {
        "facilities": [
            {"facility_id": "FAC-1", "product_type": "FACTORING", "committed_amount": 1_000_000.0, "recourse": True}
        ],
        "largestDebtorExposure": 200.0,
        "debtorBookTotal": 1000.0,
    }
    calc = RatioCalculator()
    rmap = {
        r["ratio_id"]: r
        for r in calc.compute_all_ratios(
            values, attributes=attributes, context=context, case_inputs=case_inputs
        )
    }
    assert rmap["BCR_HISTORICAL"]["status"] == "NOT_APPLICABLE"
    assert rmap["BCR_PROJECTED"]["status"] == "NOT_APPLICABLE"
    assert rmap["DEBTOR_CONCENTRATION"]["status"] == "OK"
    assert rmap["DEBTOR_CONCENTRATION"]["value"] == 0.20


def test_t9_deprecated_aliases(caplog):
    """Section 8.9: Test vector T9 — deprecated aliases LEVERAGE, SOLVENCY, totalLiabilities."""
    values, attributes, context = _t1_inputs()
    calc = RatioCalculator()

    lev = calc.compute_ratio("LEVERAGE", values, attributes=attributes, context=context)
    assert lev["ratio_id"] == "NET_DEBT_TO_EBITDA"
    assert lev["value"] == 1.4667
    assert "DEPRECATED_ALIAS" in lev["secondary_flags"]

    sol = calc.compute_ratio("SOLVENCY", values, attributes=attributes, context=context)
    assert sol["ratio_id"] == "EQUITY_RATIO"
    assert sol["value"] == 0.3636
    assert "DEPRECATED_ALIAS" in sol["secondary_flags"]

    with caplog.at_level(logging.WARNING):
        resolved, was_dep = resolve_field_alias("totalLiabilities")
    assert resolved == "totalEquityAndLiabilities"
    assert was_dep is True
    assert any("deprecated" in rec.message.lower() for rec in caplog.records)


def test_t10_undefined_cyclical_flag():
    """Section 8.10: Test vector T10 — undefined cyclical flag."""
    values, attributes, context = _t1_inputs()
    context["isCyclicalSector"] = None

    calc = RatioCalculator()
    dte = calc.compute_ratio("DEBT_TO_EBITDA", values, attributes=attributes, context=context)
    assert dte["value"] == 1.8
    assert dte["status"] == "POLICY_UNDEFINED"
    assert dte["policy_threshold"] is None
    assert "G-6" in dte["policy_gap"]


def test_acceptance_criteria_registry_and_code_invariants():
    """Section 9: Verify registry completeness, no hardcoded 365, and output contract."""
    ratios_file = Path(__file__).resolve().parents[2] / "src" / "fin" / "ratios" / "ratios.py"
    code_text = ratios_file.read_text(encoding="utf-8")
    assert "365" not in code_text, "ratios.py must not contain hard-coded 365"

    calc = RatioCalculator()
    values, attributes, context = _t1_inputs()
    outputs = calc.compute_all_ratios(values, attributes=attributes, context=context)
    assert len(outputs) == 26

    for out in outputs:
        assert out["ratio_id"] in calc.ratios_cfg
        for required_key in (
            "formula_id",
            "registry_version",
            "status",
            "computed_inputs",
            "input_provenance",
        ):
            assert required_key in out
        # Never returns PASS or FAIL
        assert out["status"] not in ("PASS", "FAIL")


def test_narratives_field_and_report_rules():
    """
    Verify field narratives and top-level report narrative:
    - Always have definition and document location
    - Avoid mentioning policy
    - Mention consistency check details and provide instructions without check codes (C-01..C-14)
    - State that confidence score is the only parameter applicable for manual override
    - Top-level report narrative highlights Top 5 Highlights across all documents within 500 words
    - Ratio narratives remain unchanged (< 100 words)
    """
    import re
    values, attributes, context = _t1_inputs()
    enriched, _, _ = compute_derived_fields(values, attributes=attributes, context=context)
    calc = RatioCalculator()
    ratios = calc.compute_all_ratios(enriched, attributes=attributes, context=context)

    for fid, val in enriched.items():
        if not isinstance(val, (int, float)):
            continue
        fn = generate_field_narrative(
            fid,
            val,
            "FY2025",
            field_type="DERIVED" if fid in ("grossDebt", "netDebt", "debtService") else "EXTRACTED",
            scale="thousands",
            source_document_name="annual_report_2025.pdf",
            source_page=42,
            raw_label=fid,
            confidence=0.95,
            failed_checks=["C-01"] if fid == "revenue" else [],
        )
        assert "Definition:" in fn
        assert "\nDocument location:" in fn
        assert "\nConsistency check:" in fn
        assert "\nInstructions:" in fn
        assert "confidence score is the only parameter applicable for manual override" in fn.lower()
        assert "policy" not in fn.lower(), f"Field narrative for {fid} mentioned policy: {fn}"
        assert not re.search(r"\bC-\d{2}\b", fn), f"Field narrative for {fid} contained check code: {fn}"
        assert len(fn.split()) <= 250

    for r in ratios:
        rn = generate_ratio_narrative(r)
        assert len(rn.split()) < 100, f"Ratio narrative for {r['ratio_id']} exceeded 100 words"

    rep_n = generate_report_narrative(
        "C-TEST-01",
        {"FY2025": enriched},
        {"FY2025": ratios},
        {"FY2025": [{"check_id": "C-01", "status": "FAILED"}]},
        documents=[{"file_name": "annual_report_2025.pdf", "page_count": 120}],
        field_sources={"revenue": {"source_document_name": "annual_report_2025.pdf", "source_page": 42}},
    )
    for idx in range(1, 6):
        assert f"\nHighlight {idx}" in rep_n
    assert "policy" not in rep_n.lower()
    assert not re.search(r"\bC-\d{2}\b", rep_n)
    assert "confidence score is the only parameter applicable for manual override" in rep_n.lower()
    assert len(rep_n.split()) <= 250, "Report narrative exceeded 250 words"


def test_document_category_classification_all_six_types():
    """
    Verify classify_document_category maps documents into the 6 required categories:
    1. Annual accounts (Signed annual accounts, audited or compiled)
    2. Interim figures (Year-to-date, quarterly or monthly management figures)
    3. Latest estimate (Expected result for the current year)
    4. Business plan (Strategy, turnaround plan, assumptions behind the forecast)
    5. Transaction data (Account statements or transaction export used by the risk model)
    6. FinancialForecast (Forecast P&L, balance sheet and cash flow, one file per scenario)
    """
    from src.fin.preprocess.detect import classify_document_category

    assert classify_document_category("2025-annual-report-final_fastned.pdf")[1:] == (
        "Annual accounts",
        "Signed annual accounts, audited or compiled",
    )
    assert classify_document_category("CTP.N.V.-H1-2026-Interim-Financial-Statements.pdf")[1:] == (
        "Interim figures",
        "Year-to-date, quarterly or monthly management figures",
    )
    assert classify_document_category("Company_Latest_Estimate_2026.pdf")[1:] == (
        "Latest estimate",
        "Expected result for the current year",
    )
    assert classify_document_category("Turnaround_Business_Plan_2026_2028.pdf")[1:] == (
        "Business plan",
        "Strategy, turnaround plan, assumptions behind the forecast",
    )
    assert classify_document_category("Bank_Account_Statements_Transaction_Export_2025.pdf")[1:] == (
        "Transaction data",
        "Account statements or transaction export used by the risk model",
    )
    assert classify_document_category("Scenario_Base_FinancialForecast_2026_2029.pdf")[1:] == (
        "FinancialForecast",
        "Forecast P&L, balance sheet and cash flow, one file per scenario",
    )
