"""Sprint 5 Phase 1 Verification Tests:
- All 4 curated jurisdiction baseline packs (`neutral-health-ifrs`, `nl-bw2-sbr`, `uk-frs102`, `de-hgb`):
  - 100% `<inputData>` covered by the 93 v2.0 canonical seed fields
  - 100% Golden Vector parity (22/22) on all 11 derived fields and 21 universal health ratios
  - Exact statutory audit classification (NL BW2, UK CA2006, DE HGB §267/§316), ISA 570 going concern,
    NL garantievermogen, DE Anlagendeckung I
- Layer 2 `policy-overlay-template.dmn`:
  - Authoritative `Policy_v1.63.pdf` BCR formula `(NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)`
  - Factoring `EXEMPT_IF`, cyclical vs non-cyclical leverage bands, `UWC-06` debtor concentration,
    statement timeliness, operating history, and `governanceConfig` parsing
- Pack resolution (`country_code`, `primary_gaap`) and XML decision diff / conflict detection
"""

from __future__ import annotations

import re
from decimal import Decimal

from src.fdi_core.adapters.kie_dmn_adapter import (
    LocalReferenceDmnAdapter,
    run_golden_dry_run,
    validate_dmn_xml_safe,
)
from src.fdi_core.validation.baseline_packs import (
    BASELINE_PACK_SPECS,
    BASELINE_PACKS_BY_KEY,
    POLICY_OVERLAY_TEMPLATE_PATH,
    compute_policy_overlay_reference,
    compute_regional_baseline_reference,
    diff_dmn_xml,
    extract_governance_config_from_xml,
    resolve_baseline_pack,
)
from src.fdi_core.validation.canonical_seed import ALL_CANONICAL_FIELD_IDS


def test_all_four_baseline_packs_cover_canonical_seed_and_pass_22_golden_vectors() -> None:
    engine = LocalReferenceDmnAdapter()
    base_xml = BASELINE_PACKS_BY_KEY["neutral-health-ifrs"].load_xml()

    assert [p.template_key for p in BASELINE_PACK_SPECS] == [
        "neutral-health-ifrs",
        "nl-bw2-sbr",
        "uk-frs102",
        "de-hgb",
    ]

    for spec in BASELINE_PACK_SPECS:
        xml = spec.load_xml()
        sha, model_name, ns, dec_cnt, inp_cnt = validate_dmn_xml_safe(xml)
        assert len(sha) == 64
        assert model_name == spec.template_key
        assert ns and spec.template_key in ns
        assert dec_cnt >= 33
        assert inp_cnt >= 48

        raw_inputs = set(re.findall(r'<(?:dmn:)?inputData[^>]*name="([^"]+)"', xml))
        normalized = {n.removeprefix("prior_") for n in raw_inputs}
        missing = sorted(normalized - ALL_CANONICAL_FIELD_IDS)
        assert missing == [], f"{spec.template_key} has non-canonical inputs: {missing}"

        report = run_golden_dry_run(engine=engine, candidate_xml=xml, baseline_xml=base_xml)
        assert report["validation"]["valid"] is True
        assert report["golden_summary"]["total_vectors"] == 22
        assert report["golden_summary"]["passed_vectors"] == 22
        assert report["golden_summary"]["parity_pct"] == "100.00"
        assert report["impact_diff"] == []


def test_pack_resolution_for_nl_uk_de_and_ifrs_fallback() -> None:
    assert resolve_baseline_pack("NL", "DUTCH_GAAP").template_key == "nl-bw2-sbr"
    assert resolve_baseline_pack("GB", "UK_GAAP").template_key == "uk-frs102"
    assert resolve_baseline_pack("DE", "HGB").template_key == "de-hgb"
    assert resolve_baseline_pack("NL", "IFRS").template_key == "neutral-health-ifrs"
    assert resolve_baseline_pack("FR", "FRENCH_GAAP").template_key == "neutral-health-ifrs"
    assert resolve_baseline_pack("DE", "LOCAL_GAAP").template_key == "de-hgb"


