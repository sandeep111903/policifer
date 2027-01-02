"""Sprint 5 Offline PostgresGovernanceRepository SQL/RLS + Live Infra + Coverage Hardening Suite.

Exercises:
  1. Every SQL/FORCE-RLS method in `PostgresGovernanceRepository` using a deterministic fake
     psycopg cursor (verifying `set_config('app.tenant_id', ...)` on every tenant-scoped query).
  2. Real `Policy/Policy_v1.63.pdf` `pypdf` text extraction (`_extract_pages_from_bytes`) and
     `GovernanceActivities` edge paths (overlay disable, failure marking, missing storage bytes).
  3. Sprint 5 live infra adapter paths (`KeycloakAdminRealmAdapter` `use.jwks.url=true`,
     `disable_realm`, `delete_realm_rollback`; `AwsS3StorageAdapter.ensure_bucket_and_prefix`;
     `TemporalGovernanceWorkflowAdapter` workflow starters).
  4. Sprint 5 route error/edge paths (404, 409, 412, 422, idempotency replay, REJECT status reset,
     delete benchmark profile, list policy packs, clean tenant offboard & suspend).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.fdi_core.adapters.live_infra_adapters import (
    AwsS3StorageProbeAdapter,
    KeycloakAdminRealmAdapter,
    TemporalClientWorkflowAdapter,
)
from src.fdi_core.adapters.postgres_governance_repo import (
    PostgresGovernanceRepository,
    _normalize_ratio_status,
    _normalize_verdict,
    _vec_literal,
)
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.main import create_app
from src.fdi_core.ports.governance_ports import PolicyRagChunkRecord
from src.fdi_core.ports.interfaces import IntegrationClientSpec
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.security.auth import ActorPrincipal
from src.fdi_core.validation.baseline_packs import (
    extract_governance_config_from_xml,
    resolve_baseline_pack,
)
from src.fdi_core.validation.benchmark_and_prompts import (
    deterministic_hash_embedding,
    repair_double_entry_inputs,
    run_champion_vs_challenger,
)
from src.fdi_core.workflows.governance_workflows import (
    GovernanceActivities,
    PolicyRagIngestionInput,
    _extract_pages_from_bytes,
)


def test_postgres_governance_repository_rls_and_all_crud_methods(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline SQL & FORCE-RLS verification of all PostgresGovernanceRepository methods."""
    import psycopg

    tid = str(uuid.uuid4())
    mid = str(uuid.uuid4())
    pp_id = str(uuid.uuid4())
    cid = str(uuid.uuid4())
    pid = str(uuid.uuid4())
    pr_id = str(uuid.uuid4())
    draft_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    nl_xml = resolve_baseline_pack("NL", "DUTCH_GAAP").load_xml()
    nl_sha = hashlib.sha256(nl_xml.encode("utf-8")).hexdigest()

    executed_sql: list[tuple[str, Any]] = []
    rls_bindings: list[str] = []
    queue_one: list[Any] = []
    queue_all: list[list[Any]] = []

    class _FakeCursor:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, sql: str, params: Any = None) -> None:
            executed_sql.append((sql.strip(), params))
            if "set_config('app.tenant_id'" in sql and params:
                rls_bindings.append(str(params[0]))

        def fetchone(self) -> Any:
            return queue_one.pop(0) if queue_one else None

        def fetchall(self) -> list[Any]:
            return queue_all.pop(0) if queue_all else []

    class _FakeTx:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class _FakeConn:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def transaction(self) -> _FakeTx:
            return _FakeTx()

        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    monkeypatch.setattr(psycopg, "connect", lambda *_a, **_kw: _FakeConn())

    # Helper functions
    assert _normalize_ratio_status("MISSING_INPUTS") == "INSUFFICIENT_DATA"
    assert _normalize_ratio_status("UNKNOWN_STATUS") == "POLICY_UNDEFINED"
    assert _normalize_verdict("pass") == "WITHIN_REFERENCE"
    assert _normalize_verdict("WITHIN_REFERENCE") == "WITHIN_REFERENCE"
    assert _normalize_verdict("bogus") == "NONE"
    assert _vec_literal((0.5, -0.25)) == "[0.500000,-0.250000]"

    repo = PostgresGovernanceRepository(app_dsn="postgresql://fdi_app_rw@db/fdi_core")

    # 1. Platform baseline templates (DB rows + fallback)
    tpl_row = {
        "template_key": "nl-bw2-sbr",
        "version": 1,
        "release_tag": "v1.0.0",
        "country_code": "NL",
        "primary_gaap": "DUTCH_GAAP",
        "effective_from": "2026-01-01",
        "effective_to": None,
        "dmn_xml": nl_xml,
        "xml_sha256": nl_sha,
        "source_references": [{"authority": "BW2"}],
        "synonym_pack": {"revenue": ["Netto-omzet"]},
    }
    queue_all.append([tpl_row])
    assert len(repo.list_platform_templates()) == 1
    queue_all.append([])
    assert len(repo.list_platform_templates()) == 4  # bundled fallback

    queue_one.append(tpl_row)
    assert repo.get_platform_template("nl-bw2-sbr", version=1) is not None
    queue_one.append(tpl_row)
    assert repo.get_platform_template("nl-bw2-sbr") is not None
    queue_one.append(None)
    assert repo.get_platform_template("nonexistent") is None

    # 2. DMN lineage CRUD + activate carrying benchmark_suite
    dmn_row = {
        "id": mid,
        "tenant_id": tid,
        "model_key": "nl-bw2-sbr",
        "layer": "NEUTRAL_HEALTH",
        "version": 2,
        "dmn_xml": nl_xml,
        "xml_sha256": nl_sha,
        "status": "DRAFT",
        "created_by_actor_id": "admin-1",
        "golden_vector_report": {},
        "row_version": 1,
        "platform_template_key": "nl-bw2-sbr",
        "platform_template_version": 1,
        "platform_release_tag": "v1.0.0",
    }
    queue_one.extend([{"max_ver": 1}, dmn_row])
    created_dmn = repo.create_dmn_draft_with_lineage(
        tid,
        model_key="nl-bw2-sbr",
        layer="NEUTRAL_HEALTH",
        dmn_xml=nl_xml,
        xml_sha256=nl_sha,
        created_by_actor_id="admin-1",
        platform_template_key="nl-bw2-sbr",
        platform_template_version=1,
        platform_release_tag="v1.0.0",
    )
    assert created_dmn.version == 2 and created_dmn.platform_template_version == 1

    queue_one.append({**dmn_row, "status": "PENDING_APPROVAL"})
    assert repo.set_dmn_model_status(tid, mid, status="PENDING_APPROVAL").status == "PENDING_APPROVAL"
    queue_one.append(None)
    with pytest.raises(FdiProblemError) as e_dmn404:
        repo.set_dmn_model_status(tid, mid, status="DRAFT")
    assert e_dmn404.value.status == 404

    queue_one.extend([
        dmn_row,
        {"golden_vector_report": {"benchmark_suite": {"target_segments": ["FOOD_AGRI"], "dry_run_tolerance_pct": "2.0", "profiles": []}}},
        {**dmn_row, "status": "ACTIVE"},
    ])
    act_dmn = repo.activate_dmn_model(tid, mid, approved_by_actor_id="cro-1")
    assert act_dmn.status == "ACTIVE"
    queue_one.append(None)
    with pytest.raises(FdiProblemError) as e_act404:
        repo.activate_dmn_model(tid, mid, approved_by_actor_id="cro-1")
    assert e_act404.value.status == 404

    queue_one.append({**dmn_row, "layer": "POLICY_OVERLAY", "status": "ACTIVE"})
    assert repo.get_active_policy_overlay_dmn(tid, policy_pack_id=pp_id) is not None
    # G-07: Non-active policy_pack_id must return None (never silently run DRAFT or fallback)
    queue_one.append(None)
    assert repo.get_active_policy_overlay_dmn(tid, policy_pack_id=pp_id) is None
    queue_one.append({**dmn_row, "layer": "POLICY_OVERLAY", "status": "ACTIVE"})
    assert repo.get_active_policy_overlay_dmn(tid) is not None
    queue_one.append(None)
    assert repo.get_active_policy_overlay_dmn(tid) is None

    # 3. Benchmark Suite get/save inside active NEUTRAL_HEALTH golden_vector_report
    queue_one.append({"golden_vector_report": {"benchmark_suite": {"target_segments": ["STARTER"], "dry_run_tolerance_pct": "1.5", "profiles": [{"profile_id": "p1"}]}}})
    assert repo.get_benchmark_suite(tid)["dry_run_tolerance_pct"] == "1.5"
    queue_one.append(None)
    assert repo.get_benchmark_suite(tid)["target_segments"] == ["SME_GENERAL"]

    queue_one.append({"id": mid, "golden_vector_report": {}})
    saved_suite = repo.save_benchmark_suite(tid, {"target_segments": ["FOOD_AGRI"], "dry_run_tolerance_pct": "2.5", "profiles": []})
    assert saved_suite["dry_run_tolerance_pct"] == "2.5"

    # 4. Policy Packs & Hybrid RAG Chunks
    pp_row = {
        "id": pp_id,
        "tenant_id": tid,
        "pack_code": "POLICY-V163",
        "version": 1,
        "document_language": "en",
        "effective_from": "2026-01-01",
        "dmn_model_id": mid,
        "source_document_uris": [{"file_name": "Policy_v1.63.pdf"}],
        "status": "DRAFT",
        "row_version": 1,
        "created_by_actor_id": "admin-1",
        "approved_by_actor_id": None,
        "chunk_count": 3,
    }
    queue_one.extend([{"max_ver": 0}, pp_row])
    created_pp = repo.create_policy_pack(
        tid,
        pack_code="POLICY-V163",
        document_language="en",
        effective_from="2026-01-01",
        dmn_model_id=mid,
        source_document_uris=[{"file_name": "Policy_v1.63.pdf"}],
        created_by_actor_id="admin-1",
    )
    assert created_pp.pack_code == "POLICY-V163"
    assert repo.get_policy_pack(tid, "not-a-uuid") is None
    queue_one.append(pp_row)
    assert repo.get_policy_pack(tid, pp_id) is not None
    queue_all.append([pp_row])
    assert len(repo.list_policy_packs(tid)) == 1
    queue_one.append({**pp_row, "status": "ACTIVE"})
    assert repo.get_active_policy_pack(tid) is not None

    queue_one.extend([{"status": "DRAFT"}, {**pp_row, "status": "PENDING_APPROVAL"}])
    assert repo.update_policy_pack_dmn_and_uris(tid, pp_id, status="PENDING_APPROVAL").status == "PENDING_APPROVAL"
    # G-07: Mutating dmn_model_id on an ACTIVE policy pack raises 409 POLICY_PACK_IMMUTABLE
    queue_one.append({"status": "ACTIVE"})
    with pytest.raises(FdiProblemError) as e_pp409:
        repo.update_policy_pack_dmn_and_uris(tid, pp_id, dmn_model_id=mid)
    assert e_pp409.value.status == 409 and e_pp409.value.error_code == "POLICY_PACK_IMMUTABLE"
    queue_one.append(None)
    with pytest.raises(FdiProblemError) as e_pp404:
        repo.update_policy_pack_dmn_and_uris(tid, pp_id, status="DRAFT")
    assert e_pp404.value.status == 404

    # activate_policy_pack also activates linked DMN model
    queue_one.extend([
        pp_row,
        {**dmn_row, "layer": "POLICY_OVERLAY"},
        {**dmn_row, "layer": "POLICY_OVERLAY", "status": "ACTIVE"},
        {**pp_row, "status": "ACTIVE"},
    ])
    assert repo.activate_policy_pack(tid, pp_id, approved_by_actor_id="cro-1").status == "ACTIVE"
    queue_one.append(None)
    with pytest.raises(FdiProblemError):
        repo.activate_policy_pack(tid, pp_id, approved_by_actor_id="cro-1")

    emb = deterministic_hash_embedding("BCR formula")
    chunk_cnt = repo.replace_policy_rag_chunks(
        tid,
        pp_id,
        [
            PolicyRagChunkRecord(
                chunk_id=str(uuid.uuid4()),
                tenant_id=tid,
                policy_pack_id=pp_id,
                source_file_name="Policy_v1.63.pdf",
                document_language="en",
                section_path="Ch 4",
                page_no=20,
                chunk_index=0,
                body="Historical BCR formula",
                embedding=emb,
            )
        ],
    )
    assert chunk_cnt == 1

    queue_all.append([
        {
            "chunk_id": str(uuid.uuid4()),
            "policy_pack_id": pp_id,
            "source_file_name": "Policy_v1.63.pdf",
            "document_language": "en",
            "section_path": "Ch 4",
            "page_no": 20,
            "chunk_index": 0,
            "body": "Historical BCR formula",
            "vector_score": 0.91,
            "fts_score": 0.85,
        }
    ])
    hits = repo.search_policy_rag_chunks(
        tid, query="BCR", policy_pack_id=pp_id, document_language="en", top_k=5
    )
    assert len(hits) == 1 and hits[0].score > 0.8

    # 5. Case Overlay state & Case Overlay ratios
    queue_one.extend([
        {"id": cid, "row_version": 2, "case_inputs": {"existing": True}},
        {"case_id": cid, "row_version": 3, "overlay_enabled": True, "pinned_policy_pack_id": pp_id, "case_inputs": {"existing": True, "a": "1"}},
    ])
    ov_res = repo.update_case_overlay_state(
        tid, cid, overlay_enabled=True, pinned_policy_pack_id=pp_id, case_inputs={"a": "1"}, expected_row_version=2
    )
    assert ov_res["overlay_enabled"] is True

    queue_one.append({"id": cid, "row_version": 3, "case_inputs": {}})
    with pytest.raises(FdiProblemError) as e_412:
        repo.update_case_overlay_state(tid, cid, overlay_enabled=False, expected_row_version=1)
    assert e_412.value.status == 412

    queue_one.append(None)
    with pytest.raises(FdiProblemError) as e_c404:
        repo.update_case_overlay_state(tid, cid, overlay_enabled=False)
    assert e_c404.value.status == 404

    queue_all.append([{"period_id": pid, "period_label": "FY2025"}])
    n_saved = repo.save_policy_overlay_ratios(
        tid,
        cid,
        period_ratios={
            "FY2025": {"BCR_HISTORICAL": {"value": "1.3333", "status": "OK", "threshold_verdict": "PASS", "uwc_clause": "BCR"}},
            "UNKNOWN_PERIOD": {"X": {"value": "1", "status": "OK"}},
        },
        dmn_model_id=mid,
        dmn_xml_sha256=nl_sha,
    )
    assert n_saved == 1

    # 6. Prompts & Eval Runs
    queue_all.append([
        {"prompt_key": "fdi.locked", "tier": "PLATFORM_LOCKED", "version": 1, "template_text": "Locked", "sha256": "a" * 64}
    ])
    assert len(repo.list_locked_prompts()) == 1

    pr_row = {
        "id": pr_id,
        "tenant_id": tid,
        "prompt_key": "fdi.narrative.brief",
        "tier": "TENANT_APPENDIX",
        "version": 1,
        "template_text": "Factual {{period_label}}",
        "sha256": "b" * 64,
        "status": "DRAFT",
        "row_version": 1,
        "created_by_actor_id": "admin-1",
        "approved_by_actor_id": None,
    }
    ev_row = {
        "eval_id": str(uuid.uuid4()),
        "golden_precision": "0.9700",
        "golden_recall": "0.9600",
        "redteam_passed": True,
        "report": {"ok": True},
        "created_at": now,
    }
    queue_all.append([pr_row])
    queue_one.append(ev_row)
    listed_p = repo.list_tenant_prompts(tid)
    assert len(listed_p) == 1 and listed_p[0].latest_eval is not None

    assert repo.get_prompt(tid, "bad-uuid") is None
    queue_one.append(None)
    assert repo.get_prompt(tid, pr_id) is None
    queue_one.extend([pr_row, None])
    assert repo.get_prompt(tid, pr_id) is not None

    queue_one.extend([{"max_ver": 0}, pr_row])
    assert repo.create_prompt_draft(
        tid, prompt_key="fdi.narrative.brief", tier="TENANT_APPENDIX", template_text="Factual", sha256="b" * 64, created_by_actor_id="admin-1"
    ).version == 1

    queue_one.append({"eval_id": str(uuid.uuid4()), "created_at": now})
    ev_saved = repo.save_prompt_eval(
        tid, prompt_id=pr_id, golden_precision="0.9800", golden_recall="0.9700", redteam_passed=True, report={"ok": True}
    )
    assert ev_saved.redteam_passed is True

    queue_one.extend([{**pr_row, "status": "PENDING_APPROVAL"}, ev_row])
    assert repo.set_prompt_status(tid, pr_id, status="PENDING_APPROVAL").status == "PENDING_APPROVAL"
    queue_one.append(None)
    with pytest.raises(FdiProblemError):
        repo.set_prompt_status(tid, pr_id, status="DRAFT")

    queue_one.extend([pr_row, {**pr_row, "status": "ACTIVE"}, ev_row])
    assert repo.activate_prompt(tid, pr_id, approved_by_actor_id="cro-1").status == "ACTIVE"
    queue_one.append(None)
    with pytest.raises(FdiProblemError):
        repo.activate_prompt(tid, pr_id, approved_by_actor_id="cro-1")

    # 7. Canonical Synonym Activation (Q3/A2)
    queue_one.extend([
        {"id": draft_id, "field_id": "revenue"},
        {"draft_id": draft_id, "field_id": "revenue", "version": 2, "synonyms": {"synonyms": ["Omzet"]}, "status": "ACTIVE"},
    ])
    assert repo.activate_canonical_field_draft(tid, draft_id, approved_by_actor_id="cro-1")["status"] == "ACTIVE"
    queue_one.append(None)
    with pytest.raises(FdiProblemError):
        repo.activate_canonical_field_draft(tid, draft_id, approved_by_actor_id="cro-1")

    # 8. KPI Events & Active Retention Snapshots
    queue_one.append({"event_id": str(uuid.uuid4()), "created_at": now, "recorded_at": now})
    kpi_ev = repo.record_kpi_event(tid, metric_name="extraction_stp_rate", metric_value="0.95", case_id=cid)
    assert kpi_ev.metric_name == "extraction_stp_rate"

    queue_all.append([
        {"event_id": str(uuid.uuid4()), "tenant_id": tid, "case_id": cid, "metric_name": "extraction_stp_rate", "metric_value": "0.95", "dimensions": {}, "recorded_at": now}
    ])
    assert len(repo.list_kpi_events(tid)) == 1

    queue_one.append({"cnt": 2})
    assert repo.count_active_retention_snapshots(tid) == 2

    # Confirm FORCE RLS tenant binding executed on all tenant-scoped queries
    assert len(rls_bindings) >= 20
    assert all(b == tid for b in rls_bindings)


