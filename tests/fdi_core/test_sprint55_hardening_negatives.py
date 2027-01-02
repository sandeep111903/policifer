"""Sprint 5.5 Governance Integrity & Honesty Negative/Positive Regression Suite (G-06..G-22)."""

from __future__ import annotations

import hashlib
import uuid

import pytest
from fastapi.testclient import TestClient

from src.fdi_core.adapters.kie_dmn_adapter import LocalReferenceDmnAdapter
from src.fdi_core.adapters.webhooks import StandardWebhookEventDeliveryAdapter
from src.fdi_core.main import AppContainer, _build_default_app, create_app
from src.fdi_core.ports.case_ports import FieldProvenanceMeta, PeriodFinancialState
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.security.auth import ActorPrincipal
from src.fdi_core.validation.baseline_packs import (
    POLICY_OVERLAY_TEMPLATE_PATH,
    merge_dmn_xml_preserving_tenant_edits,
)
from src.fdi_core.validation.benchmark_and_prompts import (
    synthesize_benchmark_candidates,
)
from src.fdi_core.validation.checks import CHECK_SEVERITY, LockedAccountingValidator
from src.fdi_core.workflows.governance_workflows import (
    GovernanceActivities,
    PolicyRagIngestionInput,
)


def _setup_active_tenant_env() -> tuple[AppContainer, TestClient, dict[str, ActorPrincipal], str, str]:
    container = build_memory_container()
    container.events = StandardWebhookEventDeliveryAdapter(dns_resolver=lambda _h, _p: ["93.184.216.34"])
    actors: dict[str, ActorPrincipal] = {
        "plat_op": ActorPrincipal(sub="plat-op-1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="mfa", auth_age_seconds=10),
        "admin": ActorPrincipal(sub="adm-1", tenant_slug="r55bank", roles=frozenset({"ADMIN"}), acr="mfa", auth_age_seconds=10),
        "cro": ActorPrincipal(sub="cro-1", tenant_slug="r55bank", roles=frozenset({"CREDIT_RISK_OFFICER"}), acr="mfa", auth_age_seconds=10),
        "fs1": ActorPrincipal(
            sub="fs-1",
            tenant_slug="r55bank",
            roles=frozenset({"FINANCIAL_SPECIALIST"}),
            allowed_portfolios=frozenset({"sme"}),
            acr="mfa",
            auth_age_seconds=10,
        ),
        "aud": ActorPrincipal(sub="aud-1", tenant_slug="r55bank", roles=frozenset({"AUDITOR"}), acr="mfa", auth_age_seconds=10),
    }
    container.actor_resolver = lambda req: actors[req.headers["x-test-actor"]]
    app = create_app(container)
    client = TestClient(app)

    r_t = client.post(
        "/fdi-platform/v1/tenants",
        headers={"Host": "platform.api.localhost", "x-test-actor": "plat_op", "Idempotency-Key": str(uuid.uuid4())},
        json={
            "tenant_slug": "r55bank",
            "legal_name": "Remediation Bank N.V.",
            "country_code": "NL",
            "data_residency_mode": "SYNTHETIC_MVP",
            "first_admin_email": "admin@r55bank.nl",
        },
    )
    assert r_t.status_code == 201
    tid = r_t.json()["tenant_id"]

    # Complete onboarding prerequisites before activating tenant
    container.tenants.save_storage_config(tid, {"repository_name": "fdi-test-bucket", "provider": "S3"})
    for role in ("PARSER", "LLM", "VLM", "EMBEDDING"):
        container.tenants.save_ai_endpoint(
            tid,
            role,
            {"provider_type": "MODAL_HTTPS", "endpoint_url": f"https://fdi.modal.run/{role.lower()}", "model_id": "m", "api_key_secret_ref": "s"},
        )
    container.tenants.save_defaults(tid, {"primary_gaap": "NL_GAAP_BW2", "default_currency": "EUR"})
    container.tenants.activate_tenant(tid)

    # Create counterparty & case
    r_cp = client.post(
        "/fdi-core/v1/counterparties",
        headers={"Host": "r55bank.api.localhost", "x-test-actor": "fs1", "Idempotency-Key": str(uuid.uuid4())},
        json={"legal_name": "Vermeer Holding B.V.", "country_code": "NL", "portfolio_id": "sme"},
    )
    assert r_cp.status_code == 201
    cp_id = r_cp.json()["counterparty_id"]

    return container, client, actors, tid, cp_id


def test_g07_g08_g13_pack_immutability_case_pinning_anti_shopping_and_snapshot_lineage() -> None:
    container, client, _actors, tid, cp_id = _setup_active_tenant_env()
    h_adm = {"Host": "r55bank.api.localhost", "x-test-actor": "admin"}
    h_cro = {"Host": "r55bank.api.localhost", "x-test-actor": "cro"}
    h_fs1 = {"Host": "r55bank.api.localhost", "x-test-actor": "fs1"}
    h_aud = {"Host": "r55bank.api.localhost", "x-test-actor": "aud"}

    # Create Policy Pack 1 (DRAFT) + confirm + activate via CRO
    pdf_bytes = b"%PDF-1.7 Policy_v1.63 authoritative banking policy"
    pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()
    r_pp1 = client.post(
        "/fdi-core/v1/admin/policy-packs/upload-intent",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "pack_code": "BANK-POLICY-V1",
            "effective_from": "2026-01-01",
            "file_name": "policy_v1.pdf",
            "size_bytes": len(pdf_bytes),
            "sha256": pdf_sha,
        },
    )
    assert r_pp1.status_code == 201
    pp1_id = r_pp1.json()["policy_pack_id"]
    obj_key = r_pp1.json()["storage_object_key"]

    # G-15: Confirm with missing/wrong S3 SHA256 must fail 422
    container.presigned_storage.simulate_client_upload(bucket="fdi-test-bucket", object_key=obj_key, data=b"WRONG_BYTES")
    r_bad_sha = client.post(
        f"/fdi-core/v1/admin/policy-packs/{pp1_id}/confirm",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "storage_object_key": obj_key,
            "sha256": pdf_sha,
            "file_name": "policy_v1.pdf",
        },
    )
    assert r_bad_sha.status_code == 422
    assert r_bad_sha.json()["error_code"] == "POLICY_OBJECT_SHA_MISMATCH"

    # Upload matching bytes and confirm with Policy Overlay DMN attached
    container.presigned_storage.simulate_client_upload(bucket="fdi-test-bucket", object_key=obj_key, data=pdf_bytes)
    r_conf1 = client.post(
        f"/fdi-core/v1/admin/policy-packs/{pp1_id}/confirm",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "storage_object_key": obj_key,
            "sha256": pdf_sha,
            "file_name": "policy_v1.pdf",
            "dmn_xml": POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8"),
            "inline_text_pages": ["Section 1: Historical BCR = (NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)."],
        },
    )
    assert r_conf1.status_code == 202

    # Create a case BEFORE Pack 1 is active -> pinned_policy_pack_id is None
    r_case0 = client.post(
        "/fdi-core/v1/cases",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": cp_id, "requested_periods": ["2025"]},
    )
    assert r_case0.status_code == 201
    case0_id = r_case0.json()["case_id"]

    # G-07: Enabling DRAFT policy pack on a case MUST fail 409 POLICY_PACK_NOT_ACTIVE
    r_draft_ov = client.patch(
        f"/fdi-core/v1/cases/{case0_id}/overlay",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"1"'},
        json={"overlay_enabled": True, "policy_pack_id": pp1_id},
    )
    assert r_draft_ov.status_code == 409
    assert r_draft_ov.json()["error_code"] == "POLICY_PACK_NOT_ACTIVE"

    # Submit Pack 1 for CRO approval & approve -> ACTIVE
    r_sub1 = client.post(
        f"/fdi-core/v1/admin/policy-packs/{pp1_id}/submit",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Activate Pack 1"},
    )
    assert r_sub1.status_code == 202
    appr1_id = r_sub1.json()["approval_id"]
    r_app1 = client.post(
        f"/fdi-core/v1/approvals/{appr1_id}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Approved by CRO"},
    )
    assert r_app1.status_code == 200

    # G-07: Re-confirming an ACTIVE policy pack MUST fail 409 POLICY_PACK_IMMUTABLE
    r_mut_active = client.post(
        f"/fdi-core/v1/admin/policy-packs/{pp1_id}/confirm",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "storage_object_key": obj_key,
            "sha256": pdf_sha,
            "file_name": "policy_v1.pdf",
            "inline_text_pages": ["Tampered text"],
        },
    )
    assert r_mut_active.status_code == 409
    assert r_mut_active.json()["error_code"] == "POLICY_PACK_IMMUTABLE"

    # G-13: New case automatically pins ACTIVE Pack 1
    r_case1 = client.post(
        "/fdi-core/v1/cases",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": cp_id, "requested_periods": ["2025"]},
    )
    assert r_case1.status_code == 201
    case1_id = r_case1.json()["case_id"]
    c1_rec = container.cases.get_case(tid, case1_id)
    assert c1_rec is not None and c1_rec.pinned_policy_pack_id == pp1_id

    # Seed financials + doc on case1 so we can toggle overlay & freeze snapshot
    container.cases.save_period_financials(
        tid,
        case1_id,
        [
            PeriodFinancialState(
                period_label="2025",
                scenario="ACTUAL",
                currency="EUR",
                scale="1",
                extracted_fields={
                    "revenue": "1000000",
                    "netResult": "200000",
                    "depreciation": "50000",
                    "interestExpense": "20000",
                    "postFinancingInterest": "25000",
                    "postFinancingPrincipalRepayments": "100000",
                    "ebitda": "270000",
                    "totalAssets": "900000",
                    "equity": "400000",
                },
                field_bboxes={},
                derived_fields={"grossDebt": "250000"},
                ratios={"EQUITY_RATIO": {"value": "0.4444", "status": "OK"}},
                validation_report={"checks": [], "tier1_blockers": []},
                dmn_model_name="nl-bw2-sbr",
                dmn_xml_sha256="a" * 64,
                field_provenance={
                    "revenue": FieldProvenanceMeta(confidence=0.98, confidence_band="TIER3_HIGH"),
                },
            )
        ],
    )

    # Toggle overlay ON with pinned pack1 -> succeeds & logs WORM audit CASE_OVERLAY_TOGGLED
    c1_pre = container.cases.get_case(tid, case1_id)
    assert c1_pre is not None
    r_ov_on = client.patch(
        f"/fdi-core/v1/cases/{case1_id}/overlay",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{c1_pre.row_version}"'},
        json={"overlay_enabled": True, "policy_pack_id": pp1_id},
    )
    assert r_ov_on.status_code == 202
    audit_entries = container.analyst.list_audit_entries(tid, case_id=case1_id)
    assert any(e.entity_type == "CASE_OVERLAY_TOGGLED" for e in audit_entries)

    # Create & activate Pack 2, then try policy-pack shopping on Case 1 -> 403 POLICY_PACK_SHOPPING_FORBIDDEN
    r_pp2 = client.post(
        "/fdi-core/v1/admin/policy-packs/upload-intent",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "pack_code": "BANK-POLICY-V2",
            "effective_from": "2026-06-01",
            "file_name": "policy_v2.pdf",
            "size_bytes": len(pdf_bytes),
            "sha256": pdf_sha,
        },
    )
    pp2_id = r_pp2.json()["policy_pack_id"]
    obj_key2 = r_pp2.json()["storage_object_key"]
    container.presigned_storage.simulate_client_upload(bucket="fdi-test-bucket", object_key=obj_key2, data=pdf_bytes)
    client.post(
        f"/fdi-core/v1/admin/policy-packs/{pp2_id}/confirm",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "storage_object_key": obj_key2,
            "sha256": pdf_sha,
            "file_name": "policy_v2.pdf",
            "inline_text_pages": ["Section 1: Policy v2"],
        },
    )
    r_sub2 = client.post(
        f"/fdi-core/v1/admin/policy-packs/{pp2_id}/submit",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Activate Pack 2"},
    )
    client.post(
        f"/fdi-core/v1/approvals/{r_sub2.json()['approval_id']}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Approved v2"},
    )

    c1_shop = container.cases.get_case(tid, case1_id)
    assert c1_shop is not None
    r_shop = client.patch(
        f"/fdi-core/v1/cases/{case1_id}/overlay",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{c1_shop.row_version}"'},
        json={"overlay_enabled": True, "policy_pack_id": pp2_id},
    )
    assert r_shop.status_code == 403
    assert r_shop.json()["error_code"] == "POLICY_PACK_SHOPPING_FORBIDDEN"

    # G-08: Freeze snapshot embeds pinned_policy_pack_id, overlay_dmn_sha256, source_documents & persists policy_pack_id
    c1_cur = container.cases.get_case(tid, case1_id)
    assert c1_cur is not None
    r_frz = client.post(
        f"/fdi-core/v1/cases/{case1_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{c1_cur.row_version}"'},
        json={"signoff_note": "Final verified figures for committee"},
    )
    assert r_frz.status_code == 201
    snap_id = r_frz.json()["snapshot_id"]
    snap = container.analyst.get_snapshot(tid, snap_id)
    assert snap is not None
    assert snap.policy_pack_id == pp1_id
    assert snap.payload["pinned_policy_pack_id"] == pp1_id
    assert snap.payload["overlay_enabled"] is True
    assert snap.payload["overlay_dmn_sha256"] is not None
    assert "source_documents" in snap.payload

    # G-16: AUDITOR can read verified snapshot & policy packs
    r_aud_snap = client.get(f"/fdi-core/v1/snapshots/{snap_id}", headers=h_aud)
    assert r_aud_snap.status_code == 200
    r_aud_packs = client.get("/fdi-core/v1/admin/policy-packs", headers=h_aud)
    assert r_aud_packs.status_code == 200


