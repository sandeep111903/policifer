"""Sprint 4.5 Standing Real-Database (Postgres 16 `fdi_app_rw`) & Real-Keycloak 26 Integration Suite.

Runs automatically in GitHub Actions (`postgres-keycloak-integration` job) whenever:
  - `FDI_INTEGRATION_POSTGRES_APP_URL` and `FDI_INTEGRATION_POSTGRES_ONBOARDING_URL` are set
  - `FDI_INTEGRATION_KEYCLOAK_URL` is set

Skips cleanly during offline unit test runs when those environment variables are absent.
Zero mocks on Postgres or Keycloak — proves FORCE RLS, WORM triggers & SHA-256 chain recomputation,
B4 provenance & override-lock re-extraction skip, H3 real ACID UoW rollback, H2 2-thread concurrent
`decide_approval` race, H8 real `fin_table_rows.id` UUIDs, A2 `canonical_fields` DRAFT, and real
Keycloak 26 `private_key_jwt` token exchange + mapper rotation + disable + active-user check.
"""

from __future__ import annotations

import base64
import hashlib
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from src.fdi_core.adapters.live_infra_adapters import KeycloakAdminRealmAdapter
from src.fdi_core.adapters.postgres_analyst_repo import PostgresAnalystTrustRepository
from src.fdi_core.adapters.postgres_repos import (
    PostgresCaseRuntimeRepository,
    PostgresTenantRepository,
)
from src.fdi_core.config import settings
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.main import create_app
from src.fdi_core.ports.ai_ports import (
    CellBBox,
    ParsedDocumentAST,
    ParsedPage,
    ParsedTable,
    ParsedTableRow,
)
from src.fdi_core.ports.analyst_ports import RowMappingRecord
from src.fdi_core.ports.case_ports import FieldProvenanceMeta, PeriodFinancialState
from src.fdi_core.ports.interfaces import IntegrationClientSpec
from src.fdi_core.ports.memory_adapters import InMemoryStorageAdapter
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.security.live_auth import KeycloakJwksActorResolver

PG_APP_URL = os.environ.get("FDI_INTEGRATION_POSTGRES_APP_URL", "").strip()
PG_ONB_URL = os.environ.get("FDI_INTEGRATION_POSTGRES_ONBOARDING_URL", "").strip()
KC_URL = os.environ.get("FDI_INTEGRATION_KEYCLOAK_URL", "").strip()
KC_ADMIN_USER = os.environ.get("FDI_INTEGRATION_KEYCLOAK_ADMIN_USER", "kcadmin")
KC_ADMIN_PASS = os.environ.get("FDI_INTEGRATION_KEYCLOAK_ADMIN_PASSWORD", "ci_kc_admin_pass")


