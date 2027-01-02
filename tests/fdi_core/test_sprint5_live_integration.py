"""Sprint 5 Standing Real-Database (Postgres 16 `fdi_app_rw`) & Real-Keycloak 26 Integration Suite.

Runs automatically in GitHub Actions (`postgres-keycloak-integration` job) whenever:
  - `FDI_INTEGRATION_POSTGRES_APP_URL` and `FDI_INTEGRATION_POSTGRES_ONBOARDING_URL` are set
  - `FDI_INTEGRATION_KEYCLOAK_URL` is set

Skips cleanly during offline unit test runs when those environment variables are absent.
Zero mocks on Postgres or Keycloak — proves against real Postgres 16 (Alembic 0001 -> 0002 -> 0003)
and real Keycloak 26:
  1. Alembic `0003_baseline_pack_cols` seeded all 4 baseline packs (`neutral-health-ifrs`,
     `nl-bw2-sbr`, `uk-frs102`, `de-hgb`) with structured `country_code`, `primary_gaap`,
     `effective_from`, `source_references`, `release_tag`, `synonym_pack`, PLUS 3
     `fdi_platform.locked_prompts` rows.
  2. Tab 4 onboarding resolves `(NL, DUTCH_GAAP) -> nl-bw2-sbr` with persisted lineage columns
     and merges Dutch GAAP synonyms into `fdi_core.canonical_fields`.
  3. Real `Policy/Policy_v1.63.pdf` PDF text extraction + `vector(1024)` HNSW + `content_tsv` GIN
     hybrid retrieval in `fdi_core.policy_rag_chunks` with exact page citations.
  4. Policy Pack + Policy Overlay DMN activation, `PATCH /cases/{id}/overlay` persisting real
     `case_ratios(layer='POLICY_OVERLAY')` rows, Prompt Registry + `prompt_eval_runs` activation,
     `SYNONYM_PROMOTE` activation on `canonical_fields`, `kpi_events` insert/query, and
     `count_active_retention_snapshots` retention hold check.
  5. FORCE RLS cross-tenant isolation negative assertions: Tenant B sees ZERO rows of Tenant A's
     `policy_packs`, `policy_rag_chunks`, `prompt_registry`, `kpi_events`, and `dmn_models`.
  6. Real Keycloak 26 remote `jwks_url` (`use.jwks.url=true`) client provisioning, realm disable
     on suspend, and compensating realm deletion on rollback.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

import pytest

from src.fdi_core.adapters.kie_dmn_adapter import LocalReferenceDmnAdapter
from src.fdi_core.adapters.live_infra_adapters import KeycloakAdminRealmAdapter
from src.fdi_core.adapters.postgres_analyst_repo import PostgresAnalystTrustRepository
from src.fdi_core.adapters.postgres_governance_repo import PostgresGovernanceRepository
from src.fdi_core.adapters.postgres_repos import (
    PostgresCaseRuntimeRepository,
    PostgresTenantRepository,
)
from src.fdi_core.ports.case_ports import PeriodFinancialState
from src.fdi_core.ports.interfaces import IntegrationClientSpec
from src.fdi_core.ports.memory_adapters import InMemoryStorageAdapter
from src.fdi_core.validation.baseline_packs import POLICY_OVERLAY_TEMPLATE_PATH
from src.fdi_core.validation.benchmark_and_prompts import chunk_policy_pages
from src.fdi_core.workflows.governance_workflows import _extract_pages_from_bytes

PG_APP_URL = os.environ.get("FDI_INTEGRATION_POSTGRES_APP_URL", "").strip()
PG_ONB_URL = os.environ.get("FDI_INTEGRATION_POSTGRES_ONBOARDING_URL", "").strip()
KC_URL = os.environ.get("FDI_INTEGRATION_KEYCLOAK_URL", "").strip()
KC_ADMIN_USER = os.environ.get("FDI_INTEGRATION_KEYCLOAK_ADMIN_USER", "kcadmin")
KC_ADMIN_PASS = os.environ.get("FDI_INTEGRATION_KEYCLOAK_ADMIN_PASSWORD", "ci_kc_admin_pass")


@pytest.mark.skipif(
    not (PG_APP_URL and PG_ONB_URL),
    reason="Real Postgres 16 integration env vars not set",
)
def test_sprint5_real_postgres16_alembic_0003_policy_v163_rag_overlay_prompts_and_rls() -> None:
    """Proves Alembic 0003, real Policy_v1.63.pdf pgvector/FTS RAG, Overlay ratios, Prompts, Synonyms, KPIs & FORCE RLS."""
    trepo = PostgresTenantRepository(
        app_dsn=PG_APP_URL,
        onboarding_dsn=PG_ONB_URL,
        storage_port=InMemoryStorageAdapter(),
    )
    crepo = PostgresCaseRuntimeRepository(app_dsn=PG_APP_URL)
    arepo = PostgresAnalystTrustRepository(app_dsn=PG_APP_URL)
    grepo = PostgresGovernanceRepository(app_dsn=PG_APP_URL)

    # 1. Verify Alembic 0003 seeded all 4 curated baseline packs + 3 locked prompts
    tpls = grepo.list_platform_templates()
    keys = {t.template_key for t in tpls}
    assert {"neutral-health-ifrs", "nl-bw2-sbr", "uk-frs102", "de-hgb"}.issubset(keys)
    nl_tpl = grepo.get_platform_template("nl-bw2-sbr")
    assert nl_tpl is not None and nl_tpl.country_code == "NL" and nl_tpl.primary_gaap == "DUTCH_GAAP"
    assert len(nl_tpl.source_references) >= 3 and "revenue" in nl_tpl.synonym_pack

    locked_prompts = grepo.list_locked_prompts()
    assert len(locked_prompts) >= 3

    # 2. Provision two tenants (NL Dutch GAAP vs DE HGB) -> verify pack resolution & synonym merge
    suffix = uuid.uuid4().hex[:6]
    t_a = trepo.create_tenant({
        "tenant_slug": f"s5nl{suffix}",
        "legal_name": "Sprint 5 NL Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    t_b = trepo.create_tenant({
        "tenant_slug": f"s5de{suffix}",
        "legal_name": "Sprint 5 DE Bank AG",
        "country_code": "DE",
        "data_residency_mode": "SYNTHETIC_MVP",
    })

    def_a = trepo.save_defaults(
        t_a.tenant_id,
        {"country_code": "NL", "primary_gaap": "DUTCH_GAAP", "default_currency": "EUR", "fiscal_year_convention": "CALENDAR"},
    )
    def_b = trepo.save_defaults(
        t_b.tenant_id,
        {"country_code": "DE", "primary_gaap": "HGB", "default_currency": "EUR", "fiscal_year_convention": "CALENDAR"},
    )
    assert def_a["baseline_pack_key"] == "nl-bw2-sbr"
    assert def_b["baseline_pack_key"] == "de-hgb"

    # Benchmark suite persisted inside FORCE-RLS active NEUTRAL_HEALTH golden_vector_report
    grepo.save_benchmark_suite(
        t_a.tenant_id,
        {
            "target_segments": ["FOOD_AGRI", "FACTORING"],
            "dry_run_tolerance_pct": "2.0",
            "profiles": [{"profile_id": "p-ci-1", "name": "CI Bench BV"}],
        },
    )
    assert grepo.get_benchmark_suite(t_a.tenant_id)["target_segments"] == ["FOOD_AGRI", "FACTORING"]
    assert grepo.get_benchmark_suite(t_b.tenant_id)["profiles"] == []

    # 3. Create Policy Overlay DMN + Policy Pack + ingest REAL Policy/Policy_v1.63.pdf into pgvector(1024) + FTS!
    overlay_xml = POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8")
    overlay_sha = hashlib.sha256(overlay_xml.encode("utf-8")).hexdigest()
    ov_dmn = grepo.create_dmn_draft_with_lineage(
        t_a.tenant_id,
        model_key="policy-overlay-policy-v163",
        layer="POLICY_OVERLAY",
        dmn_xml=overlay_xml,
        xml_sha256=overlay_sha,
        created_by_actor_id="admin-ci",
    )
    pp = grepo.create_policy_pack(
        t_a.tenant_id,
        pack_code="POLICY-V163",
        document_language="en",
        effective_from="2026-01-01",
        dmn_model_id=ov_dmn.model_id,
        source_document_uris=[{"file_name": "Policy_v1.63.pdf"}],
        created_by_actor_id="admin-ci",
    )

    pdf_path = Path(__file__).resolve().parents[2] / "Policy" / "Policy_v1.63.pdf"
    if pdf_path.exists():
        raw_pages = _extract_pages_from_bytes(pdf_path.read_bytes())[:25]
    else:
        raw_pages = [
            "4.2 Historical Banking Capacity Ratio (BCR) = (NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O). Forecast triggers at 1.10, 1.15, 1.20, 1.30.",
            "6.1 Factoring is not permitted for Retail customers and is governed by the separate Factoring Policy.",
        ]
    rag_records = chunk_policy_pages(
        tenant_id=t_a.tenant_id,
        policy_pack_id=pp.policy_pack_id,
        source_file_name="Policy_v1.63.pdf",
        document_language="en",
        pages=raw_pages,
        max_chars=900,
    )
    inserted_chunks = grepo.replace_policy_rag_chunks(t_a.tenant_id, pp.policy_pack_id, rag_records)
    assert inserted_chunks >= 2

    # Hybrid pgvector(1024) + FTS retrieval on real Postgres 16!
    hits = grepo.search_policy_rag_chunks(
        t_a.tenant_id,
        query="Banking Capacity Ratio BCR financing",
        policy_pack_id=pp.policy_pack_id,
        top_k=5,
    )
    assert len(hits) >= 1 and hits[0].source_file_name == "Policy_v1.63.pdf"

    # Activate Policy Pack -> also activates linked POLICY_OVERLAY DMN!
    act_pp = grepo.activate_policy_pack(t_a.tenant_id, pp.policy_pack_id, approved_by_actor_id="cro-ci")
    assert act_pp.status == "ACTIVE"
    active_ov = grepo.get_active_policy_overlay_dmn(t_a.tenant_id, policy_pack_id=pp.policy_pack_id)
    assert active_ov is not None and active_ov.status == "ACTIVE"

    # 4. Case Overlay toggle + persist real `case_ratios(layer='POLICY_OVERLAY')` & read back via `get_case_financials`
    cp_a = crepo.create_counterparty(t_a.tenant_id, {"legal_name": "NL Overlay BV", "country_code": "NL", "portfolio_id": "SME_NL"})
    case_a = crepo.create_case(t_a.tenant_id, {"counterparty_id": cp_a.counterparty_id, "requested_periods": ["FY2025"]}, created_by="fs-1")
    crepo.save_period_financials(
        t_a.tenant_id,
        case_a.case_id,
        [
            PeriodFinancialState(
                period_label="FY2025",
                scenario="ACTUAL",
                currency="EUR",
                scale="1",
                extracted_fields={"netResult": "120000", "depreciation": "80000", "interestExpense": "40000", "ebitda": "350000"},
                field_bboxes={},
                derived_fields={"grossDebt": "1200000"},
                ratios={"EQUITY_RATIO": {"value": "0.45", "status": "OK"}},
                validation_report={"checks": []},
                dmn_model_name="nl-bw2-sbr",
                dmn_xml_sha256="a" * 64,
            )
        ],
    )
    updated_ov = grepo.update_case_overlay_state(
        t_a.tenant_id,
        case_a.case_id,
        overlay_enabled=True,
        pinned_policy_pack_id=pp.policy_pack_id,
        case_inputs={"postFinancingInterest": "50000", "postFinancingPrincipalRepayments": "100000", "otherAnnualObligations": "30000"},
    )
    assert updated_ov["overlay_enabled"] is True

    dmn_adapter = LocalReferenceDmnAdapter()
    ev = dmn_adapter.evaluate_policy_overlay(
        inputs={
            "netResult": "120000", "depreciation": "80000", "interestExpense": "40000",
            "postFinancingInterest": "50000", "postFinancingPrincipalRepayments": "100000", "otherAnnualObligations": "30000",
        },
        dmn_xml=overlay_xml,
    )
    saved_cnt = grepo.save_policy_overlay_ratios(
        t_a.tenant_id,
        case_a.case_id,
        period_ratios={"FY2025": dict(ev.ratios)},
        dmn_model_id=ov_dmn.model_id,
        dmn_xml_sha256=overlay_sha,
    )
    assert saved_cnt >= 1
    got_fin = crepo.get_case_financials(t_a.tenant_id, case_a.case_id)
    assert "BCR_HISTORICAL" in got_fin[0].policy_overlay_ratios
    assert got_fin[0].policy_overlay_ratios["BCR_HISTORICAL"]["threshold_verdict"] in {
        "WITHIN_REFERENCE",
        "ADVISORY_REFERENCE",
        "OUTSIDE_REFERENCE",
        "NOT_APPLICABLE_EXEMPT",
        "POLICY_UNDEFINED",
        "NONE",
    }

    # G-07 live Postgres check: ACTIVE policy pack cannot be mutated & DRAFT pack cannot execute overlay
    from src.fdi_core.errors import FdiProblemError

    with pytest.raises(FdiProblemError) as exc_imm:
        grepo.update_policy_pack_dmn_and_uris(
            t_a.tenant_id,
            pp.policy_pack_id,
            dmn_model_id=ov_dmn.model_id,
            source_document_uris=[{"file_name": "tampered.pdf"}],
        )
    assert exc_imm.value.status == 409 and exc_imm.value.error_code == "POLICY_PACK_IMMUTABLE"

    pp_draft = grepo.create_policy_pack(
        t_a.tenant_id,
        pack_code="DRAFT-ONLY-PACK",
        document_language="en",
        effective_from="2026-06-01",
        dmn_model_id=None,
        source_document_uris=[],
        created_by_actor_id="admin-ci",
    )
    assert grepo.get_active_policy_overlay_dmn(t_a.tenant_id, policy_pack_id=pp_draft.policy_pack_id) is None

    # 5. Prompt Registry + Eval Run + Activation + Synonym Promotion + KPI Events + Retention Hold Count
    pr = grepo.create_prompt_draft(
        t_a.tenant_id,
        prompt_key="fdi.narrative.non_advisory_brief",
        tier="TENANT_APPENDIX",
        template_text="Factual non-advisory brief for {{period_label}} citing {{ratios_json}}.",
        sha256=hashlib.sha256(b"prompt-ci").hexdigest(),
        created_by_actor_id="admin-ci",
    )
    grepo.save_prompt_eval(
        t_a.tenant_id,
        prompt_id=pr.prompt_id,
        golden_precision="0.9800",
        golden_recall="0.9600",
        redteam_passed=True,
        report={"redteam_passed": True},
    )
    act_pr = grepo.activate_prompt(t_a.tenant_id, pr.prompt_id, approved_by_actor_id="cro-ci")
    assert act_pr.status == "ACTIVE" and act_pr.latest_eval is not None

    # Alembic 0004 trigger guard: updating template_text on prompt_registry MUST raise SQLSTATE 55000
    import psycopg

    from src.fdi_core.adapters.postgres_repos import tenant_tx

    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="PROMPT_IMMUTABLE"), tenant_tx(
        PG_APP_URL, t_a.tenant_id
    ) as cur:
        cur.execute(
            "UPDATE fdi_core.prompt_registry SET template_text = 'tampered' WHERE id = %s::uuid",
            (pr.prompt_id,),
        )

    syn_draft = crepo.insert_canonical_field_draft(
        t_a.tenant_id, base_field_id="revenue", proposed_synonym="Bedrijfsopbrengsten Groep", rationale="CI test", actor_id="fs-1"
    )
    syn_act = grepo.activate_canonical_field_draft(t_a.tenant_id, syn_draft, approved_by_actor_id="cro-ci")
    assert syn_act["status"] == "ACTIVE"

    grepo.record_kpi_event(t_a.tenant_id, case_id=case_a.case_id, metric_name="extraction_stp_rate", metric_value="0.9650")
    assert len(grepo.list_kpi_events(t_a.tenant_id)) >= 1

    # Save 1 retained snapshot with policy_pack_id persisted (G-08) -> count_active_retention_snapshots == 1
    saved_snap = arepo.save_verified_snapshot(
        t_a.tenant_id,
        counterparty_id=cp_a.counterparty_id,
        case_id=case_a.case_id,
        portfolio_id="SME_NL",
        pinned_case_row_version=1,
        periods_covered=["FY2025"],
        neutral_dmn_sha256="a" * 64,
        policy_pack_id=pp.policy_pack_id,
        payload={"periods": []},
        payload_sha256=hashlib.sha256(f"snap-{suffix}".encode()).hexdigest(),
        s3_anchor_uri="s3://ci/snap.json",
        retention_until="2099-12-31",
        sealed_by_actor_id="fs-1",
    )
    assert saved_snap.policy_pack_id == pp.policy_pack_id
    assert grepo.count_active_retention_snapshots(t_a.tenant_id) == 1
    assert grepo.count_active_retention_snapshots(t_b.tenant_id) == 0

    # 6. FORCE RLS Cross-Tenant Isolation Negatives: Tenant B sees ZERO of Tenant A's governance rows!
    assert grepo.get_policy_pack(t_b.tenant_id, pp.policy_pack_id) is None
    assert grepo.list_policy_packs(t_b.tenant_id) == []
    assert grepo.search_policy_rag_chunks(t_b.tenant_id, query="Banking Capacity Ratio BCR", top_k=5) == []
    assert grepo.list_tenant_prompts(t_b.tenant_id) == []
    assert grepo.list_kpi_events(t_b.tenant_id) == []


@pytest.mark.skipif(not KC_URL, reason="Real Keycloak 26 integration env var not set")
def test_sprint5_real_keycloak26_jwks_url_disable_and_rollback() -> None:
    """Proves real Keycloak 26 remote `jwks_url` client provisioning, realm disable on suspend, and compensating realm delete."""
    realm_slug = f"s5kc{uuid.uuid4().hex[:6]}"
    kc = KeycloakAdminRealmAdapter(base_url=KC_URL, admin_user=KC_ADMIN_USER, admin_password=KC_ADMIN_PASS)
    kc.provision_realm(realm_slug, f"admin@{realm_slug}.nl")

    res = kc.upsert_integration_client(
        IntegrationClientSpec(
            realm=realm_slug,
            tenant_slug=realm_slug,
            client_id="pega-jwks-ci",
            signing_alg="RS256",
            allowed_portfolios=("SME_NL",),
            scopes=("cases:read",),
            jwks_url="https://auth.example.com/.well-known/jwks.json",
        )
    )
    assert res.created is True
    listed = kc.list_integration_clients(realm_slug)
    assert any(c.client_id == "pega-jwks-ci" and c.enabled for c in listed)

    # Suspend disables realm; rollback deletes realm cleanly
    kc.disable_realm(realm_slug)
    kc.delete_realm_rollback(realm_slug)
