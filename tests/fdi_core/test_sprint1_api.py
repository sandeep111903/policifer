"""Sprint 1 automated pytest suite covering /fdi-platform/v1, /fdi-core/v1 Onboarding,
subdomain realm pinning, RFC 9457, SSRF/license/residency guards, SoD, and idempotency."""

from __future__ import annotations

import time
import uuid

import pytest
from fastapi.testclient import TestClient

from src.fdi_core.errors import FdiProblemError
from src.fdi_core.main import AppContainer, create_app
from src.fdi_core.ports.interfaces import ActorPrincipal
from src.fdi_core.ports.memory_adapters import (
    InMemoryIdempotencyStore,
    InMemoryIdentityProviderAdapter,
    InMemorySecretStore,
    InMemoryStorageAdapter,
    InMemoryTenantRepository,
    InMemoryWorkflowAdapter,
)
from src.fdi_core.security.auth import (
    evaluate_policy_local,
    expected_issuer_for_realm,
    extract_tenant_slug_from_host,
    validate_jwt_claims,
)


def _make_app(current_actor: list[ActorPrincipal]):
    container = AppContainer(
        tenants=InMemoryTenantRepository(),
        secrets=InMemorySecretStore(),
        storage=InMemoryStorageAdapter(),
        idp=InMemoryIdentityProviderAdapter(),
        workflow=InMemoryWorkflowAdapter(),
        idempotency=InMemoryIdempotencyStore(),
        actor_resolver=lambda _req: current_actor[0],
    )
    return create_app(container), container


def test_health_and_correlation_id_header():
    actor = [ActorPrincipal(sub="u-1", tenant_slug=None, roles=frozenset())]
    app, _ = _make_app(actor)
    client = TestClient(app)

    r = client.get("/fdi-core/v1/health/live", headers={"X-Correlation-ID": "corr-123"})
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert r.headers["X-Correlation-ID"] == "corr-123"


def test_subdomain_extraction_and_jwt_pinning():
    assert extract_tenant_slug_from_host("acme-nl.api.localhost:8443") == "acme-nl"
    assert extract_tenant_slug_from_host("evil.sub.api.localhost") is None

    now = int(time.time())
    valid_claims = {
        "sub": "user-1",
        "iss": expected_issuer_for_realm("acme-nl"),
        "aud": "fdi-core",
        "azp": "fdi-studio-bff",
        "exp": now + 240,
        "auth_time": now - 30,
        "acr": "mfa",
        "tenant_slug": "acme-nl",
        "roles": ["ADMIN"],
    }
    principal = validate_jwt_claims(
        claims=valid_claims, algorithm="RS256", expected_realm="acme-nl", expected_tenant_slug="acme-nl"
    )
    assert principal.sub == "user-1"

    # HS256 / alg confusion rejected
    with pytest.raises(FdiProblemError) as exc:
        validate_jwt_claims(claims=valid_claims, algorithm="HS256", expected_realm="acme-nl", expected_tenant_slug="acme-nl")
    assert exc.value.error_code == "INVALID_TOKEN_ALGORITHM"

    # Cross-tenant issuer mismatch rejected
    with pytest.raises(FdiProblemError) as exc2:
        validate_jwt_claims(claims=valid_claims, algorithm="RS256", expected_realm="bank-b", expected_tenant_slug="bank-b")
    assert exc2.value.error_code == "TOKEN_ISSUER_MISMATCH"