@pytest.mark.skipif(not (PG_APP_URL and PG_ONB_URL), reason="Real Postgres 16 integration env vars not set")
def test_real_postgres16_fdi_app_rw_rls_worm_provenance_uow_and_concurrency() -> None:
    """Executes strictly as least-privilege `fdi_app_rw` (NOBYPASSRLS) against real Postgres 16 + Alembic 0001/0002."""
    trepo = PostgresTenantRepository(app_dsn=PG_APP_URL, onboarding_dsn=PG_ONB_URL, storage_port=InMemoryStorageAdapter())
    crepo = PostgresCaseRuntimeRepository(app_dsn=PG_APP_URL)
    arepo = PostgresAnalystTrustRepository(app_dsn=PG_APP_URL)

    suffix = uuid.uuid4().hex[:6]
    t_a = trepo.create_tenant({
        "tenant_slug": f"pgbanka{suffix}",
        "legal_name": "PG Bank A N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    t_b = trepo.create_tenant({
        "tenant_slug": f"pgbankb{suffix}",
        "legal_name": "PG Bank B N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    trepo.save_defaults(t_a.tenant_id, {"primary_gaap": "IFRS", "default_currency": "EUR", "fiscal_year_convention": "CALENDAR"})
    trepo.save_defaults(t_b.tenant_id, {"primary_gaap": "IFRS", "default_currency": "EUR", "fiscal_year_convention": "CALENDAR"})

    cp_a = crepo.create_counterparty(t_a.tenant_id, {"legal_name": "Acme NL B.V.", "country_code": "NL", "portfolio_id": "CORP-NL"})
    case_a = crepo.create_case(t_a.tenant_id, {"counterparty_id": cp_a.counterparty_id, "requested_periods": ["2025"]}, created_by="fs-1")
    doc_a, _ = crepo.create_or_reuse_document_intent(
        t_a.tenant_id,
        tenant_slug=t_a.tenant_slug,
        case=case_a,
        original_file_name="fy2025.pdf",
        size_bytes=1024,
        sha256=hashlib.sha256(f"doc-{suffix}".encode()).hexdigest(),
        mime_type="application/pdf",
        doc_category="CAT1_STATUTORY_ACCOUNTS",
        scenario="ACTUAL",
    )

    # 1. H8/R6: Real fin_table_rows.id UUIDs persisted & returned by get_parsed_tables
    crepo.save_parsed_ast(
        t_a.tenant_id,
        case_a.case_id,
        doc_a.document_id,
        ParsedDocumentAST(
            page_count=1,
            language="nl",
            integrity_status="CLEAN",
            pages=(ParsedPage(1, "INCOME_STATEMENT", "Omzet 500000"),),
            tables=(
                ParsedTable(
                    table_ref="t_is",
                    statement_type="INCOME_STATEMENT",
                    pages=(1,),
                    currency="EUR",
                    scale="1",
                    periods=("2025",),
                    rows=(ParsedTableRow("r_1", "Netto-omzet", {"2025": "500000"}, CellBBox(1, 0, 0, 100, 10)),),
                ),
            ),
        ),
    )
    tables = crepo.get_parsed_tables(t_a.tenant_id, doc_a.document_id)
    assert len(tables) == 1 and tables[0].rows[0].table_row_id is not None
    real_row_uuid = str(uuid.UUID(tables[0].rows[0].table_row_id))

    # 2. B4: Persisted provenance + override lock + re-extraction protection verified directly in Postgres
    crepo.save_period_financials(
        t_a.tenant_id,
        case_a.case_id,
        [
            PeriodFinancialState(
                period_label="2025",
                scenario="ACTUAL",
                currency="EUR",
                scale="1",
                extracted_fields={"revenue": "500000", "cash": "60000"},
                field_bboxes={},
                derived_fields={},
                ratios={"EQUITY_RATIO": {"value": "0.45", "status": "OK"}},
                validation_report={
                    "checks": [
                        {
                            "check_id": "C-10",
                            "severity": "TIER1_BLOCKER",
                            "status": "WAIVED",
                            "residual": "100",
                            "waived_by_actor_id": "fs-2",
                            "waiver_rationale": "Confirmed rounding",
                        }
                    ]
                },
                dmn_model_name="neutral-health-ifrs",
                dmn_xml_sha256="a" * 64,
                field_provenance={
                    "revenue": FieldProvenanceMeta(
                        status="POPULATED",
                        field_type="EXTRACTED",
                        provenance_type="DOCUMENT",
                        source_document_id=doc_a.document_id,
                    ),
                    "cash": FieldProvenanceMeta(
                        status="OVERRIDDEN",
                        field_type="MANUAL",
                        provenance_type="SPECIALIST_OVERRIDE",
                        is_override_locked=True,
                        override_lock_tier="PEER_DUAL_CONTROL",
                    ),
                },
            )
        ],
    )
    # Re-extraction attempt MUST NOT overwrite the override-locked `cash` cell!
    crepo.save_extracted_periods(
        t_a.tenant_id,
        case_a.case_id,
        doc_a.document_id,
        {"2025": {"currency": "EUR", "scale": "1", "extracted_fields": {"cash": "12345", "revenue": "510000"}, "field_bboxes": {}}},
    )
    got_fin = crepo.get_case_financials(t_a.tenant_id, case_a.case_id)
    assert len(got_fin) == 1
    assert got_fin[0].extracted_fields["cash"] == "60000"  # Lock protected!
    assert got_fin[0].field_provenance["cash"].is_override_locked is True
    assert got_fin[0].field_provenance["cash"].override_lock_tier == "PEER_DUAL_CONTROL"
    assert got_fin[0].field_provenance["cash"].provenance_type == "SPECIALIST_OVERRIDE"
    assert got_fin[0].extracted_fields["revenue"] == "510000"  # Unlocked cell updated!

    # H8: Save row mapping with real table_row_id UUID & real financial_state_id FK
    arepo.save_row_mappings(
        t_a.tenant_id,
        [RowMappingRecord("", t_a.tenant_id, case_a.case_id, "2025", real_row_uuid, "revenue", "MAP", 100.0, "500000", "fs-1")],
    )
    assert len(arepo.list_row_mappings(t_a.tenant_id, case_a.case_id)) == 1

    # A2: Insert real canonical_fields DRAFT row
    draft_uuid = crepo.insert_canonical_field_draft(
        t_a.tenant_id, base_field_id="revenue", proposed_synonym="Omzet Groep", rationale="Alias", actor_id="fs-1"
    )
    assert uuid.UUID(draft_uuid)

    # 3. H3: Real Postgres ACID UoW rollback (zero partial commits across financial_states, WORM audit, outbox)
    before_audit = len(arepo.list_audit_entries(t_a.tenant_id))
    before_outbox = len(arepo.list_outbox_events(t_a.tenant_id))

    def _boom(tx: Any) -> None:
        crepo.set_case_status(t_a.tenant_id, case_a.case_id, "FROZEN", tx=tx)
        arepo.append_audit_entry(
            t_a.tenant_id,
            case_id=case_a.case_id,
            entity_type="ROLLBACK_TEST",
            entity_id=case_a.case_id,
            who_actor_id="fs-1",
            who_role="FINANCIAL_SPECIALIST",
            old_value="a",
            new_value="b",
            why_rationale="Must roll back",
            where_provenance={"k": "v"},
            tx=tx,
        )
        arepo.append_outbox_event(
            t_a.tenant_id,
            subject_id=case_a.case_id,
            event_type="fdi.test.rollback",
            correlation_id="c-rb",
            cloudevent={"id": str(uuid.uuid4())},
            tx=tx,
        )
        raise RuntimeError("forced-uow-abort")

    with pytest.raises(RuntimeError, match="forced-uow-abort"):
        arepo.run_in_uow(t_a.tenant_id, _boom)

    assert crepo.get_case(t_a.tenant_id, case_a.case_id).status != "FROZEN"  # type: ignore[union-attr]
    assert len(arepo.list_audit_entries(t_a.tenant_id)) == before_audit
    assert len(arepo.list_outbox_events(t_a.tenant_id)) == before_outbox

    # 4. H2: Real 2-thread concurrent `decide_approval` race -> exactly 1 APPROVED, 1 409 ALREADY_DECIDED
    appr = arepo.create_approval_request(
        t_a.tenant_id,
        case_id=case_a.case_id,
        portfolio_id="CORP-NL",
        request_type="MATERIAL_OVERRIDE",
        required_checker_role="FINANCIAL_SPECIALIST",
        target_entity_type="FINANCIAL_STATE",
        target_entity_id=got_fin[0].field_provenance["cash"].financial_state_id or case_a.case_id,
        diff_summary={"field_id": "cash", "old_value": "60000", "new_value": "62000"},
        maker_actor_id="fs-1",
        maker_role="FINANCIAL_SPECIALIST",
    )
    barrier = threading.Barrier(2)

    def _race(checker: str) -> str:
        barrier.wait(timeout=10)
        try:
            res = arepo.decide_approval(
                t_a.tenant_id,
                appr.approval_id,
                decision="APPROVE",
                checker_actor_id=checker,
                checker_role="FINANCIAL_SPECIALIST",
                rationale=f"Approved by {checker}",
            )
            return res.status
        except FdiProblemError as exc:
            return f"{exc.status}:{exc.error_code}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted([f.result() for f in [pool.submit(_race, "fs-2"), pool.submit(_race, "fs-3")]])
    assert outcomes == ["409:ALREADY_DECIDED", "APPROVED"]

    # H1/R1: `expire_approval` transitions PENDING -> EXPIRED in Postgres
    appr_exp = arepo.create_approval_request(
        t_a.tenant_id,
        case_id=case_a.case_id,
        portfolio_id="CORP-NL",
        request_type="MATERIAL_OVERRIDE",
        required_checker_role="FINANCIAL_SPECIALIST",
        target_entity_type="FINANCIAL_STATE",
        target_entity_id=case_a.case_id,
        diff_summary={},
        maker_actor_id="fs-1",
        maker_role="FINANCIAL_SPECIALIST",
    )
    assert arepo.expire_approval(t_a.tenant_id, appr_exp.approval_id, rationale="stale").status == "EXPIRED"

    # 5. M8 + Q7: Multi-entry WORM audit chain verified byte-for-byte against Postgres trigger + WORM UPDATE blocked!
    a1 = arepo.append_audit_entry(
        t_a.tenant_id,
        case_id=case_a.case_id,
        entity_type="FIELD_OVERRIDE",
        entity_id=case_a.case_id,
        who_actor_id="fs-1",
        who_role="FINANCIAL_SPECIALIST",
        old_value="50000",
        new_value="60000",
        why_rationale="First WORM entry",
        where_provenance={"period": "2025", "page": 2},
    )
    a2 = arepo.append_audit_entry(
        t_a.tenant_id,
        case_id=case_a.case_id,
        entity_type="SNAPSHOT_FREEZE",
        entity_id=case_a.case_id,
        who_actor_id="fs-1",
        who_role="FINANCIAL_SPECIALIST",
        old_value="IN_REVIEW",
        new_value="FROZEN",
        why_rationale="Second WORM entry",
        where_provenance={"version": 1},
    )
    valid, cnt, head = arepo.verify_audit_chain(t_a.tenant_id)
    assert valid is True and cnt >= 2 and head == a2.entry_hash and a2.prev_hash == a1.entry_hash

    anchor = arepo.save_audit_anchor(
        t_a.tenant_id,
        upto_chain_seq=a2.chain_seq,
        head_hash=a2.entry_hash,
        s3_anchor_uri=f"s3://fdi-test/{t_a.tenant_id}/audit-anchor.json",
    )
    assert anchor.upto_chain_seq == a2.chain_seq and len(arepo.list_audit_anchors(t_a.tenant_id)) == 1

    # Verify DB WORM trigger blocks UPDATE on override_audit_log as fdi_app_rw
    with psycopg.connect(PG_APP_URL) as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (t_a.tenant_id,))
        with pytest.raises(psycopg.Error):
            cur.execute("UPDATE fdi_core.override_audit_log SET why_rationale = 'TAMPERED' WHERE id = %s", (a1.audit_id,))

    # 6. M6 + R7: Snapshot v1 -> v2 `prev_snapshot_sha256` chaining + monotonic outbox `subject_seq`
    s1 = arepo.save_verified_snapshot(
        t_a.tenant_id,
        counterparty_id=cp_a.counterparty_id,
        case_id=case_a.case_id,
        portfolio_id="CORP-NL",
        pinned_case_row_version=1,
        periods_covered=["2025"],
        neutral_dmn_sha256="a" * 64,
        payload={"periods": []},
        payload_sha256="1" * 64,
        s3_anchor_uri="s3://b/s1",
        retention_until="2027-12-30T00:00:00Z",
        sealed_by_actor_id="fs-1",
    )
    s2 = arepo.save_verified_snapshot(
        t_a.tenant_id,
        counterparty_id=cp_a.counterparty_id,
        case_id=case_a.case_id,
        portfolio_id="CORP-NL",
        pinned_case_row_version=2,
        periods_covered=["2025"],
        neutral_dmn_sha256="a" * 64,
        payload={"periods": [], "prev_snapshot_sha256": s1.payload_sha256},
        payload_sha256="2" * 64,
        s3_anchor_uri="s3://b/s2",
        retention_until="2027-12-30T00:00:00Z",
        sealed_by_actor_id="fs-1",
        prev_snapshot_sha256=s1.payload_sha256,
    )
    assert s1.snapshot_version == 1 and s2.snapshot_version == 2 and s2.prev_snapshot_sha256 == "1" * 64

    ev1 = arepo.append_outbox_event(t_a.tenant_id, subject_id=case_a.case_id, event_type="fdi.e1", correlation_id="c1", cloudevent={"id": "1"})
    ev2 = arepo.append_outbox_event(t_a.tenant_id, subject_id=case_a.case_id, event_type="fdi.e2", correlation_id="c2", cloudevent={"id": "2"})
    assert (ev1.subject_seq, ev2.subject_seq) == (1, 2)

    # 7. FORCE RLS cross-tenant isolation negative: Tenant B sees ZERO rows from Tenant A!
    assert crepo.get_case(t_b.tenant_id, case_a.case_id) is None
    assert crepo.get_case_financials(t_b.tenant_id, case_a.case_id) == []
    assert arepo.list_row_mappings(t_b.tenant_id, case_a.case_id) == []
    assert arepo.list_approvals(t_b.tenant_id) == []
    assert arepo.list_audit_entries(t_b.tenant_id) == []
    assert arepo.get_snapshot(t_b.tenant_id, s1.snapshot_id) is None
    assert arepo.list_outbox_events(t_b.tenant_id) == []


@pytest.mark.skipif(not KC_URL, reason="Real Keycloak 26 integration env var not set")
def test_real_keycloak26_private_key_jwt_rotation_disable_and_active_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """Proves real RFC 7523 `private_key_jwt` exchange, R5b mapper update on rotation, R5c list/disable, and §4.1 active-user check against Keycloak 26."""
    monkeypatch.setattr(settings, "keycloak_internal_base_url", KC_URL)
    monkeypatch.setattr(settings, "keycloak_issuer_base_url", KC_URL)

    realm_slug = f"kcint{uuid.uuid4().hex[:6]}"
    kc = KeycloakAdminRealmAdapter(base_url=KC_URL, admin_user=KC_ADMIN_USER, admin_password=KC_ADMIN_PASS)
    kc.provision_realm(realm_slug, f"admin@{realm_slug}.nl")

    def _gen_rsa() -> tuple[rsa.RSAPrivateKey, str]:
        priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        der = priv.public_key().public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return priv, base64.b64encode(der).decode("ascii")

    priv1, spki1 = _gen_rsa()
    res1 = kc.upsert_integration_client(
        IntegrationClientSpec(
            realm=realm_slug,
            tenant_slug=realm_slug,
            client_id="pega-ci",
            signing_alg="RS256",
            allowed_portfolios=("CORP-NL",),
            scopes=("cases:read", "snapshots:read"),
            public_key_spki_b64=spki1,
        )
    )
    assert res1.created is True

    def _exchange_token(priv_key: rsa.RSAPrivateKey, client_id: str) -> httpx.Response:
        now = int(time.time())
        assertion = jwt.encode(
            {
                "iss": client_id,
                "sub": client_id,
                "aud": f"{KC_URL.rstrip('/')}/realms/{realm_slug}",
                "jti": str(uuid.uuid4()),
                "iat": now,
                "exp": now + 60,
            },
            priv_key,
            algorithm="RS256",
        )
        return httpx.post(
            res1.token_endpoint,
            data={
                "grant_type": "client_credentials",
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": assertion,
            },
            timeout=10.0,
        )

    # 1. Mint real Keycloak RS256 access token & verify statelessly via KeycloakJwksActorResolver + FastAPI!
    tok_resp1 = _exchange_token(priv1, "pega-ci")
    assert tok_resp1.status_code == 200, tok_resp1.text
    access_tok1 = tok_resp1.json()["access_token"]

    container = build_memory_container()
    t = container.tenants.create_tenant({
        "tenant_slug": realm_slug,
        "legal_name": "KC Int Bank",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    container.tenants.update_tenant_status(t.tenant_id, "ACTIVE")
    cp = container.cases.create_counterparty(t.tenant_id, {"legal_name": "Acme", "country_code": "NL", "portfolio_id": "CORP-NL"})
    resolver = KeycloakJwksActorResolver(
        tenant_repo=container.tenants,
        keycloak_base_url=KC_URL,
        min_refresh_interval_s=0.0,
    )
    container.actor_resolver = resolver
    client = TestClient(create_app(container))

    h1 = {"Host": f"{realm_slug}.api.localhost", "Authorization": f"Bearer {access_tok1}"}
    assert client.get("/fdi-core/v1/cases", headers=h1).status_code == 200
    # M3: `cases:write` not in initial scopes -> 403!
    assert client.post(
        "/fdi-core/v1/cases",
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": cp.counterparty_id, "requested_periods": ["2025"]},
    ).status_code == 403

    # 2. R5b: Rotate key AND update allowed_portfolios + fdi_scopes -> old key fails, new JWT carries new claims!
    priv2, spki2 = _gen_rsa()
    res2 = kc.upsert_integration_client(
        IntegrationClientSpec(
            realm=realm_slug,
            tenant_slug=realm_slug,
            client_id="pega-ci",
            signing_alg="RS256",
            allowed_portfolios=("CORP-NL", "SME-DE"),
            scopes=("cases:read", "cases:write", "snapshots:read"),
            public_key_spki_b64=spki2,
        ),
        replace_existing=True,
    )
    assert res2.created is False
    assert _exchange_token(priv1, "pega-ci").status_code in {400, 401}

    tok_resp2 = _exchange_token(priv2, "pega-ci")
    assert tok_resp2.status_code == 200, tok_resp2.text
    access_tok2 = tok_resp2.json()["access_token"]
    unverified = jwt.decode(access_tok2, options={"verify_signature": False})
    assert sorted(unverified["allowed_portfolios"]) == ["CORP-NL", "SME-DE"]
    assert "cases:write" in unverified["fdi_scopes"]

    h2 = {"Host": f"{realm_slug}.api.localhost", "Authorization": f"Bearer {access_tok2}"}
    assert client.post(
        "/fdi-core/v1/cases",
        headers={**h2, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": cp.counterparty_id, "requested_periods": ["2025"]},
    ).status_code == 201

    # 3. R5c: list_integration_clients & disable_integration_client -> token exchange immediately fails!
    listed = kc.list_integration_clients(realm_slug)
    assert any(c.client_id == "pega-ci" and c.enabled for c in listed)
    assert kc.disable_integration_client(realm_slug, "pega-ci") is True
    assert _exchange_token(priv2, "pega-ci").status_code in {400, 401}

    # 4. §4.1: Active-user check against real Keycloak user (enabled -> True, disabled -> False)
    with httpx.Client(timeout=10.0) as hc:
        adm_tok = kc._get_admin_token(hc)
        adm_hdr = {"Authorization": f"Bearer {adm_tok}", "Content-Type": "application/json"}
        u_crt = hc.post(
            f"{KC_URL.rstrip('/')}/admin/realms/{realm_slug}/users",
            headers=adm_hdr,
            json={"username": "checker1", "enabled": True, "email": "checker1@bank.nl"},
        )
        assert u_crt.status_code == 201
        user_id = u_crt.headers["location"].rstrip("/").rsplit("/", 1)[-1]
        assert kc.is_user_active(realm_slug, user_id) is True

        # Disable user & invalidate local cache -> must return False
        u_dis = hc.put(
            f"{KC_URL.rstrip('/')}/admin/realms/{realm_slug}/users/{user_id}",
            headers=adm_hdr,
            json={"enabled": False},
        )
        assert u_dis.status_code in {200, 204}
        kc._active_cache.clear()
        assert kc.is_user_active(realm_slug, user_id) is False
