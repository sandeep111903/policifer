"""Live Apache KIE DMN 1.5 CI Parity Suite (G-05, G-19, INC-23).

Runs against the real Java 21 Apache KIE DMN 1.5 service (`infra/dmn-service`) in GitHub Actions
(`kie-dmn-parity` job) whenever `FDI_INTEGRATION_KIE_DMN_URL` is set.
Always collected and Mypy type-checked locally via `@pytest.mark.skipif` (never `--ignore`d).

Proves:
  1. All 5 bundled OMG DMN 1.5 packs validate cleanly under KIE `DMNValidator`.
  2. All 22 IFRS Golden Vectors match 100.00% between live Apache KIE and `LocalReferenceDmnAdapter`.
  3. All jurisdiction (NL BW2, UK FRS 102, DE HGB) and Policy Overlay (including BCR_PROJECTED &
     neutral reference bands) Golden Vectors match 100.00% on live Apache KIE.
  4. An edited custom DMN XML evaluates on live Apache KIE with real changed outputs & non-empty
     Impact Diff vs baseline (eliminating the single-engine parity blind spot G-05).
"""

from __future__ import annotations

import json
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.fdi_core.adapters.kie_dmn_adapter import (
    ApacheKieDmnAdapter,
    LocalReferenceDmnAdapter,
    load_golden_vectors,
    run_golden_dry_run,
)
from src.fdi_core.validation.baseline_packs import (
    BASELINE_PACK_SPECS,
    POLICY_OVERLAY_TEMPLATE_PATH,
)

KIE_URL = os.getenv("FDI_INTEGRATION_KIE_DMN_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not KIE_URL,
    reason="Set FDI_INTEGRATION_KIE_DMN_URL to run live Apache KIE DMN 1.5 parity tests",
)

JURISDICTION_VECTORS_PATH = (
    Path(__file__).resolve().parent / "golden_vectors" / "jurisdiction_and_overlay_vectors.json"
)


