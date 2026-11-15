import pytest
from src.fin.ratios.ratios import RatioCalculator


def test_dscr_calculation_v2_and_after_tax():
    calc = RatioCalculator()
    values = {
        "ebitda": 2_500_000.0,
        "tax": 500_000.0,
        "interestExpense": 400_000.0,
        "currentPortionLongTermDebt": 600_000.0,
        "currentPortionLeaseLiabilities": 0.0,
    }
    res_dscr = calc.compute_ratio("DSCR", values)
    assert res_dscr["status"] == "OK"
    # Policy v2: 2.5M / (0.4M + 0.6M) = 2.5
    assert res_dscr["value"] == 2.5

    res_after_tax = calc.compute_ratio("DSCR_AFTER_TAX", values)
    assert res_after_tax["status"] == "OK"
    # Analysis after-tax: (2.5M - 0.5M) / 1.0M = 2.0
    assert res_after_tax["value"] == 2.0


def test_dscr_missing_principal_repayment():
    calc = RatioCalculator()
    # Missing currentPortionLongTermDebt must NEVER default to 0
    values = {
        "ebitda": 2_500_000.0,
        "tax": 500_000.0,
        "interestExpense": 400_000.0,
    }
    res = calc.compute_ratio("DSCR", values)
    assert res["status"] == "MISSING_INPUTS"
    assert "currentPortionLongTermDebt" in res["missing_inputs"]
    assert res["value"] is None


def test_equity_ratio_and_current_ratio():
    calc = RatioCalculator()
    values = {
        "equity": 4_000_000.0,
        "totalAssets": 10_000_000.0,
        "totalCurrentAssets": 3_000_000.0,
        "totalCurrentLiabilities": 1_500_000.0,
    }
    eq_ratio = calc.compute_ratio("EQUITY_RATIO", values)
    assert eq_ratio["status"] == "OK"
    assert eq_ratio["value"] == 0.40

    solv_alias = calc.compute_ratio("SOLVENCY", values)
    assert solv_alias["value"] == 0.40
    assert "DEPRECATED_ALIAS" in solv_alias["secondary_flags"]

    curr = calc.compute_ratio("CURRENT_RATIO", values)
    assert curr["status"] == "OK"
    assert curr["value"] == 2.0


def test_debt_to_ebitda_and_interest_cover():
    calc = RatioCalculator()
    values = {
        "longTermDebt": 5_000_000.0,
        "shortTermBankDebt": 1_000_000.0,
        "currentPortionLongTermDebt": 0.0,
        "cash": 2_000_000.0,
        "ebitda": 2_000_000.0,
        "ebit": 1_500_000.0,
        "interestExpense": 300_000.0,
    }
    net_lev = calc.compute_ratio("NET_DEBT_TO_EBITDA", values)
    assert net_lev["status"] == "OK"
    assert net_lev["value"] == 2.0

    ic = calc.compute_ratio("INTEREST_COVER", values)
    assert ic["status"] == "OK"
    assert ic["value"] == 5.0