def test_nl_uk_de_statutory_audit_and_regulatory_decisions() -> None:
    # 1. NL Book 2 BW: 2-of-3 exceeded (>7.5M assets, >=50 FTE) => MEDIUM_LARGE, audit_required=True
    nl_med = compute_regional_baseline_reference(
        "nl-bw2-sbr",
        {
            "totalAssets": "8000000",
            "revenue": "10000000",
            "employeesFte": "50",
            "subordinatedDebt": "250000",
            "subordinated_to_bank": True,
            "assuranceType": "COMPILED",
        },
    )
    meta_nl = nl_med["regulatory_metadata"]
    assert meta_nl["statutoryAuditClassification"]["size_tier"] == "MEDIUM_LARGE"
    assert meta_nl["statutoryAuditClassification"]["audit_required"] is True
    assert meta_nl["goingConcernAssuranceFlag"] == "UNAUDITED_REQUIRED_AUDIT"
    assert meta_nl["garantievermogenApplied"] is True

    # NL Micro (<450k assets, <900k revenue, <10 FTE)
    nl_micro = compute_regional_baseline_reference(
        "nl-bw2-sbr",
        {"totalAssets": "400000", "revenue": "800000", "employeesFte": "5"},
    )
    assert nl_micro["regulatory_metadata"]["statutoryAuditClassification"]["size_tier"] == "MICRO"
    assert nl_micro["regulatory_metadata"]["goingConcernAssuranceFlag"] == "CLEAN"

    # 2. UK CA2006 s.382/s.477: strictly >50 FTE (50 is NOT exceeded in UK, whereas 51 IS)
    uk_50 = compute_regional_baseline_reference(
        "uk-frs102",
        {"totalAssets": "8000000", "revenue": "10000000", "employeesFte": "50"},
    )
    assert uk_50["regulatory_metadata"]["statutoryAuditClassification"]["size_tier"] == "SMALL"
    assert uk_50["regulatory_metadata"]["statutoryAuditClassification"]["audit_required"] is False

    uk_51 = compute_regional_baseline_reference(
        "uk-frs102",
        {
            "totalAssets": "8000000",
            "revenue": "10000000",
            "employeesFte": "51",
            "assuranceType": "AUDITED",
            "goingConcernParagraph": True,
        },
    )
    assert uk_51["regulatory_metadata"]["statutoryAuditClassification"]["size_tier"] == "MEDIUM_LARGE"
    assert uk_51["regulatory_metadata"]["goingConcernAssuranceFlag"] == "QUALIFIED_OR_GOING_CONCERN"

    # 3. DE HGB §267/§316 + Anlagendeckung I
    de_res = compute_regional_baseline_reference(
        "de-hgb",
        {
            "totalAssets": "9000000",
            "revenue": "18000000",
            "employeesFte": "40",
            "equity": "2000000",
            "tangibleFixedAssets": "1500000",
            "intangibleFixedAssets": "300000",
            "financialFixedAssets": "200000",
            "assuranceType": "AUDITED",
        },
    )
    assert de_res["regulatory_metadata"]["statutoryAuditClassification"]["size_tier"] == "MITTELGROSS_GROSS"
    assert de_res["regulatory_metadata"]["statutoryAuditClassification"]["audit_required"] is True
    assert de_res["regulatory_metadata"]["goingConcernAssuranceFlag"] == "CLEAN"
    assert de_res["ratios"]["ANLAGENDECKUNG_I"] == {"value": "1.0000", "status": "OK"}


