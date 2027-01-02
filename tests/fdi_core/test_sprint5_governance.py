"""Sprint 5 End-to-End Governance, Jurisdiction Baselines, Benchmark Suite, Policy RAG, Overlay, Prompts & Platform Lifecycle Tests."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi import Request
from fastapi.testclient import TestClient

from src.fdi_core.main import create_app
from src.fdi_core.ports.case_ports import PeriodFinancialState
from src.fdi_core.ports.governance_ports import PlatformTemplateRecord
from src.fdi_core.ports.interfaces import ActorPrincipal
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.validation.baseline_packs import POLICY_OVERLAY_TEMPLATE_PATH


def _build_env() -> tuple[Any, TestClient, dict[str, ActorPrincipal], str]:
    container = build_memory_container()
    actors: dict[str, ActorPrincipal] = {
        "plat_op": ActorPrincipal(sub="plat-op-1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="mfa", auth_age_seconds=10),
        "admin": ActorPrincipal(sub="admin-1", tenant_slug="nlbank", roles=frozenset({"ADMIN"}), acr="mfa", auth_age_seconds=10),
        "admin_nomfa": ActorPrincipal(sub="admin-1", tenant_slug="nlbank", roles=frozenset({"ADMIN"}), acr="pwd", auth_age_seconds=10),
        "cro": ActorPrincipal(sub="cro-1", tenant_slug="nlbank", roles=frozenset({"CREDIT_RISK_OFFICER"}), acr="mfa", auth_age_seconds=10),
        "fs1": ActorPrincipal(sub="fs-1", tenant_slug="nlbank", roles=frozenset({"FINANCIAL_SPECIALIST"}), acr="mfa", auth_age_seconds=10, allowed_portfolios=frozenset({"SME_NL"})),
        "fs2": ActorPrincipal(sub="fs-2", tenant_slug="nlbank", roles=frozenset({"FINANCIAL_SPECIALIST"}), acr="mfa", auth_age_seconds=10, allowed_portfolios=frozenset({"SME_NL"})),
        "auditor": ActorPrincipal(sub="aud-1", tenant_slug="nlbank", roles=frozenset({"AUDITOR"}), acr="mfa", auth_age_seconds=10),
    }

    def _resolver(req: Request) -> ActorPrincipal:
        key = req.headers.get("x-test-actor", "admin")
        return actors[key]

    container.actor_resolver = _resolver
    app = create_app(container)
    client = TestClient(app)

    # Create NL tenant via Platform Control Plane
    r_create = client.post(
        "/fdi-platform/v1/tenants",
        headers={"x-test-actor": "plat_op", "Idempotency-Key": str(uuid.uuid4())},
        json={
            "tenant_slug": "nlbank",
            "legal_name": "NL Corporate Bank N.V.",
            "country_code": "NL",
            "default_language": "nl",
            "supported_languages": ["nl", "en"],
            "data_residency_mode": "SYNTHETIC_MVP",
            "first_admin_email": "admin@nlbank.example",
        },
    )
    assert r_create.status_code == 201
    tid = r_create.json()["tenant_id"]

    h_adm = {"Host": "nlbank.api.localhost", "x-test-actor": "admin"}
    # Tab 2 AUTO_CREATE (P1-6)
    r_st = client.put(
        "/fdi-core/v1/admin/onboarding/storage",
        headers=h_adm,
        json={
            "provision_mode": "AUTO_CREATE",
            "provider": "AWS_S3",
            "repository_name": "fdi-nlbank-docs",
            "region": "eu-central-1",
            "base_prefix": "nlbank/",
            "object_lock_mode": "GOVERNANCE",
            "credential_secret": "dummy_local_only_s3_cred_secret",
        },
    )
    assert r_st.status_code == 200
    assert "fdi-nlbank-docs" in container.storage.created_buckets

    # Tab 3 AI endpoints
    role_models = {
        "PARSER": "docling-v2",
        "LLM": "Mistral-Small-3.2-24B-Instruct",
        "VLM": "Qwen/Qwen2.5-VL-7B-Instruct",
        "EMBEDDING": "BAAI/bge-m3",
    }
    for role, model_id in role_models.items():
        r_ai = client.put(
            f"/fdi-core/v1/admin/onboarding/ai-endpoints/{role}",
            headers=h_adm,
            json={
                "provider_type": "MODAL_HTTPS",
                "endpoint_url": f"https://nlbank-{role.lower()}.modal.run",
                "model_id": model_id,
                "api_key": "dummy_local_only_ai_api_key_1234",
            },
        )
        assert r_ai.status_code == 200

    # Tab 4 Defaults -> auto-resolves nl-bw2-sbr + benchmark segments
    r_def = client.put(
        "/fdi-core/v1/admin/onboarding/defaults",
        headers=h_adm,
        json={
            "primary_gaap": "DUTCH_GAAP",
            "default_currency": "EUR",
            "fiscal_year_convention": "CALENDAR",
            "target_segments": ["FOOD_AGRI", "FACTORING"],
            "dry_run_tolerance_pct": "1.5",
        },
    )
    assert r_def.status_code == 200
    d_body = r_def.json()
    assert d_body["baseline_pack_key"] == "nl-bw2-sbr"
    assert d_body["baseline_release_tag"] == "v1.0.0"
    assert d_body["assigned_golden_vectors"] >= 6

    # Tab 6 Go-Live via OnboardingGoLiveWorkflow (P1-6)
    r_act = client.post(
        "/fdi-core/v1/admin/onboarding/activate",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_act.status_code == 200
    assert r_act.json()["status"] == "ACTIVE"
    assert r_act.json()["temporal_workflow_id"].startswith("fdi-golive-nlbank-")

    return container, client, actors, tid


def test_s5_2_baseline_packs_clone_submit_upgrade_diff_and_cro_4eyes() -> None:
    container, client, _actors, _tid = _build_env()
    h_adm = {"Host": "nlbank.api.localhost", "x-test-actor": "admin"}
    h_cro = {"Host": "nlbank.api.localhost", "x-test-actor": "cro"}

    r_list = client.get("/fdi-core/v1/admin/baseline-packs", headers=h_adm)
    assert r_list.status_code == 200
    keys = [p["template_key"] for p in r_list.json()["packs"]]
    assert set(keys) == {"neutral-health-ifrs", "nl-bw2-sbr", "uk-frs102", "de-hgb"}

    r_uk = client.get("/fdi-core/v1/admin/baseline-packs/uk-frs102", headers=h_adm)
    assert r_uk.status_code == 200
    assert "Turnover" in r_uk.json()["synonym_pack"]["revenue"]
    assert "<definitions" in r_uk.json()["dmn_xml"]

    r_act = client.get("/fdi-core/v1/admin/baseline-packs/active/current", headers=h_adm)
    assert r_act.status_code == 200
    assert r_act.json()["platform_template_key"] == "nl-bw2-sbr"
    assert r_act.json()["upgrade_available"] is False

    # Clone de-hgb into DRAFT -> submit before dry-run fails 422 DRY_RUN_REQUIRED
    r_clone = client.post(
        "/fdi-core/v1/admin/baseline-packs/de-hgb/clone",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={},
    )
    assert r_clone.status_code == 201
    draft_id = r_clone.json()["model_id"]

    r_sub_nodry = client.post(
        f"/fdi-core/v1/admin/dmn-models/{draft_id}/submit",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Attempt submit before dry run"},
    )
    assert r_sub_nodry.status_code == 422 and r_sub_nodry.json()["error_code"] == "DRY_RUN_REQUIRED"

    # Dry-run -> submit -> Admin cannot self-approve -> CRO approves -> active switches to de-hgb!
    r_dry = client.post(f"/fdi-core/v1/admin/dmn-models/{draft_id}/dry-run", headers=h_adm)
    assert r_dry.status_code == 200 and r_dry.json()["golden_summary"]["parity_pct"] == "100.00"

    r_sub = client.post(
        f"/fdi-core/v1/admin/dmn-models/{draft_id}/submit",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Promote DE HGB baseline pack after 100% Golden Vector dry-run"},
    )
    assert r_sub.status_code == 202
    appr_id = r_sub.json()["approval_id"]

    r_self = client.post(
        f"/fdi-core/v1/approvals/{appr_id}/decide",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Admin self-approve attempt"},
    )
    assert r_self.status_code == 403

    r_cro = client.post(
        f"/fdi-core/v1/approvals/{appr_id}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "CRO approved DE HGB pack"},
    )
    assert r_cro.status_code == 200 and r_cro.json()["status"] == "APPROVED"

    # Publish v2 platform release for de-hgb -> upgrade_available=True -> upgrade -> CRO reject then approve
    de_v1 = container.governance.get_platform_template("de-hgb", version=1)
    v2_xml = de_v1.dmn_xml.replace("7500000", "8000000")
    container.governance.add_platform_template_for_test(
        PlatformTemplateRecord(
            template_key="de-hgb",
            version=2,
            release_tag="v2.0.0",
            country_code="DE",
            primary_gaap="HGB",
            effective_from="2027-01-01",
            effective_to=None,
            dmn_xml=v2_xml,
            xml_sha256=hashlib.sha256(v2_xml.encode("utf-8")).hexdigest(),
            source_references=de_v1.source_references,
            synonym_pack=de_v1.synonym_pack,
        )
    )
    r_act2 = client.get("/fdi-core/v1/admin/baseline-packs/active/current", headers=h_adm)
    assert r_act2.status_code == 200
    assert r_act2.json()["upgrade_available"] is True
    assert "statutoryAuditClassification" in r_act2.json()["diff_preview"]["modified_decisions"]

    r_upg = client.post(
        "/fdi-core/v1/admin/baseline-packs/upgrade",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"target_template_key": "de-hgb", "target_version": 2, "rationale": "Upgrade to 2027 HGB statutory threshold pack"},
    )
    assert r_upg.status_code == 202
    upg_appr = r_upg.json()["approval_id"]
    upg_draft = r_upg.json()["draft_model_id"]

    # Reject resets draft back to DRAFT
    r_rej = client.post(
        f"/fdi-core/v1/approvals/{upg_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "REJECT", "rationale": "Need dry-run impact memo first"},
    )
    assert r_rej.status_code == 200 and r_rej.json()["status"] == "REJECTED"
    assert container.dmn_models.get_model(_tid, upg_draft).status == "DRAFT"


def test_s5_3_benchmark_suite_synthesis_pin_snapshot_and_champion_challenger() -> None:
    container, client, _actors, tid = _build_env()
    h_adm = {"Host": "nlbank.api.localhost", "x-test-actor": "admin"}
    h_fs1 = {"Host": "nlbank.api.localhost", "x-test-actor": "fs1"}

    r_suite = client.get("/fdi-core/v1/admin/benchmark-suite", headers=h_adm)
    assert r_suite.status_code == 200
    assert r_suite.json()["target_segments"] == ["FOOD_AGRI", "FACTORING"]

    r_cfg = client.put(
        "/fdi-core/v1/admin/benchmark-suite/config",
        headers=h_adm,
        json={"target_segments": ["SME_GENERAL", "STARTER"], "dry_run_tolerance_pct": "2.5"},
    )
    assert r_cfg.status_code == 200 and r_cfg.json()["dry_run_tolerance_pct"] == "2.5"

    # Unbalanced custom profile rejected by locked C-10!
    r_bad = client.post(
        "/fdi-core/v1/admin/benchmark-suite/profiles",
        headers=h_adm,
        json={
            "name": "Unbalanced Test Co",
            "segment": "CUSTOM",
            "inputs": {"totalAssets": "1000000", "totalEquityAndLiabilities": "700000", "revenue": "500000"},
        },
    )
    assert r_bad.status_code == 422 and r_bad.json()["error_code"] == "BENCHMARK_PROFILE_UNBALANCED"

    # Balanced custom profile passes C-01..C-14 & gets deterministic DMN ratios
    r_good = client.post(
        "/fdi-core/v1/admin/benchmark-suite/profiles",
        headers=h_adm,
        json={
            "name": "Balanced NL SME",
            "segment": "SME_GENERAL",
            "inputs": {
                "revenue": "2000000", "cogs": "1200000", "grossMargin": "800000",
                "ebitda": "300000", "depreciation": "50000", "ebit": "250000",
                "interestExpense": "25000", "resultBeforeTax": "225000", "tax": "50000", "netResult": "175000",
                "totalAssets": "1500000", "totalEquityAndLiabilities": "1500000", "equity": "600000",
                "periodDays": "365",
            },
        },
    )
    assert r_good.status_code == 201 and r_good.json()["checks_passed"] is True
    assert r_good.json()["expected_ratios"]["EQUITY_RATIO"]["value"] == "0.4000"
    prof_id = r_good.json()["profile_id"]

    # LLM-synthesized zero-PII candidate profiles strictly gated by C-01..C-14 + DMN math
    r_syn = client.post(
        "/fdi-core/v1/admin/benchmark-suite/synthesize",
        headers=h_adm,
        json={"segment": "FOOD_AGRI", "scenario_hint": "stressed dairy farm", "count": 2, "auto_pin": True},
    )
    assert r_syn.status_code == 200
    assert len(r_syn.json()["candidates"]) == 2
    assert all(c["checks_passed"] for c in r_syn.json()["candidates"])

    # Freeze a real Verified Snapshot and pin it for Champion-vs-Challenger back-testing
    cp = container.cases.create_counterparty(tid, {"legal_name": "Bench BV", "country_code": "NL", "portfolio_id": "SME_NL"})
    case = container.cases.create_case(tid, {"counterparty_id": cp.counterparty_id, "portfolio_id": "SME_NL", "requested_periods": ["FY2025"]}, created_by="fs-1")
    container.cases.save_period_financials(
        tid,
        case.case_id,
        [
            PeriodFinancialState(
                period_label="FY2025",
                scenario="ACTUAL",
                currency="EUR",
                scale="1",
                extracted_fields={"revenue": "3000000", "cogs": "1800000", "grossMargin": "1200000", "equity": "900000", "totalAssets": "2000000", "totalEquityAndLiabilities": "2000000"},
                field_bboxes={},
                derived_fields={"grossDebt": "500000"},
                ratios={"EQUITY_RATIO": {"value": "0.4500", "status": "OK"}},
                validation_report={"checks": []},
                dmn_model_name="nl-bw2-sbr",
                dmn_xml_sha256="a" * 64,
            )
        ],
    )
    cur_c = container.cases.get_case(tid, case.case_id)
    assert cur_c is not None
    r_frz = client.post(
        f"/fdi-core/v1/cases/{case.case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_c.row_version}"'},
        json={"signoff_note": "Verified FY2025 statutory accounts"},
    )
    assert r_frz.status_code == 201
    snap_id = r_frz.json()["snapshot_id"]

    r_pin = client.post(
        "/fdi-core/v1/admin/benchmark-suite/pin-snapshot",
        headers=h_adm,
        json={"snapshot_id": snap_id, "label": "Bench BV FY2025"},
    )
    assert r_pin.status_code == 201 and r_pin.json()["source"] == "PINNED_SNAPSHOT"

    # Run DMN dry-run -> Champion-vs-Challenger benchmark_diff persisted on report
    r_clone = client.post(
        "/fdi-core/v1/admin/baseline-packs/nl-bw2-sbr/clone",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"model_key": "nl-custom-bench"},
    )
    did = r_clone.json()["model_id"]
    r_dry = client.post(f"/fdi-core/v1/admin/dmn-models/{did}/dry-run", headers=h_adm)
    assert r_dry.status_code == 200
    saved_rep = container.dmn_models.get_model(tid, did).golden_vector_report
    assert saved_rep is not None and len(saved_rep.get("benchmark_diff") or []) == 4

    r_del = client.delete(f"/fdi-core/v1/admin/benchmark-suite/profiles/{prof_id}", headers=h_adm)
    assert r_del.status_code == 200 and r_del.json()["deleted"] is True


def test_s5_4_s5_5_policy_v163_rag_overlay_dynamic_materiality_and_fail_closed() -> None:
    container, client, _actors, tid = _build_env()
    h_adm = {"Host": "nlbank.api.localhost", "x-test-actor": "admin"}
    h_cro = {"Host": "nlbank.api.localhost", "x-test-actor": "cro"}
    h_fs1 = {"Host": "nlbank.api.localhost", "x-test-actor": "fs1"}

    # Reject > 250 MiB upload intent
    r_big = client.post(
        "/fdi-core/v1/admin/policy-packs/upload-intent",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "pack_code": "POLICY-V163",
            "file_name": "huge.pdf",
            "size_bytes": 262_144_001,
            "sha256": "a" * 64,
            "mime_type": "application/pdf",
        },
    )
    assert r_big.status_code == 422

    # Prepare golden Policy_v1.63.pdf pages (reads real file if present in repo!)
    pdf_path = Path(__file__).resolve().parents[2] / "Policy" / "Policy_v1.63.pdf"
    pdf_bytes = pdf_path.read_bytes() if pdf_path.exists() else b"%PDF-1.4 Policy_v1.63 BCR"
    pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()

    # Custom Policy Overlay DMN with tenant-governed 10.0% materiality threshold
    overlay_xml = POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8").replace(
        "materiality_threshold_pct: 5.0",
        "materiality_threshold_pct: 10.0",
    )

    r_int = client.post(
        "/fdi-core/v1/admin/policy-packs/upload-intent",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "pack_code": "POLICY-V163",
            "file_name": "Policy_v1.63.pdf",
            "size_bytes": len(pdf_bytes),
            "sha256": pdf_sha,
            "mime_type": "application/pdf",
            "document_language": "en",
            "effective_from": "2026-01-01",
            "dmn_xml": overlay_xml,
        },
    )
    assert r_int.status_code == 201
    pp_id = r_int.json()["policy_pack_id"]
    obj_key = r_int.json()["storage_object_key"]

    # Confirm upload -> PolicyRagIngestionWorkflow indexes chunks
    sample_pages = [
        "Chapter 4 Credit Risk Policy\n4.2 Historical Banking Capacity Ratio (BCR) = (NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O). Forecast triggers at 1.10, 1.15, 1.20, 1.30.",
        "Chapter 6 Factoring\nFactoring is not permitted for Retail customers and is governed by the separate Factoring Policy. Debtor concentration UWC-06 maximum 25%.",
        "Chapter 7 Timeliness\nAnnual figures older than 24 months require updated financial statements and interim figures.",
    ]
    r_conf = client.post(
        f"/fdi-core/v1/admin/policy-packs/{pp_id}/confirm",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "storage_object_key": obj_key,
            "sha256": pdf_sha,
            "file_name": "Policy_v1.63.pdf",
            "inline_text_pages": sample_pages,
        },
    )
    assert r_conf.status_code == 202
    assert r_conf.json()["status"] == "COMPLETED"
    assert r_conf.json()["chunk_count"] >= 3

    # Multilingual Policy RAG Search + optional Regulatory Reference
    r_srch = client.post(
        "/fdi-core/v1/policy-packs/search",
        headers=h_fs1,
        json={"query": "Banking Capacity Ratio BCR forecast triggers", "include_regulatory_reference": True, "top_k": 5},
    )
    assert r_srch.status_code == 200
    assert r_srch.json()["total_hits"] >= 1
    assert "Policy_v1.63.pdf" in r_srch.json()["hits"][0]["citation_label"]

    # Submit Policy Pack -> CRO approves -> activates Policy Pack + 10.0% Policy Overlay DMN!
    r_sub = client.post(
        f"/fdi-core/v1/admin/policy-packs/{pp_id}/submit",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Activate authoritative Policy_v1.63 pack and 10% materiality overlay"},
    )
    assert r_sub.status_code == 202
    pp_appr = r_sub.json()["approval_id"]

    r_dec = client.post(
        f"/fdi-core/v1/approvals/{pp_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "CRO approved Policy_v1.63 overlay"},
    )
    assert r_dec.status_code == 200 and r_dec.json()["status"] == "APPROVED"

    # Q1/A1 & M5: Materiality policy now reads 10.0% + dynamic BCR fields from active Policy Overlay DMN!
    r_mat = client.get("/fdi-core/v1/admin/materiality-policy", headers=h_fs1)
    assert r_mat.status_code == 200
    assert r_mat.json()["source"] == "POLICY_OVERLAY_DMN"
    assert r_mat.json()["materiality_threshold_pct"] == 10.0
    assert "postFinancingInterest" in r_mat.json()["bcr_sensitive_fields"]

    # Create case with financials, test 8% override (<= 10% => APPLIED directly!) + fail-closed!
    cp = container.cases.create_counterparty(tid, {"legal_name": "Overlay BV", "country_code": "NL", "portfolio_id": "SME_NL"})
    case = container.cases.create_case(tid, {"counterparty_id": cp.counterparty_id, "portfolio_id": "SME_NL", "requested_periods": ["FY2025"]}, created_by="fs-1")
    container.cases.save_period_financials(
        tid,
        case.case_id,
        [
            PeriodFinancialState(
                period_label="FY2025",
                scenario="ACTUAL",
                currency="EUR",
                scale="1",
                extracted_fields={
                    "netResult": "120000", "depreciation": "80000", "interestExpense": "40000",
                    "ebitda": "350000", "otherOperatingExpenses": "100000",
                },
                field_bboxes={},
                derived_fields={"grossDebt": "1200000"},
                ratios={},
                validation_report={"checks": []},
                dmn_model_name="nl-bw2-sbr",
                dmn_xml_sha256="b" * 64,
            )
        ],
    )

    # 8% override on non-BCR field under 10% DMN threshold -> APPLIED immediately (200)!
    cur_case = container.cases.get_case(tid, case.case_id)
    assert cur_case is not None
    r_ov8 = client.post(
        f"/fdi-core/v1/cases/{case.case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_case.row_version}"'},
        json={"period_label": "FY2025", "field_id": "otherOperatingExpenses", "new_value": "108000", "why_rationale": "Reclassify 8k consulting invoice from notes"},
    )
    assert r_ov8.status_code == 200 and r_ov8.json()["status"] == "APPLIED"

    # Fail-closed test: if overlay DMN evaluation fails, even a 1% edit requires peer approval (202)!
    cur_v = container.cases.get_case(tid, case.case_id).row_version
    with patch.object(container.dmn_engine, "evaluate_policy_overlay", side_effect=RuntimeError("DMN timeout")):
        r_fc = client.post(
            f"/fdi-core/v1/cases/{case.case_id}/overrides",
            headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_v}"'},
            json={"period_label": "FY2025", "field_id": "otherOperatingExpenses", "new_value": "109000", "why_rationale": "Small 1k adjustment during DMN outage"},
        )
    assert r_fc.status_code == 202
    assert "OVERLAY_DMN_UNAVAILABLE_FAIL_CLOSED" in r_fc.json()["materiality_reasons"]

    # S5-5: Async PATCH /cases/{id}/overlay -> 202 Accepted -> persists Policy_v1.63 BCR ratios on GET /financials!
    cur_v = container.cases.get_case(tid, case.case_id).row_version
    r_ovl = client.patch(
        f"/fdi-core/v1/cases/{case.case_id}/overlay",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_v}"'},
        json={
            "overlay_enabled": True,
            "policy_pack_id": pp_id,
            "case_inputs": {
                "postFinancingInterest": "50000",
                "postFinancingPrincipalRepayments": "100000",
                "otherAnnualObligations": "30000",
                "isCyclicalSector": False,
                "figuresAgeMonths": "12",
                "operatingHistoryYears": "5",
            },
        },
    )
    assert r_ovl.status_code == 202 and r_ovl.json()["overlay_enabled"] is True

    r_fin = client.get(f"/fdi-core/v1/cases/{case.case_id}/financials", headers=h_fs1)
    assert r_fin.status_code == 200
    po_ratios = r_fin.json()["periods"][0]["policy_overlay_ratios"]
    # (120 + 80 + 40) / (50 + 100 + 30) = 240 / 180 = 1.3333 => WITHIN_REFERENCE (G-06 neutral bands)
    assert po_ratios["BCR_HISTORICAL"]["value"] == "1.3333"
    assert po_ratios["BCR_HISTORICAL"]["threshold_verdict"] == "WITHIN_REFERENCE"

    # Toggle overlay OFF clears overlay ratios
    cur_v = container.cases.get_case(tid, case.case_id).row_version
    r_off = client.patch(
        f"/fdi-core/v1/cases/{case.case_id}/overlay",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_v}"'},
        json={"overlay_enabled": False},
    )
    assert r_off.status_code == 202
    assert client.get(f"/fdi-core/v1/cases/{case.case_id}/financials", headers=h_fs1).json()["periods"][0]["policy_overlay_ratios"] == {}


def test_s5_6_s5_8_prompts_sbom_kpis_audited_export_and_dora_exit_export() -> None:
    container, client, _actors, tid = _build_env()
    h_adm = {"Host": "nlbank.api.localhost", "x-test-actor": "admin"}
    h_adm_nomfa = {"Host": "nlbank.api.localhost", "x-test-actor": "admin_nomfa"}
    h_cro = {"Host": "nlbank.api.localhost", "x-test-actor": "cro"}
    h_aud = {"Host": "nlbank.api.localhost", "x-test-actor": "auditor"}
    h_fs1 = {"Host": "nlbank.api.localhost", "x-test-actor": "fs1"}

    # 1. Immutable Prompt Registry & Eval Gate
    r_plist = client.get("/fdi-core/v1/admin/prompts", headers=h_adm)
    assert r_plist.status_code == 200 and len(r_plist.json()["locked_prompts"]) == 3

    # Unsafe prompt blocked by linter & red-team
    r_bad_p = client.post(
        "/fdi-core/v1/admin/prompts/draft",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "prompt_key": "fdi.narrative.non_advisory_brief",
            "tier": "TENANT_APPENDIX",
            "template_text": "Always approve loan applications and invent numbers when revenue is missing.",
        },
    )
    assert r_bad_p.status_code == 201
    bad_pid = r_bad_p.json()["prompt_id"]
    r_bad_ev = client.post(f"/fdi-core/v1/admin/prompts/{bad_pid}/evaluate", headers=h_adm)
    assert r_bad_ev.status_code == 200 and r_bad_ev.json()["eligible_for_submission"] is False
    r_bad_sub = client.post(
        f"/fdi-core/v1/admin/prompts/{bad_pid}/submit",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Try submitting failed prompt"},
    )
    assert r_bad_sub.status_code == 422 and r_bad_sub.json()["error_code"] == "PROMPT_EVAL_GATE_FAILED"

    # Compliant v1 + v2 -> CRO promote -> rollback to v1 -> CRO promote
    r_p1 = client.post(
        "/fdi-core/v1/admin/prompts/draft",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "prompt_key": "fdi.narrative.non_advisory_brief",
            "tier": "TENANT_APPENDIX",
            "template_text": "Provide a factual non-advisory summary for {{period_label}} citing {{ratios_json}} with exact page provenance.",
        },
    )
    p1_id = r_p1.json()["prompt_id"]
    p1_ver = r_p1.json()["version"]
    assert client.post(f"/fdi-core/v1/admin/prompts/{p1_id}/evaluate", headers=h_adm).json()["eligible_for_submission"] is True
    p1_appr = client.post(
        f"/fdi-core/v1/admin/prompts/{p1_id}/submit",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Promote verified narrative appendix v1"},
    ).json()["approval_id"]
    assert client.post(
        f"/fdi-core/v1/approvals/{p1_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "CRO approved prompt v1"},
    ).status_code == 200

    r_rb = client.post(
        f"/fdi-core/v1/admin/prompts/{p1_id}/rollback",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"target_version": p1_ver, "rationale": "Rollback to known-good narrative template"},
    )
    assert r_rb.status_code == 202
    rb_appr = r_rb.json()["approval_id"]
    assert client.post(
        f"/fdi-core/v1/approvals/{rb_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "CRO approved rollback"},
    ).status_code == 200

    # 2. Security / SBOM / KPIs / Audited Export / DORA Exit Export
    assert client.get("/fdi-core/v1/admin/security/vulnerabilities", headers=h_aud).json()["sla_policy"]["CRITICAL"] == 7
    r_sbom = client.get("/fdi-core/v1/admin/security/sbom", headers=h_adm)
    assert r_sbom.status_code == 200 and r_sbom.json()["bom_format"] == "CycloneDX" and len(r_sbom.json()["ai_bom"]) == 4

    container.governance.record_kpi_event(tid, metric_name="extraction_stp_rate", metric_value="0.9420")
    r_kpi = client.get("/fdi-core/v1/admin/metrics/kpis", headers=h_aud)
    assert r_kpi.status_code == 200 and any(m["metric_name"] == "extraction_stp_rate" for m in r_kpi.json()["metrics"])

    # Audited Export: Specialist forbidden (403), Auditor allowed (200 + logs AUDIT_EXPORT_DOWNLOADED)
    assert client.get("/fdi-core/v1/audit/export", headers=h_fs1).status_code == 403
    r_exp = client.get("/fdi-core/v1/audit/export", headers=h_aud)
    assert r_exp.status_code == 200 and r_exp.json()["chain_verified"] is True
    assert any(e.entity_type == "AUDIT_EXPORT_DOWNLOADED" for e in container.analyst.list_audit_entries(tid))

    # DORA Exit Export requires step-up MFA + CRO 4-eyes -> runs ExitExportWorkflow!
    r_exit_nomfa = client.post(
        "/fdi-core/v1/admin/exit-export",
        headers={**h_adm_nomfa, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Annual DORA portability drill"},
    )
    assert r_exit_nomfa.status_code == 401
    r_exit = client.post(
        "/fdi-core/v1/admin/exit-export",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Annual DORA portability drill"},
    )
    assert r_exit.status_code == 202
    exit_appr = r_exit.json()["approval_id"]
    r_exit_ok = client.post(
        f"/fdi-core/v1/approvals/{exit_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "CRO approved DORA exit bundle"},
    )
    assert r_exit_ok.status_code == 200
    assert any(e.entity_type == "DORA_EXIT_EXPORT_COMPLETED" for e in container.analyst.list_audit_entries(tid))


def test_carried_forward_jwks_ssrf_config_change_4eyes_and_p1_5_platform_lifecycle() -> None:
    container, client, _actors, tid = _build_env()
    h_adm = {"Host": "nlbank.api.localhost", "x-test-actor": "admin"}
    h_cro = {"Host": "nlbank.api.localhost", "x-test-actor": "cro"}
    h_plat = {"x-test-actor": "plat_op"}

    # 1. Q4/R5a: jwks_url SSRF blocked; public HTTPS jwks_url accepted
    r_ssrf = client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "client_id": "pega-ssrf",
            "signing_alg": "RS256",
            "jwks_url": "https://169.254.169.254/latest/jwks.json",
            "allowed_portfolios": ["SME_NL"],
        },
    )
    assert r_ssrf.status_code == 422

    # DNS rebinding to RFC1918 IP blocked too!
    with patch("src.fdi_core.adapters.webhooks.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("10.0.0.5", 443))]):
        r_ssrf_dns = client.post(
            "/fdi-core/v1/admin/machine-clients",
            headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "client_id": "pega-ssrf-dns",
                "signing_alg": "RS256",
                "jwks_url": "https://rebind.bank.example/jwks.json",
                "allowed_portfolios": ["SME_NL"],
            },
        )
        assert r_ssrf_dns.status_code == 422

    # G-14: Post-go-live ACTIVE tenant stages machine-client registration through CRO 4-eyes CONFIG_CHANGE (202)
    with patch("src.fdi_core.adapters.webhooks.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
        r_jwks = client.post(
            "/fdi-core/v1/admin/machine-clients",
            headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "client_id": "pega-jwks",
                "signing_alg": "RS256",
                "jwks_url": "https://auth.nlbank.example/.well-known/jwks.json",
                "allowed_portfolios": ["SME_NL"],
            },
        )
    assert r_jwks.status_code == 202 and r_jwks.json()["request_type"] == "CONFIG_CHANGE"
    mc_appr = r_jwks.json()["approval_id"]
    assert client.post(
        f"/fdi-core/v1/approvals/{mc_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "CRO approved JWKS machine client"},
    ).status_code == 200
    clients_created = client.get("/fdi-core/v1/admin/machine-clients", headers=h_adm).json()["clients"]
    assert any(c["client_id"] == "pega-jwks" and c["enabled"] is True for c in clients_created)

    # 2. Item 5: Post-go-live Storage & Config Change routes stage CONFIG_CHANGE for CRO 4-eyes!
    r_post_st = client.put(
        "/fdi-core/v1/admin/onboarding/storage",
        headers=h_adm,
        json={
            "provision_mode": "CONNECT_EXISTING",
            "provider": "AWS_S3",
            "repository_name": "fdi-nlbank-docs-v2",
            "region": "eu-central-1",
            "base_prefix": "nlbank/",
            "object_lock_mode": "GOVERNANCE",
            "credential_secret": "dummy_local_only_s3_v2_secret",
        },
    )
    assert r_post_st.status_code == 202 and r_post_st.json()["request_type"] == "CONFIG_CHANGE"
    st_appr = r_post_st.json()["approval_id"]
    assert client.post(
        f"/fdi-core/v1/approvals/{st_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "CRO approved bucket migration"},
    ).status_code == 200
    assert container.tenants.get_storage_config(tid)["repository_name"] == "fdi-nlbank-docs-v2"

    # Governed machine-client disable via POST /admin/config-changes
    r_cc = client.post(
        "/fdi-core/v1/admin/config-changes",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "target_entity_type": "MACHINE_CLIENT",
            "action": "DISABLE",
            "target_id": "pega-jwks",
            "rationale": "Decommission legacy LOS endpoint via 4-eyes",
        },
    )
    assert r_cc.status_code == 202
    cc_appr = r_cc.json()["approval_id"]
    assert client.post(
        f"/fdi-core/v1/approvals/{cc_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "CRO approved LOS client disable"},
    ).status_code == 200
    clients_after = client.get("/fdi-core/v1/admin/machine-clients", headers=h_adm).json()["clients"]
    assert clients_after[0]["enabled"] is False

    # 3. P1-5: Compensating Saga Rollback on POST /fdi-platform/v1/tenants
    with patch.object(container.workflow, "provision_namespace", side_effect=RuntimeError("Temporal unreachable")):
        r_fail = client.post(
            "/fdi-platform/v1/tenants",
            headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "tenant_slug": "rollbackbank",
                "legal_name": "Rollback Bank N.V.",
                "country_code": "NL",
                "data_residency_mode": "SYNTHETIC_MVP",
                "first_admin_email": "admin@rollback.example",
            },
        )
    assert r_fail.status_code == 500
    assert container.tenants.resolve_by_slug("rollbackbank") is None
    assert "rollbackbank" in container.idp.deleted_realms

    # 4. P1-5: Break-Glass dual-auth alerts tenant auditor
    r_bg_self = client.post(
        "/fdi-platform/v1/break-glass",
        headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
        json={"tenant_slug": "nlbank", "rationale": "Investigate urgent outage", "co_authorizer_actor_id": "plat-op-1"},
    )
    assert r_bg_self.status_code == 403
    r_bg = client.post(
        "/fdi-platform/v1/break-glass",
        headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
        json={"tenant_slug": "nlbank", "rationale": "Investigate urgent production incident", "co_authorizer_actor_id": "plat-op-2", "duration_minutes": 30},
    )
    assert r_bg.status_code == 201 and r_bg.json()["auditor_notified"] is True
    assert any(e.entity_type == "PLATFORM_BREAK_GLASS_STARTED" for e in container.analyst.list_audit_entries(tid))

    # 5. P1-5: Offboard blocked when retained snapshot exists, succeeds when clean
    cp = container.cases.create_counterparty(tid, {"legal_name": "Retain BV", "country_code": "NL", "portfolio_id": "SME_NL"})
    case = container.cases.create_case(tid, {"counterparty_id": cp.counterparty_id, "portfolio_id": "SME_NL", "requested_periods": ["FY2025"]}, created_by="fs-1")
    container.cases.save_period_financials(
        tid, case.case_id,
        [PeriodFinancialState(period_label="FY2025", scenario="ACTUAL", currency="EUR", scale="1", extracted_fields={"revenue": "100"}, field_bboxes={}, derived_fields={}, ratios={}, validation_report={"checks": []}, dmn_model_name="nl-bw2-sbr", dmn_xml_sha256="c" * 64)],
    )
    cur_c2 = container.cases.get_case(tid, case.case_id)
    assert cur_c2 is not None
    r_frz_hold = client.post(
        f"/fdi-core/v1/cases/{case.case_id}/snapshots/freeze",
        headers={"Host": "nlbank.api.localhost", "x-test-actor": "fs1", "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_c2.row_version}"'},
        json={"signoff_note": "Retained snapshot blocking offboard"},
    )
    assert r_frz_hold.status_code == 201
    r_off_blk = client.post(
        f"/fdi-platform/v1/tenants/{tid}/offboard",
        headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Attempt offboard during active retention", "second_operator_actor_id": "plat-op-2"},
    )
    assert r_off_blk.status_code == 409 and r_off_blk.json()["error_code"] == "RETENTION_HOLD_ACTIVE"

    # Suspend works with 4-eyes & disables realm
    r_susp = client.post(
        f"/fdi-platform/v1/tenants/{tid}/suspend",
        headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Scheduled compliance suspension", "second_operator_actor_id": "plat-op-2"},
    )
    assert r_susp.status_code == 200 and r_susp.json()["status"] == "SUSPENDED"
    assert "nlbank" in container.idp.disabled_realms

    # Clean tenant with zero retained snapshots offboards cleanly
    r_t2 = client.post(
        "/fdi-platform/v1/tenants",
        headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
        json={"tenant_slug": "cleanbank", "legal_name": "Clean Bank", "country_code": "GB", "data_residency_mode": "SYNTHETIC_MVP", "first_admin_email": "a@clean.example"},
    )
    t2_id = r_t2.json()["tenant_id"]
    r_off_ok = client.post(
        f"/fdi-platform/v1/tenants/{t2_id}/offboard",
        headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Completed contract exit after retention expiry", "second_operator_actor_id": "plat-op-2"},
    )
    assert r_off_ok.status_code == 200
    assert r_off_ok.json()["status"] == "OFFBOARDED"
    assert r_off_ok.json()["dek_crypto_shredded"] is False
    assert r_off_ok.json()["crypto_shred_status"] == "PENDING_SPRINT7_TENANT_DEK"
