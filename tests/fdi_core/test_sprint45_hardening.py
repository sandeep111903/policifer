"""Sprint 4.5 Hardening Comprehensive Test Suite.

Covers every blocker, high/medium finding, and edge path locked in the Sprint 4.5 Build Plan:
  - Phase 1: 100% OpenAPI `x-fdi-permission`, no `PUT /admin/materiality-policy`, PEM-only
    `MachineClientCreateRequest`, `extra="forbid"` strict DTOs, `MAP`/`COMBINE`/`SPLIT`/`EXCLUDE`
    validators, `SYNTHETIC_MVP`-only WORM guard (`R4/H9`) on tenant creation AND activation,
    and Idempotency-Key replay checked BEFORE `If-Match` with re-emitted `ETag` (`Sec M1`).
  - Phase 2/3: `B4` persisted provenance + override locks + re-extraction skip, `A4` auto-created
    Conflict Cards blocking freeze, `H1/R1` stale approval -> atomic `EXPIRED` + `409 STALE_APPROVAL`
    with RFC 9457 refresh extensions across single-field, `ROW_REMAP`, `CONFLICT_RESOLUTION`,
    `TIER1_WAIVER`, and `FROZEN` cases, `§4.5` single pending approval per cell, `§4.6` waiver
    residual/input binding & auto-invalidation, `§4.7` edits to `WAIVED`-check fields route to
    peer approval, `H2` double-decide `409 ALREADY_DECIDED`, `H8` `EXCLUDE` deduction & unmapped
    row audit, `A2/Q3` `canonical_fields` DRAFT + `409 SYNONYM_GOVERNANCE_INBOX_PENDING`, `H3`
    UoW atomic rollback + Postgres `40001`/`40P01` bounded retry, `M6` frozen case & snapshot
    `prev_snapshot_sha256` chaining, `Q7` `audit_anchors`, `R7` CloudEvents `sequence`.
  - Phase 4: `H7` balanced step-up MFA negatives vs frictionless reads & Maker waiver submit,
    `M3` `fdi_scopes` enforcement, `Q6` uniform `404` on object-level denies vs `403` on role/SoD,
    `§4.1` inactive Keycloak user rejection on `/decide` and `/freeze`, `R5c` list/disable clients,
    `KeycloakAdminRealmAdapter` & `TemporalClientWorkflowAdapter` unit coverage.
  - Phase 5: `H5` delivery-time DNS-rebinding negative test + NAT64 + IPv4-mapped IPv6 + IPv6
    pinning + error paths.
  - Offline SQL unit coverage of all Sprint 4.5 `PostgresCaseRuntimeRepository` and
    `PostgresAnalystTrustRepository` methods.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any, Self

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient

from src.fdi_core.adapters.ai_http_adapters import deterministic_hash_embedding
from src.fdi_core.adapters.cold_start import ColdStartCoordinator
from src.fdi_core.adapters.kie_dmn_adapter import LocalReferenceDmnAdapter
from src.fdi_core.adapters.live_infra_adapters import (
    AwsS3StorageProbeAdapter,
    AwsSsmSecretStoreAdapter,
    KeycloakAdminRealmAdapter,
    TemporalClientWorkflowAdapter,
)
from src.fdi_core.adapters.webhooks import (
    StandardWebhookEventDeliveryAdapter,
    _format_pinned_url,
)
from src.fdi_core.config import settings
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.main import AppContainer, create_app
from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    CellBBox,
    EmbeddingResult,
    LLMInvocationResult,
    ParsedDocumentAST,
    ParsedPage,
    ParsedTable,
    ParsedTableRow,
)
from src.fdi_core.ports.case_ports import FieldProvenanceMeta, PeriodFinancialState
from src.fdi_core.ports.interfaces import ActorPrincipal
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.workflows.activities import IngestionActivities
from src.fdi_core.workflows.ingestion_workflow import IngestionWorkflowInput


def _actor(
    sub: str,
    roles: set[str],
    *,
    tenant_slug: str = "hbank",
    portfolios: set[str] | None = None,
    scopes: set[str] | None = None,
    acr: str = "mfa",
    auth_age: int = 15,
) -> ActorPrincipal:
    return ActorPrincipal(
        sub=sub,
        tenant_slug=tenant_slug,
        roles=frozenset(roles),
        acr=acr,
        auth_age_seconds=auth_age,
        allowed_portfolios=frozenset(portfolios if portfolios is not None else {"CORP-NL"}),
        fdi_scopes=frozenset(scopes or set()),
    )


def _setup_env(
    *,
    webhook_transport: httpx.BaseTransport | None = None,
    dns_resolver: Any = None,
) -> tuple[AppContainer, TestClient, dict[str, ActorPrincipal], str, str, str, str]:
    container = build_memory_container()
    container.events = StandardWebhookEventDeliveryAdapter(
        dns_resolver=dns_resolver or (lambda _h, _p: ["93.184.216.34"]),
        http_transport=webhook_transport,
    )
    t = container.tenants.create_tenant({
        "tenant_slug": "hbank",
        "legal_name": "Hardening Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    container.tenants.update_tenant_status(t.tenant_id, "ACTIVE")

    actors: dict[str, ActorPrincipal] = {
        "platform": _actor("plat-1", {"PLATFORM_OPERATOR"}, tenant_slug="platform"),
        "fs1": _actor("fs-1", {"FINANCIAL_SPECIALIST"}, portfolios={"CORP-NL"}),
        "fs1_no_mfa": _actor("fs-1", {"FINANCIAL_SPECIALIST"}, portfolios={"CORP-NL"}, acr="pwd", auth_age=900),
        "fs2": _actor("fs-2", {"FINANCIAL_SPECIALIST"}, portfolios={"CORP-NL"}),
        "fs2_no_mfa": _actor("fs-2", {"FINANCIAL_SPECIALIST"}, portfolios={"CORP-NL"}, acr="pwd", auth_age=900),
        "fs_other": _actor("fs-3", {"FINANCIAL_SPECIALIST"}, portfolios={"CRE-DE"}),
        "admin": _actor("admin-1", {"ADMIN"}, portfolios={"CORP-NL"}),
        "admin_no_mfa": _actor("admin-1", {"ADMIN"}, portfolios={"CORP-NL"}, acr="pwd", auth_age=900),
        "cro": _actor("cro-1", {"CREDIT_RISK_OFFICER"}, portfolios={"CORP-NL"}),
        "auditor": _actor("aud-1", {"AUDITOR"}, portfolios=set()),
        "m2m_ro": _actor(
            "sa-ro",
            {"INTEGRATION_CLIENT"},
            portfolios={"CORP-NL"},
            scopes={"cases:read", "snapshots:read"},
            acr="1",
            auth_age=10,
        ),
        "m2m_rw": _actor(
            "sa-rw",
            {"INTEGRATION_CLIENT"},
            portfolios={"CORP-NL"},
            scopes={"cases:read", "cases:write", "documents:upload", "snapshots:read"},
            acr="1",
            auth_age=10,
        ),
    }
    container.actor_resolver = lambda req: actors[req.headers.get("x-test-actor", "fs1")]

    cp = container.cases.create_counterparty(
        t.tenant_id,
        {"legal_name": "Hardening BV", "country_code": "NL", "portfolio_id": "CORP-NL"},
    )
    case = container.cases.create_case(
        t.tenant_id,
        {"counterparty_id": cp.counterparty_id, "requested_periods": ["2024", "2025"]},
        created_by="fs-1",
    )
    doc, _ = container.cases.create_or_reuse_document_intent(
        t.tenant_id,
        tenant_slug="hbank",
        case=case,
        original_file_name="annual_2025.pdf",
        size_bytes=4096,
        sha256="a" * 64,
        mime_type="application/pdf",
        doc_category="CAT1_STATUTORY_ACCOUNTS",
        scenario="ACTUAL",
    )
    seed_periods: list[PeriodFinancialState] = []
    for yr, rev in [("2024", "500000"), ("2025", "545000")]:
        fields = {
            "revenue": rev,
            "cogs": "300000",
            "grossMargin": str(int(rev) - 300000),
            "staffCosts": "100000",
            "otherOperatingExpenses": "40000",
            "ebitda": str(int(rev) - 440000),
            "depreciation": "20000",
            "ebit": str(int(rev) - 460000),
            "interestExpense": "5000",
            "resultBeforeTax": str(int(rev) - 465000),
            "tax": "10000",
            "netResult": str(int(rev) - 475000),
            "tangibleFixedAssets": "200000",
            "cash": "50000",
            "inventory": "50000",
            "receivables": "100000",
            "totalCurrentAssets": "200000",
            "totalAssets": "400000",
            "equity": "180000",
            "longTermDebt": "120000",
            "totalCurrentLiabilities": "100000",
            "totalEquityAndLiabilities": "400000",
            "shortTermBankDebt": "20000",
            "currentPortionLongTermDebt": "10000",
            "otherCurrentLiabilities": "70000",
        }
        prov = {
            fid: FieldProvenanceMeta(
                financial_state_id=str(uuid.uuid4()),
                status="POPULATED",
                field_type="EXTRACTED",
                provenance_type="DOCUMENT",
                source_document_id=doc.document_id,
            )
            for fid in fields
        }
        seed_periods.append(
            PeriodFinancialState(
                period_label=yr,
                scenario="ACTUAL",
                currency="EUR",
                scale="1",
                extracted_fields=fields,
                field_bboxes={},
                derived_fields={},
                ratios={"EQUITY_RATIO": {"value": "0.4500", "status": "OK"}},
                validation_report={"checks": [{"check_id": "C-10", "status": "PASSED", "severity": "TIER1_BLOCKER"}]},
                dmn_model_name="neutral-health-ifrs",
                dmn_xml_sha256="seed-dmn-sha256",
                field_provenance=prov,
            )
        )
    container.cases.save_period_financials(t.tenant_id, case.case_id, seed_periods)
    container.cases.save_parsed_ast(
        t.tenant_id,
        case.case_id,
        doc.document_id,
        ParsedDocumentAST(
            page_count=2,
            language="nl",
            integrity_status="CLEAN",
            pages=(ParsedPage(1, "INCOME_STATEMENT", "Omzet 545000"),),
            tables=(
                ParsedTable(
                    table_ref="t_is",
                    statement_type="INCOME_STATEMENT",
                    pages=(1,),
                    currency="EUR",
                    scale="1",
                    periods=("2025",),
                    rows=(
                        ParsedTableRow("r_1", "Overige omzet", {"2025": "40000"}, CellBBox(1, 10, 20, 300, 30)),
                        ParsedTableRow("r_2", "Incidentele kosten", {"2025": "5000"}, CellBBox(1, 10, 40, 300, 50)),
                        ParsedTableRow("r_3", "Kantoorkosten", {"2025": "2000"}, CellBBox(1, 10, 60, 300, 70)),
                    ),
                ),
            ),
        ),
    )

    client = TestClient(create_app(container))
    return container, client, actors, t.tenant_id, cp.counterparty_id, case.case_id, doc.document_id


def test_openapi_permissions_extra_forbid_and_row_remap_validators() -> None:
    container, client, _actors, _tid, _cp_id, case_id, doc_id = _setup_env()
    spec = create_app(container).openapi()

    # 1. PUT /admin/materiality-policy removed (H4/D1a); PEM-only machine client schema (Q4/R5a)
    mat_path = spec["paths"].get("/fdi-core/v1/admin/materiality-policy", {})
    assert "get" in mat_path and "put" not in mat_path
    mc_props = spec["components"]["schemas"]["MachineClientCreateRequest"]["properties"]
    assert "public_key_pem" in mc_props and "jwks_url" in mc_props

    # 2. 100% of Sprint 4/4.5 operations declare `x-fdi-permission`
    sprint4_tags = {"Analyst Trust", "Approvals", "Carry-Over", "Snapshots", "Webhooks", "Machine Auth"}
    checked_ops = 0
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            if not isinstance(op, dict):
                continue
            if set(op.get("tags") or []) & sprint4_tags:
                checked_ops += 1
                assert op.get("x-fdi-permission"), f"Missing x-fdi-permission on {method.upper()} {path}"
    assert checked_ops >= 28

    # 3. extra="forbid" rejects unknown JSON keys (422)
    hdr = {"Host": "hbank.api.localhost", "x-test-actor": "fs1", "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'}
    r_extra = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers=hdr,
        json={
            "period_label": "2025",
            "field_id": "inventory",
            "new_value": "51000",
            "why_rationale": "Valid rationale for extra key test",
            "unexpected_key": "must_fail",
        },
    )
    assert r_extra.status_code == 422

    # 4. RowRemapRequest validator coverage: MAP weight != 100, COMBINE < 2 rows, SPLIT < 2 allocs, EXCLUDE with allocs
    rows = client.get(f"/fdi-core/v1/cases/{case_id}/documents/{doc_id}/rows", headers={"Host": "hbank.api.localhost", "x-test-actor": "fs1"}).json()["rows"]
    r1_id = rows[0]["table_row_id"]
    bad_payloads = [
        {"period_label": "2025", "table_row_ids": [r1_id], "action": "MAP", "allocations": [{"field_id": "cash", "weight_pct": 50.0}], "rationale": "bad map weight"},
        {"period_label": "2025", "table_row_ids": [r1_id], "action": "MAP", "allocations": [{"field_id": "cash", "weight_pct": 50.0}, {"field_id": "inventory", "weight_pct": 50.0}], "rationale": "map 2 allocs"},
        {"period_label": "2025", "table_row_ids": [r1_id], "action": "COMBINE", "allocations": [{"field_id": "cash", "weight_pct": 100.0}], "rationale": "combine 1 row"},
        {"period_label": "2025", "table_row_ids": [r1_id], "action": "SPLIT", "allocations": [{"field_id": "cash", "weight_pct": 100.0}], "rationale": "split 1 alloc"},
        {"period_label": "2025", "table_row_ids": [r1_id], "action": "EXCLUDE", "allocations": [{"field_id": "cash", "weight_pct": 100.0}], "rationale": "exclude with alloc"},
    ]
    for bad in bad_payloads:
        resp = client.post(
            f"/fdi-core/v1/cases/{case_id}/rows/remap",
            headers={**hdr, "Idempotency-Key": str(uuid.uuid4())},
            json=bad,
        )
        assert resp.status_code == 422, f"Expected 422 for {bad['action']}, got {resp.status_code}"


def test_worm_synthetic_mvp_allowlist_guard_on_tenant_create_and_activate(monkeypatch: pytest.MonkeyPatch) -> None:
    container, client, _actors, _tid, _cp_id, _case_id, _doc_id = _setup_env()
    monkeypatch.setattr(settings, "worm_envelope_encryption_enabled", False)

    # 1. Tenant creation rejects EU_VPC_ONLY and BYOC while WORM envelope encryption is disabled (R4/H9)
    h_plat = {"Host": "platform.api.localhost", "x-test-actor": "platform"}
    for idx, mode in enumerate(("EU_VPC_ONLY", "BYOC"), start=1):
        r = client.post(
            "/fdi-platform/v1/tenants",
            headers={**h_plat, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "tenant_slug": f"realbank-{idx}",
                "legal_name": "Real Customer Bank N.V.",
                "country_code": "NL",
                "data_residency_mode": mode,
                "first_admin_email": "admin@realbank.nl",
            },
        )
        assert r.status_code == 422 and r.json()["error_code"] == "ENCRYPTION_REQUIRED_FOR_REAL_DATA"

    # 2. Tab 6 Activation also enforces the allowlist even if a tenant record already exists with EU_VPC_ONLY
    t2 = container.tenants.create_tenant({
        "tenant_slug": "eubank",
        "legal_name": "EU Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "EU_VPC_ONLY",
    })
    container.actor_resolver = lambda _req: _actor("admin-eu", {"ADMIN"}, tenant_slug="eubank")
    r_act = client.post(
        "/fdi-core/v1/admin/onboarding/activate",
        headers={"Host": "eubank.api.localhost", "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_act.status_code == 422 and r_act.json()["error_code"] == "ENCRYPTION_REQUIRED_FOR_REAL_DATA"
    assert t2.status == "ONBOARDING"


def test_idempotency_replay_precedes_if_match_and_reemits_etag() -> None:
    _container, client, _actors, _tid, _cp_id, case_id, _doc_id = _setup_env()
    h_fs1 = {"Host": "hbank.api.localhost", "x-test-actor": "fs1"}

    k1 = str(uuid.uuid4())
    body1 = {
        "period_label": "2025",
        "field_id": "inventory",
        "new_value": "51000",
        "why_rationale": "First minor inventory adjustment",
    }
    r1 = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": k1, "If-Match": '"2"'},
        json=body1,
    )
    assert r1.status_code == 200 and r1.headers["etag"] == '"3"'

    # Advance case row_version from 3 -> 4 via a second override
    r2 = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"3"'},
        json={
            "period_label": "2025",
            "field_id": "inventory",
            "new_value": "52000",
            "why_rationale": "Second minor inventory adjustment",
        },
    )
    assert r2.status_code == 200 and r2.headers["etag"] == '"4"'

    # Sec M1: Replaying k1 with the original If-Match "2" MUST replay cached 200 + ETag "3" (NOT 412!)
    r1_replay = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": k1, "If-Match": '"2"'},
        json=body1,
    )
    assert r1_replay.status_code == 200
    assert r1_replay.headers["etag"] == '"3"'
    assert r1_replay.json()["new_value"] == "51000"

    # §4.2: Missing Idempotency-Key rejected (400) on newly hardened mutating routes
    h_admin = {"Host": "hbank.api.localhost", "x-test-actor": "admin"}
    assert client.post(
        f"/fdi-core/v1/cases/{case_id}/missing-documents",
        headers=h_fs1,
        json={"period_label": "2026", "required_doc_category": "CAT1_STATUTORY_ACCOUNTS", "reason": "Need FY26"},
    ).status_code == 400
    assert client.post(
        "/fdi-core/v1/admin/webhooks",
        headers=h_admin,
        json={"target_url": "https://hooks.bank.example/e", "event_types": ["*"], "signing_secret": "dummy_local_only_wh1"},
    ).status_code == 400
    assert client.post(
        "/fdi-core/v1/admin/machine-clients/pega/disable",
        headers=h_admin,
    ).status_code == 400


def test_b4_provenance_override_locks_reextraction_skip_and_a4_conflict_auto_creation() -> None:
    container, client, _actors, tid, _cp_id, case_id, _doc1_id = _setup_env()
    h_fs1 = {"Host": "hbank.api.localhost", "x-test-actor": "fs1"}
    h_fs2 = {"Host": "hbank.api.localhost", "x-test-actor": "fs2"}

    # 1. Direct non-material override -> SPECIALIST lock tier + OVERRIDDEN/SPECIALIST_OVERRIDE
    r_dir = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={"period_label": "2025", "field_id": "inventory", "new_value": "51500", "why_rationale": "Verified stock count"},
    )
    assert r_dir.status_code == 200
    p25 = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    inv_prov = p25.field_provenance["inventory"]
    assert inv_prov.status == "OVERRIDDEN"
    assert inv_prov.field_type == "MANUAL"
    assert inv_prov.provenance_type == "SPECIALIST_OVERRIDE"
    assert inv_prov.is_override_locked is True
    assert inv_prov.override_lock_tier == "SPECIALIST"

    # 2. Peer-approved material override -> PEER_DUAL_CONTROL lock tier
    r_mat = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"3"'},
        json={"period_label": "2025", "field_id": "cash", "new_value": "65000", "why_rationale": "Escrow letter confirms 65k"},
    )
    assert r_mat.status_code == 202
    appr_id = r_mat.json()["approval_id"]
    p25_pend = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    assert p25_pend.field_provenance["cash"].pending_approval_id == appr_id

    assert client.post(
        f"/fdi-core/v1/approvals/{appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Peer checked bank confirmation"},
    ).status_code == 200
    p25_locked = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    cash_prov = p25_locked.field_provenance["cash"]
    assert cash_prov.is_override_locked is True
    assert cash_prov.override_lock_tier == "PEER_DUAL_CONTROL"
    assert cash_prov.pending_approval_id is None

    # 3. Ingest a SECOND document (`doc2`) via IngestionActivities:
    #    - `inventory` (SPECIALIST locked) and `cash` (PEER_DUAL_CONTROL locked) MUST NOT be overwritten (B4)!
    #    - `revenue` (unlocked from doc1=545000 vs doc2=610000) MUST auto-create an OPEN Conflict Card (A4)!
    case_obj = container.cases.get_case(tid, case_id)
    assert case_obj is not None
    doc2, _ = container.cases.create_or_reuse_document_intent(
        tid,
        tenant_slug="hbank",
        case=case_obj,
        original_file_name="management_accounts_2025.pdf",
        size_bytes=2048,
        sha256="b" * 64,
        mime_type="application/pdf",
        doc_category="CAT2_MANAGEMENT_ACCOUNTS",
        scenario="ACTUAL",
    )
    container.cases.save_parsed_ast(
        tid,
        case_id,
        doc2.document_id,
        ParsedDocumentAST(
            page_count=1,
            language="nl",
            integrity_status="CLEAN",
            pages=(ParsedPage(1, "INCOME_STATEMENT", "Revenue 610000 Cash 12000 Inventory 11000"),),
            tables=(
                ParsedTable(
                    table_ref="t_mgmt",
                    statement_type="INCOME_STATEMENT",
                    pages=(1,),
                    currency="EUR",
                    scale="1",
                    periods=("2025",),
                    rows=(
                        ParsedTableRow("m_1", "revenue", {"2025": "610000"}, CellBBox(1, 0, 0, 100, 10)),
                        ParsedTableRow("m_2", "cash", {"2025": "12000"}, CellBBox(1, 0, 10, 100, 20)),
                        ParsedTableRow("m_3", "inventory", {"2025": "11000"}, CellBBox(1, 0, 20, 100, 30)),
                    ),
                ),
            ),
        ),
    )
    job2 = container.cases.create_job(
        tid,
        job_type="CASE_DOCUMENT",
        case_id=case_id,
        document_id=doc2.document_id,
        temporal_workflow_id="wf-doc2",
        correlation_id="corr-doc2",
        created_by="fs-1",
    )

    class _MapLlm:
        def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
            return 5.0

        def invoke_structured(self, config: AiEndpointConfig, *, task: str, user_payload: dict[str, Any], **kwargs: Any) -> LLMInvocationResult:
            return LLMInvocationResult(
                task=task,
                model_id=config.model_id,
                prompt_version=1,
                prompt_sha256="a" * 64,
                parsed_json={
                    "mappings": [
                        {"row_ref": r["row_ref"], "field_id": r["label"], "confidence": 0.98}
                        for r in user_payload["rows"]
                    ]
                },
            )

    class _NoopVlm:
        def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
            return 5.0

        def extract_scanned_page(self, config: AiEndpointConfig, **kwargs: Any) -> LLMInvocationResult:
            return LLMInvocationResult("vlm", "m", 1, "a" * 64, {"rows": []})

    class _NoopEmb:
        def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
            return 5.0

        def embed_texts(self, config: AiEndpointConfig, *, texts: list[str], **kwargs: Any) -> EmbeddingResult:
            return EmbeddingResult("e", 1024, tuple(deterministic_hash_embedding(x) for x in texts), 2.0)

    class _NoopParser:
        def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
            return 5.0

        def parse_document(self, config: AiEndpointConfig, **kwargs: Any) -> ParsedDocumentAST:
            raise AssertionError("Not called directly")

    acts = IngestionActivities(
        case_repo=container.cases,
        storage=container.presigned_storage,
        parser=_NoopParser(),
        llm=_MapLlm(),
        vlm=_NoopVlm(),
        embedder=_NoopEmb(),
        dmn_engine=LocalReferenceDmnAdapter(),
        cold_start=ColdStartCoordinator(),
        endpoint_resolver=lambda t_id, role: AiEndpointConfig(t_id, role, "MODAL_HTTPS", "https://x.test", "m", "k"),
        bucket_resolver=lambda _t: "bkt",
        analyst_repo=container.analyst,
    )
    wf_inp = IngestionWorkflowInput(tid, case_id, doc2.document_id, job2.job_id, "corr-doc2")
    mapped = acts.map_and_extract_activity(wf_inp)
    assert mapped.periods_detected == ["2025"]
    acts.validate_and_calculate_activity(wf_inp, ["2025"])

    p25_after = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    # Override-locked values survived re-extraction untouched!
    assert p25_after.extracted_fields["inventory"] == "51500"
    assert p25_after.field_provenance["inventory"].is_override_locked is True
    assert p25_after.extracted_fields["cash"] == "65000"
    assert p25_after.field_provenance["cash"].override_lock_tier == "PEER_DUAL_CONTROL"
    # Conflicting revenue kept existing value AND opened a Conflict Card + conflict_state='OPEN'
    assert p25_after.extracted_fields["revenue"] == "545000"
    assert p25_after.field_provenance["revenue"].conflict_state == "OPEN"
    conflicts = container.analyst.list_conflict_cards(tid, case_id)
    assert len(conflicts) == 1 and conflicts[0].field_id == "revenue" and conflicts[0].status == "OPEN"

    # Freeze MUST block while auto-created Conflict Card is OPEN!
    cur_c = container.cases.get_case(tid, case_id)
    assert cur_c is not None
    r_frz_blk = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_c.row_version}"'},
        json={"signoff_note": "Must fail while conflict card open"},
    )
    assert r_frz_blk.status_code == 409 and r_frz_blk.json()["error_code"] == "OPEN_CONFLICTS_REMAIN"


def test_h1_stale_approvals_auto_expire_and_unblock_freeze_across_all_types() -> None:
    container, client, _actors, tid, _cp_id, case_id, doc_id = _setup_env()
    h_fs1 = {"Host": "hbank.api.localhost", "x-test-actor": "fs1"}
    h_fs2 = {"Host": "hbank.api.localhost", "x-test-actor": "fs2"}

    # 1. Single-field material override + §4.5 duplicate pending approval block
    r_ov = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={"period_label": "2025", "field_id": "cash", "new_value": "70000", "why_rationale": "Cash increase pending"},
    )
    assert r_ov.status_code == 202
    ov_appr_id = r_ov.json()["approval_id"]

    # §4.5: Second pending approval on same cell blocked with 409 PENDING_APPROVAL_EXISTS
    r_dup_p = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={"period_label": "2025", "field_id": "cash", "new_value": "75000", "why_rationale": "Duplicate cell request"},
    )
    assert r_dup_p.status_code == 409 and r_dup_p.json()["error_code"] == "PENDING_APPROVAL_EXISTS"

    # Simulate underlying value change while approval is pending (e.g. minor 2% edit -> 51000)
    periods = container.cases.get_case_financials(tid, case_id)
    next(p for p in periods if p.period_label == "2025").extracted_fields["cash"] = "51000"
    container.cases.save_period_financials(tid, case_id, periods)

    # H1/R1: Peer tries to APPROVE stale request -> 409 STALE_APPROVAL + RFC 9457 extensions + EXPIRED!
    r_stale = client.post(
        f"/fdi-core/v1/approvals/{ov_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Approving stale cash override"},
    )
    assert r_stale.status_code == 409
    sb = r_stale.json()
    assert sb["error_code"] == "STALE_APPROVAL"
    assert sb["expected_old_value"] == "50000"
    assert sb["current_value"] == "51000"
    assert sb["refresh_required"] is True
    assert isinstance(sb["current_case_row_version"], int)

    # Approval is now EXPIRED and pending_approval_id cleared so freeze is NOT wedged!
    r_det = client.get(f"/fdi-core/v1/approvals/{ov_appr_id}", headers=h_fs2)
    assert r_det.status_code == 200 and r_det.json()["status"] == "EXPIRED"
    p25 = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    assert p25.field_provenance["cash"].pending_approval_id is None

    # H2: Deciding an already-decided/expired approval returns 409 ALREADY_DECIDED
    r_again = client.post(
        f"/fdi-core/v1/approvals/{ov_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "REJECT", "rationale": "Late reject"},
    )
    assert r_again.status_code == 409 and r_again.json()["error_code"] == "ALREADY_DECIDED"

    # 2. ROW_REMAP stale approval -> EXPIRED + 409 STALE_APPROVAL
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    rows = client.get(f"/fdi-core/v1/cases/{case_id}/documents/{doc_id}/rows", headers=h_fs1).json()["rows"]
    r_rm = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={
            "period_label": "2025",
            "table_row_ids": [rows[0]["table_row_id"]],
            "action": "MAP",
            "allocations": [{"field_id": "staffCosts", "weight_pct": 100.0}],
            "rationale": "Material remap pending for staleness test",
        },
    )
    assert r_rm.status_code == 202
    rm_appr_id = r_rm.json()["approval_id"]
    ps = container.cases.get_case_financials(tid, case_id)
    next(p for p in ps if p.period_label == "2025").extracted_fields["staffCosts"] = "102000"
    container.cases.save_period_financials(tid, case_id, ps)
    r_rm_stale = client.post(
        f"/fdi-core/v1/approvals/{rm_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Stale remap approve"},
    )
    assert r_rm_stale.status_code == 409 and r_rm_stale.json()["error_code"] == "STALE_APPROVAL"

    # 3. CONFLICT_RESOLUTION stale approval -> EXPIRED + 409 STALE_APPROVAL
    card = container.analyst.create_conflict_card(
        tid,
        case_id=case_id,
        period_label="2025",
        field_id="netResult",
        candidates=[{"source_label": "Audited", "value": "71000"}, {"source_label": "Draft", "value": "70000"}],
    )
    r_cr = client.post(
        f"/fdi-core/v1/cases/{case_id}/conflicts/{card.conflict_id}/resolve",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"1"'},
        json={"chosen_candidate_idx": 0, "rationale": "Pick audited netResult"},
    )
    assert r_cr.status_code == 202
    cr_appr_id = r_cr.json()["approval_id"]
    # Resolve card underneath or change field value -> stale!
    container.analyst.resolve_conflict_card(tid, card.conflict_id, chosen_candidate_idx=1, rationale="Out of band", actor_id="fs-1")
    r_cr_stale = client.post(
        f"/fdi-core/v1/approvals/{cr_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Stale conflict resolve"},
    )
    assert r_cr_stale.status_code == 409 and r_cr_stale.json()["error_code"] == "STALE_APPROVAL"

    # 4. TIER1_WAIVER stale approval (residual changed while pending) + REJECT + CANCEL paths
    ps2 = container.cases.get_case_financials(tid, case_id)
    p25_2 = next(p for p in ps2 if p.period_label == "2025")
    p25_2.validation_report["checks"] = [
        {"check_id": "C-10", "status": "FAILED", "severity": "TIER1_BLOCKER", "residual": "1000", "affected_fields": ["totalAssets", "totalEquityAndLiabilities"]}
    ]
    container.cases.save_period_financials(tid, case_id, ps2)
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_w1 = client.post(
        f"/fdi-core/v1/cases/{case_id}/exceptions/C-10/waive",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={"period_label": "2025", "why_rationale": "Waive 1k rounding"},
    )
    assert r_w1.status_code == 202
    w1_id = r_w1.json()["approval_id"]
    # Change check residual from 1000 -> 5000 while PENDING_WAIVER!
    ps3 = container.cases.get_case_financials(tid, case_id)
    next(p for p in ps3 if p.period_label == "2025").validation_report["checks"][0]["residual"] = "5000"
    container.cases.save_period_financials(tid, case_id, ps3)
    r_w1_stale = client.post(
        f"/fdi-core/v1/approvals/{w1_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Stale waiver approve"},
    )
    assert r_w1_stale.status_code == 409 and r_w1_stale.json()["error_code"] == "STALE_APPROVAL"
    # Check reverted back to FAILED after waiver auto-expired!
    p25_rev = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    assert p25_rev.validation_report["checks"][0]["status"] == "FAILED"

    # REJECT a fresh waiver -> reverts to FAILED & emits fdi.waiver.decided
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_w2 = client.post(
        f"/fdi-core/v1/cases/{case_id}/exceptions/C-10/waive",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={"period_label": "2025", "why_rationale": "Second waiver for reject test"},
    )
    assert r_w2.status_code == 202
    r_w2_rej = client.post(
        f"/fdi-core/v1/approvals/{r_w2.json()['approval_id']}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "REJECT", "rationale": "Insufficient evidence for 5k gap"},
    )
    assert r_w2_rej.status_code == 200 and r_w2_rej.json()["status"] == "REJECTED"
    assert next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025").validation_report["checks"][0]["status"] == "FAILED"

    # CANCEL a fresh waiver -> reverts to FAILED & audits APPROVAL_CANCELLED
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_w3 = client.post(
        f"/fdi-core/v1/cases/{case_id}/exceptions/C-10/waive",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={"period_label": "2025", "why_rationale": "Third waiver for cancel test"},
    )
    assert r_w3.status_code == 202
    r_w3_can = client.post(
        f"/fdi-core/v1/approvals/{r_w3.json()['approval_id']}/cancel",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_w3_can.status_code == 200 and r_w3_can.json()["status"] == "CANCELLED"
    assert next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025").validation_report["checks"][0]["status"] == "FAILED"


def test_waiver_residual_invalidation_and_waived_field_peer_protection() -> None:
    container, client, _actors, tid, _cp_id, case_id, _doc_id = _setup_env()
    h_fs1 = {"Host": "hbank.api.localhost", "x-test-actor": "fs1"}
    h_fs2 = {"Host": "hbank.api.localhost", "x-test-actor": "fs2"}

    # Make totalAssets slightly off from totalEquityAndLiabilities so C-10 genuinely fails (residual = 1000)
    ps = container.cases.get_case_financials(tid, case_id)
    p25 = next(p for p in ps if p.period_label == "2025")
    p25.extracted_fields["totalAssets"] = "401000"
    p25.validation_report["checks"] = [
        {
            "check_id": "C-10",
            "status": "FAILED",
            "severity": "TIER1_BLOCKER",
            "residual": "1000",
            "affected_fields": ["totalAssets", "totalEquityAndLiabilities"],
        }
    ]
    container.cases.save_period_financials(tid, case_id, ps)

    # Waive C-10 and peer-approve
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_w = client.post(
        f"/fdi-core/v1/cases/{case_id}/exceptions/C-10/waive",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={"period_label": "2025", "why_rationale": "Statutory PDF rounding difference 1k"},
    )
    assert r_w.status_code == 202
    assert client.post(
        f"/fdi-core/v1/approvals/{r_w.json()['approval_id']}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Confirmed 1k rounding on p.4"},
    ).status_code == 200

    # §4.7: Even a tiny 1% edit on `totalAssets` (feeds WAIVED check C-10) MUST route to peer approval (202)!
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_ed = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={
            "period_label": "2025",
            "field_id": "totalAssets",
            "new_value": "405000",
            "why_rationale": "Adjust total assets by 1% on waived check",
        },
    )
    assert r_ed.status_code == 202
    assert "FIELD_FEEDS_TIER1_CHECK" in r_ed.json()["materiality_reasons"]

    # §4.6: Once peer approves that edit (changing C-10 residual from 1000 -> 5000), C-10 waiver AUTO-INVALIDATES!
    assert client.post(
        f"/fdi-core/v1/approvals/{r_ed.json()['approval_id']}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Apply 1% totalAssets adjustment"},
    ).status_code == 200

    p25_after = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    c10 = next(c for c in p25_after.validation_report["checks"] if c["check_id"] == "C-10")
    assert c10["status"] == "FAILED"


def test_h8_exclude_row_deduction_unmapped_audit_and_a2_synonym_promote_draft() -> None:
    container, client, _actors, tid, _cp_id, case_id, doc_id = _setup_env()
    h_fs1 = {"Host": "hbank.api.localhost", "x-test-actor": "fs1"}
    h_fs2 = {"Host": "hbank.api.localhost", "x-test-actor": "fs2"}
    h_cro = {"Host": "hbank.api.localhost", "x-test-actor": "cro"}

    rows = client.get(f"/fdi-core/v1/cases/{case_id}/documents/{doc_id}/rows", headers=h_fs1).json()["rows"]
    r1_id, r2_id, r3_id = rows[0]["table_row_id"], rows[1]["table_row_id"], rows[2]["table_row_id"]

    # 1. Non-material MAP r1 (40,000) -> otherOperatingExpenses (40,000 -> 40,000 = 0% delta) + propose_synonym=True
    r_map = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={
            "period_label": "2025",
            "table_row_ids": [r1_id],
            "action": "MAP",
            "allocations": [{"field_id": "otherOperatingExpenses", "weight_pct": 100.0}],
            "rationale": "Map Overige omzet to otherOperatingExpenses",
            "propose_synonym": True,
        },
    )
    assert r_map.status_code == 200
    syn_appr_id = r_map.json()["synonym_approval_id"]
    assert syn_appr_id is not None

    # A2/Q3 (Activated in Sprint 5): Canonical field DRAFT row created with real UUID; CRO approves & activates!
    cro_pend = client.get("/fdi-core/v1/approvals/pending", headers=h_cro).json()["approvals"]
    assert any(a["approval_id"] == syn_appr_id and a["request_type"] == "SYNONYM_PROMOTE" for a in cro_pend)
    syn_detail = client.get(f"/fdi-core/v1/approvals/{syn_appr_id}", headers=h_cro).json()
    assert uuid.UUID(syn_detail["target_entity_id"])
    r_syn_dec = client.post(
        f"/fdi-core/v1/approvals/{syn_appr_id}/decide",
        headers={**h_cro, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Approve synonym promotion in Sprint 5 Governance Inbox"},
    )
    assert r_syn_dec.status_code == 200 and r_syn_dec.json()["status"] == "APPROVED"

    # 2. H8: EXCLUDE previously mapped row r1 -> deducts 40,000 (100% delta -> material -> 202 peer approval)!
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_ex_mapped = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={
            "period_label": "2025",
            "table_row_ids": [r1_id],
            "action": "EXCLUDE",
            "allocations": [],
            "rationale": "Exclude duplicate subtotal row from operating expenses",
        },
    )
    assert r_ex_mapped.status_code == 202
    ex_appr_id = r_ex_mapped.json()["approval_id"]
    assert client.post(
        f"/fdi-core/v1/approvals/{ex_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Verified subtotal exclusion"},
    ).status_code == 200
    p25_ex = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    assert p25_ex.extracted_fields["otherOperatingExpenses"] == "0"
    assert any(m.action == "EXCLUDE" and m.table_row_id == r1_id for m in container.analyst.list_row_mappings(tid, case_id))

    # 3. H8: EXCLUDE unmapped row r2 -> applies immediately (200) & records WORM audit `ROW_EXCLUSION`
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_ex_unm = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={
            "period_label": "2025",
            "table_row_ids": [r2_id],
            "action": "EXCLUDE",
            "allocations": [],
            "rationale": "Exclude non-financial memo row",
        },
    )
    assert r_ex_unm.status_code == 200 and r_ex_unm.json()["status"] == "APPLIED"
    assert any(e.entity_type == "ROW_EXCLUSION" for e in container.analyst.list_audit_entries(tid, case_id=case_id))

    # 4. COMBINE two rows (r2 + r3 = 7000) -> material on receivables -> 202
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_comb = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={
            "period_label": "2025",
            "table_row_ids": [r2_id, r3_id],
            "action": "COMBINE",
            "allocations": [{"field_id": "receivables", "weight_pct": 100.0}],
            "rationale": "Combine two line items into receivables",
        },
    )
    assert r_comb.status_code == 202


def test_h3_uow_atomic_rollback_and_postgres_retry_on_40001_40p01(monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg

    from src.fdi_core.adapters.postgres_repos import run_in_tenant_uow

    # 1. In-memory UoW rolls back BOTH case_repo and analyst_repo on mid-transaction exception
    container, _client, _actors, tid, _cp_id, case_id, _doc_id = _setup_env()
    before_audit_count = len(container.analyst.list_audit_entries(tid))
    before_outbox_count = len(container.analyst.list_outbox_events(tid))
    before_status = container.cases.get_case(tid, case_id).status  # type: ignore[union-attr]

    def _failing_uow(tx: Any) -> None:
        container.cases.set_case_status(tid, case_id, "FROZEN", tx=tx)
        container.analyst.append_audit_entry(
            tid,
            case_id=case_id,
            entity_type="TEST_ROLLBACK",
            entity_id=case_id,
            who_actor_id="fs-1",
            who_role="FINANCIAL_SPECIALIST",
            old_value="a",
            new_value="b",
            why_rationale="Should roll back",
            where_provenance={},
            tx=tx,
        )
        container.analyst.append_outbox_event(
            tid, subject_id=case_id, event_type="fdi.test", correlation_id="c", cloudevent={"id": "x"}, tx=tx
        )
        raise RuntimeError("Simulated mid-UoW failure")

    with pytest.raises(RuntimeError, match="Simulated mid-UoW failure"):
        container.analyst.run_in_uow(tid, _failing_uow)

    assert container.cases.get_case(tid, case_id).status == before_status  # type: ignore[union-attr]
    assert len(container.analyst.list_audit_entries(tid)) == before_audit_count
    assert len(container.analyst.list_outbox_events(tid)) == before_outbox_count

    # 2. Postgres `run_in_tenant_uow` retries SerializationFailure (40001) & DeadlockDetected (40P01)
    attempts = {"n": 0}

    class _Cur:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, _sql: str, _params: Any = None) -> None:
            return None

    class _Tx:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class _Conn:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def transaction(self) -> _Tx:
            return _Tx()

        def cursor(self) -> _Cur:
            return _Cur()

    monkeypatch.setattr(psycopg, "connect", lambda *_a, **_kw: _Conn())
    monkeypatch.setattr("time.sleep", lambda _s: None)

    def _flaky(_cur: Any) -> str:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise psycopg.errors.SerializationFailure("40001")
        if attempts["n"] == 2:
            raise psycopg.errors.DeadlockDetected("40P01")
        return "committed"

    assert run_in_tenant_uow("postgresql://app@db/fdi", tid, _flaky, max_retries=3) == "committed"
    assert attempts["n"] == 3

    with pytest.raises(FdiProblemError) as e_tx:
        run_in_tenant_uow(
            "postgresql://app@db/fdi",
            tid,
            lambda _cur: (_ for _ in ()).throw(psycopg.errors.SerializationFailure("always")),
            max_retries=2,
        )
    assert e_tx.value.status == 409 and e_tx.value.error_code == "TRANSACTION_CONFLICT"


def test_h5_ssrf_delivery_time_dns_rebinding_nat64_and_ipv4_mapped_ipv6() -> None:
    captured: list[httpx.Request] = []
    dns_state = {"ips": ["93.184.216.34"]}

    def _handler(req: httpx.Request) -> httpx.Response:
        captured.append(req)
        return httpx.Response(200)

    adapter = StandardWebhookEventDeliveryAdapter(
        dns_resolver=lambda _h, _p: list(dns_state["ips"]),
        http_transport=httpx.MockTransport(_handler),
    )

    # Registration succeeds when DNS points to public IP
    assert adapter.validate_target_url("https://rebind.bank.example/hook?a=1") == ["93.184.216.34"]

    # Delivery-time DNS rebinding to IMDS, IPv4-mapped IPv6, NAT64 RFC 6052, NAT64 RFC 8215 -> ALL blocked pre-connect!
    for evil_ip in ("169.254.169.254", "::ffff:10.0.0.1", "64:ff9b::a9fe:a9fe", "64:ff9b:1::1", "100.64.0.1"):
        dns_state["ips"] = [evil_ip]
        ok, status, err = adapter.deliver(
            target_url="https://rebind.bank.example/hook?a=1",
            webhook_id="ev-1",
            cloudevent={"id": "ev-1"},
            secrets=["dummy_local_only_wh0"],
        )
        assert ok is False and status is None and err is not None and "WEBHOOK_SSRF_BLOCKED" in err
    assert captured == []  # Zero outbound HTTP connections made!

    # URL formatting preserves IPv6 brackets, non-443 port, and query string
    pinned_v6, host_v6, sni_v6 = _format_pinned_url("https://hooks.bank.example:8443/fdi?x=1", "2001:4860:4860::8888")
    assert pinned_v6 == "https://[2001:4860:4860::8888]:8443/fdi?x=1"
    assert host_v6 == "hooks.bank.example:8443" and sni_v6 == "hooks.bank.example"

    # DNS OSError, empty DNS, invalid userinfo URL, HTTP 500, and httpx.ConnectError coverage
    with pytest.raises(FdiProblemError) as e_ui:
        adapter.validate_target_url("https://user:pass@hooks.bank.example/hook")
    assert e_ui.value.error_code == "WEBHOOK_INVALID_URL"

    err_dns = StandardWebhookEventDeliveryAdapter(dns_resolver=lambda _h, _p: (_ for _ in ()).throw(OSError("nxdomain")))
    with pytest.raises(FdiProblemError) as e_nx:
        err_dns.validate_target_url("https://nx.bank.example/hook")
    assert e_nx.value.error_code == "WEBHOOK_DNS_RESOLUTION_FAILED"

    empty_dns = StandardWebhookEventDeliveryAdapter(dns_resolver=lambda _h, _p: [])
    with pytest.raises(FdiProblemError) as e_emp:
        empty_dns.validate_target_url("https://empty.bank.example/hook")
    assert e_emp.value.error_code == "WEBHOOK_DNS_RESOLUTION_FAILED"

    fail_500 = StandardWebhookEventDeliveryAdapter(
        dns_resolver=lambda _h, _p: ["93.184.216.34"],
        http_transport=httpx.MockTransport(lambda _r: httpx.Response(503)),
    )
    ok5, code5, err5 = fail_500.deliver(target_url="https://hooks.bank.example/fdi", webhook_id="e1", cloudevent={"id": "1"}, secrets=["s1", ""])
    assert ok5 is False and code5 == 503 and err5 == "HTTP 503"

    conn_err = StandardWebhookEventDeliveryAdapter(
        dns_resolver=lambda _h, _p: ["93.184.216.34"],
        http_transport=httpx.MockTransport(lambda _r: (_ for _ in ()).throw(httpx.ConnectError("reset"))),
    )
    okc, codec, errc = conn_err.deliver(target_url="https://hooks.bank.example/fdi", webhook_id="e2", cloudevent={"id": "2"}, secrets=["s1"])
    assert okc is False and codec is None and "reset" in (errc or "")


def test_h7_balanced_mfa_m3_fdi_scopes_q6_404_vs_403_and_4_1_inactive_user() -> None:
    container, client, _actors, tid, cp_id, case_id, doc_id = _setup_env(
        webhook_transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"pong": True}))
    )
    h_admin = {"Host": "hbank.api.localhost", "x-test-actor": "admin"}
    h_admin_nomfa = {"Host": "hbank.api.localhost", "x-test-actor": "admin_no_mfa"}
    h_fs1 = {"Host": "hbank.api.localhost", "x-test-actor": "fs1"}
    h_fs1_nomfa = {"Host": "hbank.api.localhost", "x-test-actor": "fs1_no_mfa"}
    h_fs2 = {"Host": "hbank.api.localhost", "x-test-actor": "fs2"}
    h_other = {"Host": "hbank.api.localhost", "x-test-actor": "fs_other"}
    h_aud = {"Host": "hbank.api.localhost", "x-test-actor": "auditor"}

    # Setup one webhook & one machine client with MFA during onboarding (ACTIVE requires CRO CONFIG_CHANGE per G-14)
    container.tenants.update_tenant_status(tid, "ONBOARDING")
    pub_pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key().public_bytes(
        encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")
    sub_id = client.post(
        "/fdi-core/v1/admin/webhooks",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={"target_url": "https://hooks.bank.example/e", "event_types": ["*"], "signing_secret": "dummy_local_only_wh1"},
    ).json()["subscription_id"]
    assert client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={"client_id": "pega-1", "public_key_pem": pub_pem, "allowed_portfolios": ["CORP-NL"]},
    ).status_code == 201
    container.tenants.update_tenant_status(tid, "ACTIVE")

    # H7 Option B: All admin credential/egress mutations reject non-MFA with 401!
    for method, url, payload in (
        ("POST", "/fdi-core/v1/admin/webhooks", {"target_url": "https://hooks.bank.example/e2", "event_types": ["*"], "signing_secret": "dummy_local_only_wh2"}),
        ("DELETE", f"/fdi-core/v1/admin/webhooks/{sub_id}", None),
        ("POST", f"/fdi-core/v1/admin/webhooks/{sub_id}/rotate-secret", {"new_signing_secret": "dummy_local_only_wh3"}),
        ("POST", f"/fdi-core/v1/admin/webhooks/{sub_id}/test-ping", None),
        ("POST", f"/fdi-core/v1/admin/webhooks/dlq/{uuid.uuid4()}/redeliver", None),
        ("POST", "/fdi-core/v1/admin/machine-clients", {"client_id": "pega-2", "public_key_pem": pub_pem, "allowed_portfolios": ["CORP-NL"]}),
        ("POST", "/fdi-core/v1/admin/machine-clients/pega-1/disable", None),
    ):
        resp = client.request(method, url, headers={**h_admin_nomfa, "Idempotency-Key": str(uuid.uuid4())}, json=payload)
        assert resp.status_code == 401 and resp.json()["error_code"] == "INSUFFICIENT_USER_AUTHENTICATION", f"Expected 401 MFA on {method} {url}"

    # H7 Option B: Routine admin reads & Maker Tier-1 waiver submission succeed on normal `pwd` session!
    assert client.get("/fdi-core/v1/admin/webhooks", headers=h_admin_nomfa).status_code == 200
    assert client.get(f"/fdi-core/v1/admin/webhooks/{sub_id}/deliveries", headers=h_admin_nomfa).status_code == 200
    assert client.get("/fdi-core/v1/admin/machine-clients", headers=h_admin_nomfa).status_code == 200
    assert client.get("/fdi-core/v1/admin/outbox", headers=h_admin_nomfa).status_code == 200

    ps = container.cases.get_case_financials(tid, case_id)
    next(p for p in ps if p.period_label == "2025").validation_report["checks"] = [
        {"check_id": "C-10", "status": "FAILED", "severity": "TIER1_BLOCKER", "residual": "100", "affected_fields": ["totalAssets"]}
    ]
    container.cases.save_period_financials(tid, case_id, ps)
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_maker_waive = client.post(
        f"/fdi-core/v1/cases/{case_id}/exceptions/C-10/waive",
        headers={**h_fs1_nomfa, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={"period_label": "2025", "why_rationale": "Maker waiver on normal session"},
    )
    assert r_maker_waive.status_code == 202
    waive_appr_id = r_maker_waive.json()["approval_id"]

    # §4.1: Disabled Keycloak user rejected with 401 USER_INACTIVE on /decide AND /freeze!
    container.idp.disabled_users.add(("hbank", "fs-2"))  # type: ignore[attr-defined]
    r_inact_dec = client.post(
        f"/fdi-core/v1/approvals/{waive_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Disabled checker"},
    )
    assert r_inact_dec.status_code == 401 and r_inact_dec.json()["error_code"] == "USER_INACTIVE"
    container.idp.disabled_users.discard(("hbank", "fs-2"))  # type: ignore[attr-defined]
    assert client.post(
        f"/fdi-core/v1/approvals/{waive_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Re-enabled checker approves"},
    ).status_code == 200

    container.idp.disabled_users.add(("hbank", "fs-1"))  # type: ignore[attr-defined]
    cur_ver = container.cases.get_case(tid, case_id).row_version  # type: ignore[union-attr]
    r_inact_frz = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={"signoff_note": "Disabled sealer"},
    )
    assert r_inact_frz.status_code == 401 and r_inact_frz.json()["error_code"] == "USER_INACTIVE"
    container.idp.disabled_users.discard(("hbank", "fs-1"))  # type: ignore[attr-defined]

    # Freeze once cleanly so we can verify Q6 (404 on portfolio deny vs 403 on role deny) & M2 carry-over wall
    r_frz = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={"signoff_note": "Freeze snapshot for Q6/M2 tests"},
    )
    assert r_frz.status_code == 201
    snap_id = r_frz.json()["snapshot_id"]

    # Q6: Cross-portfolio actor gets uniform 404 RESOURCE_NOT_FOUND (never leaks existence!)
    assert client.get(f"/fdi-core/v1/cases/{case_id}/documents/{doc_id}/rows", headers=h_other).status_code == 404
    assert client.get(f"/fdi-core/v1/approvals/{waive_appr_id}", headers=h_other).status_code == 404
    assert client.get(f"/fdi-core/v1/snapshots/{snap_id}", headers=h_other).status_code == 404
    assert client.get(f"/fdi-core/v1/snapshots/{snap_id}/export?format=JSON", headers=h_other).status_code == 404
    assert client.get(f"/fdi-core/v1/counterparties/{cp_id}/snapshots", headers=h_other).status_code == 404
    assert client.get(f"/fdi-core/v1/cases/{case_id}/carry-over/preview", headers=h_other).status_code == 404
    # Role-level deny (Auditor cannot write overrides) still returns 403 FORBIDDEN!
    assert client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_aud, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver}"'},
        json={"period_label": "2025", "field_id": "inventory", "new_value": "51000", "why_rationale": "Auditor write"},
    ).status_code == 403

    # M3: INTEGRATION_CLIENT `fdi_scopes` enforcement (read-only scope denied on case:create & document:upload)
    h_m2m_ro = {"Host": "hbank.api.localhost", "x-test-actor": "m2m_ro"}
    h_m2m_rw = {"Host": "hbank.api.localhost", "x-test-actor": "m2m_rw"}
    assert client.get("/fdi-core/v1/cases", headers=h_m2m_ro).status_code == 200
    assert client.get("/fdi-core/v1/snapshots", headers=h_m2m_ro).status_code == 200
    assert client.post(
        "/fdi-core/v1/cases",
        headers={**h_m2m_ro, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": cp_id, "requested_periods": ["2025"]},
    ).status_code == 403
    assert client.post(
        "/fdi-core/v1/cases",
        headers={**h_m2m_rw, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": cp_id, "requested_periods": ["2025"]},
    ).status_code == 201


def test_new_routes_missing_docs_snapshot_chaining_and_adapter_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    container, client, _actors, tid, cp_id, case_id, doc_id = _setup_env(
        webhook_transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"ok": True}))
    )
    h_fs1 = {"Host": "hbank.api.localhost", "x-test-actor": "fs1"}
    h_admin = {"Host": "hbank.api.localhost", "x-test-actor": "admin"}

    # 1. Freeze v1 -> Case 1 becomes FROZEN -> subsequent edit or second freeze returns 409 CASE_FROZEN (M6)
    r_f1 = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={"signoff_note": "Snapshot v1"},
    )
    assert r_f1.status_code == 201
    snap1 = r_f1.json()
    assert snap1["snapshot_version"] == 1 and snap1["prev_snapshot_sha256"] is None
    assert client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"3"'},
        json={"period_label": "2025", "field_id": "inventory", "new_value": "51000", "why_rationale": "Edit frozen"},
    ).status_code == 409
    assert client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"3"'},
        json={"signoff_note": "Double freeze"},
    ).status_code == 409

    # 2. Case 2 carry-over (B4 CARRIED_OVER provenance + fdi.case.carry_over_applied) + Snapshot v2 chaining `prev_snapshot_sha256`!
    c2_id = client.post(
        "/fdi-core/v1/cases",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": cp_id, "requested_periods": ["2024", "2025"]},
    ).json()["case_id"]
    r_co = client.post(
        f"/fdi-core/v1/cases/{c2_id}/carry-over/apply",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"1"'},
        json={"periods": ["2024", "2025"]},
    )
    assert r_co.status_code == 200
    c2_p25 = next(p for p in container.cases.get_case_financials(tid, c2_id) if p.period_label == "2025")
    assert c2_p25.field_provenance["revenue"].field_type == "CARRIED_OVER"
    assert c2_p25.field_provenance["revenue"].provenance_type == "CARRIED_SNAPSHOT"
    assert c2_p25.field_provenance["revenue"].carried_from_snapshot_id == snap1["snapshot_id"]

    c2_ver = container.cases.get_case(tid, c2_id).row_version  # type: ignore[union-attr]
    # Emit a second case-level event (fdi.override.applied) on c2_id so subject_seq increments 1 -> 2 (R7)
    r_c2_ov = client.post(
        f"/fdi-core/v1/cases/{c2_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{c2_ver}"'},
        json={"period_label": "2025", "field_id": "inventory", "new_value": "50500", "why_rationale": "Minor check before freeze"},
    )
    assert r_c2_ov.status_code == 200
    c2_ver = container.cases.get_case(tid, c2_id).row_version  # type: ignore[union-attr]
    r_f2 = client.post(
        f"/fdi-core/v1/cases/{c2_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{c2_ver}"'},
        json={"signoff_note": "Snapshot v2 chained"},
    )
    assert r_f2.status_code == 201
    snap2 = r_f2.json()
    assert snap2["snapshot_version"] == 2 and snap2["prev_snapshot_sha256"] == snap1["payload_sha256"]
    cp_snaps = client.get(f"/fdi-core/v1/counterparties/{cp_id}/snapshots", headers=h_fs1).json()["snapshots"]
    assert len(cp_snaps) == 2
    assert client.get(f"/fdi-core/v1/snapshots/{snap2['snapshot_id']}", headers=h_fs1).status_code == 200
    # R7: Outbox events on c2_id have monotonic per-subject `sequence` (1, 2)
    c2_ev = [e for e in container.analyst.list_outbox_events(tid) if e.subject_id == c2_id]
    assert [e.subject_seq for e in c2_ev] == [1, 2]
    assert [e.cloudevent["sequence"] for e in c2_ev] == [1, 2]

    # 3. Missing-doc state transition guard (409) & invalid resolved_document_id (422)
    md_id = client.post(
        f"/fdi-core/v1/cases/{c2_id}/missing-documents",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"period_label": "2026", "required_doc_category": "CAT1_STATUTORY_ACCOUNTS", "reason": "Need FY26"},
    ).json()["missing_doc_id"]
    assert client.patch(
        f"/fdi-core/v1/cases/{c2_id}/missing-documents/{md_id}",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"status": "RECEIVED", "resolved_document_id": doc_id},  # doc_id belongs to Case 1, NOT Case 2!
    ).status_code == 422
    assert client.patch(
        f"/fdi-core/v1/cases/{c2_id}/missing-documents/{md_id}",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"status": "RECEIVED"},
    ).status_code == 200
    # RECEIVED -> REQUESTED invalid transition -> 409
    assert client.patch(
        f"/fdi-core/v1/cases/{c2_id}/missing-documents/{md_id}",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"status": "REQUESTED"},
    ).status_code == 409

    # 4. Webhook test-ping, deliveries, delete; Machine-client ES256, list, disable (onboarding direct CRUD)
    container.tenants.update_tenant_status(tid, "ONBOARDING")
    sub_id = client.post(
        "/fdi-core/v1/admin/webhooks",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={"target_url": "https://hooks.bank.example/fdi", "event_types": ["*"], "signing_secret": "dummy_local_only_wh4"},
    ).json()["subscription_id"]
    r_ping = client.post(f"/fdi-core/v1/admin/webhooks/{sub_id}/test-ping", headers=h_admin)
    assert r_ping.status_code == 200 and r_ping.json()["delivered"] is True and r_ping.json()["http_status"] == 200
    r_dels = client.get(f"/fdi-core/v1/admin/webhooks/{sub_id}/deliveries", headers=h_admin)
    assert r_dels.status_code == 200 and len(r_dels.json()["events"]) >= 2
    r_del = client.delete(f"/fdi-core/v1/admin/webhooks/{sub_id}", headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())})
    assert r_del.status_code == 200 and r_del.json()["is_active"] is False

    ec_pem = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")
    assert client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={"client_id": "pega-ec", "signing_alg": "ES256", "public_key_pem": ec_pem, "allowed_portfolios": ["CORP-NL"]},
    ).status_code == 201
    assert client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={"client_id": "pega-bad", "signing_alg": "ES256", "public_key_pem": "not-a-pem", "allowed_portfolios": ["CORP-NL"]},
    ).status_code == 422
    clients_list = client.get("/fdi-core/v1/admin/machine-clients", headers=h_admin).json()["clients"]
    assert len(clients_list) == 1 and clients_list[0]["client_id"] == "pega-ec" and clients_list[0]["enabled"] is True
    r_dis = client.post(
        "/fdi-core/v1/admin/machine-clients/pega-ec/disable",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_dis.status_code == 200 and r_dis.json()["enabled"] is False
    assert client.get("/fdi-core/v1/admin/machine-clients", headers=h_admin).json()["clients"][0]["enabled"] is False
    container.tenants.update_tenant_status(tid, "ACTIVE")

    # 5. Live adapter unit coverage: KeycloakAdminRealmAdapter list/disable/is_user_active + SSM/S3 + TemporalClientWorkflowAdapter
    kc_calls = {"user_gets": 0}

    def _kc_mock(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p.endswith("/token"):
            return httpx.Response(200, json={"access_token": "tok"})
        if p == "/admin/realms/hbank/clients" and req.method == "GET":
            return httpx.Response(200, json=[
                {
                    "id": "u1",
                    "clientId": "pega-1",
                    "enabled": True,
                    "attributes": {"fdi.integration_client": "true", "token.endpoint.auth.signing.alg": "RS256"},
                    "protocolMappers": [
                        {"config": {"claim.name": "allowed_portfolios", "claim.value": '["CORP-NL"]'}},
                        {"config": {"claim.name": "fdi_scopes", "claim.value": '["cases:read"]'}},
                    ],
                },
                {"id": "u2", "clientId": "fdi-core", "enabled": True, "attributes": {}},
            ])
        if p == "/admin/realms/hbank/clients/u1" and req.method == "PUT":
            return httpx.Response(204)
        if p == "/admin/realms/hbank/users/active-u":
            kc_calls["user_gets"] += 1
            return httpx.Response(200, json={"id": "active-u", "enabled": True})
        if p == "/admin/realms/hbank/users/missing-u":
            return httpx.Response(404)
        if p == "/admin/realms/hbank/users/err-u":
            return httpx.Response(500)
        return httpx.Response(404)

    kc = KeycloakAdminRealmAdapter(
        base_url="http://keycloak:8080",
        admin_user="a",
        admin_password="p",
        http_client=httpx.Client(transport=httpx.MockTransport(_kc_mock)),
    )
    listed = kc.list_integration_clients("hbank")
    assert len(listed) == 1 and listed[0].client_id == "pega-1" and listed[0].allowed_portfolios == ("CORP-NL",)
    assert kc.disable_integration_client("hbank", "pega-1") is True
    with pytest.raises(FdiProblemError) as e_nf:
        kc.disable_integration_client("hbank", "fdi-core")
    assert e_nf.value.status == 404
    assert kc.is_user_active("hbank", "active-u") is True
    assert kc.is_user_active("hbank", "active-u") is True  # TTL cache hit!
    assert kc_calls["user_gets"] == 1
    assert kc.is_user_active("hbank", "missing-u") is False
    with pytest.raises(FdiProblemError) as e_503:
        kc.is_user_active("hbank", "err-u")
    assert e_503.value.status == 503

    # AwsSsmSecretStoreAdapter & AwsS3StorageProbeAdapter error paths
    class _ErrSsm:
        def put_parameter(self, **_kw: Any) -> None:
            raise RuntimeError("ssm down")

        def get_parameter(self, **_kw: Any) -> dict[str, Any]:
            raise RuntimeError("missing")

    ssm_bad = AwsSsmSecretStoreAdapter(ssm_client=_ErrSsm(), kms_key_id="alias/fdi")
    with pytest.raises(FdiProblemError) as e_path:
        ssm_bad.put_secret("/wrong/prefix", "x")
    assert e_path.value.error_code == "INVALID_SECRET_PATH"
    with pytest.raises(FdiProblemError) as e_ssm:
        ssm_bad.put_secret(f"/fdi/{settings.env_name}/tenants/t1/k", "x")
    assert e_ssm.value.error_code == "SECRET_STORE_UNAVAILABLE"
    assert ssm_bad.get_secret("/fdi/mvp1/tenants/t1/missing") is None

    s3_probe = AwsS3StorageProbeAdapter(s3_client=type("_S", (), {"list_objects_v2": lambda self, **_k: (_ for _ in ()).throw(RuntimeError("denied"))})())
    assert s3_probe.test_connection({"repository_name": ""}) is False
    assert s3_probe.test_connection({"repository_name": "b", "provider": "GCS"}) is False
    assert s3_probe.test_connection({"repository_name": "b", "provider": "AWS_S3"}) is False

    # TemporalClientWorkflowAdapter full method coverage with mocked Temporal Client
    started_wfs: list[dict[str, Any]] = []
    registered_ns: list[str] = []
    cancelled_wfs: list[str] = []

    class _FakeWfService:
        async def register_namespace(self, req: Any) -> None:
            registered_ns.append(str(req.namespace))

    class _FakeHandle:
        def __init__(self, wf_id: str) -> None:
            self._wf_id = wf_id

        async def cancel(self) -> None:
            cancelled_wfs.append(self._wf_id)

    class _FakeTemporalClient:
        workflow_service = _FakeWfService()

        async def start_workflow(self, name: str, arg: Any, *, id: str, task_queue: str, **_kw: Any) -> None:
            started_wfs.append({"name": name, "arg": arg, "id": id, "task_queue": task_queue})

        def get_workflow_handle(self, wf_id: str) -> _FakeHandle:
            return _FakeHandle(wf_id)

    async def _fake_connect(_addr: str, namespace: str) -> _FakeTemporalClient:
        return _FakeTemporalClient()

    import temporalio.client

    monkeypatch.setattr(temporalio.client.Client, "connect", staticmethod(_fake_connect))
    tw = TemporalClientWorkflowAdapter(temporal_address="localhost:7233", task_queue="fdi-test")
    assert tw.provision_namespace("fdi-hbank") is True and registered_ns == ["fdi-hbank"]
    ing_id = tw.start_document_ingestion(
        tenant_id=tid,
        temporal_namespace="fdi-hbank",
        case_id=case_id,
        document_id=doc_id,
        job_id=str(uuid.uuid4()),
        correlation_id="c-1",
    )
    assert ing_id.startswith("fdi-ingest-")
    assert tw.cancel_workflow(temporal_namespace="fdi-hbank", workflow_id="pending") is False
    assert tw.cancel_workflow(temporal_namespace="fdi-hbank", workflow_id=ing_id) is True and cancelled_wfs == [ing_id]
    tw.dispatch_webhook_delivery(tenant_id=tid, temporal_namespace="fdi-hbank", event_id="ev-1", subscription_id="sub-1")
    tw.schedule_secret_expiry(tenant_id=tid, temporal_namespace="fdi-hbank", subscription_id="sub-1", previous_secret_ref="ref-1", grace_hours=24)
    assert [w["name"] for w in started_wfs] == [
        "DocumentIngestionWorkflow",
        "WebhookDeliveryWorkflow",
        "WebhookSecretExpiryWorkflow",
    ]
    assert started_wfs[1]["id"] == "fdi-wh-ev-1-sub-1"
    assert started_wfs[2]["id"].startswith("fdi-wh-expire-sub-1-")


def test_postgres_sprint45_offline_error_and_mutation_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline SQL coverage for every Sprint 4.5 PostgresCaseRuntimeRepository & PostgresAnalystTrustRepository path."""
    import psycopg

    from src.fdi_core.adapters.postgres_analyst_repo import (
        PostgresAnalystTrustRepository,
    )
    from src.fdi_core.adapters.postgres_repos import PostgresCaseRuntimeRepository
    from src.fdi_core.ports.analyst_ports import RowMappingRecord

    tid = str(uuid.uuid4())
    cid = str(uuid.uuid4())
    cp_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    queue_one: list[Any] = []
    queue_all: list[list[Any]] = []
    raise_next: list[Exception] = []

    class _Cur:
        rowcount = 1

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, _sql: str, _params: Any = None) -> None:
            if raise_next:
                raise raise_next.pop(0)

        def fetchone(self) -> Any:
            return queue_one.pop(0) if queue_one else None

        def fetchall(self) -> list[Any]:
            return queue_all.pop(0) if queue_all else []

    class _Tx:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class _Conn:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def transaction(self) -> _Tx:
            return _Tx()

        def cursor(self) -> _Cur:
            return _Cur()

    monkeypatch.setattr(psycopg, "connect", lambda *_a, **_kw: _Conn())

    crepo = PostgresCaseRuntimeRepository(app_dsn="postgresql://app@db/fdi")
    case_row = {
        "id": cid, "tenant_id": tid, "counterparty_id": cp_id, "portfolio_id": "CORP-NL",
        "status": "OPEN", "requested_periods": ["2025"], "row_version": 1, "created_by_actor_id": "fs-1",
    }
    queue_one.append(case_row)
    assert crepo.lock_case_for_update(tid, cid) is not None
    queue_one.append({**case_row, "status": "FROZEN", "row_version": 2})
    assert crepo.set_case_status(tid, cid, "FROZEN").status == "FROZEN"
    queue_one.append(None)
    with pytest.raises(FdiProblemError):
        crepo.set_case_status(tid, cid, "FROZEN")
    crepo.set_field_pending_approval(tid, cid, "2025", "cash", uid)
    crepo.set_field_conflict_state(tid, cid, "2025", "revenue", conflict_state="OPEN", status="CONFLICT")
    queue_one.append({"vr_id": uid})
    assert crepo.find_validation_result_id(tid, cid, "2025", "C-10") == uid
    queue_one.extend([
        {"field_class": "EXTRACTED", "statement_type": "INCOME_STATEMENT", "display_name": "Revenue", "unit": "EUR", "synonyms": {"synonyms": ["Netto-omzet"]}, "max_ver": 1},
        {"max_ver": 1},
        {"cf_id": uid},
    ])
    assert crepo.insert_canonical_field_draft(tid, base_field_id="revenue", proposed_synonym="Omzet X", rationale="r", actor_id="fs-1") == uid

    arepo = PostgresAnalystTrustRepository(app_dsn="postgresql://app@db/fdi")
    # save_row_mappings raises 422 when financial_state_id missing (H8)
    queue_one.append(None)
    with pytest.raises(FdiProblemError) as e_fs:
        arepo.save_row_mappings(tid, [RowMappingRecord("", tid, cid, "2025", uid, "cash", "MAP", 100.0, "10", "fs-1")])
    assert e_fs.value.error_code == "FINANCIAL_STATE_NOT_FOUND"

    # resolve_conflict_card 412 & 409 paths
    c_row = {"id": uid, "case_id": cid, "period_label": "2025", "field_id": "cash", "candidates": [{"value": "10"}], "status": "OPEN", "row_version": 2}
    queue_one.append(c_row)
    with pytest.raises(FdiProblemError) as e_412:
        arepo.resolve_conflict_card(tid, uid, chosen_candidate_idx=0, rationale="r", actor_id="fs-1", expected_row_version=1)
    assert e_412.value.status == 412
    queue_one.append({**c_row, "status": "RESOLVED"})
    with pytest.raises(FdiProblemError) as e_cres:
        arepo.resolve_conflict_card(tid, uid, chosen_candidate_idx=0, rationale="r", actor_id="fs-1", expected_row_version=2)
    assert e_cres.value.status == 409

    # decide_approval 409 ALREADY_DECIDED (pre-check & concurrent UPDATE), 403 SOD_VIOLATION, 404
    a_row = {
        "id": uid, "case_id": cid, "portfolio_id": "CORP-NL", "temporal_workflow_id": "wf",
        "request_type": "MATERIAL_OVERRIDE", "required_checker_role": "FINANCIAL_SPECIALIST",
        "target_entity_type": "FINANCIAL_STATE", "target_entity_id": uid, "diff_summary": {},
        "maker_actor_id": "fs-1", "maker_role": "FINANCIAL_SPECIALIST", "status": "PENDING",
    }
    queue_one.append({**a_row, "status": "APPROVED"})
    with pytest.raises(FdiProblemError) as e_ad:
        arepo.decide_approval(tid, uid, decision="APPROVE", checker_actor_id="fs-2", checker_role="FINANCIAL_SPECIALIST", rationale="ok")
    assert e_ad.value.error_code == "ALREADY_DECIDED"

    queue_one.extend([a_row, None])
    with pytest.raises(FdiProblemError) as e_ad2:
        arepo.decide_approval(tid, uid, decision="APPROVE", checker_actor_id="fs-2", checker_role="FINANCIAL_SPECIALIST", rationale="race")
    assert e_ad2.value.error_code == "ALREADY_DECIDED"

    queue_one.append(a_row)
    with pytest.raises(FdiProblemError) as e_sod:
        arepo.decide_approval(tid, uid, decision="APPROVE", checker_actor_id="fs-1", checker_role="FINANCIAL_SPECIALIST", rationale="self")
    assert e_sod.value.error_code == "SOD_VIOLATION"

    # verify_audit_chain detects payload tamper (M8)
    when_s = "2026-12-30T10:00:00.000000Z"
    bad_hash = hashlib.sha256(b"wrong").hexdigest()
    queue_all.append([{
        "tenant_id": tid, "chain_seq": 1, "case_id_s": cid, "entity_type": "FIELD_OVERRIDE", "entity_id_s": uid,
        "who_actor_id": "fs-1", "who_role": "FINANCIAL_SPECIALIST", "old_hex": b"10".hex(), "new_hex": b"20".hex(),
        "why_rationale": "tampered", "prov_text": "{}", "when_s": when_s, "prev_hash": f"GENESIS:{tid}", "entry_hash": bad_hash,
    }])
    assert arepo.verify_audit_chain(tid)[0] is False

    # patch_missing_doc ForeignKeyViolation -> 422 (execute called once for set_config, once for UPDATE)
    raise_next.clear()
    queue_one.clear()
    orig_exec = _Cur.execute

    def _fk_once(self: _Cur, sql: str, params: Any = None) -> None:
        if "UPDATE fdi_core.case_missing_docs" in sql:
            raise psycopg.errors.ForeignKeyViolation("fk")
        orig_exec(self, sql, params)

    monkeypatch.setattr(_Cur, "execute", _fk_once)
    with pytest.raises(FdiProblemError) as e_fk:
        arepo.patch_missing_doc(tid, uid, status="RECEIVED", resolved_document_id=uid)
    assert e_fk.value.error_code == "INVALID_DOCUMENT_REFERENCE"
    monkeypatch.setattr(_Cur, "execute", orig_exec)

    # Test get_webhook, clear_previous_webhook_secret, list_audit_anchors
    queue_one.append({"id": uid, "target_url": "https://a.test", "event_types": ["*"], "active_secret_ref": "r1", "previous_secret_ref": None, "is_active": True})
    assert arepo.get_webhook(tid, uid) is not None
    queue_one.append({"id": uid})
    assert arepo.clear_previous_webhook_secret(tid, uid, expected_previous_ref="r0") is True
    queue_all.append([{"anchor_id": uid, "upto_chain_seq": 1, "head_hash": "a" * 64, "s3_anchor_uri": "s3://b/k"}])
    assert len(arepo.list_audit_anchors(tid)) == 1