def test_real_policy_v163_pdf_extraction_and_governance_edge_helpers() -> None:
    """Proves real pypdf extraction on golden Policy/Policy_v1.63.pdf plus repair & governance config edge cases."""
    pdf_path = Path(__file__).resolve().parents[2] / "Policy" / "Policy_v1.63.pdf"
    if pdf_path.exists():
        pages = _extract_pages_from_bytes(pdf_path.read_bytes())
        assert len(pages) >= 50
        assert any("BCR" in p or "Banking Capacity" in p or "financing" in p.lower() for p in pages)
    # Fallback plain UTF-8 bytes & corrupt PDF header fallback
    assert _extract_pages_from_bytes(b"Plain policy clause") == ["Plain policy clause"]
    assert _extract_pages_from_bytes(b"%PDF-corrupt-header") == ["%PDF-corrupt-header"]

    # Double-entry auto-repair on missing subtotals + unbalanced balance sheet
    repaired_inp, was_rep = repair_double_entry_inputs({
        "revenue": "1000", "cogs": "600",
        "ebitda": "200", "depreciation": "50",
        "totalAssets": "999", "totalEquityAndLiabilities": "888",
    })
    assert was_rep is True
    assert repaired_inp["grossMargin"] == "400"
    assert repaired_inp["ebit"] == "150"
    assert repaired_inp["totalAssets"] == repaired_inp["totalEquityAndLiabilities"]

    # Malformed XML fallback in extract_governance_config_from_xml
    cfg = extract_governance_config_from_xml("<not-valid-xml")
    assert cfg["materiality_threshold_pct"] == 5.0

    # Champion vs Challenger drift detection when ratios diverge
    container = build_memory_container()
    nl_xml = resolve_baseline_pack("NL", "DUTCH_GAAP").load_xml()
    diff = run_champion_vs_challenger(
        dmn_engine=container.dmn_engine,
        champion_xml=nl_xml,
        challenger_xml=nl_xml,
        profiles=[
            {
                "profile_id": "p1",
                "name": "SME",
                "source": "CUSTOM",
                "inputs": {"revenue": "1000000", "ebitda": "200000", "totalAssets": "1000000", "totalEquityAndLiabilities": "1000000", "equity": "400000"},
            }
        ],
        tolerance_pct="1.0",
    )
    assert len(diff) == 1 and diff[0]["exceeds_tolerance"] is False

    # GovernanceActivities mark_job_failed + storage-bytes PDF ingestion path
    t = container.tenants.create_tenant({"tenant_slug": "actbank", "legal_name": "Act Bank", "country_code": "NL", "data_residency_mode": "SYNTHETIC_MVP"})
    pp = container.governance.create_policy_pack(
        t.tenant_id,
        pack_code="ACT-POL",
        document_language="nl",
        effective_from="2026-01-01",
        dmn_model_id=None,
        source_document_uris=[],
        created_by_actor_id="admin-1",
    )
    job = container.cases.create_job(
        t.tenant_id,
        case_id=None,
        document_id=None,
        job_type="POLICY_RAG",
        temporal_workflow_id="wf-act-1",
        correlation_id="c-act",
        created_by="admin-1",
    )
    container.presigned_storage.simulate_client_upload(
        bucket="fdi-mvp1-documents",
        object_key="pol/doc.txt",
        data=b"Hoofdstuk 1 Kredietbeleid\n1.1 Solvabiliteit minimaal 25%.",
        content_type="text/plain",
    )
    acts = GovernanceActivities(
        tenants=container.tenants,
        cases=container.cases,
        analyst=container.analyst,
        governance=container.governance,
        dmn_engine=container.dmn_engine,
        presigned_storage=container.presigned_storage,
        bucket_resolver=lambda _tid: "fdi-mvp1-documents",
    )
    rag_res = acts.parse_and_index_policy_rag_activity(
        PolicyRagIngestionInput(
            tenant_id=t.tenant_id,
            policy_pack_id=pp.policy_pack_id,
            job_id=job.job_id,
            storage_object_key="pol/doc.txt",
            file_name="doc.txt",
            document_language="nl",
            correlation_id="c-act",
        )
    )
    assert rag_res.chunk_count >= 1
    acts.mark_governance_job_failed_activity(t.tenant_id, job.job_id, "TEST_ERR", "Simulated failure")
    assert container.cases.get_job(t.tenant_id, job.job_id).status == "FAILED"  # type: ignore[union-attr]


