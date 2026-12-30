"""Sprint 3.5 Hardening Tests:
- P0-1: Authoritative v2.0 canonical field seed (93 fields) strictly contains 100% of neutral-health-ifrs.dmn inputs
- P0-2 / P0-3: All 7 Temporal activities are synchronous `def` (non-blocking threadpool) with zero in-process AST caches
- P0-5: EmbeddedTemporalWorkerRegistry boots supervised workers for ACTIVE tenants and exposes health_snapshot
- P1-1 / P1-2 / P1-7 / P2: If-Match (428/412), cursor pagination, retry_job idempotency release on failure, WORM_IMMUTABLE, nbf, traceparent
"""

from __future__ import annotations

import inspect
import re
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient

from src.fdi_core.errors import FdiProblemError, map_worm_db_error
from src.fdi_core.main import create_app
from src.fdi_core.ports.interfaces import ActorPrincipal
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.security.auth import validate_jwt_claims
from src.fdi_core.security.http_guards import (
    decode_cursor,
    encode_cursor,
    paginate_items,
    parse_if_match_version,
    require_if_match_version,
)
from src.fdi_core.validation.canonical_seed import (
    ALL_CANONICAL_FIELD_IDS,
    CORE_FINANCIAL_FIELDS,
    PLATFORM_CANONICAL_FIELDS,
)
from src.fdi_core.workflows.activities import IngestionActivities
from src.fdi_core.workflows.worker_main import EmbeddedTemporalWorkerRegistry

DMN_PATH = Path(__file__).resolve().parents[2] / "infra" / "dmn-service" / "src" / "main" / "resources" / "neutral-health-ifrs.dmn"


def test_p0_1_canonical_v2_seed_covers_100_percent_of_dmn_inputs() -> None:
    extracted_cnt = sum(1 for f in CORE_FINANCIAL_FIELDS if f.field_class == "EXTRACTED")
    derived_cnt = sum(1 for f in CORE_FINANCIAL_FIELDS if f.field_class == "DERIVED")
    assert extracted_cnt == 42
    assert derived_cnt == 11
    assert len(CORE_FINANCIAL_FIELDS) == 53
    assert len(PLATFORM_CANONICAL_FIELDS) == 93
    assert len(ALL_CANONICAL_FIELD_IDS) == 93

    dmn_xml = DMN_PATH.read_text(encoding="utf-8")
    raw_inputs = set(re.findall(r'<(?:dmn:)?inputData[^>]*name="([^"]+)"', dmn_xml))
    assert len(raw_inputs) >= 40
    normalized_inputs = {name.removeprefix("prior_") for name in raw_inputs}
    missing = sorted(normalized_inputs - ALL_CANONICAL_FIELD_IDS)
    assert missing == [], f"DMN inputs missing from v2.0 canonical seed: {missing}"


def test_p0_2_and_p0_3_activities_are_sync_and_stateless() -> None:
    activity_names = [
        "preflight_warmup_activity",
        "mark_job_failed_activity",
        "parse_document_activity",
        "map_and_extract_activity",
        "embed_case_chunks_activity",
        "validate_and_calculate_activity",
        "generate_narrative_activity",
    ]
    for name in activity_names:
        fn = getattr(IngestionActivities, name)
        assert not inspect.iscoroutinefunction(fn), f"{name} must be sync def for ThreadPoolExecutor (P0-3)"

    # Verify zero in-process AST/mapped caches exist on IngestionActivities source
    src = inspect.getsource(IngestionActivities)
    assert "self._parsed_ast" not in src
    assert "self._mapped_periods" not in src