def _dec_eq(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return str(a) == str(b)


def test_live_kie_readiness_and_all_five_bundled_dmn_packs_validate() -> None:
    resp = httpx.get(f"{KIE_URL.rstrip('/')}/q/health/ready", timeout=15.0)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "UP"
    for key in ("neutral-health-ifrs", "nl-bw2-sbr", "uk-frs102", "de-hgb", "policy-overlay-template"):
        assert key in body["bundled_models"]

    kie = ApacheKieDmnAdapter(base_url=KIE_URL)
    for spec in BASELINE_PACK_SPECS:
        val = kie.validate_dmn(spec.load_xml())
        assert val.valid is True, f"KIE validation failed for {spec.template_key}: {val.errors}"
        assert val.decision_count > 0

    ov_val = kie.validate_dmn(POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8"))
    assert ov_val.valid is True, f"KIE validation failed for policy-overlay-template: {ov_val.errors}"


def test_live_kie_matches_all_22_ifrs_golden_vectors_and_reference_oracle() -> None:
    kie = ApacheKieDmnAdapter(base_url=KIE_URL)
    ref = LocalReferenceDmnAdapter()
    vectors = load_golden_vectors()
    assert len(vectors) == 22

    for vec in vectors:
        k_res = kie.evaluate_dmn(model_key="neutral-health-ifrs", inputs=vec["inputs"])
        r_res = ref.evaluate_dmn(model_key="neutral-health-ifrs", inputs=vec["inputs"])
        assert k_res.status == "OK"
        for dk, ev in vec["expected"]["derived"].items():
            assert _dec_eq(k_res.derived.get(dk), ev), f"{vec['vector_id']} derived.{dk}: KIE={k_res.derived.get(dk)} exp={ev}"
            assert _dec_eq(k_res.derived.get(dk), r_res.derived.get(dk))
        for rk, eobj in vec["expected"]["ratios"].items():
            kobj = k_res.ratios.get(rk) or {}
            robj = r_res.ratios.get(rk) or {}
            assert _dec_eq(kobj.get("value"), eobj.get("value")), f"{vec['vector_id']} ratio.{rk}: KIE={kobj} exp={eobj}"
            assert kobj.get("status") == eobj.get("status")
            assert _dec_eq(kobj.get("value"), robj.get("value"))


def test_live_kie_matches_nl_uk_de_and_policy_overlay_golden_vectors() -> None:
    kie = ApacheKieDmnAdapter(base_url=KIE_URL)
    ref = LocalReferenceDmnAdapter()
    suite = json.loads(JURISDICTION_VECTORS_PATH.read_text(encoding="utf-8"))

    for vec in suite["jurisdiction_vectors"]:
        mk = vec["model_key"]
        k_res = kie.evaluate_dmn(model_key=mk, inputs=vec["inputs"])
        r_res = ref.evaluate_dmn(model_key=mk, inputs=vec["inputs"])
        assert k_res.status == "OK"
        for dk, ev in vec.get("expected_derived", {}).items():
            assert _dec_eq(k_res.derived.get(dk), ev), f"{vec['vector_id']} derived.{dk}"
            assert _dec_eq(k_res.derived.get(dk), r_res.derived.get(dk))
        for rk, eobj in vec.get("expected_ratios", {}).items():
            kobj = k_res.ratios.get(rk) or {}
            assert _dec_eq(kobj.get("value"), eobj.get("value")), f"{vec['vector_id']} {rk}: {kobj}"
            assert kobj.get("status") == eobj.get("status")
        exp_meta = vec.get("expected_regulatory_metadata", {})
        assert k_res.regulatory_metadata.get("pack_key") == exp_meta["pack_key"]
        assert k_res.regulatory_metadata.get("goingConcernAssuranceFlag") == exp_meta["goingConcernAssuranceFlag"]
        if "garantievermogenApplied" in exp_meta:
            assert k_res.regulatory_metadata.get("garantievermogenApplied") is exp_meta["garantievermogenApplied"]
        k_cls = k_res.regulatory_metadata.get("statutoryAuditClassification") or {}
        e_cls = exp_meta["statutoryAuditClassification"]
        assert k_cls.get("size_tier") == e_cls["size_tier"]
        assert k_cls.get("audit_required") is e_cls["audit_required"]

    for ovec in suite["policy_overlay_vectors"]:
        k_ov = kie.evaluate_policy_overlay(model_key=ovec["model_key"], inputs=ovec["inputs"])
        r_ov = ref.evaluate_policy_overlay(model_key=ovec["model_key"], inputs=ovec["inputs"])
        assert k_ov.status == "OK"
        for rk, eobj in ovec["expected_ratios"].items():
            kobj = k_ov.ratios.get(rk) or {}
            robj = r_ov.ratios.get(rk) or {}
            assert _dec_eq(kobj.get("value"), eobj.get("value")), f"{ovec['vector_id']} {rk}: KIE={kobj} exp={eobj}"
            assert kobj.get("status") == eobj.get("status")
            assert kobj.get("threshold_verdict") == eobj.get("threshold_verdict")
            assert kobj.get("threshold_verdict") not in {"PASS", "BREACH"}
            assert _dec_eq(kobj.get("value"), robj.get("value"))
            assert kobj.get("threshold_verdict") == robj.get("threshold_verdict")


def test_live_kie_evaluates_edited_custom_dmn_with_non_empty_impact_diff() -> None:
    kie = ApacheKieDmnAdapter(base_url=KIE_URL)
    base_xml = BASELINE_PACK_SPECS[0].load_xml()
    # Edit CURRENT_RATIO formula in DMN XML (multiply by 2) to prove KIE actually executes custom FEEL!
    assert "totalCurrentAssets / totalCurrentLiabilities" in base_xml
    edited_xml = base_xml.replace(
        "totalCurrentAssets / totalCurrentLiabilities",
        "(totalCurrentAssets / totalCurrentLiabilities) * 2",
        1,
    )
    report = run_golden_dry_run(
        engine=kie,
        candidate_xml=edited_xml,
        baseline_xml=base_xml,
        vectors=load_golden_vectors()[:2],
    )
    assert report["validation"]["valid"] is True
    assert len(report["impact_diff"]) >= 1
    diff_metrics = {c["metric"] for item in report["impact_diff"] for c in item["changes"]}
    assert "ratios.CURRENT_RATIO" in diff_metrics