def test_g14_post_go_live_webhook_and_machine_client_stage_cro_four_eyes() -> None:
    _container, client, _actors, _tid, _cp_id = _setup_active_tenant_env()
    h_adm = {"Host": "r55bank.api.localhost", "x-test-actor": "admin"}
    h_cro = {"Host": "r55bank.api.localhost", "x-test-actor": "cro"}

    # ACTIVE tenant + sod_enforced=True -> webhook creation stages 202 PENDING_APPROVAL
    r_wh = client.post(
        "/fdi-core/v1/admin/webhooks",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "target_url": "https://hooks.bank.example/fdi",
            "event_types": ["fdi.snapshot.frozen"],
            "signing_secret": "whsec_super_secure_test_secret_1234",
        },
    )
    assert r_wh.status_code == 202
    wh_appr = r_wh.json()["approval_id"]
    assert r_wh.json()["required_checker_role"] == "CREDIT_RISK_OFFICER"

    # CRO approves -> webhook is created!
    r_wh_ok = client.post(
        f"/fdi-core/v1/approvals/{wh_appr}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Webhook vetted"},
    )
    assert r_wh_ok.status_code == 200
    assert len(client.get("/fdi-core/v1/admin/webhooks", headers=h_adm).json()["subscriptions"]) == 1

    # Generic /admin/config-changes SSRF rejection on AI_ENDPOINT
    r_ssrf = client.post(
        "/fdi-core/v1/admin/config-changes",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "target_entity_type": "AI_ENDPOINT",
            "action": "UPSERT",
            "role": "LLM",
            "payload": {"endpoint_url": "http://169.254.169.254/latest/meta-data"},
            "rationale": "Malicious SSRF attempt",
        },
    )
    assert r_ssrf.status_code == 422