def test_full_platform_create_and_6tab_onboarding_flow():
    platform_op = ActorPrincipal(
        sub="op-1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="mfa", auth_age_seconds=30
    )
    actor = [platform_op]
    app, container = _make_app(actor)
    client = TestClient(app)

    # 1. Step-up MFA enforced on /fdi-platform/v1/tenants
    actor[0] = ActorPrincipal(sub="op-1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="pwd", auth_age_seconds=10)
    r_mfa = client.post(
        "/fdi-platform/v1/tenants",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"tenant_slug": "rab-nl", "legal_name": "Bank NL", "country_code": "NL", "first_admin_email": "a@bank.nl"},
    )
    assert r_mfa.status_code == 401
    assert r_mfa.headers["content-type"].startswith("application/problem+json")
    assert r_mfa.json()["error_code"] == "INSUFFICIENT_USER_AUTHENTICATION"

    # 2. Create tenant cleanly + verify scoped Idempotency replay & 409 mismatch
    actor[0] = platform_op
    idem_key = str(uuid.uuid4())
    payload = {
        "tenant_slug": "rab-nl",
        "legal_name": "Bank NL",
        "country_code": "NL",
        "default_language": "nl",
        "supported_languages": ["nl", "en"],
        "data_residency_mode": "SYNTHETIC_MVP",
        "first_admin_email": "admin@bank.nl",
    }
    r1 = client.post("/fdi-platform/v1/tenants", headers={"Idempotency-Key": idem_key}, json=payload)
    assert r1.status_code == 201
    tenant_id = r1.json()["tenant_id"]

    # Replay with identical payload returns exact same tenant_id
    r_replay = client.post("/fdi-platform/v1/tenants", headers={"Idempotency-Key": idem_key}, json=payload)
    assert r_replay.status_code == 201
    assert r_replay.json()["tenant_id"] == tenant_id

    # Reusing same Idempotency-Key with different payload returns 409 Conflict
    r_conflict = client.post(
        "/fdi-platform/v1/tenants",
        headers={"Idempotency-Key": idem_key},
        json={**payload, "legal_name": "Different Bank"},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"

    # Switch to tenant ADMIN on host rab-nl.api.localhost
    actor[0] = ActorPrincipal(sub="adm-1", tenant_slug="rab-nl", roles=frozenset({"ADMIN"}), acr="mfa", auth_age_seconds=20)
    h = {"Host": "rab-nl.api.localhost"}

    # 3. Activation blocked before mandatory tabs completed
    r_early = client.post("/fdi-core/v1/admin/onboarding/activate", headers={**h, "Idempotency-Key": str(uuid.uuid4())})
    assert r_early.status_code == 422
    assert r_early.json()["error_code"] == "ONBOARDING_INCOMPLETE"

    # 4. Tab 1 IdP (blocks SSRF loopback URL, accepts valid HTTPS)
    r_ssrf = client.put(
        "/fdi-core/v1/admin/onboarding/idp",
        headers=h,
        json={"idp_protocol": "OIDC", "idp_issuer_url": "https://169.254.169.254/latest", "client_id": "c1", "client_secret": "supersecret123"},
    )
    assert r_ssrf.status_code == 422
    assert r_ssrf.json()["error_code"] == "EGRESS_POLICY_VIOLATION"

    r_idp = client.put(
        "/fdi-core/v1/admin/onboarding/idp",
        headers=h,
        json={"idp_protocol": "OIDC", "idp_issuer_url": "https://sso.bank.nl/realms/main", "client_id": "c1", "client_secret": "supersecret123"},
    )
    assert r_idp.status_code == 200
    assert f"/fdi/mvp1/tenants/{tenant_id}/idp/client_secret" in container.secrets.vault

    # 5. Tab 2 Storage
    r_st = client.put(
        "/fdi-core/v1/admin/onboarding/storage",
        headers=h,
        json={
            "provision_mode": "CONNECT_EXISTING",
            "provider": "AWS_S3",
            "repository_name": "fdi-mvp1-documents",
            "region": "eu-central-1",
            "base_prefix": "rab-nl/",
            "credential_secret": "iam-role-token-xyz",
        },
    )
    assert r_st.status_code == 200

    # 6. Tab 3 AI Endpoints: block CC-BY-NC Jina v3 & non-Apache Qwen2.5-VL-72B; accept all 4 commercial models
    r_bad_emb = client.put(
        "/fdi-core/v1/admin/onboarding/ai-endpoints/EMBEDDING",
        headers=h,
        json={"provider_type": "MODAL_HTTPS", "endpoint_url": "https://fdi.modal.run/emb", "model_id": "jinaai/jina-embeddings-v3", "api_key": "bearer-strong-key"},
    )
    assert r_bad_emb.status_code == 422
    assert r_bad_emb.json()["error_code"] == "MODEL_LICENSE_PROHIBITED"

    r_bad_vlm = client.put(
        "/fdi-core/v1/admin/onboarding/ai-endpoints/VLM",
        headers=h,
        json={"provider_type": "MODAL_HTTPS", "endpoint_url": "https://fdi.modal.run/vlm", "model_id": "Qwen/Qwen2.5-VL-72B-Instruct", "api_key": "bearer-strong-key"},
    )
    assert r_bad_vlm.status_code == 422
    assert r_bad_vlm.json()["error_code"] == "MODEL_LICENSE_PROHIBITED"

    for role, model in [
        ("PARSER", "docling-rapidocr"),
        ("LLM", "Mistral-Small-3.2-24B-Instruct"),
        ("VLM", "Qwen/Qwen2.5-VL-7B-Instruct"),
        ("EMBEDDING", "BAAI/bge-m3"),
    ]:
        r_ai = client.put(
            f"/fdi-core/v1/admin/onboarding/ai-endpoints/{role}",
            headers=h,
            json={"provider_type": "MODAL_HTTPS", "endpoint_url": f"https://fdi.modal.run/{role.lower()}", "model_id": model, "api_key": "bearer-strong-key"},
        )
        assert r_ai.status_code == 200

    # 7. Tab 4 Defaults
    r_def = client.put(
        "/fdi-core/v1/admin/onboarding/defaults",
        headers=h,
        json={"primary_gaap": "DUTCH_GAAP", "default_currency": "EUR", "fiscal_year_convention": "CALENDAR"},
    )
    assert r_def.status_code == 200
    assert r_def.json()["seeded_fields"] == 53

    # 8. Tab 6 Activate Tenant -> ACTIVE
    r_act = client.post("/fdi-core/v1/admin/onboarding/activate", headers={**h, "Idempotency-Key": str(uuid.uuid4())})
    assert r_act.status_code == 200
    assert r_act.json()["status"] == "ACTIVE"


def test_eu_vpc_residency_blocks_public_modal_endpoint(monkeypatch):
    from src.fdi_core.config import settings

    # Simulate Sprint 7 encryption enabled so this Sprint 1 test exercises Tab 3 EU_VPC AI egress checks
    monkeypatch.setattr(settings, "worm_envelope_encryption_enabled", True)
    op = ActorPrincipal(sub="op-1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="mfa", auth_age_seconds=10)
    actor = [op]
    app, _ = _make_app(actor)
    client = TestClient(app)
    r = client.post(
        "/fdi-platform/v1/tenants",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={
            "tenant_slug": "tier1-de",
            "legal_name": "Tier1 Bank AG",
            "country_code": "DE",
            "data_residency_mode": "EU_VPC_ONLY",
            "first_admin_email": "adm@tier1.de",
        },
    )
    assert r.status_code == 201
    actor[0] = ActorPrincipal(sub="adm-de", tenant_slug="tier1-de", roles=frozenset({"ADMIN"}), acr="mfa", auth_age_seconds=10)
    r_blocked = client.put(
        "/fdi-core/v1/admin/onboarding/ai-endpoints/LLM",
        headers={"Host": "tier1-de.api.localhost"},
        json={"provider_type": "MODAL_HTTPS", "endpoint_url": "https://my-app.modal.run/v1", "model_id": "Mistral-Small-3.2-24B-Instruct", "api_key": "bearer-strong-key"},
    )
    assert r_blocked.status_code == 422
    assert r_blocked.json()["error_code"] == "EGRESS_POLICY_VIOLATION"


def test_sod_mutual_exclusivity_and_idempotency_never_caches_5xx():
    # Mutually exclusive ADMIN + CREDIT_RISK_OFFICER blocked
    dual = ActorPrincipal(sub="u-dual", tenant_slug="acme", roles=frozenset({"ADMIN", "CREDIT_RISK_OFFICER"}), acr="mfa", auth_age_seconds=10)
    assert not evaluate_policy_local(plane="tenant", action="approval:decide", actor=dual, resource_tenant_slug="acme", request_type="DMN_NEUTRAL_EDIT", maker_actor_id="other")

    # Peer FS approves override in same portfolio; cannot self-approve
    fs_peer = ActorPrincipal(sub="fs-2", tenant_slug="acme", roles=frozenset({"FINANCIAL_SPECIALIST"}), allowed_portfolios=frozenset({"sme"}), acr="mfa", auth_age_seconds=10)
    assert evaluate_policy_local(plane="tenant", action="approval:decide", actor=fs_peer, resource_tenant_slug="acme", resource_portfolio_id="sme", request_type="MATERIAL_OVERRIDE", maker_actor_id="fs-1")
    assert not evaluate_policy_local(plane="tenant", action="approval:decide", actor=fs_peer, resource_tenant_slug="acme", resource_portfolio_id="sme", request_type="MATERIAL_OVERRIDE", maker_actor_id="fs-2")

    # Idempotency store never caches 5xx
    store = InMemoryIdempotencyStore()
    assert store.acquire(tenant_id="t1", principal="u1", endpoint="POST:/x", key="k1", request_hash="h1")[0] == "ACQUIRED"
    store.complete(tenant_id="t1", principal="u1", endpoint="POST:/x", key="k1", status_code=503, body={"error": "warming"})
    assert store.acquire(tenant_id="t1", principal="u1", endpoint="POST:/x", key="k1", request_hash="h1")[0] == "ACQUIRED"