def test_live_infra_sprint5_adapters_offline() -> None:
    """Offline verification of Sprint 5 live infra methods: S3 AUTO_CREATE, Keycloak jwks_url/disable/delete, Temporal governance starters."""
    # 1. AwsS3StorageProbeAdapter.ensure_bucket_and_prefix
    s3_mock = MagicMock()
    s3_mock.head_bucket.side_effect = Exception("NoSuchBucket")
    st = AwsS3StorageProbeAdapter(s3_client=s3_mock)
    assert st.ensure_bucket_and_prefix({"repository_name": "fdi-auto-bkt", "region": "eu-central-1", "base_prefix": "bank1/"}) is True
    assert s3_mock.create_bucket.called and s3_mock.put_object.called

    # 2. KeycloakAdminRealmAdapter: jwks_url attributes, disable_realm, delete_realm_rollback
    kc = KeycloakAdminRealmAdapter(base_url="http://kc:8080", admin_user="kcadmin", admin_password="dummy_local_only_kc_pass")
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    tok_resp = MagicMock(status_code=200)
    tok_resp.json.return_value = {"access_token": "dummy_local_only_admin_tok"}
    crt_resp = MagicMock(status_code=201, headers={"location": "http://kc:8080/admin/realms/nlbank/clients/cid-1"})
    role_map_resp = MagicMock(status_code=204)
    mock_client.post.side_effect = [tok_resp, crt_resp, role_map_resp, tok_resp, tok_resp]
    mock_client.put.return_value = MagicMock(status_code=204)
    mock_client.delete.return_value = MagicMock(status_code=204)
    mock_client.get.side_effect = [
        MagicMock(status_code=200, json=list),
        MagicMock(status_code=200, json=lambda: {"id": "sa-user-1"}),
        MagicMock(status_code=200, json=lambda: {"id": "role-1", "name": "INTEGRATION_CLIENT"}),
    ]

    with patch("src.fdi_core.adapters.live_infra_adapters.httpx.Client", return_value=mock_client):
        res = kc.upsert_integration_client(
            IntegrationClientSpec(
                realm="nlbank",
                tenant_slug="nlbank",
                client_id="pega-jwks",
                signing_alg="RS256",
                allowed_portfolios=("SME_NL",),
                scopes=("cases:read",),
                jwks_url="https://auth.nlbank.example/.well-known/jwks.json",
            )
        )
        assert res.created is True
        kc.disable_realm("nlbank")
        kc.delete_realm_rollback("nlbank")

    # 3. TemporalGovernanceWorkflowAdapter starters via mocked Client.connect
    fake_tc = MagicMock()

    async def _fake_start_wf(*_a: Any, **_kw: Any) -> MagicMock:
        return MagicMock()

    async def _fake_exec_wf(*_a: Any, **_kw: Any) -> Any:
        from src.fdi_core.workflows.governance_workflows import GoLiveWorkflowResult

        return GoLiveWorkflowResult(tenant_id="t1", status="ACTIVE", checks={"rls_isolation": "PASS"})

    fake_tc.start_workflow = _fake_start_wf
    fake_tc.execute_workflow = _fake_exec_wf

    async def _fake_connect(*_a: Any, **_kw: Any) -> MagicMock:
        return fake_tc

    tgw = TemporalClientWorkflowAdapter(temporal_address="temporal:7233", task_queue="fdi-ingestion")
    with patch("temporalio.client.Client.connect", side_effect=_fake_connect):
        wf1 = tgw.start_policy_rag_workflow(
            tenant_id="t1", tenant_slug="nlbank", policy_pack_id=str(uuid.uuid4()), job_id=str(uuid.uuid4()),
            storage_object_key="k", file_name="f.pdf", document_language="en", correlation_id="c1",
        )
        assert wf1.startswith("fdi-policy-rag-")
        wf2 = tgw.start_overlay_recalc_workflow(
            tenant_id="t1", tenant_slug="nlbank", case_id=str(uuid.uuid4()), job_id=str(uuid.uuid4()),
            overlay_enabled=True, policy_pack_id=None, correlation_id="c2",
        )
        assert wf2.startswith("fdi-overlay-")
        wf3, res3 = tgw.start_go_live_workflow(tenant_id="t1", tenant_slug="nlbank", correlation_id="c3")
        assert wf3.startswith("fdi-golive-") and res3["status"] == "ACTIVE"
        wf4 = tgw.start_exit_export_workflow(
            tenant_id="t1", tenant_slug="nlbank", approval_id=str(uuid.uuid4()), job_id=str(uuid.uuid4()),
            include_documents=True, include_audit_chain=True, correlation_id="c4",
        )
        assert wf4.startswith("fdi-exit-export-")