def test_policy_overlay_template_authoritative_bcr_and_governance_config() -> None:
    xml = POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8")
    _, name, _, dec_cnt, inp_cnt = validate_dmn_xml_safe(xml)
    assert name == "policy-overlay-template"
    assert dec_cnt == 9
    assert inp_cnt == 20

    gov = extract_governance_config_from_xml(xml)
    assert gov["materiality_threshold_pct"] == Decimal("5.0")
    assert "postFinancingInterest" in gov["bcr_sensitive_fields"]

    engine = LocalReferenceDmnAdapter()
    # Policy_v1.63 BCR = (NW 120 + AS_H 80 + R_H 40 - PO 20 + C_H 10) / (R_N 50 + AL_N 100 + O 30) = 230 / 180 = 1.2778 => WITHIN_REFERENCE
    res = engine.evaluate_policy_overlay(
        inputs={
            "netResult": "120000",
            "depreciation": "80000",
            "interestExpense": "40000",
            "projectedNetResult": "135000",
            "projectedDepreciation": "80000",
            "projectedInterestExpense": "35000",
            "privateWithdrawals": "20000",
            "profitNormalizationCorrection": "10000",
            "postFinancingInterest": "50000",
            "postFinancingPrincipalRepayments": "100000",
            "otherAnnualObligations": "30000",
            "grossDebt": "1200000",
            "ebitda": "350000",
            "isCyclicalSector": True,
            "largestDebtorExposure": "300000",
            "debtorBookTotal": "1000000",
            "figuresAgeMonths": "20",
            "operatingHistoryYears": "2",
        },
        dmn_xml=xml,
    )
    assert res.status == "OK"
    assert res.governance["materiality_threshold_pct"] == "5.0"
    assert res.ratios["BCR_HISTORICAL"] == {
        "value": "1.2778",
        "status": "OK",
        "threshold_verdict": "WITHIN_REFERENCE",
        "uwc_clause": "UWC-BCR-REF-120",
    }
    # BCR_PROJECTED = (135 + 80 + 35 - 20 + 10) / 180 = 240 / 180 = 1.3333 => WITHIN_REFERENCE (G-11)
    assert res.ratios["BCR_PROJECTED"] == {
        "value": "1.3333",
        "status": "OK",
        "threshold_verdict": "WITHIN_REFERENCE",
        "uwc_clause": "UWC-BCRP-REF-120",
    }
    # 1200/350 = 3.4286 => cyclical ADVISORY_REFERENCE (3.0 < x <= 4.0)
    assert res.ratios["DEBT_TO_EBITDA_POLICY"]["threshold_verdict"] == "ADVISORY_REFERENCE"
    assert res.ratios["DEBT_TO_EBITDA_POLICY"]["uwc_clause"] == "UWC-LEV-CYC"
    # 300/1000 = 0.30 > 0.25 => UWC-06 OUTSIDE_REFERENCE
    assert res.ratios["DEBTOR_CONCENTRATION"]["threshold_verdict"] == "OUTSIDE_REFERENCE"
    assert res.ratios["DEBTOR_CONCENTRATION"]["uwc_clause"] == "UWC-06"
    assert res.ratios["FIGURES_TIMELINESS_MONTHS"]["threshold_verdict"] == "ADVISORY_REFERENCE"
    assert res.ratios["OPERATING_HISTORY_YEARS"]["threshold_verdict"] == "ADVISORY_REFERENCE"

    # Factoring-only BCR EXEMPT_IF -> NOT_APPLICABLE_EXEMPT
    fact_res = compute_policy_overlay_reference({"isFactoringOnly": True}, dmn_xml=xml)
    assert fact_res["ratios"]["BCR_HISTORICAL"]["status"] == "EXEMPT"
    assert fact_res["ratios"]["BCR_HISTORICAL"]["threshold_verdict"] == "NOT_APPLICABLE_EXEMPT"
    assert fact_res["ratios"]["BCR_PROJECTED"]["threshold_verdict"] == "NOT_APPLICABLE_EXEMPT"


def test_dmn_xml_diff_detects_tenant_vs_platform_conflicts() -> None:
    base = BASELINE_PACKS_BY_KEY["neutral-health-ifrs"].load_xml()
    nl = BASELINE_PACKS_BY_KEY["nl-bw2-sbr"].load_xml()
    tenant_edit = base.replace("decimal(grossMargin / revenue, 4)", "decimal(grossMargin / revenue, 6)")
    platform_v2 = base.replace("decimal(grossMargin / revenue, 4)", "decimal(grossMargin / revenue, 5)")

    diff_nl = diff_dmn_xml(base, nl)
    assert "statutoryAuditClassification" in diff_nl["added_decisions"]
    assert diff_nl["has_conflicts"] is False

    diff_conflict = diff_dmn_xml(tenant_edit, platform_v2, original_base_xml=base)
    assert diff_conflict["has_conflicts"] is True
    assert diff_conflict["conflicts"][0]["decision_name"] == "GROSS_MARGIN_PCT"
