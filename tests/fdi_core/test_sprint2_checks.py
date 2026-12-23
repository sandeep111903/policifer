"""Sprint 2 unit tests for Locked Double-Entry Integrity Checks (C-01 through C-14)."""

from __future__ import annotations

import json
from pathlib import Path

from src.fdi_core.validation.checks import CHECK_SEVERITY, LockedAccountingValidator

GOLDEN_PATH = Path(__file__).resolve().parent / "golden_vectors" / "neutral_health_vectors.json"


def _load_gv01():
    data = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    gv1 = data["vectors"][0]["inputs"]
    curr = {k: v for k, v in gv1.items() if not k.startswith("prior_")}
    prior = {k[6:]: v for k, v in gv1.items() if k.startswith("prior_")}
    return curr, prior


def test_c01_through_c12_all_pass_on_degroot_fy2025_filing():
    curr, prior = _load_gv01()
    validator = LockedAccountingValidator()
    report = validator.run_all_checks(curr, prior_values=prior)

    by_id = {c.check_id: c for c in report.checks}
    assert len(by_id) == 14
    for cid in [f"C-{i:02d}" for i in range(1, 13)]:
        assert by_id[cid].status == "PASSED", f"{cid} expected PASSED, got {by_id[cid]}"
    assert by_id["C-13"].status == "SKIPPED"
    assert by_id["C-14"].status == "SKIPPED"
    assert report.tier1_blockers == []
    assert report.tier2_warnings == []
    assert report.failed_check_ids == []


def test_tier1_blockers_and_tier2_warnings_and_tier3_infos_classified():
    curr, prior = _load_gv01()
    # Introduce:
    # - C-01 TIER1_BLOCKER failure (grossMargin off by 20M)
    # - C-10 TIER1_BLOCKER failure (totalEquityAndLiabilities off by 10M)
    # - C-11 TIER2_WARNING failure (prior equity off by 5M)
    # - C-13 TIER3_INFO warning (recourse factoring advance > shortTermBankDebt)
    # - C-14 TIER3_INFO warning (reported netDebt diverges from derived netDebt)
    broken = {
        **curr,
        "grossMargin": "181650000",
        "totalEquityAndLiabilities": "378000000",
        "netDebt.reported_value": "50000000",
    }
    broken_prior = {**prior, "equity": "147060000"}
    validator = LockedAccountingValidator()
    report = validator.run_all_checks(
        broken,
        prior_values=broken_prior,
        case_inputs={
            "factoringAdvanceOutstanding": "25000000",
            "facilities": [{"product_type": "FACTORING", "recourse": True}],
        },
        derived_values={"netDebt": "69000000"},
    )

    assert "C-01" in report.tier1_blockers
    assert "C-10" in report.tier1_blockers
    assert "C-11" in report.tier2_warnings
    assert "C-13" in report.tier3_infos
    assert "C-14" in report.tier3_infos
    # TIER3_INFO warnings must NOT enter failed_check_ids or flag fields
    assert "C-13" not in report.failed_check_ids
    assert "C-14" not in report.failed_check_ids
    assert CHECK_SEVERITY["C-10"] == "TIER1_BLOCKER"
    assert CHECK_SEVERITY["C-13"] == "TIER3_INFO"


def test_c02_skipped_when_ebitda_derived_and_c04_proposes_other_financial_result():
    curr, _ = _load_gv01()
    # Remove otherFinancialResult (was -500000) so C-04 fails and proposes -500000
    mod = {**curr, "ebitda_source": "DERIVED", "otherFinancialResult": None, "resultBeforeTax": "30500000"}
    # Keep ebit=36.9M, finInc=1.8M, intExp=7.2M -> expected rbt=31.5M vs actual 30.5M -> diff -1.0M (> 0.5% tol)
    validator = LockedAccountingValidator()
    report = validator.run_all_checks(mod)
    by_id = {c.check_id: c for c in report.checks}

    assert by_id["C-02"].status == "SKIPPED"
    assert by_id["C-04"].status == "FAILED"
    assert report.proposals["otherFinancialResult"] == "-1000000"


def test_c10_resolves_ifrs_total_liabilities_alias_and_c12_blocks_invalid_subdebt():
    curr, _ = _load_gv01()
    # Supply IFRS totalLiabilities (= totalAssets - equity = 220M) instead of totalEquityAndLiabilities
    mod = {k: v for k, v in curr.items() if k != "totalEquityAndLiabilities"}
    mod["totalLiabilities"] = "220000000"
    # Break C-12: subordinatedDebt (60M) + leaseLiabilitiesNonCurrent (20M) > longTermDebt (65M)
    mod["subordinatedDebt"] = "60000000"
    mod["leaseLiabilitiesNonCurrent"] = "20000000"

    validator = LockedAccountingValidator()
    report = validator.run_all_checks(mod)
    by_id = {c.check_id: c for c in report.checks}

    assert by_id["C-10"].status == "PASSED"
    assert by_id["C-12"].status == "FAILED"
    assert "C-12" in report.tier1_blockers