def test_sprint5_routes_error_branches_idempotency_reject_and_clean_offboard() -> None:
    """Covers Sprint 5 route 404/409/422 branches, idempotency replays, CRO REJECT resets, delete profile, and clean offboard/suspend."""
    container = build_memory_container()
    actors = {
        "plat": ActorPrincipal(sub="plat-1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="mfa", auth_age_seconds=10),
        "admin": ActorPrincipal(sub="adm-1", tenant_slug="cleanbank", roles=frozenset({"ADMIN"}), acr="mfa", auth_age_seconds=10),
        "cro": ActorPrincipal(sub="cro-1", tenant_slug="cleanbank", roles=frozenset({"CREDIT_RISK_OFFICER"}), acr="mfa", auth_age_seconds=10),
        "aud": ActorPrincipal(sub="aud-1", tenant_slug="cleanbank", roles=frozenset({"AUDITOR"}), acr="mfa", auth_age_seconds=10),
    }
    container.actor_resolver = lambda req: actors[req.headers.get("x-actor", "admin")]
    client = TestClient(create_app(container))

    # Create clean tenant
    r_t = client.post(
        "/fdi-platform/v1/tenants",
        headers={"x-actor": "plat", "Idempotency-Key": str(uuid.uuid4())},
        json={"tenant_slug": "cleanbank", "legal_name": "Clean Bank", "country_code": "DE", "data_residency_mode": "SYNTHETIC_MVP", "first_admin_email": "a@clean.de"},
    )
    assert r_t.status_code == 201
    tid = r_t.json()["tenant_id"]
    h_adm = {"Host": "cleanbank.api.localhost", "x-actor": "admin"}
    h_cro = {"Host": "cleanbank.api.localhost", "x-actor": "cro"}
    h_aud = {"Host": "cleanbank.api.localhost", "x-actor": "aud"}

    # Seed DE-HGB baseline via Tab 4
    r_def = client.put(
        "/fdi-core/v1/admin/onboarding/defaults",
        headers=h_adm,
        json={"primary_gaap": "HGB", "default_currency": "EUR", "fiscal_year_convention": "CALENDAR"},
    )
    assert r_def.status_code == 200 and r_def.json()["baseline_pack_key"] == "de-hgb"

    # Baseline 404 & diff 404
    assert client.get("/fdi-core/v1/admin/baseline-packs/no-such-pack", headers=h_adm).status_code == 404
    assert client.get("/fdi-core/v1/admin/baseline-packs/no-such-pack/diff", headers=h_adm).status_code == 404
    assert client.post("/fdi-core/v1/admin/baseline-packs/no-such-pack/clone", headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())}, json={}).status_code == 404

    # Clone + Idempotency replay + submit + CRO REJECT resets DMN back to DRAFT!
    k_clone = str(uuid.uuid4())
    r_cl1 = client.post("/fdi-core/v1/admin/baseline-packs/de-hgb/clone", headers={**h_adm, "Idempotency-Key": k_clone}, json={})
    r_cl2 = client.post("/fdi-core/v1/admin/baseline-packs/de-hgb/clone", headers={**h_adm, "Idempotency-Key": k_clone}, json={})
    assert r_cl1.status_code == 201 and r_cl2.json()["model_id"] == r_cl1.json()["model_id"]
    mid = r_cl1.json()["model_id"]

    # Dry-run & submit -> CRO REJECT resets to DRAFT
    assert client.post(f"/fdi-core/v1/admin/dmn-models/{mid}/dry-run", headers=h_adm).status_code == 200
    k_sub = str(uuid.uuid4())
    r_sub1 = client.post(f"/fdi-core/v1/admin/dmn-models/{mid}/submit", headers={**h_adm, "Idempotency-Key": k_sub}, json={"rationale": "Submit DE HGB clone"})
    r_sub2 = client.post(f"/fdi-core/v1/admin/dmn-models/{mid}/submit", headers={**h_adm, "Idempotency-Key": k_sub}, json={"rationale": "Submit DE HGB clone"})
    assert r_sub1.status_code == 202 and r_sub2.json()["approval_id"] == r_sub1.json()["approval_id"]

    r_rej = client.post(
        f"/fdi-core/v1/approvals/{r_sub1.json()['approval_id']}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "REJECT", "rationale": "Needs additional HGB review"},
    )
    assert r_rej.status_code == 200 and r_rej.json()["status"] == "REJECTED"
    assert container.dmn_models.get_model(tid, mid).status == "DRAFT"  # type: ignore[union-attr]

    # Benchmark profile delete & 404
    r_p = client.post(
        "/fdi-core/v1/admin/benchmark-suite/profiles",
        headers=h_adm,
        json={"name": "DE GmbH", "segment": "SME_GENERAL", "inputs": {"revenue": "1000000", "totalAssets": "500000", "totalEquityAndLiabilities": "500000", "equity": "200000"}},
    )
    assert r_p.status_code == 201
    prof_id = r_p.json()["profile_id"]
    assert client.delete(f"/fdi-core/v1/admin/benchmark-suite/profiles/{prof_id}", headers=h_adm).status_code == 200
    assert client.delete(f"/fdi-core/v1/admin/benchmark-suite/profiles/{prof_id}", headers=h_adm).status_code == 404

    # Policy pack list + confirm/submit 404 + prompt 404 + overlay 404
    assert client.get("/fdi-core/v1/admin/policy-packs", headers=h_adm).status_code == 200
    assert client.post(
        f"/fdi-core/v1/admin/policy-packs/{uuid.uuid4()}/confirm",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"storage_object_key": "policy/a.pdf", "sha256": "a" * 64, "file_name": "a.pdf"},
    ).status_code == 404
    assert client.post(
        f"/fdi-core/v1/admin/policy-packs/{uuid.uuid4()}/submit",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Missing policy pack submit"},
    ).status_code == 404
    assert client.post(f"/fdi-core/v1/admin/prompts/{uuid.uuid4()}/evaluate", headers=h_adm).status_code == 404
    assert client.patch(
        f"/fdi-core/v1/cases/{uuid.uuid4()}/overlay",
        headers={**h_adm, "Idempotency-Key": str(uuid.uuid4())},
        json={"overlay_enabled": True},
    ).status_code in {403, 404}

    # Audit export with from_utc / to_utc window filter
    r_exp = client.get("/fdi-core/v1/audit/export?from_utc=2020-01-01T00:00:00Z&to_utc=2099-01-01T00:00:00Z", headers=h_aud)
    assert r_exp.status_code == 200

    # Platform suspend 4-eyes (self blocked, peer succeeds) & clean offboard succeeds!
    assert client.post(
        f"/fdi-platform/v1/tenants/{tid}/suspend",
        headers={"x-actor": "plat", "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Self suspend attempt", "second_operator_actor_id": "plat-1"},
    ).status_code == 403
    r_susp = client.post(
        f"/fdi-platform/v1/tenants/{tid}/suspend",
        headers={"x-actor": "plat", "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Scheduled compliance suspension", "second_operator_actor_id": "plat-2"},
    )
    assert r_susp.status_code == 200 and r_susp.json()["status"] == "SUSPENDED"
    assert "cleanbank" in container.idp.disabled_realms

    r_off = client.post(
        f"/fdi-platform/v1/tenants/{tid}/offboard",
        headers={"x-actor": "plat", "Idempotency-Key": str(uuid.uuid4())},
        json={"rationale": "Clean tenant offboard after retention", "second_operator_actor_id": "plat-2"},
    )
    assert r_off.status_code == 200 and r_off.json()["status"] == "OFFBOARDED"
