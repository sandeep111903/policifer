"""Live Keycloak JWKS RS256/ES256 JWT Verification and HTTP OPA Authorization Adapter."""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx
import jwt
from fastapi import Request

from src.fdi_core.config import settings
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.interfaces import ActorPrincipal, TenantRepositoryPort
from src.fdi_core.security.auth import (
    evaluate_policy_local,
    extract_tenant_slug_from_host,
    validate_jwt_claims,
)


class KeycloakJwksActorResolver:
    """Subdomain-first Keycloak JWKS cryptographic JWT verifier (`RS256`/`ES256` only).

    Security properties:
      - Never trusts unverified JWT `iss` or `tenant_slug` to select the JWKS URL.
      - Pins JWKS URL strictly to `{keycloak_internal_base_url}/realms/{resolved_realm}/protocol/openid-connect/certs`.
      - Enforces `alg in ("RS256", "ES256")` and non-empty `kid` before JWKS lookup.
      - Caches JWKS public keys per `(realm, kid)` with bounded TTL and anti-stampede refresh cooldown.
    """

    def __init__(
        self,
        *,
        tenant_repo: TenantRepositoryPort,
        keycloak_base_url: str | None = None,
        platform_realm: str | None = None,
        cache_ttl_s: int | None = None,
        min_refresh_interval_s: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.tenant_repo = tenant_repo
        self.keycloak_base_url = (keycloak_base_url or settings.keycloak_internal_base_url).rstrip("/")
        self.platform_realm = platform_realm or settings.platform_keycloak_realm
        self.cache_ttl_s = cache_ttl_s if cache_ttl_s is not None else settings.jwks_cache_ttl_s
        self.min_refresh_interval_s = min_refresh_interval_s
        self._http_client = http_client
        self._lock = threading.Lock()
        self._keys: dict[tuple[str, str], tuple[Any, float]] = {}
        self._last_refresh: dict[str, float] = {}

    def _resolve_realm_and_slug(self, request: Request) -> tuple[str, str | None]:
        path = request.url.path
        if path.startswith("/fdi-platform/v1"):
            return (self.platform_realm, None)

        slug = extract_tenant_slug_from_host(request.headers.get("host", ""))
        if not slug:
            raise FdiProblemError(
                status=400,
                error_code="TENANT_HOST_REQUIRED",
                title="Tenant Subdomain Required",
                detail="Tenant API requests must target a valid tenant subdomain.",
            )
        if slug == self.platform_realm and path == "/fdi-core/v1/me":
            return (self.platform_realm, None)

        tenant = self.tenant_repo.resolve_by_slug(slug)
        if tenant is None:
            raise FdiProblemError(
                status=404,
                error_code="RESOURCE_NOT_FOUND",
                title="Not Found",
                detail="Requested resource was not found.",
            )
        if tenant.status in {"SUSPENDED", "OFFBOARDED"}:
            raise FdiProblemError(
                status=403,
                error_code="TENANT_SUSPENDED",
                title="Tenant Suspended",
                detail="Access for this tenant is currently suspended.",
            )
        return (tenant.keycloak_realm, tenant.tenant_slug)

    def _fetch_realm_jwks(self, realm: str) -> None:
        url = f"{self.keycloak_base_url}/realms/{realm}/protocol/openid-connect/certs"
        try:
            if self._http_client is not None:
                resp = self._http_client.get(url)
            else:
                with httpx.Client(timeout=5.0) as client:
                    resp = client.get(url)
        except httpx.HTTPError as exc:
            raise FdiProblemError(
                status=503,
                error_code="IDP_JWKS_UNAVAILABLE",
                title="Identity Provider Unavailable",
                detail="Unable to retrieve JWKS signing keys from identity provider.",
            ) from exc

        if resp.status_code != 200:
            raise FdiProblemError(
                status=503,
                error_code="IDP_JWKS_UNAVAILABLE",
                title="Identity Provider Unavailable",
                detail="Identity provider returned a non-200 JWKS response.",
            )

        payload = resp.json()
        now = time.monotonic()
        exp = now + float(self.cache_ttl_s)
        with self._lock:
            self._last_refresh[realm] = now
            for jwk_dict in payload.get("keys", []):
                kid = jwk_dict.get("kid")
                if not kid:
                    continue
                if jwk_dict.get("use") not in (None, "sig"):
                    continue
                pub_key = jwt.PyJWK.from_dict(jwk_dict).key
                self._keys[(realm, str(kid))] = (pub_key, exp)

    def _get_signing_key(self, realm: str, kid: str) -> Any:
        now = time.monotonic()
        with self._lock:
            cached = self._keys.get((realm, kid))
            if cached is not None and cached[1] > now:
                return cached[0]
            last_ref = self._last_refresh.get(realm, 0.0)
            can_refresh = (now - last_ref) >= self.min_refresh_interval_s or cached is not None

        if can_refresh:
            self._fetch_realm_jwks(realm)
            with self._lock:
                refreshed = self._keys.get((realm, kid))
                if refreshed is not None:
                    return refreshed[0]

        raise FdiProblemError(
            status=401,
            error_code="UNKNOWN_SIGNING_KEY",
            title="Unauthorized",
            detail="Token signing key identifier is not recognized by the realm.",
        )

    def __call__(self, request: Request) -> ActorPrincipal:
        auth_header = request.headers.get("authorization", "")
        if not auth_header.startswith("Bearer ") or len(auth_header) <= 7:
            raise FdiProblemError(
                status=401,
                error_code="UNAUTHORIZED",
                title="Unauthorized",
                detail="Valid Keycloak Bearer token is required.",
            )
        token = auth_header[7:].strip()

        expected_realm, expected_slug = self._resolve_realm_and_slug(request)

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise FdiProblemError(
                status=401,
                error_code="MALFORMED_TOKEN",
                title="Unauthorized",
                detail="Authentication token header is malformed.",
            ) from exc

        alg = str(header.get("alg") or "")
        if alg not in settings.allowed_jwt_algorithms:
            raise FdiProblemError(
                status=401,
                error_code="INVALID_TOKEN_ALGORITHM",
                title="Unauthorized",
                detail="Authentication token algorithm is not permitted.",
            )
        kid = str(header.get("kid") or "").strip()
        if not kid:
            raise FdiProblemError(
                status=401,
                error_code="INVALID_TOKEN_HEADER",
                title="Unauthorized",
                detail="Authentication token is missing required key identifier (kid).",
            )

        public_key = self._get_signing_key(expected_realm, kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                public_key,
                algorithms=[alg],
                options={"verify_aud": False, "verify_iss": False, "verify_exp": False},
            )
        except jwt.PyJWTError as exc:
            raise FdiProblemError(
                status=401,
                error_code="INVALID_TOKEN_SIGNATURE",
                title="Unauthorized",
                detail="Authentication token cryptographic signature verification failed.",
            ) from exc

        return validate_jwt_claims(
            claims=claims,
            algorithm=alg,
            expected_realm=expected_realm,
            expected_tenant_slug=expected_slug,
        )


class HttpOpaAuthorizer:
    """Fail-closed HTTP OPA Policy Decision Point client (`POST /v1/data/fdi/authz/allow`).

    Combines live OPA Rego decision evaluation with in-process `evaluate_policy_local`
    defense-in-depth so neither a Rego misconfiguration nor a route bug can fail open.
    """

    def __init__(
        self,
        *,
        opa_url: str | None = None,
        timeout_s: float = 5.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.opa_url = opa_url or settings.opa_url
        self.timeout_s = timeout_s
        self._http_client = http_client

    def __call__(
        self,
        *,
        plane: str,
        action: str,
        actor: ActorPrincipal,
        resource_tenant_slug: str | None = None,
        resource_portfolio_id: str | None = None,
        request_type: str | None = None,
        maker_actor_id: str | None = None,
        bundle_override_actors: list[str] | None = None,
        correlation_id: str | None = None,
    ) -> bool:
        resource_obj: dict[str, Any] = {
            "bundle_override_actors": list(bundle_override_actors or []),
        }
        if resource_tenant_slug is not None:
            resource_obj["tenant_slug"] = resource_tenant_slug
        if resource_portfolio_id is not None:
            resource_obj["portfolio_id"] = resource_portfolio_id
        if request_type is not None:
            resource_obj["request_type"] = request_type
        if maker_actor_id is not None:
            resource_obj["maker_actor_id"] = maker_actor_id

        payload = {
            "input": {
                "plane": plane,
                "action": action,
                "actor": {
                    "sub": actor.sub,
                    "tenant_slug": actor.tenant_slug,
                    "roles": sorted(actor.roles),
                    "acr": actor.acr,
                    "auth_age_seconds": actor.auth_age_seconds,
                    "allowed_portfolios": sorted(actor.allowed_portfolios),
                    "fdi_scopes": sorted(actor.fdi_scopes),
                },
                "resource": resource_obj,
            }
        }
        headers = {"Content-Type": "application/json"}
        if correlation_id:
            headers["X-Correlation-ID"] = correlation_id

        try:
            if self._http_client is not None:
                resp = self._http_client.post(self.opa_url, json=payload, headers=headers)
            else:
                with httpx.Client(timeout=self.timeout_s) as client:
                    resp = client.post(self.opa_url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise FdiProblemError(
                status=503,
                error_code="AUTHZ_ENGINE_UNAVAILABLE",
                title="Authorization Engine Unavailable",
                detail="Policy authorization service could not be reached.",
            ) from exc

        if resp.status_code != 200:
            raise FdiProblemError(
                status=503,
                error_code="AUTHZ_ENGINE_ERROR",
                title="Authorization Engine Error",
                detail="Policy authorization service returned an invalid status.",
            )

        opa_allowed = bool(resp.json().get("result", False))
        if not opa_allowed:
            return False

        return evaluate_policy_local(
            plane=plane,
            action=action,
            actor=actor,
            resource_tenant_slug=resource_tenant_slug,
            resource_portfolio_id=resource_portfolio_id,
            request_type=request_type,
            maker_actor_id=maker_actor_id,
            bundle_override_actors=bundle_override_actors,
            correlation_id=correlation_id,
        )
