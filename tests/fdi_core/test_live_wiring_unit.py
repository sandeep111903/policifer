"""Unit tests for Pre-Sprint-4 Live Runtime Wiring:
- Cryptographic RS256 JWKS verification (valid, alg=HS256, forged signature, wrong tenant, unknown kid, suspended tenant)
- HTTP OPA Policy Decision Point adapter (allow, deny -> uniform 404, fail-closed 503, X-Correlation-ID propagation)
- AWS SSM SecureString & S3 probe adapters + Keycloak realm provisioner
- PostgreSQL status/date/pgvector helpers & platform-plane idempotency routing
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from src.fdi_core.adapters.live_infra_adapters import (
    AwsS3StorageProbeAdapter,
    AwsSsmSecretStoreAdapter,
    KeycloakAdminRealmAdapter,
)
from src.fdi_core.adapters.postgres_repos import (
    PostgresIdempotencyStore,
    derive_period_dates,
    format_pgvector_literal,
    map_dmn_ratio_status_to_db,
)
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.main import create_app
from src.fdi_core.ports.memory_adapters import InMemoryTenantRepository
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.security.live_auth import HttpOpaAuthorizer, KeycloakJwksActorResolver


def _generate_rsa_jwk(kid: str) -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_json = jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key())
    jwk_dict = json.loads(jwk_json)
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"
    return priv, jwk_dict


def _mint_rs256_jwt(
    priv_key: rsa.RSAPrivateKey,
    *,
    kid: str,
    realm: str,
    sub: str = "user-123",
    tenant_slug: str | None = "degroot",
    roles: list[str] | None = None,
    portfolios: list[str] | None = None,
    acr: str = "mfa",
    aud: str = "fdi-core",
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": sub,
        "iss": f"http://keycloak:8080/realms/{realm}",
        "aud": aud,
        "azp": "fdi-portal",
        "iat": now,
        "auth_time": now - 10,
        "exp": now + 600,
        "acr": acr,
        "realm_access": {"roles": roles or ["FINANCIAL_SPECIALIST"]},
        "allowed_portfolios": portfolios or ["CORP-NL"],
    }
    if tenant_slug is not None:
        claims["tenant_slug"] = tenant_slug
    return jwt.encode(claims, priv_key, algorithm="RS256", headers={"kid": kid})


def test_keycloak_jwks_rs256_verification_and_security_rejections() -> None:
    priv_good, jwk_good = _generate_rsa_jwk("kid-good-1")
    priv_attacker, _ = _generate_rsa_jwk("kid-good-1")

    tenant_repo = InMemoryTenantRepository()
    ctx = tenant_repo.create_tenant({
        "tenant_slug": "degroot",
        "legal_name": "De Groot Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })
    tenant_repo.create_tenant({
        "tenant_slug": "otherbank",
        "legal_name": "Other Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })

    jwks_calls: list[str] = []

    def _jwks_handler(req: httpx.Request) -> httpx.Response:
        jwks_calls.append(str(req.url))
        if req.url.path in {
            "/realms/degroot/protocol/openid-connect/certs",
            "/realms/otherbank/protocol/openid-connect/certs",
            "/realms/platform/protocol/openid-connect/certs",
        }:
            return httpx.Response(200, json={"keys": [jwk_good]})
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(_jwks_handler))
    resolver = KeycloakJwksActorResolver(
        tenant_repo=tenant_repo,
        keycloak_base_url="http://keycloak:8080",
        http_client=mock_http,
        min_refresh_interval_s=0.0,
    )

    container = build_memory_container()
    container.tenants = tenant_repo
    container.actor_resolver = resolver
    client = TestClient(create_app(container))

    # 1. Valid RS256 token with realm_access.roles -> 200 OK
    tok = _mint_rs256_jwt(priv_good, kid="kid-good-1", realm="degroot", tenant_slug="degroot")
    r_ok = client.get(
        "/fdi-core/v1/me",
        headers={"Host": "degroot.api.localhost", "Authorization": f"Bearer {tok}"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["tenant_slug"] == "degroot"
    assert r_ok.json()["roles"] == ["FINANCIAL_SPECIALIST"]
    assert len(jwks_calls) == 1  # Cached on subsequent requests

    # Second call uses cached JWKS key without hitting Keycloak again
    r_ok2 = client.get(
        "/fdi-core/v1/me",
        headers={"Host": "degroot.api.localhost", "Authorization": f"Bearer {tok}"},
    )
    assert r_ok2.status_code == 200
    assert len(jwks_calls) == 1

    # 2. HS256 algorithm confusion attack -> 401 INVALID_TOKEN_ALGORITHM
    hs_tok = jwt.encode({"sub": "attacker"}, "shared-secret-key-with-32-bytes!!", algorithm="HS256", headers={"kid": "kid-good-1"})
    r_hs = client.get(
        "/fdi-core/v1/me",
        headers={"Host": "degroot.api.localhost", "Authorization": f"Bearer {hs_tok}"},
    )
    assert r_hs.status_code == 401
    assert r_hs.json()["error_code"] == "INVALID_TOKEN_ALGORITHM"

    # 3. Forged RS256 signature with attacker RSA key claiming same kid -> 401 INVALID_TOKEN_SIGNATURE
    forged_tok = _mint_rs256_jwt(priv_attacker, kid="kid-good-1", realm="degroot", tenant_slug="degroot")
    r_forged = client.get(
        "/fdi-core/v1/me",
        headers={"Host": "degroot.api.localhost", "Authorization": f"Bearer {forged_tok}"},
    )
    assert r_forged.status_code == 401
    assert r_forged.json()["error_code"] == "INVALID_TOKEN_SIGNATURE"

    # 4. Cross-tenant replay (degroot token sent to otherbank.api.localhost) -> 401 TOKEN_ISSUER_MISMATCH
    r_cross = client.get(
        "/fdi-core/v1/me",
        headers={"Host": "otherbank.api.localhost", "Authorization": f"Bearer {tok}"},
    )
    assert r_cross.status_code == 401
    assert r_cross.json()["error_code"] == "TOKEN_ISSUER_MISMATCH"

    # 5. Unknown kid -> refreshes JWKS once, then 401 UNKNOWN_SIGNING_KEY
    unk_tok = _mint_rs256_jwt(priv_good, kid="kid-rotated-unknown", realm="degroot", tenant_slug="degroot")
    r_unk = client.get(
        "/fdi-core/v1/me",
        headers={"Host": "degroot.api.localhost", "Authorization": f"Bearer {unk_tok}"},
    )
    assert r_unk.status_code == 401
    assert r_unk.json()["error_code"] == "UNKNOWN_SIGNING_KEY"

    # 6. Suspended tenant -> 403 TENANT_SUSPENDED
    tenant_repo.update_tenant_status(ctx.tenant_id, "SUSPENDED")
    r_susp = client.get(
        "/fdi-core/v1/me",
        headers={"Host": "degroot.api.localhost", "Authorization": f"Bearer {tok}"},
    )
    assert r_susp.status_code == 403
    assert r_susp.json()["error_code"] == "TENANT_SUSPENDED"


def test_http_opa_authorizer_allow_deny_and_fail_closed() -> None:
    priv, jwk = _generate_rsa_jwk("kid-opa")
    tenant_repo = InMemoryTenantRepository()
    tenant_repo.create_tenant({
        "tenant_slug": "degroot",
        "legal_name": "De Groot Bank N.V.",
        "country_code": "NL",
        "data_residency_mode": "SYNTHETIC_MVP",
    })

    seen_opa_requests: list[tuple[str | None, dict[str, Any]]] = []
    opa_mode = {"state": "allow"}

    def _opa_handler(req: httpx.Request) -> httpx.Response:
        seen_opa_requests.append((req.headers.get("x-correlation-id"), json.loads(req.content.decode("utf-8"))))
        if opa_mode["state"] == "error":
            raise httpx.ConnectError("OPA unreachable")
        if opa_mode["state"] == "deny":
            return httpx.Response(200, json={"result": False})
        return httpx.Response(200, json={"result": True})

    jwks_http = httpx.Client(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"keys": [jwk]}))
    )
    opa_http = httpx.Client(transport=httpx.MockTransport(_opa_handler))

    container = build_memory_container()
    container.tenants = tenant_repo
    container.actor_resolver = KeycloakJwksActorResolver(tenant_repo=tenant_repo, http_client=jwks_http)
    container.policy_authorizer = HttpOpaAuthorizer(
        opa_url="http://opa:8181/v1/data/fdi/authz/allow",
        http_client=opa_http,
    )
    client = TestClient(create_app(container))
    tok = _mint_rs256_jwt(priv, kid="kid-opa", realm="degroot", tenant_slug="degroot")

    # 1. OPA allow + X-Correlation-ID propagation
    r1 = client.get(
        "/fdi-core/v1/counterparties",
        headers={
            "Host": "degroot.api.localhost",
            "Authorization": f"Bearer {tok}",
            "X-Correlation-ID": "corr-opa-test-001",
        },
    )
    assert r1.status_code == 200
    assert seen_opa_requests[-1][0] == "corr-opa-test-001"
    assert seen_opa_requests[-1][1]["input"]["action"] == "case:read"

    # 2. OPA policy/role deny on collection route -> 403 FORBIDDEN (Q6: 404 reserved for object-level/portfolio denies)
    opa_mode["state"] = "deny"
    r2 = client.get(
        "/fdi-core/v1/counterparties",
        headers={"Host": "degroot.api.localhost", "Authorization": f"Bearer {tok}"},
    )
    assert r2.status_code == 403
    assert r2.json()["error_code"] == "FORBIDDEN"

    # 3. OPA unreachable -> fail-closed 503 AUTHZ_ENGINE_UNAVAILABLE (never fail-open!)
    opa_mode["state"] = "error"
    r3 = client.get(
        "/fdi-core/v1/counterparties",
        headers={"Host": "degroot.api.localhost", "Authorization": f"Bearer {tok}"},
    )
    assert r3.status_code == 503
    assert r3.json()["error_code"] == "AUTHZ_ENGINE_UNAVAILABLE"


def test_live_infra_and_postgres_helpers() -> None:
    # 1. DMN ratio status -> Postgres CHECK constraint mapping
    assert map_dmn_ratio_status_to_db("OK") == "OK"
    assert map_dmn_ratio_status_to_db("MISSING_INPUTS") == "INSUFFICIENT_DATA"
    assert map_dmn_ratio_status_to_db("PARTIAL") == "INSUFFICIENT_DATA"
    assert map_dmn_ratio_status_to_db("DIVISION_BY_ZERO") == "DIV_BY_ZERO"
    assert map_dmn_ratio_status_to_db("NEGATIVE_NUMERATOR") == "OK"
    assert map_dmn_ratio_status_to_db("EXEMPT") == "EXEMPT"

    # 2. Period date derivation & pgvector formatting
    assert derive_period_dates("FY2025") == ("2025-01-01", "2025-12-31", 365)
    assert derive_period_dates("2024-06-30") == ("2024-01-01", "2024-06-30", 365)
    assert format_pgvector_literal((0.5, -0.25)) == "[0.50000000,-0.25000000]"

    # 3. Platform-plane idempotency routing (no UUID cast error for tenant_id='platform')
    idem = PostgresIdempotencyStore(app_dsn="postgresql://unused/unused")
    k = str(uuid.uuid4())
    st, _, _ = idem.acquire(tenant_id="platform", principal="op-1", endpoint="POST:/fdi-platform/v1/tenants", key=k, request_hash="h1")
    assert st == "ACQUIRED"
    idem.complete(tenant_id="platform", principal="op-1", endpoint="POST:/fdi-platform/v1/tenants", key=k, status_code=201, body={"ok": True})
    st2, code, body = idem.acquire(tenant_id="platform", principal="op-1", endpoint="POST:/fdi-platform/v1/tenants", key=k, request_hash="h1")
    assert (st2, code, body) == ("REPLAY", 201, {"ok": True})

    # 4. SSM secret store enforces /fdi/<env>/tenants/* prefix & caches SecureString
    stored_ssm: dict[str, str] = {}

    class _FakeSsm:
        def put_parameter(self, **kwargs: Any) -> None:
            stored_ssm[kwargs["Name"]] = kwargs["Value"]

        def get_parameter(self, *, Name: str, WithDecryption: bool) -> dict[str, Any]:
            assert WithDecryption is True
            return {"Parameter": {"Value": stored_ssm[Name]}}

    ssm = AwsSsmSecretStoreAdapter(ssm_client=_FakeSsm())
    with pytest.raises(FdiProblemError) as exc_info:
        ssm.put_secret("/fdi/mvp1/db/app_rw_password", "forbidden-overwrite")
    assert exc_info.value.error_code == "INVALID_SECRET_PATH"

    ref = ssm.put_secret("/fdi/mvp1/tenants/t-123/ai/llm_api_key", "super-secret-token")
    assert ssm.get_secret(ref) == "super-secret-token"

    # 5. S3 storage probe & Keycloak realm admin provisioner
    class _FakeS3:
        def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
            assert kwargs["Bucket"] == "fdi-mvp1-documents-933516006454"
            return {"KeyCount": 0}

    probe = AwsS3StorageProbeAdapter(s3_client=_FakeS3())
    assert probe.test_connection({"provider": "AWS_S3", "repository_name": "fdi-mvp1-documents-933516006454", "base_prefix": "degroot/"}) is True

    def _kc_admin(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "kc-admin-tok"})
        if req.url.path == "/admin/realms":
            return httpx.Response(201)
        return httpx.Response(404)

    kc = KeycloakAdminRealmAdapter(
        base_url="http://keycloak:8080",
        admin_user="kcadmin",
        admin_password="secret",
        http_client=httpx.Client(transport=httpx.MockTransport(_kc_admin)),
    )
    assert kc.provision_realm("degroot", "admin@degroot.nl") == {"realm": "degroot", "invite_sent_to": "admin@degroot.nl"}
