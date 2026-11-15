import pytest
from src.fin.validation.checks import AccountingValidator

def test_balance_sheet_validation_pass():
    val = AccountingValidator(tolerance=1.0)
    values = {
        "totalAssets": 10_000_000.0,
        "totalLiabilities": 10_000_000.0,
    }
    res = val.validate_balance_sheet(values)
    assert res["status"] == "PASSED"

def test_balance_sheet_validation_fail():
    val = AccountingValidator(tolerance=1.0)
    values = {
        "totalAssets": 10_000_000.0,
        "totalLiabilities": 9_500_000.0,
    }
    res = val.validate_balance_sheet(values)
    assert res["status"] == "FAILED"
    assert res["diff"] == 500_000.0

def test_pnl_chain_reconciliation():
    val = AccountingValidator(tolerance=1.0)
    values = {
        "revenue": 10_000_000.0,
        "cogs": 6_000_000.0,
        "grossMargin": 4_000_000.0,
        "ebitda": 2_000_000.0,
        "depreciation": 500_000.0,
        "ebit": 1_500_000.0,
        "resultBeforeTax": 1_200_000.0,
        "tax": 300_000.0,
        "netResult": 900_000.0,
    }
    results = val.validate_pnl_chain(values)
    for r in results:
        assert r["status"] == "PASSED", f"Check {r['check']} failed"
