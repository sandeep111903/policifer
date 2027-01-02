"""Sprint 5.7 DMN Engine Guard, Jurisdiction Vectors, Formula Studio & Declarative Policy Rules Tests."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.fdi_core.adapters.kie_dmn_adapter import (
    DEFAULT_BASELINE_DMN_PATH,
    LocalReferenceDmnAdapter,
)
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.main import AppContainer, create_app
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.security.auth import ActorPrincipal
from src.fdi_core.validation.declarative_rules import (
    DeclarativeRuleSpec,
    analyze_policy_pack_lifecycle,
    compile_declarative_rules_to_dmn,
)
from src.fdi_core.validation.formula_studio import validate_formula_spec

JURISDICTION_VECTORS_PATH = (
    Path(__file__).resolve().parent / "golden_vectors" / "jurisdiction_and_overlay_vectors.json"
)


def _setup_tenant_client() -> tuple[AppContainer, TestClient, str]:
    container = build_memory_container()
    actors = {
        "plat_op": ActorPrincipal(sub="p1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="mfa", auth_age_seconds=10),
        "admin": ActorPrincipal(sub="a1", tenant_slug="f57bank", roles=frozenset({"ADMIN"}), acr="mfa", auth_age_seconds=10),
        "aud": ActorPrincipal(sub="aud1", tenant_slug="f57bank", roles=frozenset({"AUDITOR"}), acr="mfa", auth_age_seconds=10),
    }
    container.actor_resolver = lambda req: actors[req.headers["x-test-actor"]]
    client = TestClient(create_app(container))
    r_t = client.post(
        "/fdi-platform/v1/tenants",
        headers={"Host": "platform.api.localhost", "x-test-actor": "plat_op", "Idempotency-Key": str(uuid.uuid4())},
        json={
            "tenant_slug": "f57bank",
            "legal_name": "Formula Studio Bank N.V.",
            "country_code": "NL",
            "data_residency_mode": "SYNTHETIC_MVP",
            "first_admin_email": "admin@f57bank.nl",
        },
    )
    assert r_t.status_code == 201
    return container, client, r_t.json()["tenant_id"]


def test_g05_jurisdiction_and_overlay_golden_vectors_and_strict_edited_xml_guard() -> None:
    ref = LocalReferenceDmnAdapter(strict_bundled_only=True)
    suite = json.loads(JURISDICTION_VECTORS_PATH.read_text(encoding="utf-8"))

    for vec in suite["jurisdiction_vectors"]:
        res = ref.evaluate_dmn(model_key=vec["model_key"], inputs=vec["inputs"])
        assert res.status == "OK"
        for dk, ev in vec.get("expected_derived", {}).items():
            assert Decimal(str(res.derived[dk])) == Decimal(str(ev))
        for rk, eobj in vec.get("expected_ratios", {}).items():
            assert Decimal(str(res.ratios[rk]["value"])) == Decimal(str(eobj["value"]))
            assert res.ratios[rk]["status"] == eobj["status"]
        exp_meta = vec["expected_regulatory_metadata"]
        assert res.regulatory_metadata["pack_key"] == exp_meta["pack_key"]
        assert res.regulatory_metadata["goingConcernAssuranceFlag"] == exp_meta["goingConcernAssuranceFlag"]
        assert res.regulatory_metadata["statutoryAuditClassification"]["size_tier"] == exp_meta["statutoryAuditClassification"]["size_tier"]

    for ovec in suite["policy_overlay_vectors"]:
        ov = ref.evaluate_policy_overlay(model_key=ovec["model_key"], inputs=ovec["inputs"])
        assert ov.status == "OK"
        for rk, eobj in ovec["expected_ratios"].items():
            got = ov.ratios[rk]
            if eobj["value"] is None:
                assert got["value"] is None
            else:
                assert Decimal(str(got["value"])) == Decimal(str(eobj["value"]))
            assert got["status"] == eobj["status"]
            assert got["threshold_verdict"] == eobj["threshold_verdict"]
            assert got["threshold_verdict"] not in {"PASS", "BREACH"}

    # Strict guard refuses edited custom DMN on offline oracle -> requires Apache KIE DMN 1.5!
    edited = DEFAULT_BASELINE_DMN_PATH.read_text(encoding="utf-8").replace("neutral-health-ifrs", "custom-edited-dmn", 1)
    with pytest.raises(FdiProblemError) as exc:
        ref.evaluate_dmn(dmn_xml=edited, inputs={"revenue": "100"})
    assert exc.value.error_code == "KIE_ENGINE_REQUIRED_FOR_EDITED_DMN"


def test_g10_formula_studio_4layer_gates_and_api_endpoints() -> None:
    _container, client, _tid = _setup_tenant_client()
    h_adm = {"Host": "f57bank.api.localhost", "x-test-actor": "admin"}

    # 1. Catalog lists immutable IFRS defaults side-by-side
    r_cat = client.get("/fdi-core/v1/admin/formula-studio/catalog", headers=h_adm)
    assert r_cat.status_code == 200
    ids = {i["formula_id"] for i in r_cat.json()["items"]}
    assert "DSCR" in ids and "GUARANTEE_CAPITAL_RATIO" in ids

    # 2. Layer 1: Multi-hop circular dependency A -> B -> C -> A rejected 422 FORMULA_CYCLE_DETECTED
    r_cyc = client.post(
        "/fdi-core/v1/admin/formula-studio/validate",
        headers=h_adm,
        json={
            "formula_id": "customA",
            "expression": "customB + revenue",
            "existing_custom_formulas": {
                "customB": "customC * 2",
                "customC": "customA - ebitda",
            },
        },
    )
    assert r_cyc.status_code == 422
    assert r_cyc.json()["error_code"] == "FORMULA_CYCLE_DETECTED"

    # 3. Layer 2: Unit mismatch (revenue EUR + employeesFte FTE) rejected 422 FORMULA_UNIT_MISMATCH
    r_unit = client.post(
        "/fdi-core/v1/admin/formula-studio/validate",
        headers=h_adm,
        json={"formula_id": "badMetric", "expression": "revenue + employeesFte"},
    )
    assert r_unit.status_code == 422
    assert r_unit.json()["error_code"] == "FORMULA_UNIT_MISMATCH"

    # Valid cross-unit division (revenue EUR / employeesFte FTE -> CURRENCY_PER_FTE) succeeds!
    r_ok = client.post(
        "/fdi-core/v1/admin/formula-studio/validate",
        headers=h_adm,
        json={"formula_id": "revenuePerFte", "expression": "revenue / employeesFte"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["inferred_unit"] == "CURRENCY_PER_FTE"

    # 4. Layer 3: Locked accounting check C-01 cannot be modified (403)
    with pytest.raises(FdiProblemError) as exc_lock:
        validate_formula_spec(formula_id="C-01", expression="revenue - cogs")
    assert exc_lock.value.status == 403

    # 5. Layer 4: Create custom Formula Studio DMN draft & revert to immutable IFRS default
    r_draft = client.post(
        "/fdi-core/v1/admin/formula-studio/drafts",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"formula_id": "revenuePerFte", "expression": "revenue / employeesFte"},
    )
    assert r_draft.status_code == 201
    assert r_draft.json()["status"] == "DRAFT"
    assert r_draft.json()["dry_run_passed"] is True

    r_rev = client.post(
        "/fdi-core/v1/admin/formula-studio/revert/DSCR",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_rev.status_code == 201
    assert r_rev.json()["feel_expression"] == "REVERTED_TO_IMMUTABLE_IFRS_BASELINE"


def test_g11_g12_declarative_policy_rule_compiler_and_policy_pack_diff_and_lifecycle() -> None:
    container, client, tid = _setup_tenant_client()
    h_adm = {"Host": "f57bank.api.localhost", "x-test-actor": "admin"}

    # G-11: Compile declarative policy rules JSON -> validated OMG DMN 1.5 XML (zero PASS/BREACH!)
    r_comp = client.post(
        "/fdi-core/v1/admin/policy-packs/compile-rules",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "model_name": "bank-overlay-v2",
            "materiality_threshold_pct": "6.0",
            "rules": [
                {
                    "ratio_id": "CUSTOM_SOLVENCY",
                    "formula": "equity / totalAssets",
                    "direction": "HIGHER_IS_BETTER",
                    "within_reference_threshold": "0.25",
                    "advisory_reference_threshold": "0.18",
                    "exempt_if_field": "isFactoringOnly",
                    "uwc_clause": "POL-SOLV-01",
                },
                {
                    "ratio_id": "CUSTOM_LEVERAGE",
                    "formula": "grossDebt / ebitda",
                    "direction": "LOWER_IS_BETTER",
                    "within_reference_threshold": "3.5",
                    "advisory_reference_threshold": "4.5",
                    "uwc_clause": "POL-LEV-02",
                },
            ],
        },
    )
    assert r_comp.status_code == 201
    body = r_comp.json()
    assert body["draft_model_id"] is not None
    assert "WITHIN_REFERENCE" in body["dmn_xml"]
    assert "OUTSIDE_REFERENCE" in body["dmn_xml"]
    assert '"PASS"' not in body["dmn_xml"]
    assert '"BREACH"' not in body["dmn_xml"]

    # G-12: Lifecycle authority flags (TEST_PROXY vs AUTHORITATIVE) + missing companion detection
    life_test = analyze_policy_pack_lifecycle(
        name="TEST-CRP-001 Sample",
        status="DRAFT",
        indexed_texts=["See Business Rules UWC and Factoring Policy for details."],
        attached_companion_docs=["TEST-CRP-001.pdf"],
    )
    assert life_test["lifecycle_flag"] == "TEST_PROXY"
    assert "Business Rules UWC" in life_test["policy_undefined_companions"]
    assert "Factoring Policy" in life_test["policy_undefined_companions"]

    # Diff two policy packs via API
    xml_v1, sha_v1 = compile_declarative_rules_to_dmn(
        model_name="ov-v1",
        rules=[DeclarativeRuleSpec(ratio_id="CUSTOM_SOLVENCY", formula="equity / totalAssets", within_reference_threshold=Decimal("0.20"))],
    )
    m1 = container.dmn_models.create_draft(tid, model_key="ov-v1", layer="POLICY_OVERLAY", dmn_xml=xml_v1, xml_sha256=sha_v1, created_by_actor_id="a1")
    p1 = container.governance.create_policy_pack(
        tid,
        pack_code="POLICY-V1",
        document_language="en",
        effective_from="2025-01-01",
        dmn_model_id=m1.model_id,
        source_document_uris=[{"file_name": "p1.pdf"}],
        created_by_actor_id="a1",
    )

    p2 = container.governance.create_policy_pack(
        tid,
        pack_code="POLICY-V2",
        document_language="en",
        effective_from="2026-01-01",
        dmn_model_id=body["draft_model_id"],
        source_document_uris=[{"file_name": "p2.pdf"}],
        created_by_actor_id="a1",
    )

    r_diff = client.get(f"/fdi-core/v1/admin/policy-packs/{p1.policy_pack_id}/diff/{p2.policy_pack_id}", headers=h_adm)
    assert r_diff.status_code == 200
    diff_j = r_diff.json()
    assert diff_j["has_changes"] is True
    assert "CUSTOM_LEVERAGE" in diff_j["added_decisions"]
    assert "CUSTOM_SOLVENCY" in diff_j["changed_decisions"]
