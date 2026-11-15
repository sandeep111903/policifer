import json
from pathlib import Path
import pytest
from src.fin.validation.checks import AccountingValidator
from src.fin.ratios.ratios import RatioCalculator

def test_golden_fastned_validation_and_ratios():
    golden_file = Path("tests/fin/golden/fastned_2025_expected.json")
    with open(golden_file, "r", encoding="utf-8") as f:
        golden = json.load(f)

    fields = golden["canonical_fields"]
    scale = golden["scale"]

    # 1. Test Accounting checks
    validator = AccountingValidator(tolerance=scale * 5)
    balance_res = validator.validate_balance_sheet(fields)
    assert balance_res["status"] == "PASSED", f"Balance check failed: {balance_res}"

    pnl_results = validator.validate_pnl_chain(fields)
    for res in pnl_results:
        assert res["status"] == "PASSED", f"P&L chain check failed: {res}"

    # 2. Test Ratio Calculations
    calculator = RatioCalculator()
    ratios = {r["ratio_id"]: r for r in calculator.compute_all_ratios(fields)}

    # Equity ratio (formerly Solvency)
    solv = ratios["EQUITY_RATIO"]
    assert solv["status"] == "OK"
    assert round(solv["value"], 4) == golden["expected_ratios"]["solvency"]

    # Deprecated alias SOLVENCY also resolves to EQUITY_RATIO
    solv_alias = calculator.compute_ratio("SOLVENCY", fields)
    assert round(solv_alias["value"], 4) == golden["expected_ratios"]["solvency"]
    assert "DEPRECATED_ALIAS" in solv_alias["secondary_flags"]

    # Current ratio
    curr = ratios["CURRENT_RATIO"]
    assert curr["status"] == "OK"
    assert round(curr["value"], 2) == golden["expected_ratios"]["current_ratio"]

    # Working capital days
    wc = ratios["WORKING_CAPITAL_DAYS"]
    assert wc["status"] == "OK"
    assert round(wc["computed_inputs"]["DSO"], 1) == golden["expected_ratios"]["working_capital_dso"]
    assert round(wc["computed_inputs"]["DIO"], 1) == golden["expected_ratios"]["working_capital_dio"]
    assert round(wc["computed_inputs"]["DPO"], 1) == golden["expected_ratios"]["working_capital_dpo"]