def test_p0_5_worker_registry_starts_only_active_tenants_and_tracks_health() -> None:
    container = build_memory_container()
    t1 = container.tenants.create_tenant({
        "tenant_slug": "active-bank",
        "legal_name": "Active Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    container.tenants.update_tenant_status(t1.tenant_id, "ACTIVE")
    container.tenants.create_tenant({
        "tenant_slug": "onboarding-bank",
        "legal_name": "Onboarding Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })

    reg = EmbeddedTemporalWorkerRegistry(
        container=container,
        temporal_address="127.0.0.1:19999",
        task_queue="fdi-ingestion",
        initial_backoff_s=0.05,
        max_backoff_s=0.1,
    )
    started = reg.start_for_active_tenants()
    try:
        assert started == ["fdi-active-bank"]
        snap = reg.health_snapshot()
        assert "fdi-active-bank" in snap
        assert "fdi-onboarding-bank" not in snap
    finally:
        reg.shutdown()


def test_p1_1_if_match_and_p1_2_cursor_pagination_and_p2_guards() -> None:
    # 1. If-Match parser & enforcement (428 / 412 / 400 / strong & weak ETag)
    assert parse_if_match_version('"3"') == 3
    assert parse_if_match_version('W/"7"') == 7
    require_if_match_version('"5"', 5)

    with pytest.raises(FdiProblemError) as e_req:
        require_if_match_version(None, 5)
    assert e_req.value.status == 428 and e_req.value.error_code == "PRECONDITION_REQUIRED"

    with pytest.raises(FdiProblemError) as e_stale:
        require_if_match_version('"4"', 5)
    assert e_stale.value.status == 412 and e_stale.value.error_code == "PRECONDITION_FAILED"

    with pytest.raises(FdiProblemError) as e_bad:
        parse_if_match_version('"abc"')
    assert e_bad.value.status == 400 and e_bad.value.error_code == "INVALID_IF_MATCH"

    # 2. Cursor pagination helper
    p1, c1 = paginate_items([1, 2, 3, 4, 5], limit=2)
    assert p1 == [1, 2] and c1 == encode_cursor(2)
    p2, c2 = paginate_items([1, 2, 3, 4, 5], limit=2, cursor=c1)
    assert p2 == [3, 4] and c2 is not None
    p3, c3 = paginate_items([1, 2, 3, 4, 5], limit=2, cursor=c2)
    assert p3 == [5] and c3 is None

    with pytest.raises(FdiProblemError) as e_cur:
        decode_cursor("!!!not-valid-base64!!!")
    assert e_cur.value.status == 400 and e_cur.value.error_code == "INVALID_CURSOR"

    # 3. WORM SQLSTATE 55000 error mapper
    err = map_worm_db_error(RuntimeError("WORM_IMMUTABILITY_VIOLATION: DELETE on fdi_core.override_audit_log is prohibited"))
    assert err.status == 409 and err.error_code == "WORM_IMMUTABLE"

    # 4. JWT nbf future rejection (beyond 30s clock-skew leeway)
    now = int(time.time())
    with pytest.raises(FdiProblemError) as e_nbf:
        validate_jwt_claims(
            claims={
                "sub": "u-1",
                "iss": "http://keycloak:8080/realms/degroot",
                "aud": "fdi-core",
                "azp": "fdi-portal",
                "exp": now + 300,
                "nbf": now + 120,
                "tenant_slug": "degroot",
            },
            algorithm="RS256",
            expected_realm="degroot",
            expected_tenant_slug="degroot",
        )
    assert e_nbf.value.status == 401 and e_nbf.value.error_code == "TOKEN_NOT_YET_VALID"


def test_p1_2_api_cursor_pagination_traceparent_and_p1_7_retry_idempotency_release() -> None:
    container = build_memory_container()
    t = container.tenants.create_tenant({
        "tenant_slug": "pagbank",
        "legal_name": "Pagination Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    actor = ActorPrincipal(
        sub="fs-1",
        tenant_slug="pagbank",
        roles=frozenset({"FINANCIAL_SPECIALIST"}),
        acr="mfa",
        auth_age_seconds=10,
        allowed_portfolios=frozenset({"CORP-NL"}),
    )
    container.actor_resolver = lambda _req: actor

    # Make workflow starter fail once on retry to prove idempotency key is released (never stuck IN_PROGRESS)
    fail_once = {"should_fail": True}
    orig_start = container.ingestion_workflow.start_document_ingestion

    def _flaky_start(**kwargs: Any) -> str:
        if fail_once["should_fail"]:
            fail_once["should_fail"] = False
            raise RuntimeError("Transient Temporal disconnect")
        return orig_start(**kwargs)

    container.ingestion_workflow.start_document_ingestion = _flaky_start  # type: ignore[method-assign]

    client = TestClient(create_app(container), raise_server_exceptions=False)
    headers = {
        "Host": "pagbank.api.localhost",
        "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
    }

    # Create 3 counterparties and verify cursor pagination + W3C traceparent echo
    for idx in range(3):
        r = client.post(
            "/fdi-core/v1/counterparties",
            headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            json={"legal_name": f"Corp {idx} B.V.", "country_code": "NL", "portfolio_id": "CORP-NL"},
        )
        assert r.status_code == 201
        assert r.headers.get("traceparent") == headers["traceparent"]

    page1 = client.get("/fdi-core/v1/counterparties?limit=2", headers=headers)
    assert page1.status_code == 200
    b1 = page1.json()
    assert len(b1["counterparties"]) == 2 and b1["next_cursor"] is not None

    page2 = client.get(f"/fdi-core/v1/counterparties?limit=2&cursor={b1['next_cursor']}", headers=headers)
    assert page2.status_code == 200
    b2 = page2.json()
    assert len(b2["counterparties"]) == 1 and b2["next_cursor"] is None

    # Create a failed job and verify retry releases Idempotency-Key on 500 so same key succeeds on retry!
    cp_id = b1["counterparties"][0]["counterparty_id"]
    case_r = client.post(
        "/fdi-core/v1/cases",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": cp_id, "requested_periods": ["FY2025"]},
    )
    case_id = case_r.json()["case_id"]
    job = container.cases.create_job(
        t.tenant_id,
        job_type="CASE_DOCUMENT",
        case_id=case_id,
        document_id=str(uuid.uuid4()),
        temporal_workflow_id="wf-failed",
        correlation_id="c-1",
        created_by="fs-1",
    )
    container.cases.update_job(t.tenant_id, job.job_id, status="FAILED", current_step="failed", progress_pct=100)

    idem_retry = str(uuid.uuid4())
    r_fail = client.post(f"/fdi-core/v1/jobs/{job.job_id}/retry", headers={**headers, "Idempotency-Key": idem_retry})
    assert r_fail.status_code == 500  # Transient error

    # Retrying with the EXACT SAME Idempotency-Key must succeed (202), NOT return 409 IN_PROGRESS!
    r_ok = client.post(f"/fdi-core/v1/jobs/{job.job_id}/retry", headers={**headers, "Idempotency-Key": idem_retry})
    assert r_ok.status_code == 202

    # Idempotent cancel_job
    idem_cancel = str(uuid.uuid4())
    r_c1 = client.post(f"/fdi-core/v1/jobs/{job.job_id}/cancel", headers={**headers, "Idempotency-Key": idem_cancel})
    assert r_c1.status_code == 200 and r_c1.json()["status"] == "CANCELLED"
    r_c2 = client.post(f"/fdi-core/v1/jobs/{job.job_id}/cancel", headers={**headers, "Idempotency-Key": idem_cancel})
    assert r_c2.status_code == 200 and r_c2.json()["status"] == "CANCELLED"


def test_postgres_repositories_rls_binding_and_full_crud_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline SQL/RLS verification of Postgres* repositories via deterministic fake psycopg cursor."""
    import psycopg

    from src.fdi_core.adapters.postgres_repos import (
        PostgresCaseRuntimeRepository,
        PostgresDmnModelRepository,
        PostgresIdempotencyStore,
        PostgresTenantRepository,
    )
    from src.fdi_core.adapters.presigned_storage import AwsS3PresignedStorageAdapter
    from src.fdi_core.config import Settings
    from src.fdi_core.ports.ai_ports import (
        CellBBox,
        ParsedDocumentAST,
        ParsedPage,
        ParsedTable,
        ParsedTableRow,
    )
    from src.fdi_core.ports.case_ports import (
        CaseChunkRecord,
        JobStepRecord,
        PeriodFinancialState,
    )
    from src.fdi_core.ports.memory_adapters import InMemoryStorageAdapter
    from src.fdi_core.runtime import build_live_container
    from src.fdi_core.workflows.worker_main import build_ingestion_activities

    tid = str(uuid.uuid4())
    cp_id = str(uuid.uuid4())
    case_id = str(uuid.uuid4())
    doc_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    dmn_id = str(uuid.uuid4())
    period_id = str(uuid.uuid4())
    table_id = str(uuid.uuid4())

    executed_sql: list[tuple[str, Any]] = []
    rls_tenant_bindings: list[str] = []
    queue_one: list[Any] = []
    queue_all: list[list[Any]] = []
    raise_next: list[Exception] = []

    class _FakeCursor:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, sql: str, params: Any = None) -> None:
            executed_sql.append((sql.strip(), params))
            if "set_config('app.tenant_id'" in sql and params:
                rls_tenant_bindings.append(str(params[0]))
            if raise_next:
                raise raise_next.pop(0)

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

    # 1. PostgresTenantRepository
    trepo = PostgresTenantRepository(
        app_dsn="postgresql://app@db/fdi",
        onboarding_dsn="postgresql://onb@db/fdi",
        storage_port=InMemoryStorageAdapter(),
    )
    tenant_row = {
        "id": tid,
        "tenant_slug": "degroot",
        "keycloak_realm": "degroot",
        "temporal_namespace": "fdi-degroot",
        "status": "ONBOARDING",
        "data_residency_mode": "SYNTHETIC_MVP",
        "portfolio_walls_enabled": True,
        "sod_enforced": True,
        "default_language": "nl",
        "supported_languages": ["nl", "en"],
    }
    queue_one.append(tenant_row)
    assert trepo.resolve_by_slug("degroot") is not None

    queue_all.append([{**tenant_row, "status": "ACTIVE"}])
    assert len(trepo.list_active_tenants()) == 1

    queue_one.append(tenant_row)
    created_t = trepo.create_tenant({"tenant_slug": "degroot", "legal_name": "De Groot", "country_code": "NL"})
    assert created_t.tenant_slug == "degroot"

    raise_next.append(psycopg.errors.UniqueViolation("dup"))
    with pytest.raises(FdiProblemError) as e_dup:
        trepo.create_tenant({"tenant_slug": "degroot", "legal_name": "De Groot", "country_code": "NL"})
    assert e_dup.value.status == 409

    queue_one.append({**tenant_row, "status": "ACTIVE"})
    assert trepo.update_tenant_status(tid, "ACTIVE").status == "ACTIVE"
    queue_one.append(None)
    with pytest.raises(FdiProblemError) as e_404:
        trepo.update_tenant_status(tid, "ACTIVE")
    assert e_404.value.status == 404

    queue_one.append({"idp_config_id": str(uuid.uuid4())})
    assert "idp_config_id" in trepo.save_idp_config(
        tid, {"idp_protocol": "OIDC", "idp_issuer_url": "https://a", "client_id": "c", "client_secret_ref": "r"}
    )
    queue_one.append({"storage_config_id": str(uuid.uuid4())})
    assert "storage_config_id" in trepo.save_storage_config(
        tid,
        {
            "provision_mode": "CONNECT_EXISTING",
            "provider": "AWS_S3",
            "repository_name": "bkt",
            "region": "eu-central-1",
            "base_prefix": "p/",
            "credential_ref": "r",
        },
    )
    queue_one.append({"storage_config_id": "s1", "repository_name": "bkt"})
    assert trepo.get_storage_config(tid) is not None
    queue_one.append({"config_id": "a1"})
    assert trepo.save_ai_endpoint(
        tid, "LLM", {"provider_type": "MODAL_HTTPS", "endpoint_url": "https://x", "model_id": "m", "api_key_ref": "k"}
    )["config_id"] == "a1"
    queue_all.append([{"endpoint_role": "LLM"}])
    assert len(trepo.list_ai_endpoints(tid)) == 1

    # save_defaults (fallback seed + baseline template)
    queue_one.extend([{"cnt": 0}, {"cnt": 93}, None])
    d_res = trepo.save_defaults(tid, {"primary_gaap": "IFRS", "default_currency": "EUR", "fiscal_year_convention": "CALENDAR"})
    assert d_res["seeded_fields"] == 93

    # activate_tenant (all 4 live probes pass!)
    queue_one.extend([
        {"storage_config_id": "s1", "repository_name": "bkt"},  # get_storage_config
        {"cnt": 1},  # active neutral dmn count
        {"cnt": 0},  # decoy RLS storage
        {"cnt": 0},  # decoy RLS ai
        {"chain_seq": 1, "prev_hash": f"GENESIS:{tid}", "entry_hash": "a" * 64},  # WORM audit insert
        {**tenant_row, "status": "ACTIVE"},  # update_tenant_status
    ])
    queue_all.append([{"endpoint_role": r} for r in ("PARSER", "LLM", "VLM", "EMBEDDING")])
    act_res = trepo.activate_tenant(tid)
    assert act_res["status"] == "ACTIVE" and act_res["checks"]["worm_audit"] == "PASS"

    # 2. PostgresIdempotencyStore (UUID tenant path)
    idem = PostgresIdempotencyStore(app_dsn="postgresql://app@db/fdi")
    ik = str(uuid.uuid4())
    queue_one.append({"state": "IN_PROGRESS"})
    assert idem.acquire(tenant_id=tid, principal="u1", endpoint="POST:/x", key=ik, request_hash="h1")[0] == "ACQUIRED"
    idem.complete(tenant_id=tid, principal="u1", endpoint="POST:/x", key=ik, status_code=201, body={"ok": 1})
    idem.complete(tenant_id=tid, principal="u1", endpoint="POST:/x", key=ik, status_code=500, body={})
    queue_one.extend([None, {"request_hash": "h1", "state": "COMPLETED", "response_status": 201, "response_body": {"ok": 1}}])
    assert idem.acquire(tenant_id=tid, principal="u1", endpoint="POST:/x", key=ik, request_hash="h1") == ("REPLAY", 201, {"ok": 1})
    queue_one.extend([None, {"request_hash": "diff", "state": "COMPLETED", "response_status": 201, "response_body": {}}])
    with pytest.raises(FdiProblemError) as e_mis:
        idem.acquire(tenant_id=tid, principal="u1", endpoint="POST:/x", key=ik, request_hash="h1")
    assert e_mis.value.error_code == "IDEMPOTENCY_PAYLOAD_MISMATCH"
    queue_one.extend([None, {"request_hash": "h1", "state": "IN_PROGRESS", "response_status": None, "response_body": None}])
    with pytest.raises(FdiProblemError) as e_inp:
        idem.acquire(tenant_id=tid, principal="u1", endpoint="POST:/x", key=ik, request_hash="h1")
    assert e_inp.value.error_code == "IDEMPOTENCY_IN_PROGRESS"

    # 3. PostgresDmnModelRepository
    drepo = PostgresDmnModelRepository(app_dsn="postgresql://app@db/fdi")
    dmn_row = {
        "id": dmn_id,
        "tenant_id": tid,
        "model_key": "neutral-health-ifrs",
        "layer": "NEUTRAL_HEALTH",
        "version": 2,
        "dmn_xml": "<xml/>",
        "xml_sha256": "b" * 64,
        "status": "DRAFT",
        "row_version": 1,
    }
    queue_one.append(None)  # fallback platform baseline
    queue_all.append([dmn_row])
    assert len(drepo.list_models(tid)) == 2
    queue_one.append(dmn_row)
    assert drepo.get_model(tid, dmn_id) is not None
    assert drepo.get_model(tid, "not-a-uuid") is None
    queue_one.append({**dmn_row, "status": "ACTIVE"})
    assert drepo.get_active_neutral_baseline(tid).model_id == dmn_id
    queue_one.extend([{"max_ver": 1}, dmn_row])
    assert drepo.create_draft(tid, model_key="neutral-health-ifrs", layer="NEUTRAL_HEALTH", dmn_xml="<x/>", xml_sha256="b" * 64, created_by_actor_id="u1").version == 2
    queue_one.append({**dmn_row, "row_version": 2})
    assert drepo.save_dry_run_report(tid, dmn_id, {"ok": True}).row_version == 2

    # 4. PostgresCaseRuntimeRepository (full CRUD + durable AST + periods + chunks/search)
    crepo = PostgresCaseRuntimeRepository(app_dsn="postgresql://app@db/fdi")
    cp_row = {"id": cp_id, "tenant_id": tid, "legal_name": "De Groot", "country_code": "NL", "portfolio_id": "CORP-NL"}
    case_row = {
        "id": case_id,
        "tenant_id": tid,
        "counterparty_id": cp_id,
        "portfolio_id": "CORP-NL",
        "status": "OPEN",
        "requested_periods": ["FY2025"],
        "row_version": 1,
        "created_by_actor_id": "fs-1",
    }
    doc_row = {
        "id": doc_id,
        "tenant_id": tid,
        "case_id": case_id,
        "counterparty_id": cp_id,
        "portfolio_id": "CORP-NL",
        "original_file_name": "a.pdf",
        "storage_object_key": "k",
        "size_bytes": 100,
        "sha256": "c" * 64,
        "mime_type": "application/pdf",
        "upload_status": "PENDING_UPLOAD",
        "integrity_status": "CLEAN",
    }
    job_row = {
        "id": job_id,
        "tenant_id": tid,
        "job_type": "CASE_DOCUMENT",
        "case_id": case_id,
        "document_id": doc_id,
        "temporal_workflow_id": "wf-1",
        "correlation_id": "c-1",
        "status": "QUEUED",
        "current_step": "queued",
        "progress_pct": 0,
    }
    queue_one.append(cp_row)
    cp_rec = crepo.create_counterparty(tid, {"legal_name": "De Groot", "country_code": "NL", "portfolio_id": "CORP-NL"})
    queue_all.append([cp_row])
    assert len(crepo.list_counterparties(tid, frozenset({"CORP-NL"}))) == 1
    assert crepo.list_counterparties(tid, frozenset()) == []
    queue_one.append(cp_row)
    assert crepo.get_counterparty(tid, cp_id) is not None
    queue_one.extend([cp_row, case_row])
    case_rec = crepo.create_case(tid, {"counterparty_id": cp_id, "requested_periods": ["FY2025"]}, created_by="fs-1")
    queue_all.append([case_row])
    assert len(crepo.list_cases(tid, None, external_case_ref="BP-1")) == 1
    queue_one.append(case_row)
    assert crepo.get_case(tid, case_id) is not None

    # Document intent create + FAILED reuse + non-failed duplicate 409
    queue_one.extend([None, None, doc_row])
    d_rec, reused = crepo.create_or_reuse_document_intent(
        tid, tenant_slug="degroot", case=case_rec, original_file_name="a.pdf", size_bytes=100, sha256="c" * 64, mime_type="application/pdf", doc_category="CAT1_STATUTORY_ACCOUNTS", scenario="ACTUAL"
    )
    assert not reused and d_rec.document_id == doc_id
    queue_one.extend([{**doc_row, "upload_status": "FAILED"}, doc_row])
    _, reused2 = crepo.create_or_reuse_document_intent(
        tid, tenant_slug="degroot", case=case_rec, original_file_name="a.pdf", size_bytes=100, sha256="c" * 64, mime_type="application/pdf", doc_category="CAT1_STATUTORY_ACCOUNTS", scenario="ACTUAL"
    )
    assert reused2 is True
    queue_one.append({**doc_row, "upload_status": "UPLOADED"})
    with pytest.raises(FdiProblemError) as e_sha:
        crepo.create_or_reuse_document_intent(
            tid, tenant_slug="degroot", case=case_rec, original_file_name="a.pdf", size_bytes=100, sha256="c" * 64, mime_type="application/pdf", doc_category="CAT1_STATUTORY_ACCOUNTS", scenario="ACTUAL"
        )
    assert e_sha.value.error_code == "DOCUMENT_DUPLICATE_SHA"

    queue_one.append(doc_row)
    assert crepo.get_document(tid, case_id, doc_id) is not None
    queue_all.append([doc_row])
    assert len(crepo.list_documents(tid, case_id)) == 1
    queue_one.append({**doc_row, "upload_status": "UPLOADED"})
    assert crepo.update_document_status(tid, doc_id, upload_status="UPLOADED").upload_status == "UPLOADED"

    # Jobs + steps
    queue_one.append(job_row)
    assert crepo.create_job(tid, job_type="CASE_DOCUMENT", case_id=case_id, document_id=doc_id, temporal_workflow_id="wf-1", correlation_id="c-1", created_by="fs-1").job_id == job_id
    queue_one.append(job_row)
    queue_all.append([{"step_seq": 1, "step_name": "parse", "status": "COMPLETED", "duration_ms": 10, "metadata": {}}])
    assert len((crepo.get_job(tid, job_id) or job_row).steps) == 1  # type: ignore[union-attr]
    queue_all.extend([[job_row], []])
    assert len(crepo.list_jobs(tid, case_id=case_id)) == 1
    queue_one.append({**job_row, "status": "PARSING"})
    queue_all.append([])
    assert crepo.update_job(tid, job_id, status="PARSING", current_step="p", progress_pct=20, append_step=JobStepRecord(1, "parse", "COMPLETED")).status == "PARSING"

    # Durable AST staging (P0-2)
    ast = ParsedDocumentAST(
        page_count=1,
        language="nl",
        integrity_status="CLEAN",
        pages=(ParsedPage(page_no=1, page_type="INCOME_STATEMENT", text="Revenue 100"),),
        tables=(
            ParsedTable(
                table_ref="t1",
                statement_type="INCOME_STATEMENT",
                pages=(1,),
                currency="EUR",
                scale="1",
                periods=("2025",),
                rows=(ParsedTableRow("r1", "Revenue", {"2025": "100"}, CellBBox(1, 0, 0, 10, 10)),),
            ),
        ),
    )
    queue_one.append({"table_id": table_id})
    crepo.save_parsed_ast(tid, case_id, doc_id, ast)
    queue_all.extend([
        [{"table_id": table_id, "table_ref": "t1", "statement_type": "INCOME_STATEMENT", "pages": [1], "scale": 1, "currency": "EUR", "periods": ["2025"], "raw_json": {"scale_str": "1"}}],
        [{"table_row_id": str(uuid.uuid4()), "row_ref": "r1", "label_orig": "Revenue", "is_subtotal": False, "values": {"2025": "100"}, "bbox": {"page_no": 1, "x0": 0, "y0": 0, "x1": 10, "y1": 10}, "injection_flags": []}],
    ])
    assert len(crepo.get_parsed_tables(tid, doc_id)) == 1
    queue_all.append([{"chunk_id": str(uuid.uuid4()), "case_id": case_id, "document_id": doc_id, "page_no": 1, "chunk_index": 0, "body": "Revenue 100"}])
    assert len(crepo.get_pending_case_chunks(tid, doc_id)) == 1
    queue_one.append({"table_id": table_id})
    crepo.record_mapping_run(tid, doc_id, prompt_sha256="a" * 64, model_id="m", input_hash="h", validated_output={"mappings": []})
    queue_one.append({"period_id": period_id})
    crepo.save_extracted_periods(tid, case_id, doc_id, {"2025": {"currency": "EUR", "scale": "1", "extracted_fields": {"revenue": "100"}, "field_bboxes": {}}})
    queue_all.extend([
        [{"period_id": period_id, "period_label": "2025", "scenario": "ACTUAL", "currency": "EUR"}],
        [{"field_id": "revenue", "value": Decimal(100), "bbox": None, "method": "scale:1"}],
    ])
    assert "2025" in crepo.get_extracted_periods(tid, case_id)

    # Financials & chunks/search
    pstate = PeriodFinancialState(
        period_label="2025",
        scenario="ACTUAL",
        currency="EUR",
        scale="1",
        extracted_fields={"revenue": "100", "periodDays": "365"},
        field_bboxes={"revenue": {"page_no": 1, "x0": 0, "y0": 0, "x1": 10, "y1": 10}},
        derived_fields={"grossDebt": "50"},
        ratios={"DSCR": {"value": "3.0321", "status": "OK"}},
        validation_report={"checks": [{"check_id": "C-01", "severity": "TIER1_BLOCKER", "status": "PASSED"}], "tier1_blockers": []},
        dmn_model_name="neutral-health-ifrs",
        dmn_xml_sha256="d" * 64,
        narrative_brief="Factual summary.",
    )
    queue_one.extend([{"id": dmn_id}, {"period_id": period_id}])
    crepo.save_period_financials(tid, case_id, [pstate])
    queue_all.extend([
        [{"period_id": period_id, "period_label": "2025", "scenario": "ACTUAL", "currency": "EUR"}],
        [{"financial_state_id": str(uuid.uuid4()), "field_id": "revenue", "value": 100, "unit": "EUR", "status": "POPULATED", "field_type": "EXTRACTED", "provenance_type": "DOCUMENT", "bbox": {"page_no": 1}, "method": "scale:1", "narrative": "Factual summary."}],
        [{"ratio_id": "DSCR", "value": 3.0321, "status": "OK", "dmn_xml_sha256": "d" * 64, "input_trace": {"raw_ratio": {"value": "3.0321", "status": "OK"}, "dmn_model_name": "neutral-health-ifrs", "scale": "1"}, "narrative": "Factual summary."}],
        [{"validation_result_id": str(uuid.uuid4()), "details": {"raw_check": {"check_id": "C-01", "status": "PASSED"}, "report_meta": {"tier1_blockers": []}}}],
    ])
    got_fin = crepo.get_case_financials(tid, case_id)
    assert len(got_fin) == 1 and got_fin[0].ratios["DSCR"]["value"] == "3.0321"

    crepo.save_case_chunks(tid, case_id, [CaseChunkRecord(str(uuid.uuid4()), tid, case_id, doc_id, 1, 0, "Revenue 100", (0.1, 0.2))])
    queue_all.append([{"chunk_id": str(uuid.uuid4()), "document_id": doc_id, "page_no": 1, "chunk_index": 0, "vector_score": 0.9, "fts_score": 0.5, "snippet": "Revenue 100"}])
    hits = crepo.search_case_chunks(tid, case_id, query_text="revenue", query_embedding=(0.1, 0.2), top_k=5)
    assert len(hits) == 1 and hits[0]["score"] > 0.7
    assert tid in rls_tenant_bindings

    # 5. AwsS3PresignedStorageAdapter + build_live_container + build_ingestion_activities
    class _FakeS3Client:
        def generate_presigned_post(self, **kw: Any) -> dict[str, Any]:
            return {"url": f"https://{kw['Bucket']}.s3.amazonaws.com", "fields": {"key": kw["Key"]}}

        def head_object(self, **kw: Any) -> dict[str, Any]:
            return {"ContentLength": 12, "ContentType": "application/pdf"}

        def get_object(self, **kw: Any) -> dict[str, Any]:
            class _Body:
                def read(self) -> bytes:
                    return b"%PDF-1.4 ok!"

            return {"Body": _Body()}

        def generate_presigned_url(self, _op: str, *, Params: dict[str, Any], ExpiresIn: int) -> str:
            return f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?exp={ExpiresIn}"

    s3a = AwsS3PresignedStorageAdapter(s3_client=_FakeS3Client())
    pol = s3a.create_presigned_post(bucket="bkt", object_key="k.pdf", content_type="application/pdf", max_bytes=1024, sha256_hex="a" * 64)
    assert pol.bucket == "bkt"
    meta = s3a.inspect_uploaded_object(bucket="bkt", object_key="k.pdf")
    assert meta.exists and meta.size_bytes == 12
    assert "exp=300" in s3a.create_presigned_viewer_url(bucket="bkt", object_key="k.pdf")

    with pytest.raises(RuntimeError):
        build_live_container(Settings(database_app_url="", database_onboarding_url=""))
    live_c = build_live_container(Settings(database_app_url="postgresql://a@h/d", database_onboarding_url="postgresql://o@h/d"))
    acts = build_ingestion_activities(live_c)
    assert acts.case_repo is live_c.cases
    assert cp_rec.counterparty_id == cp_id