def test_g15_g17_g19_g20_g21_g22_honesty_checks_merge_and_fail_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    container, client, _actors, tid, _cp_id = _setup_active_tenant_env()
    h_adm = {"Host": "r55bank.api.localhost", "x-test-actor": "admin"}
    h_plat = {"Host": "platform.api.localhost", "x-test-actor": "plat_op"}

    # G-17: C-13 and C-14 are TIER2_WARNING and CHECK_SEVERITY is immutable
    assert CHECK_SEVERITY["C-13"] == "TIER2_WARNING"
    assert CHECK_SEVERITY["C-14"] == "TIER2_WARNING"
    with pytest.raises(TypeError):
        CHECK_SEVERITY["C-01"] = "TIER3_INFO"  # type: ignore[index]
    rep = LockedAccountingValidator().run_all_checks(
        {
            "facilities": [{"product_type": "FACTORING", "recourse": True}],
            "factoringAdvanceOutstanding": "1200000",
            "shortTermBankDebt": "500000",
            "netDebt.reported_value": "1000000",
        },
        derived_values={"netDebt": "500000"},
    )
    assert "C-13" in rep.tier2_warnings
    assert "C-14" in rep.tier2_warnings

    # G-15: Zero-page policy RAG parse fails cleanly instead of indexing placeholder
    acts = GovernanceActivities(
        tenants=container.tenants,
        cases=container.cases,
        analyst=container.analyst,
        governance=container.governance,
        dmn_engine=container.dmn_engine,
        presigned_storage=container.presigned_storage,
        bucket_resolver=lambda _t: "fdi-test-bucket",
    )
    pp = container.governance.create_policy_pack(
        tid,
        pack_code="EMPTY-PACK",
        document_language="en",
        effective_from="2026-01-01",
        dmn_model_id=None,
        source_document_uris=[],
        created_by_actor_id="adm-1",
    )
    job = container.cases.create_job(
        tid, job_type="POLICY_RAG", case_id=None, document_id=None, temporal_workflow_id="wf-empty", correlation_id="c", created_by="adm-1"
    )
    res_empty = acts.parse_and_index_policy_rag_activity(
        PolicyRagIngestionInput(
            tenant_id=tid,
            policy_pack_id=pp.policy_pack_id,
            job_id=job.job_id,
            storage_object_key="missing/key.pdf",
            file_name="empty.pdf",
            document_language="en",
            correlation_id="c",
            inline_text_pages=[],
        )
    )
    assert res_empty.chunk_count == 0
    j_after = container.cases.get_job(tid, job.job_id)
    assert j_after is not None and j_after.status == "FAILED" and j_after.error_code == "POLICY_PARSE_EMPTY"

    # G-19: 3-way XML merge preserves non-conflicting tenant decision edits
    base_xml = POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8")
    tenant_xml = base_xml.replace("materiality_threshold_pct: 5.0", "materiality_threshold_pct: 7.5", 1)
    new_plat_xml = base_xml.replace("POL-HIST-3Y", "POL-HIST-4Y", 1)
    merged_xml, preserved = merge_dmn_xml_preserving_tenant_edits(
        tenant_xml, new_plat_xml, original_base_xml=base_xml
    )
    assert "governanceConfig" in preserved
    assert "materiality_threshold_pct: 7.5" in merged_xml
    assert "POL-HIST-4Y" in merged_xml

    # G-20: Honest labels on benchmark synthesis & static security/SBOM endpoints
    cands, _, _ = synthesize_benchmark_candidates(
        segment="SME", country_code="NL", scenario_hint="healthy", count=1, dmn_engine=LocalReferenceDmnAdapter()
    )
    assert cands and cands[0]["source"] == "DETERMINISTIC_SYNTHETIC"

    r_vuln = client.get("/fdi-core/v1/admin/security/vulnerabilities", headers=h_adm)
    assert r_vuln.status_code == 200
    assert r_vuln.json()["source_mode"] == "STATIC_BASELINE"
    assert r_vuln.json()["scanner_connected"] is False

    r_sbom = client.get("/fdi-core/v1/admin/security/sbom", headers=h_adm)
    assert r_sbom.status_code == 200 and r_sbom.json()["source_mode"] == "STATIC_BASELINE"

    # G-21: Honest offboard crypto-shredding status
    r_off = client.post(
        f"/fdi-platform/v1/tenants/{tid}/offboard",
        headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Customer contract ended cleanly", "second_operator_actor_id": "plat-op-2"},
    )
    assert r_off.status_code == 200
    assert r_off.json()["dek_crypto_shredded"] is False
    assert r_off.json()["crypto_shred_status"] == "PENDING_SPRINT7_TENANT_DEK"

    # G-22: _build_default_app fails fast in live mode without DB URLs unless FDI_ALLOW_OFFLINE_IMPORT=1
    from src.fdi_core.config import settings

    monkeypatch.setattr(settings, "runtime_mode", "live")
    monkeypatch.setattr(settings, "database_app_url", "")
    monkeypatch.delenv("FDI_ALLOW_OFFLINE_IMPORT", raising=False)
    with pytest.raises(RuntimeError, match="G-22"):
        _build_default_app()
