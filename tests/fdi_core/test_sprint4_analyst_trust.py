"""Sprint 4 Comprehensive Test Suite — Analyst Trust, Overrides, Carry-Over, Snapshots, Webhooks & Machine Auth.

Exit Proofs covered:
  1. Row viewer + Row Remap (MAP, SPLIT sum==100%, SPLIT!=100% 422, COMBINE, EXCLUDE + SYNONYM_PROMOTE draft) + If-Match 428/412
  2. Conflict Cards + If-Match concurrency + resolution recalculation
  3. 5-W Override Lock + configurable materiality threshold (default 5% + custom 10%) + BCR/Tier-1 triggers + peer-FS 4-eyes SoD
  4. Tier-1 Waiver workflow + Verified Snapshot Exit Gate (blocks on FAILED/PENDING_WAIVER, unblocks on peer-FS WAIVED)
  5. Verified Snapshot Freeze (S3 Object Lock GOVERNANCE / 365d anchor-first) + JSON & XLSX export + WORM SHA-256 chain verification & tamper detection
  6. 3-Year Counterparty Carry-Over preview & apply + Missing-Doc Chaser + Presigned PDF.js viewer URL
  7. P1-3 INTEGRATION_CLIENT bank systems via per-tenant Keycloak `private_key_jwt` (client provisioning, MFA, no silent key overwrite, stateless token verification, role-exclusivity)
  8. SSRF-Safe Standard Webhooks (blocks IMDS/RFC1918/loopback/HTTP/redirects) + dual-secret HMAC rotation + Outbox DLQ redeliver
  9. Offline SQL/FORCE-RLS unit verification of PostgresAnalystTrustRepository across all Sprint 4 tables
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import time
import uuid
import zipfile
from typing import Any, Self

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from src.fdi_core.adapters.live_infra_adapters import KeycloakAdminRealmAdapter
from src.fdi_core.adapters.webhooks import StandardWebhookEventDeliveryAdapter
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.main import AppContainer, create_app
from src.fdi_core.ports.ai_ports import (
    CellBBox,
    ParsedDocumentAST,
    ParsedPage,
    ParsedTable,
    ParsedTableRow,
)
from src.fdi_core.ports.case_ports import PeriodFinancialState
from src.fdi_core.ports.interfaces import ActorPrincipal, IntegrationClientSpec
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.security.live_auth import KeycloakJwksActorResolver


def _make_actor(
    sub: str,
    roles: set[str],
    *,
    tenant_slug: str = "s4bank",
    portfolios: set[str] | None = None,
    acr: str = "mfa",
    auth_age: int = 20,
) -> ActorPrincipal:
    return ActorPrincipal(
        sub=sub,
        tenant_slug=tenant_slug,
        roles=frozenset(roles),
        acr=acr,
        auth_age_seconds=auth_age,
        allowed_portfolios=frozenset(portfolios if portfolios is not None else {"CORP-NL"}),
    )


def _setup_tenant_and_case(
    *,
    webhook_transport: httpx.BaseTransport | None = None,
    dns_ips: list[str] | None = None,
) -> tuple[AppContainer, TestClient, dict[str, ActorPrincipal], str, str, str]:
    container = build_memory_container()
    container.events = StandardWebhookEventDeliveryAdapter(
        dns_resolver=lambda _host, _port: list(dns_ips if dns_ips is not None else ["93.184.216.34"]),
        http_transport=webhook_transport,
    )
    t = container.tenants.create_tenant({
        "tenant_slug": "s4bank",
        "legal_name": "Sprint 4 Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    container.tenants.update_tenant_status(t.tenant_id, "ACTIVE")

    actors = {
        "fs1": _make_actor("fs-1", {"FINANCIAL_SPECIALIST"}, portfolios={"CORP-NL"}),
        "fs2": _make_actor("fs-2", {"FINANCIAL_SPECIALIST"}, portfolios={"CORP-NL"}),
        "fs2_no_mfa": _make_actor("fs-2", {"FINANCIAL_SPECIALIST"}, portfolios={"CORP-NL"}, acr="pwd", auth_age=900),
        "fs_other_port": _make_actor("fs-3", {"FINANCIAL_SPECIALIST"}, portfolios={"CRE-DE"}),
        "admin": _make_actor("admin-1", {"ADMIN"}, portfolios={"CORP-NL"}),
        "admin_no_mfa": _make_actor("admin-1", {"ADMIN"}, portfolios={"CORP-NL"}, acr="pwd", auth_age=900),
        "cro": _make_actor("cro-1", {"CREDIT_RISK_OFFICER"}, portfolios={"CORP-NL"}),
        "auditor": _make_actor("aud-1", {"AUDITOR"}, portfolios=set()),
    }
    container.actor_resolver = lambda req: actors[req.headers.get("x-test-actor", "fs1")]

    cp = container.cases.create_counterparty(
        t.tenant_id,
        {"legal_name": "De Groot Kaashandel B.V.", "country_code": "NL", "portfolio_id": "CORP-NL"},
    )
    case = container.cases.create_case(
        t.tenant_id,
        {"counterparty_id": cp.counterparty_id, "requested_periods": ["2023", "2024", "2025"]},
        created_by="fs-1",
    )

    # Seed balanced 3-year financials + parsed AST table for row viewer / remap tests
    seed_periods: list[PeriodFinancialState] = []
    for yr, rev in [("2023", "460000"), ("2024", "500000"), ("2025", "545000")]:
        seed_periods.append(
            PeriodFinancialState(
                period_label=yr,
                scenario="ACTUAL",
                currency="EUR",
                scale="1",
                extracted_fields={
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
                },
                field_bboxes={},
                derived_fields={},
                ratios={"EQUITY_RATIO": {"value": "0.4500", "status": "OK"}},
                validation_report={"checks": [{"check_id": "C-10", "status": "PASSED", "severity": "TIER1_BLOCKER"}]},
                dmn_model_name="neutral-health-ifrs",
                dmn_xml_sha256="seed-dmn-sha256",
            )
        )
    container.cases.save_period_financials(t.tenant_id, case.case_id, seed_periods)

    doc, _ = container.cases.create_or_reuse_document_intent(
        t.tenant_id,
        tenant_slug="s4bank",
        case=case,
        original_file_name="annual_2025.pdf",
        size_bytes=2048,
        sha256="a" * 64,
        mime_type="application/pdf",
        doc_category="CAT1_STATUTORY_ACCOUNTS",
        scenario="ACTUAL",
    )
    container.cases.save_parsed_ast(
        t.tenant_id,
        case.case_id,
        doc.document_id,
        ParsedDocumentAST(
            page_count=2,
            language="nl",
            integrity_status="CLEAN",
            pages=(ParsedPage(1, "INCOME_STATEMENT", "Netto-omzet 545000"),),
            tables=(
                ParsedTable(
                    table_ref="t_is",
                    statement_type="INCOME_STATEMENT",
                    pages=(1,),
                    currency="EUR",
                    scale="1",
                    periods=("2025",),
                    rows=(
                        ParsedTableRow("r_1", "Overige omzet", {"2025": "100000"}, CellBBox(1, 10, 20, 300, 30)),
                        ParsedTableRow("r_2", "Incidentele kosten", {"2025": "5000"}, CellBBox(1, 10, 40, 300, 50)),
                    ),
                ),
            ),
        ),
    )

    client = TestClient(create_app(container))
    return container, client, actors, t.tenant_id, case.case_id, doc.document_id


def test_row_viewer_remap_split_validation_if_match_and_conflict_cards() -> None:
    container, client, _actors, tid, case_id, doc_id = _setup_tenant_and_case()
    hdr = {"Host": "s4bank.api.localhost", "x-test-actor": "fs1"}

    # 1. Row viewer lists extracted rows for the specific document with real UUIDs & cursor support
    r_rows = client.get(f"/fdi-core/v1/cases/{case_id}/documents/{doc_id}/rows?limit=1", headers=hdr)
    assert r_rows.status_code == 200
    body = r_rows.json()
    assert body["document_id"] == doc_id and len(body["rows"]) == 1 and body["next_cursor"] is not None
    row1_id = body["rows"][0]["table_row_id"]
    assert uuid.UUID(row1_id)  # Real UUID from fin_table_rows.id (H8/R6)

    # 2. Missing If-Match -> 428; stale If-Match -> 412
    r_428 = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "period_label": "2025",
            "table_row_ids": [row1_id],
            "action": "MAP",
            "allocations": [{"field_id": "otherOperatingExpenses", "weight_pct": 100.0}],
            "rationale": "Reclassify line item to operating expenses",
        },
    )
    assert r_428.status_code == 428 and r_428.json()["error_code"] == "PRECONDITION_REQUIRED"

    r_412 = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"99"'},
        json={
            "period_label": "2025",
            "table_row_ids": [row1_id],
            "action": "MAP",
            "allocations": [{"field_id": "otherOperatingExpenses", "weight_pct": 100.0}],
            "rationale": "Stale version test",
        },
    )
    assert r_412.status_code == 412 and r_412.json()["error_code"] == "PRECONDITION_FAILED"

    # 3. SPLIT != 100% -> 422 validation error (Pydantic schema validator)
    r_bad_split = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={
            "period_label": "2025",
            "table_row_ids": [row1_id],
            "action": "SPLIT",
            "allocations": [
                {"field_id": "staffCosts", "weight_pct": 60.0},
                {"field_id": "otherOperatingExpenses", "weight_pct": 30.0},
            ],
            "rationale": "Invalid split sum",
        },
    )
    assert r_bad_split.status_code == 422

    # 4. Material SPLIT == 100% (-40% on staffCosts: 100k -> 60k) MUST route to peer FS approval (202, B3)!
    h_fs2 = {"Host": "s4bank.api.localhost", "x-test-actor": "fs2"}
    r_split = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={
            "period_label": "2025",
            "table_row_ids": [row1_id],
            "action": "SPLIT",
            "allocations": [
                {"field_id": "staffCosts", "weight_pct": 60.0},
                {"field_id": "otherOperatingExpenses", "weight_pct": 40.0},
            ],
            "rationale": "Split overhead per footnote 4",
            "propose_synonym": True,
        },
    )
    assert r_split.status_code == 202
    sb = r_split.json()
    assert sb["status"] == "PENDING_PEER_APPROVAL" and sb["materiality_flag"] is True
    assert sb["recalculated"] is False and sb["approval_id"] is not None
    assert "DELTA_EXCEEDS_5_PCT" in sb["materiality_reasons"]
    # Self-approval MUST fail (403); peer FS with MFA approves (200) and applies remap + synonym draft
    assert client.post(
        f"/fdi-core/v1/approvals/{sb['approval_id']}/decide",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Self-approve remap attempt"},
    ).status_code == 403
    r_split_ok = client.post(
        f"/fdi-core/v1/approvals/{sb['approval_id']}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Peer verified 60/40 split against footnote 4"},
    )
    assert r_split_ok.status_code == 200 and r_split_ok.json()["status"] == "APPROVED"
    p25_after = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    assert p25_after.extracted_fields["staffCosts"] == "60000"
    assert any(a.request_type == "SYNONYM_PROMOTE" for a in container.analyst.list_approvals(tid, status="PENDING"))

    # 4b. Non-material MAP (within 5%: otherOperatingExpenses 40000 -> 40000 = 0% via 40% split or small row) applies immediately (200)
    cur_c = container.cases.get_case(tid, case_id)
    assert cur_c is not None
    r_minor_map = client.post(
        f"/fdi-core/v1/cases/{case_id}/rows/remap",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_c.row_version}"'},
        json={
            "period_label": "2025",
            "table_row_ids": [row1_id],
            "action": "MAP",
            "allocations": [{"field_id": "receivables", "weight_pct": 100.0}],
            "rationale": "Re-link receivables line item with zero value delta",
            "propose_synonym": True,
        },
    )
    assert r_minor_map.status_code == 200
    assert r_minor_map.json()["status"] == "APPLIED" and r_minor_map.json()["synonym_approval_id"] is not None
    assert r_minor_map.headers["etag"] == f'"{cur_c.row_version + 1}"'

    # 5. Conflict Card: non-material (+4% cash: 50k -> 52k) resolves immediately (200) with If-Match
    card = container.analyst.create_conflict_card(
        tid,
        case_id=case_id,
        period_label="2025",
        field_id="cash",
        candidates=[
            {"source_label": "Audited 2025", "value": "52000", "trust_tier": 1, "page_no": 3},
            {"source_label": "Draft Interim", "value": "50000", "trust_tier": 4, "page_no": 2},
        ],
        recommended_candidate_idx=0,
    )
    r_clist = client.get(f"/fdi-core/v1/cases/{case_id}/conflicts", headers=hdr)
    assert r_clist.status_code == 200 and len(r_clist.json()["conflicts"]) == 1

    r_c412 = client.post(
        f"/fdi-core/v1/cases/{case_id}/conflicts/{card.conflict_id}/resolve",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"7"'},
        json={"chosen_candidate_idx": 0, "rationale": "Audited statutory filing takes precedence"},
    )
    assert r_c412.status_code == 412

    r_cres = client.post(
        f"/fdi-core/v1/cases/{case_id}/conflicts/{card.conflict_id}/resolve",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"1"'},
        json={"chosen_candidate_idx": 0, "rationale": "Audited statutory filing takes precedence"},
    )
    assert r_cres.status_code == 200 and r_cres.json()["status"] == "RESOLVED"

    # 5b. Conflict Card on BCR input (netResult) MUST route to peer FS approval (202, card stays OPEN until approved, B3!)
    bcr_card = container.analyst.create_conflict_card(
        tid,
        case_id=case_id,
        period_label="2025",
        field_id="netResult",
        candidates=[
            {"source_label": "Audited 2025", "value": "71000", "trust_tier": 1, "page_no": 4},
            {"source_label": "Draft Interim", "value": "70000", "trust_tier": 4, "page_no": 2},
        ],
        recommended_candidate_idx=0,
    )
    r_cbcr = client.post(
        f"/fdi-core/v1/cases/{case_id}/conflicts/{bcr_card.conflict_id}/resolve",
        headers={**hdr, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"1"'},
        json={"chosen_candidate_idx": 0, "rationale": "Select audited netResult for BCR"},
    )
    assert r_cbcr.status_code == 202
    assert r_cbcr.json()["status"] == "OPEN" and r_cbcr.json()["materiality_flag"] is True
    assert "BCR_SENSITIVE_INPUT" in r_cbcr.json()["materiality_reasons"]
    bcr_appr_id = r_cbcr.json()["approval_id"]
    assert bcr_appr_id is not None
    # Peer FS approves -> conflict card becomes RESOLVED and netResult updates to 71000
    assert client.post(
        f"/fdi-core/v1/approvals/{bcr_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Peer confirmed audited netResult"},
    ).status_code == 200
    resolved_bcr = container.analyst.get_conflict_card(tid, bcr_card.conflict_id)
    assert resolved_bcr is not None and resolved_bcr.status == "RESOLVED"
    p25_final = next(p for p in container.cases.get_case_financials(tid, case_id) if p.period_label == "2025")
    assert p25_final.extracted_fields["netResult"] == "71000"


def test_configurable_materiality_peer_fs_sod_and_tier1_waiver_snapshot_gate() -> None:
    container, client, _actors, tid, case_id, _doc_id = _setup_tenant_and_case()
    h_fs1 = {"Host": "s4bank.api.localhost", "x-test-actor": "fs1"}
    h_fs2 = {"Host": "s4bank.api.localhost", "x-test-actor": "fs2"}
    h_admin = {"Host": "s4bank.api.localhost", "x-test-actor": "admin"}

    # 1. Small non-BCR non-Tier-1 change (2% on inventory: 50000 -> 51000) applies immediately (200)
    r_minor = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={
            "period_label": "2025",
            "field_id": "inventory",
            "new_value": "51000",
            "why_rationale": "Minor rounding reconciliation from footnote 6",
        },
    )
    assert r_minor.status_code == 200
    assert r_minor.json()["status"] == "APPLIED" and r_minor.json()["materiality_flag"] is False
    assert r_minor.json()["case_row_version"] == 3

    # 2. Material change (> 5%: cash 50000 -> 60000 = +20%) routes to peer-FS approval (202)
    r_mat = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"3"'},
        json={
            "period_label": "2025",
            "field_id": "cash",
            "new_value": "60000",
            "why_rationale": "Include restricted escrow cash confirmed by bank letter",
        },
    )
    assert r_mat.status_code == 202
    mb = r_mat.json()
    assert mb["status"] == "PENDING_PEER_APPROVAL" and mb["materiality_flag"] is True
    assert "DELTA_EXCEEDS_5_PCT" in mb["materiality_reasons"]
    appr_id = mb["approval_id"]

    # 3. Peer-FS SoD negative tests: self-approval (403), cross-portfolio object-level deny (404, Q6), stale MFA (401)
    assert client.post(
        f"/fdi-core/v1/approvals/{appr_id}/decide",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Trying to self-approve"},
    ).status_code == 403

    assert client.post(
        f"/fdi-core/v1/approvals/{appr_id}/decide",
        headers={"Host": "s4bank.api.localhost", "x-test-actor": "fs_other_port", "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Different portfolio peer"},
    ).status_code == 404

    assert client.post(
        f"/fdi-core/v1/approvals/{appr_id}/decide",
        headers={"Host": "s4bank.api.localhost", "x-test-actor": "fs2_no_mfa", "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Missing step-up MFA"},
    ).status_code == 401

    # 4. Same-portfolio peer FS approves with MFA -> 200 APPROVED & applies override + dual-control audit
    r_ok = client.post(
        f"/fdi-core/v1/approvals/{appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Verified escrow bank confirmation letter"},
    )
    assert r_ok.status_code == 200 and r_ok.json()["status"] == "APPROVED"

    # 5. Materiality policy is read-only fixed 5.0% in Sprint 4.5 (standalone PUT removed per H4/D1a/Q1)
    r_pol_get = client.get("/fdi-core/v1/admin/materiality-policy", headers=h_admin)
    assert r_pol_get.status_code == 200
    assert r_pol_get.json()["materiality_threshold_pct"] == 5.0
    assert r_pol_get.json()["source"] == "PLATFORM_DEFAULT_MVP"
    r_pol_put = client.put("/fdi-core/v1/admin/materiality-policy", headers=h_admin, json={"materiality_threshold_pct": 10.0})
    assert r_pol_put.status_code == 405

    # 6. BCR-sensitive field (netResult) ALWAYS requires peer approval even for 1% edit
    cur_c = container.cases.get_case(tid, case_id)
    assert cur_c is not None
    r_bcr = client.post(
        f"/fdi-core/v1/cases/{case_id}/overrides",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_c.row_version}"'},
        json={
            "period_label": "2025",
            "field_id": "netResult",
            "new_value": "70500",
            "why_rationale": "1% net profit normalization",
        },
    )
    assert r_bcr.status_code == 202 and "BCR_SENSITIVE_INPUT" in r_bcr.json()["materiality_reasons"]
    # Cancel that pending approval (now requires Idempotency-Key per §4.2) so we can test Tier-1 waiver cleanly
    assert client.post(
        f"/fdi-core/v1/approvals/{r_bcr.json()['approval_id']}/cancel",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
    ).status_code == 200

    # 7. Inject a FAILED Tier-1 check (C-10) -> snapshot freeze MUST block (409) until peer FS waives it
    periods = container.cases.get_case_financials(tid, case_id)
    p25 = next(p for p in periods if p.period_label == "2025")
    p25.validation_report["checks"] = [{"check_id": "C-10", "status": "FAILED", "severity": "TIER1_BLOCKER", "residual": "1000", "affected_fields": ["totalAssets", "totalEquityAndLiabilities"]}]
    container.cases.save_period_financials(tid, case_id, periods)
    cur_c = container.cases.get_case(tid, case_id)
    assert cur_c is not None

    r_blocked = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_c.row_version}"'},
        json={"signoff_note": "Attempt freeze with failed C-10"},
    )
    assert r_blocked.status_code == 409 and r_blocked.json()["error_code"] == "TIER1_BLOCKERS_UNRESOLVED"

    r_waive = client.post(
        f"/fdi-core/v1/cases/{case_id}/exceptions/C-10/waive",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_c.row_version}"'},
        json={"period_label": "2025", "why_rationale": "Published statutory PDF contains EUR 1k rounding difference"},
    )
    assert r_waive.status_code == 202
    waiver_appr_id = r_waive.json()["approval_id"]
    assert client.post(
        f"/fdi-core/v1/approvals/{waiver_appr_id}/decide",
        headers={**h_fs2, "Idempotency-Key": str(uuid.uuid4())},
        json={"decision": "APPROVE", "rationale": "Confirmed EUR 1k rounding on statutory balance sheet p.3"},
    ).status_code == 200

    # Now freeze succeeds (201) with S3 Object Lock GOVERNANCE / 365d anchor + audit_anchors + FROZEN case!
    cur_ver = container.cases.get_case(tid, case_id)
    assert cur_ver is not None
    r_freeze = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{cur_ver.row_version}"'},
        json={"signoff_note": "All checks verified or peer-waived; freezing FY2023-2025 snapshot"},
    )
    assert r_freeze.status_code == 201
    snap = r_freeze.json()
    assert snap["object_lock_mode"] == "GOVERNANCE"
    assert snap["periods_covered"] == ["2023", "2024", "2025"]
    assert snap["s3_anchor_uri"].startswith("s3://")
    assert container.cases.get_case(tid, case_id).status == "FROZEN"  # type: ignore[union-attr]
    assert len(container.analyst.list_audit_anchors(tid)) == 1

    # Verify S3 Object Lock metadata was written FIRST
    assert len(container.presigned_storage.object_locks) == 1  # type: ignore[attr-defined]
    lock_meta = next(iter(container.presigned_storage.object_locks.values()))  # type: ignore[attr-defined]
    assert lock_meta["mode"] == "GOVERNANCE"

    # Export JSON & valid OOXML XLSX
    r_json = client.get(f"/fdi-core/v1/snapshots/{snap['snapshot_id']}/export?format=JSON", headers=h_fs1)
    assert r_json.status_code == 200 and r_json.json()["expires_in_s"] == 300
    r_xlsx = client.get(f"/fdi-core/v1/snapshots/{snap['snapshot_id']}/export?format=XLSX", headers=h_fs1)
    assert r_xlsx.status_code == 200 and r_xlsx.json()["export_format"] == "XLSX"
    xlsx_bytes = next(b for (_, k), (b, ct) in container.presigned_storage.objects.items() if k.endswith(".xlsx"))  # type: ignore[attr-defined]
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        assert "xl/worksheets/sheet1.xml" in zf.namelist()

    # Verify WORM SHA-256 hash chain + chain_head_hash + tamper detection (/audit-trail)
    r_audit = client.get(f"/fdi-core/v1/cases/{case_id}/audit-trail", headers=h_fs1)
    assert r_audit.status_code == 200 and r_audit.json()["chain_valid"] is True
    assert r_audit.json()["chain_head_hash"] and len(r_audit.json()["chain_head_hash"]) == 64
    assert len(r_audit.json()["entries"]) >= 6
    # Simulate tampering in memory to verify chain detects mutation immediately
    container.analyst._audit_logs[tid][0].why_rationale = "TAMPERED"  # type: ignore[attr-defined]
    valid_after_tamper, _cnt, _head = container.analyst.verify_audit_chain(tid)
    assert valid_after_tamper is False


def test_3yr_carry_over_missing_docs_and_presigned_pdf_viewer() -> None:
    container, client, _actors, tid, case_id, doc_id = _setup_tenant_and_case()
    h_fs1 = {"Host": "s4bank.api.localhost", "x-test-actor": "fs1"}

    # Freeze 3-year snapshot (2023, 2024, 2025) on Case 1
    r_f = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={"signoff_note": "Verified 3-year baseline snapshot"},
    )
    assert r_f.status_code == 201
    snap_id = r_f.json()["snapshot_id"]

    # Open Case 2 for the same counterparty & test 3-year carry-over preview + apply
    c1 = container.cases.get_case(tid, case_id)
    assert c1 is not None
    r_c2 = client.post(
        "/fdi-core/v1/cases",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": c1.counterparty_id, "requested_periods": ["2023", "2024", "2025", "2026"]},
    )
    assert r_c2.status_code == 201
    case2_id = r_c2.json()["case_id"]

    r_prev = client.get(f"/fdi-core/v1/cases/{case2_id}/carry-over/preview", headers=h_fs1)
    assert r_prev.status_code == 200
    pb = r_prev.json()
    assert pb["latest_snapshot_id"] == snap_id
    assert [p["period_label"] for p in pb["available_periods"]] == ["2023", "2024", "2025"]

    r_app = client.post(
        f"/fdi-core/v1/cases/{case2_id}/carry-over/apply",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"1"'},
        json={"periods": ["2023", "2024", "2025"]},
    )
    assert r_app.status_code == 200
    ab = r_app.json()
    assert ab["carried_periods"] == ["2023", "2024", "2025"] and ab["fields_copied"] >= 60

    # Missing-doc chaser CRUD (requires Idempotency-Key per §4.2)
    r_md1 = client.post(
        f"/fdi-core/v1/cases/{case2_id}/missing-documents",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"period_label": "2026", "required_doc_category": "CAT1_STATUTORY_ACCOUNTS", "reason": "FY2026 audited annual accounts required"},
    )
    assert r_md1.status_code == 201
    md_id = r_md1.json()["missing_doc_id"]
    r_md2 = client.patch(
        f"/fdi-core/v1/cases/{case2_id}/missing-documents/{md_id}",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4())},
        json={"status": "REQUESTED"},
    )
    assert r_md2.status_code == 200 and r_md2.json()["status"] == "REQUESTED"
    assert len(client.get(f"/fdi-core/v1/cases/{case2_id}/missing-documents", headers=h_fs1).json()["missing_documents"]) == 1

    # Presigned PDF.js viewer URL (<= 5 min)
    r_view = client.get(f"/fdi-core/v1/cases/{case_id}/documents/{doc_id}/viewer-url", headers=h_fs1)
    assert r_view.status_code == 200
    assert r_view.json()["expires_in_s"] == 300 and "X-Amz-Expires=300" in r_view.json()["viewer_url"]


def test_p1_3_bank_system_clients_provisioned_in_keycloak_and_tokens_verified_statelessly() -> None:
    """Bank systems use per-tenant Keycloak `client_credentials` + `private_key_jwt`; FDI keeps zero sign-in state."""
    container, client, actors, tid, case_id, _doc_id = _setup_tenant_and_case()
    h_admin = {"Host": "s4bank.api.localhost", "x-test-actor": "admin"}

    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_pem = priv_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    reg_body = {"client_id": "pega-los-nl", "public_key_pem": pub_pem, "allowed_portfolios": ["CORP-NL"]}

    # 1. Registration requires step-up MFA and an Idempotency-Key
    r_no_mfa = client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={"Host": "s4bank.api.localhost", "x-test-actor": "admin_no_mfa", "Idempotency-Key": str(uuid.uuid4())},
        json=reg_body,
    )
    assert r_no_mfa.status_code == 401 and r_no_mfa.json()["error_code"] == "INSUFFICIENT_USER_AUTHENTICATION"
    assert client.post("/fdi-core/v1/admin/machine-clients", headers=h_admin, json=reg_body).status_code == 400

    # 2. Weak key / both-or-neither key sources rejected
    weak_pem = rsa.generate_private_key(public_exponent=65537, key_size=1024).public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    r_weak = client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={**reg_body, "public_key_pem": weak_pem},
    )
    assert r_weak.status_code == 422 and r_weak.json()["error_code"] == "INVALID_PUBLIC_KEY"
    assert client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={**reg_body, "jwks_url": "https://keys.bank.example/jwks.json"},
    ).status_code == 422

    # Onboarding setup tests direct registration (post-go-live ACTIVE requires CRO CONFIG_CHANGE 4-eyes per G-14)
    container.tenants.update_tenant_status(tid, "ONBOARDING")
    # 3. Valid registration provisions the Keycloak client (201) + WORM audit entry
    r_reg = client.post("/fdi-core/v1/admin/machine-clients", headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())}, json=reg_body)
    assert r_reg.status_code == 201
    rb = r_reg.json()
    assert rb["created"] is True and rb["client_authentication"] == "private_key_jwt" and rb["realm"] == "s4bank"
    assert rb["token_endpoint"].endswith("/realms/s4bank/protocol/openid-connect/token")
    assert rb["access_token_lifespan_s"] == 300
    spec = container.idp.integration_clients[("s4bank", "pega-los-nl")]  # type: ignore[attr-defined]
    assert spec.public_key_spki_b64 and spec.allowed_portfolios == ("CORP-NL",)

    # 4. Re-registering the same client_id never silently overwrites the key (409); explicit rotation -> 200
    r_dup = client.post("/fdi-core/v1/admin/machine-clients", headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())}, json=reg_body)
    assert r_dup.status_code == 409 and r_dup.json()["error_code"] == "MACHINE_CLIENT_EXISTS"
    r_rot = client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={**reg_body, "replace_existing_key": True},
    )
    assert r_rot.status_code == 200 and r_rot.json()["created"] is False
    container.tenants.update_tenant_status(tid, "ACTIVE")
    audit_types = [e.entity_type for e in container.analyst.list_audit_entries(tid)]
    assert "MACHINE_CLIENT_REGISTERED" in audit_types and "MACHINE_CLIENT_KEY_ROTATED" in audit_types

    # 5. Keycloak-issued service-account tokens are verified statelessly via realm JWKS
    kc_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    kc_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(kc_priv.public_key()))
    kc_jwk.update({"kid": "kc-s4bank-1", "use": "sig", "alg": "RS256"})
    resolver = KeycloakJwksActorResolver(
        tenant_repo=container.tenants,
        keycloak_base_url="http://keycloak:8080",
        http_client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"keys": [kc_jwk]}))),
        min_refresh_interval_s=0.0,
    )
    test_actor_lookup = container.actor_resolver
    container.actor_resolver = lambda req: resolver(req) if req.headers.get("authorization") else test_actor_lookup(req)

    def _kc_token(**overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": "http://keycloak:8080/realms/s4bank",
            "aud": ["fdi-core", "account"],
            "azp": "pega-los-nl",
            "sub": str(uuid.uuid4()),
            "preferred_username": "service-account-pega-los-nl",
            "iat": now,
            "exp": now + 300,
            "acr": "1",
            "realm_access": {"roles": ["INTEGRATION_CLIENT", "default-roles-s4bank", "offline_access"]},
            "tenant_slug": "s4bank",
            "allowed_portfolios": ["CORP-NL"],
            "fdi_scopes": ["cases:write", "cases:read", "documents:upload", "snapshots:read"],
        }
        claims.update(overrides)
        return jwt.encode(claims, kc_priv, algorithm="RS256", headers={"kid": "kc-s4bank-1"})

    h_m2m = {"Host": "s4bank.api.localhost", "Authorization": f"Bearer {_kc_token()}"}
    assert client.get("/fdi-core/v1/cases", headers=h_m2m).status_code == 200
    assert client.get("/fdi-core/v1/snapshots", headers=h_m2m).status_code == 200
    # Bank system can never freeze (401 missing MFA or 403 forbidden), approve, or register clients
    r_m2m_frz = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_m2m, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={"signoff_note": "Machine client must not freeze"},
    )
    assert r_m2m_frz.status_code in {401, 403}
    r_m2m_reg = client.post(
        "/fdi-core/v1/admin/machine-clients",
        headers={**h_m2m, "Idempotency-Key": str(uuid.uuid4())},
        json={**reg_body, "client_id": "rogue-client"},
    )
    assert r_m2m_reg.status_code in {401, 403}

    # 6. Negative token rules: role mixing, non-service-account, no portfolios, expired
    def _get(tok: str) -> httpx.Response:
        return client.get("/fdi-core/v1/cases", headers={"Host": "s4bank.api.localhost", "Authorization": f"Bearer {tok}"})

    r_mixed = _get(_kc_token(realm_access={"roles": ["INTEGRATION_CLIENT", "FINANCIAL_SPECIALIST"]}))
    assert r_mixed.status_code == 403 and r_mixed.json()["error_code"] == "MACHINE_ROLE_NOT_EXCLUSIVE"
    r_human = _get(_kc_token(preferred_username="jan.devries"))
    assert r_human.status_code == 401 and r_human.json()["error_code"] == "MACHINE_TOKEN_NOT_SERVICE_ACCOUNT"
    r_noport = _get(_kc_token(allowed_portfolios=[]))
    assert r_noport.status_code == 403 and r_noport.json()["error_code"] == "MACHINE_CLIENT_NO_PORTFOLIOS"
    r_exp = _get(_kc_token(exp=int(time.time()) - 120))
    assert r_exp.status_code == 401 and r_exp.json()["error_code"] == "TOKEN_EXPIRED"
    assert actors["admin"].sub == "admin-1"


def test_keycloak_admin_adapter_provisions_private_key_jwt_client_and_role() -> None:
    """Live Keycloak Admin REST payloads: client-jwt auth, FDI claim mappers, INTEGRATION_CLIENT role, no silent overwrite."""
    calls: list[tuple[str, str, Any]] = []
    state: dict[str, Any] = {"clients": []}

    def _kc(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content and req.headers.get("content-type", "").startswith("application/json") else None
        calls.append((req.method, req.url.path, body))
        p = req.url.path
        if p.endswith("/protocol/openid-connect/token"):
            return httpx.Response(200, json={"access_token": "adm"})
        if p == "/admin/realms/s4bank/clients" and req.method == "GET":
            return httpx.Response(200, json=state["clients"])
        if p == "/admin/realms/s4bank/clients" and req.method == "POST":
            state["clients"] = [{"id": "c-uuid-1", "clientId": body["clientId"], "attributes": body["attributes"]}]
            return httpx.Response(201, headers={"Location": "http://keycloak:8080/admin/realms/s4bank/clients/c-uuid-1"})
        if p == "/admin/realms/s4bank/clients/c-uuid-1" and req.method == "PUT":
            return httpx.Response(204)
        if p == "/admin/realms/s4bank/clients/c-uuid-1/protocol-mappers/models" and req.method == "GET":
            return httpx.Response(200, json=[
                {"id": "m-1", "name": "fdi-audience"},
                {"id": "m-2", "name": "fdi-tenant_slug"},
                {"id": "m-3", "name": "fdi-allowed_portfolios"},
            ])
        if p.startswith("/admin/realms/s4bank/clients/c-uuid-1/protocol-mappers/models") and req.method in {"PUT", "POST"}:
            return httpx.Response(204)
        if p.endswith("/service-account-user"):
            return httpx.Response(200, json={"id": "sa-user-1"})
        if p == "/admin/realms/s4bank/roles/INTEGRATION_CLIENT":
            return httpx.Response(200, json={"id": "role-ic", "name": "INTEGRATION_CLIENT"})
        if p == "/admin/realms/s4bank/users/sa-user-1/role-mappings/realm":
            return httpx.Response(204)
        return httpx.Response(404)

    kc = KeycloakAdminRealmAdapter(
        base_url="http://keycloak:8080",
        admin_user="kcadmin",
        admin_password="x",
        http_client=httpx.Client(transport=httpx.MockTransport(_kc)),
    )
    spec = IntegrationClientSpec(
        realm="s4bank",
        tenant_slug="s4bank",
        client_id="pega-los-nl",
        signing_alg="RS256",
        allowed_portfolios=("CORP-NL",),
        scopes=("cases:read",),
        public_key_spki_b64="MIIBIjANBgkq",
    )
    res = kc.upsert_integration_client(spec)
    assert res.created is True and res.token_endpoint == "http://keycloak:8080/realms/s4bank/protocol/openid-connect/token"

    created = next(b for (m, p, b) in calls if m == "POST" and p == "/admin/realms/s4bank/clients")
    assert created["clientAuthenticatorType"] == "client-jwt"
    assert created["serviceAccountsEnabled"] is True and created["standardFlowEnabled"] is False and created["directAccessGrantsEnabled"] is False
    assert created["attributes"]["jwt.credential.public.key"] == "MIIBIjANBgkq"
    assert created["attributes"]["use.jwks.url"] == "false"
    assert created["attributes"]["token.endpoint.auth.signing.alg"] == "RS256"
    assert created["attributes"]["access.token.lifespan"] == "300"
    mappers = {m["name"]: m for m in created["protocolMappers"]}
    assert mappers["fdi-audience"]["config"]["included.client.audience"] == "fdi-core"
    assert mappers["fdi-tenant_slug"]["config"]["claim.value"] == "s4bank"
    assert json.loads(mappers["fdi-allowed_portfolios"]["config"]["claim.value"]) == ["CORP-NL"]
    role_map = next(b for (m, p, b) in calls if p.endswith("/role-mappings/realm"))
    assert role_map == [{"id": "role-ic", "name": "INTEGRATION_CLIENT"}]

    # No silent overwrite; explicit rotation issues PUT on client + reconciles /protocol-mappers/models (R5b)
    with pytest.raises(FdiProblemError) as dup:
        kc.upsert_integration_client(spec)
    assert dup.value.error_code == "MACHINE_CLIENT_EXISTS" and dup.value.status == 409
    rotated = kc.upsert_integration_client(
        IntegrationClientSpec(**{**spec.__dict__, "public_key_spki_b64": "NEW_KEY_SPKI", "allowed_portfolios": ("CORP-NL", "SME-DE")}),
        replace_existing=True,
    )
    assert rotated.created is False
    put_body = next(b for (m, p, b) in calls if m == "PUT" and p == "/admin/realms/s4bank/clients/c-uuid-1")
    assert put_body["id"] == "c-uuid-1" and put_body["attributes"]["jwt.credential.public.key"] == "NEW_KEY_SPKI"
    mapper_puts = [b for (m, p, b) in calls if m == "PUT" and "/protocol-mappers/models/" in p]
    mapper_posts = [b for (m, p, b) in calls if m == "POST" and p.endswith("/protocol-mappers/models")]
    assert len(mapper_puts) == 3 and len(mapper_posts) == 1
    assert mapper_posts[0]["name"] == "fdi-fdi_scopes"

    # Refuses to modify a non-integration client (e.g. the fdi-core portal client)
    state["clients"] = [{"id": "c-uuid-9", "clientId": "pega-los-nl", "attributes": {}}]
    with pytest.raises(FdiProblemError) as reserved:
        kc.upsert_integration_client(spec, replace_existing=True)
    assert reserved.value.error_code == "CLIENT_ID_RESERVED"


def test_ssrf_webhook_blocks_dual_secret_rotation_and_dlq_redeliver() -> None:
    captured: list[dict[str, Any]] = []
    mode = {"response": 302}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append({
            "url": str(request.url),
            "headers": dict(request.headers),
            "body": request.content,
            "extensions": dict(request.extensions),
        })
        if mode["response"] == 302:
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, json={"received": True})

    container, client, _actors, _tid, case_id, _doc_id = _setup_tenant_and_case(
        webhook_transport=httpx.MockTransport(_handler),
        dns_ips=["93.184.216.34"],
    )
    h_admin = {"Host": "s4bank.api.localhost", "x-test-actor": "admin"}
    h_fs1 = {"Host": "s4bank.api.localhost", "x-test-actor": "fs1"}

    # 1. SSRF negative tests (HTTP, IMDS, loopback, RFC1918, localhost)
    for bad_url in (
        "http://hooks.bank.example/events",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/hook",
        "https://10.0.0.5/hook",
        "https://localhost/hook",
    ):
        r_bad = client.post(
            "/fdi-core/v1/admin/webhooks",
            headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
            json={"target_url": bad_url, "event_types": ["fdi.snapshot.frozen"], "signing_secret": "whsec_super_secret_key_1"},
        )
        assert r_bad.status_code == 422, f"Expected 422 SSRF block for {bad_url}, got {r_bad.status_code}"

    # DNS resolving to private IP must also be blocked
    bad_dns_adapter = StandardWebhookEventDeliveryAdapter(dns_resolver=lambda _h, _p: ["192.168.1.50"])
    with pytest.raises(Exception) as exc_priv:
        bad_dns_adapter.validate_target_url("https://rebind.evil.example/hook")
    assert "WEBHOOK_SSRF_BLOCKED" in str(getattr(exc_priv.value, "error_code", ""))

    # 2. Register valid public HTTPS webhook & rotate signing secret during onboarding (post-go-live ACTIVE requires CRO 4-eyes per G-14)
    container.tenants.update_tenant_status(_tid, "ONBOARDING")
    r_wh = client.post(
        "/fdi-core/v1/admin/webhooks",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={"target_url": "https://hooks.bank.example/fdi", "event_types": ["fdi.snapshot.frozen"], "signing_secret": "whsec_old_secret_123456"},
    )
    assert r_wh.status_code == 201
    sub_id = r_wh.json()["subscription_id"]
    assert sub_id in r_wh.json()["active_secret_ref"]  # M4: secret path keyed by subscription_id
    r_rot = client.post(
        f"/fdi-core/v1/admin/webhooks/{sub_id}/rotate-secret",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
        json={"new_signing_secret": "whsec_new_secret_654321"},
    )
    assert r_rot.status_code == 200 and r_rot.json()["previous_secret_ref"] is not None
    assert len(container.webhook_workflow.scheduled_expiries) == 1  # type: ignore[attr-defined]
    container.tenants.update_tenant_status(_tid, "ACTIVE")

    # 3. Freeze snapshot -> writes PENDING outbox + dispatches async Temporal relay (H6/R2, ZERO inline HTTP in request!)
    r_frz = client.post(
        f"/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        headers={**h_fs1, "Idempotency-Key": str(uuid.uuid4()), "If-Match": '"2"'},
        json={"signoff_note": "Trigger CloudEvent webhook"},
    )
    assert r_frz.status_code == 201
    assert len(captured) == 0  # Request path did NOT do synchronous outbound HTTP!
    dispatched = container.webhook_workflow.dispatched_deliveries  # type: ignore[attr-defined]
    assert len(dispatched) == 1

    # Execute WebhookActivities relay -> hits 302 redirect -> non-retryable SSRF/redirect error -> marked DEAD_LETTER
    from src.fdi_core.workflows.webhook_workflow import (
        WebhookActivities,
        WebhookDeliveryInput,
    )

    wh_acts = WebhookActivities(analyst_repo=container.analyst, secrets=container.secrets, events=container.events)
    ev_id = dispatched[0]["event_id"]
    wh_inp = WebhookDeliveryInput(tenant_id=dispatched[0]["tenant_id"], event_id=ev_id, subscription_id=sub_id)
    with pytest.raises(Exception, match="WEBHOOK_REDIRECT_BLOCKED"):
        wh_acts.deliver_webhook_activity(wh_inp)
    wh_acts.mark_outbox_dead_letter_activity(wh_inp, "WEBHOOK_REDIRECT_BLOCKED: HTTP redirects are prohibited")
    dlq = client.get("/fdi-core/v1/admin/outbox?status=DEAD_LETTER", headers=h_admin).json()["events"]
    assert len(dlq) == 1 and "WEBHOOK_REDIRECT_BLOCKED" in (dlq[0]["last_error"] or "")

    # 4. Fix endpoint to return 200 -> redeliver via DLQ route re-queues + dispatches; worker succeeds with DUAL HMAC!
    mode["response"] = 200
    r_redel = client.post(
        f"/fdi-core/v1/admin/webhooks/dlq/{ev_id}/redeliver",
        headers={**h_admin, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_redel.status_code == 200 and r_redel.json()["delivery_status"] == "PENDING"
    deliv_res = wh_acts.deliver_webhook_activity(wh_inp)
    assert deliv_res.delivered is True and deliv_res.http_status == 200

    last_req = captured[-1]
    assert last_req["url"] == "https://93.184.216.34/fdi"  # H5: connected directly to validated pinned IP!
    assert last_req["headers"]["host"] == "hooks.bank.example"
    assert last_req["extensions"].get("sni_hostname") == b"hooks.bank.example"
    assert last_req["extensions"].get("pinned_ip") == "93.184.216.34"
    sig_parts = last_req["headers"]["webhook-signature"].split(" ")
    assert len(sig_parts) == 2
    ts = last_req["headers"]["webhook-timestamp"]
    signed_msg = f"{ev_id}.{ts}.".encode() + last_req["body"]
    exp_new = "v1," + base64.b64encode(hmac.new(b"whsec_new_secret_654321", signed_msg, hashlib.sha256).digest()).decode("ascii")
    exp_old = "v1," + base64.b64encode(hmac.new(b"whsec_old_secret_123456", signed_msg, hashlib.sha256).digest()).decode("ascii")
    assert sig_parts == [exp_new, exp_old]
    assert container.analyst.list_outbox_events(container.tenants.resolve_by_slug("s4bank").tenant_id, status="DELIVERED")  # type: ignore[union-attr]


def test_postgres_analyst_trust_repository_rls_and_crud(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline SQL/FORCE-RLS verification of PostgresAnalystTrustRepository across all Sprint 4 tables."""
    import psycopg

    from src.fdi_core.adapters.postgres_analyst_repo import (
        PostgresAnalystTrustRepository,
    )
    from src.fdi_core.ports.analyst_ports import RowMappingRecord

    tid = str(uuid.uuid4())
    cid = str(uuid.uuid4())
    cp_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    queue_one: list[Any] = []
    queue_all: list[list[Any]] = []
    rls_calls: list[str] = []

    class _Cur:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, sql: str, params: Any = None) -> None:
            if "set_config('app.tenant_id'" in sql and params:
                rls_calls.append(str(params[0]))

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
    repo = PostgresAnalystTrustRepository(app_dsn="postgresql://app@db/fdi")

    # Row mappings
    queue_one.append({"fs_id": uid})
    repo.save_row_mappings(tid, [RowMappingRecord("", tid, cid, "2025", uid, "revenue", "MAP", 100.0, "500", "fs-1")])
    queue_all.append([{"id": uid, "table_row_id": uid, "action": "MAP", "weight_pct": 100.0, "contributed_value": 500, "mapped_by_actor_id": "fs-1", "field_id": "revenue", "period_label": "2025"}])
    assert len(repo.list_row_mappings(tid, cid)) == 1

    # Conflicts
    queue_one.extend([{"id": uid}, {"id": uid, "row_version": 1}])
    c_rec = repo.create_conflict_card(tid, case_id=cid, period_label="2025", field_id="cash", candidates=[{"value": "10", "source_label": "A"}])
    assert c_rec.conflict_id == uid
    c_row = {"id": uid, "case_id": cid, "period_label": "2025", "field_id": "cash", "candidates": [{"value": "10", "source_label": "A"}], "status": "OPEN", "row_version": 1}
    queue_all.append([c_row])
    assert len(repo.list_conflict_cards(tid, cid)) == 1
    queue_one.extend([c_row, {"row_version": 2}])
    assert repo.resolve_conflict_card(tid, uid, chosen_candidate_idx=0, rationale="Audited", actor_id="fs-1").status == "RESOLVED"

    # Approvals
    a_row = {
        "id": uid, "case_id": cid, "portfolio_id": "CORP-NL", "temporal_workflow_id": "wf-1",
        "request_type": "MATERIAL_OVERRIDE", "required_checker_role": "FINANCIAL_SPECIALIST",
        "target_entity_type": "FINANCIAL_STATE", "target_entity_id": uid,
        "diff_summary": {"bundle_override_actors": ["fs-1"]}, "maker_actor_id": "fs-1", "maker_role": "FINANCIAL_SPECIALIST", "status": "PENDING",
    }
    queue_one.append(a_row)
    assert repo.create_approval_request(tid, case_id=cid, portfolio_id="CORP-NL", request_type="MATERIAL_OVERRIDE", required_checker_role="FINANCIAL_SPECIALIST", target_entity_type="FINANCIAL_STATE", target_entity_id=uid, diff_summary={}, maker_actor_id="fs-1", maker_role="FINANCIAL_SPECIALIST").approval_id == uid
    queue_all.append([a_row])
    assert len(repo.list_approvals(tid, status="PENDING", required_checker_role="FINANCIAL_SPECIALIST", allowed_portfolios=frozenset({"CORP-NL"}))) == 1
    queue_one.extend([a_row, {**a_row, "status": "APPROVED", "checker_actor_id": "fs-2"}])
    assert repo.decide_approval(tid, uid, decision="APPROVE", checker_actor_id="fs-2", checker_role="FINANCIAL_SPECIALIST", rationale="OK").status == "APPROVED"
    queue_one.extend([a_row, {**a_row, "status": "CANCELLED"}])
    assert repo.cancel_approval(tid, uid, maker_actor_id="fs-1").status == "CANCELLED"
    queue_one.append({**a_row, "status": "EXPIRED"})
    assert repo.expire_approval(tid, uid, rationale="stale").status == "EXPIRED"

    # Audit log & SHA-256 recomputed chain verify (M8) + audit_anchors (Q7)
    when_s = "2026-12-30T10:00:00.000000Z"
    expected_hash = hashlib.sha256(
        "|".join([tid, "1", cid, "FIELD_OVERRIDE", uid, "fs-1", "FINANCIAL_SPECIALIST", b"10".hex(), b"20".hex(), "ok", "{}", when_s, f"GENESIS:{tid}"]).encode("utf-8")
    ).hexdigest()
    au_row = {
        "id": uid, "chain_seq": 1, "case_id": cid, "entity_type": "FIELD_OVERRIDE", "entity_id": uid,
        "who_actor_id": "fs-1", "who_role": "FINANCIAL_SPECIALIST", "what_old_value_enc": b"10", "what_new_value_enc": b"20",
        "why_rationale": "ok", "where_provenance": {}, "materiality_flag": False, "dual_control_approver_actor_id": None,
        "prev_hash": f"GENESIS:{tid}", "entry_hash": expected_hash, "when_utc": when_s,
    }
    queue_one.append(au_row)
    assert repo.append_audit_entry(tid, case_id=cid, entity_type="FIELD_OVERRIDE", entity_id=uid, who_actor_id="fs-1", who_role="FINANCIAL_SPECIALIST", old_value="10", new_value="20", why_rationale="ok", where_provenance={}).chain_seq == 1
    queue_all.append([{
        "tenant_id": tid, "chain_seq": 1, "case_id_s": cid, "entity_type": "FIELD_OVERRIDE", "entity_id_s": uid,
        "who_actor_id": "fs-1", "who_role": "FINANCIAL_SPECIALIST", "old_hex": b"10".hex(), "new_hex": b"20".hex(),
        "why_rationale": "ok", "prov_text": "{}", "when_s": when_s, "prev_hash": f"GENESIS:{tid}", "entry_hash": expected_hash,
    }])
    assert repo.verify_audit_chain(tid) == (True, 1, expected_hash)
    queue_one.append({"anchor_id": uid, "upto_chain_seq": 1, "head_hash": expected_hash, "s3_anchor_uri": "s3://b/a"})
    assert repo.save_audit_anchor(tid, upto_chain_seq=1, head_hash=expected_hash, s3_anchor_uri="s3://b/a").upto_chain_seq == 1

    # Missing docs
    md_row = {"id": uid, "case_id": cid, "period_label": "2026", "required_doc_category": "CAT1_STATUTORY_ACCOUNTS", "reason": "need", "status": "MISSING", "resolved_document_id": None}
    queue_one.append(md_row)
    assert repo.create_missing_doc(tid, case_id=cid, period_label="2026", required_doc_category="CAT1_STATUTORY_ACCOUNTS", reason="need").missing_doc_id == uid
    queue_all.append([md_row])
    assert len(repo.list_missing_docs(tid, cid)) == 1
    queue_one.append({**md_row, "status": "RECEIVED"})
    assert repo.patch_missing_doc(tid, uid, status="RECEIVED").status == "RECEIVED"

    # Verified Snapshots
    queue_one.extend([{"max_ver": 0}, {"id": uid}])
    s_rec = repo.save_verified_snapshot(tid, counterparty_id=cp_id, case_id=cid, portfolio_id="CORP-NL", pinned_case_row_version=1, periods_covered=["2025"], neutral_dmn_sha256="b" * 64, payload={"periods": []}, payload_sha256="c" * 64, s3_anchor_uri="s3://b/k", retention_until="2027-12-30", sealed_by_actor_id="fs-1")
    assert s_rec.snapshot_version == 1
    s_row = {"id": uid, "counterparty_id": cp_id, "case_id": cid, "portfolio_id": "CORP-NL", "snapshot_version": 1, "pinned_case_row_version": 1, "periods_covered": ["2025"], "neutral_dmn_sha256": "b" * 64, "payload_enc": json.dumps({"periods": []}).encode(), "payload_sha256": "c" * 64, "s3_anchor_uri": "s3://b/k", "retention_until": "2027-12-30", "sealed_by_actor_id": "fs-1", "signoff_note": "ok"}
    queue_one.append(s_row)
    assert repo.get_snapshot(tid, uid) is not None
    queue_all.append([s_row])
    assert repo.get_latest_counterparty_snapshot(tid, cp_id) is not None

    # Webhooks & Outbox (with per-subject sequence)
    wh_row = {"id": uid, "target_url": "https://hooks.bank.example/fdi", "event_types": ["*"], "active_secret_ref": "r1", "previous_secret_ref": None, "is_active": True}
    queue_one.append(wh_row)
    assert repo.create_webhook(tid, target_url="https://hooks.bank.example/fdi", event_types=["*"], active_secret_ref="r1").subscription_id == uid
    queue_all.append([wh_row])
    assert len(repo.list_webhooks(tid)) == 1
    queue_one.append({**wh_row, "active_secret_ref": "r2", "previous_secret_ref": "r1"})
    assert repo.rotate_webhook_secret(tid, uid, new_secret_ref="r2").previous_secret_ref == "r1"
    queue_one.append({**wh_row, "is_active": False})
    assert repo.deactivate_webhook(tid, uid).is_active is False

    ob_row = {"id": uid, "subject_id": cid, "subject_seq": 1, "event_type": "fdi.snapshot.frozen", "correlation_id": "c1", "cloudevent_json": {"id": "1", "sequence": 1}, "delivery_status": "PENDING", "attempts": 0, "last_error": None}
    queue_one.extend([{"max_seq": 0}, ob_row])
    assert repo.append_outbox_event(tid, subject_id=cid, event_type="fdi.snapshot.frozen", correlation_id="c1", cloudevent={"id": "1"}).subject_seq == 1
    queue_all.append([ob_row])
    assert len(repo.list_outbox_events(tid, status="PENDING")) == 1
    queue_one.append(ob_row)
    assert repo.get_outbox_event(tid, uid) is not None
    queue_one.append({**ob_row, "delivery_status": "DELIVERED", "attempts": 1})
    assert repo.update_outbox_delivery(tid, uid, delivery_status="DELIVERED", attempts=1).delivery_status == "DELIVERED"

    assert all(x == tid for x in rls_calls) and len(rls_calls) >= 20
