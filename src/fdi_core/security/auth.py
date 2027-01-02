"""Subdomain tenant resolution, pinned JWKS JWT verification, and OPA authorization."""

from __future__ import annotations

import time
from typing import Any

from fastapi import Request

from src.fdi_core.config import settings
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.interfaces import (
    ActorPrincipal,
    TenantContext,
    TenantRepositoryPort,
)


def extract_tenant_slug_from_host(host_header: str) -> str | None:
    """Resolve tenant_slug strictly from request Host subdomain (never from unverified JWT claims)."""
    host = host_header.split(":", 1)[0].strip().lower()
    suffix = settings.api_host_suffix.lower()
    if host.endswith(suffix) and len(host) > len(suffix):
        slug = host[: -len(suffix)]
        if "." not in slug and slug:
            return slug
    return None


def expected_issuer_for_realm(realm: str) -> str:
    base = (settings.keycloak_issuer_base_url or settings.keycloak_internal_base_url).rstrip("/")
    return f"{base}/realms/{realm}"


def validate_jwt_claims(
    *,
    claims: dict[str, Any],
    algorithm: str,
    expected_realm: str,
    expected_tenant_slug: str | None,
) -> ActorPrincipal:
    """Enforce Security Blocker #1: RS256/ES256 only, pinned iss/aud/azp, tenant == host."""
    if algorithm not in settings.allowed_jwt_algorithms:
        raise FdiProblemError(
            status=401,
            error_code="INVALID_TOKEN_ALGORITHM",
            title="Unauthorized",
            detail="Authentication token algorithm is not permitted.",
        )
    expected_iss = expected_issuer_for_realm(expected_realm)
    if claims.get("iss") != expected_iss:
        raise FdiProblemError(
            status=401,
            error_code="TOKEN_ISSUER_MISMATCH",
            title="Unauthorized",
            detail="Token issuer does not match the resolved realm.",
        )
    aud = claims.get("aud")
    aud_ok = aud == settings.jwt_audience or (isinstance(aud, list) and settings.jwt_audience in aud)
    if not aud_ok:
        raise FdiProblemError(
            status=401,
            error_code="TOKEN_AUDIENCE_MISMATCH",
            title="Unauthorized",
            detail="Token audience is invalid for this API.",
        )
    if not claims.get("azp"):
        raise FdiProblemError(
            status=401,
            error_code="TOKEN_AZP_MISSING",
            title="Unauthorized",
            detail="Authorized party claim is missing.",
        )
    now = int(time.time())
    leeway = 30
    if int(claims.get("exp", 0)) <= (now - leeway):
        raise FdiProblemError(
            status=401,
            error_code="TOKEN_EXPIRED",
            title="Unauthorized",
            detail="Authentication token has expired.",
        )
    if claims.get("nbf") is not None and int(claims["nbf"]) > (now + leeway):
        raise FdiProblemError(
            status=401,
            error_code="TOKEN_NOT_YET_VALID",
            title="Unauthorized",
            detail="Authentication token is not valid yet (nbf).",
        )
    token_slug = claims.get("tenant_slug")
    if expected_tenant_slug is not None and token_slug != expected_tenant_slug:
        raise FdiProblemError(
            status=403,
            error_code="TENANT_MISMATCH",
            title="Forbidden",
            detail="Token tenant does not match request host.",
        )

    auth_time = int(claims.get("auth_time", 0))
    auth_age = max(0, now - auth_time) if auth_time else 999999
    raw_roles = claims.get("roles") or (claims.get("realm_access") or {}).get("roles") or []
    roles = frozenset(str(r) for r in raw_roles)
    portfolios = frozenset(str(p) for p in claims.get("allowed_portfolios", []))

    if "INTEGRATION_CLIENT" in roles:
        return _machine_principal_from_claims(claims, roles=roles, portfolios=portfolios, tenant_slug=token_slug)

    return ActorPrincipal(
        sub=str(claims["sub"]),
        tenant_slug=token_slug,
        roles=roles,
        acr=str(claims.get("acr", "pwd")),
        auth_age_seconds=auth_age,
        allowed_portfolios=portfolios,
    )


FDI_TENANT_ROLES: frozenset[str] = frozenset(
    {"ADMIN", "CREDIT_RISK_OFFICER", "FINANCIAL_SPECIALIST", "AUDITOR", "INTEGRATION_CLIENT"}
)
KEYCLOAK_SERVICE_ACCOUNT_PREFIX = "service-account-"


def _machine_principal_from_claims(
    claims: dict[str, Any],
    *,
    roles: frozenset[str],
    portfolios: frozenset[str],
    tenant_slug: Any,
) -> ActorPrincipal:
    """Bank-system tokens issued by the tenant Keycloak realm (`client_credentials` + `private_key_jwt`).

    Rules:
      - `INTEGRATION_CLIENT` must be the ONLY FDI role (never combined with a human role).
      - Token must belong to a Keycloak service account (`preferred_username = service-account-<azp>`).
      - At least one allowed portfolio must be present.
      - Principal is `client:<azp>` and can never satisfy step-up MFA.
    """
    fdi_roles = roles & FDI_TENANT_ROLES
    if fdi_roles != {"INTEGRATION_CLIENT"}:
        raise FdiProblemError(
            status=403,
            error_code="MACHINE_ROLE_NOT_EXCLUSIVE",
            title="Forbidden",
            detail="INTEGRATION_CLIENT cannot be combined with other FDI roles.",
        )
    azp = str(claims.get("azp") or "")
    username = str(claims.get("preferred_username") or "")
    if username != f"{KEYCLOAK_SERVICE_ACCOUNT_PREFIX}{azp}":
        raise FdiProblemError(
            status=401,
            error_code="MACHINE_TOKEN_NOT_SERVICE_ACCOUNT",
            title="Unauthorized",
            detail="INTEGRATION_CLIENT tokens must be issued to a bank-system service account.",
        )
    if not portfolios:
        raise FdiProblemError(
            status=403,
            error_code="MACHINE_CLIENT_NO_PORTFOLIOS",
            title="Forbidden",
            detail="Bank-system client has no allowed portfolios.",
        )
    raw_scopes = claims.get("fdi_scopes") or []
    fdi_scopes = frozenset(str(s) for s in raw_scopes) if isinstance(raw_scopes, (list, tuple, set, frozenset)) else frozenset()
    return ActorPrincipal(
        sub=f"client:{azp}",
        tenant_slug=tenant_slug,
        roles=frozenset({"INTEGRATION_CLIENT"}),
        acr="client_credentials",
        auth_age_seconds=999999,
        allowed_portfolios=portfolios,
        fdi_scopes=fdi_scopes,
    )


def require_step_up_mfa(actor: ActorPrincipal) -> None:
    """RFC 9470 step-up MFA enforcement for high-impact actions."""
    if actor.acr != "mfa" or actor.auth_age_seconds > settings.max_step_up_mfa_age_s:
        raise FdiProblemError(
            status=401,
            error_code="INSUFFICIENT_USER_AUTHENTICATION",
            title="Step-Up MFA Required",
            detail="Recent multi-factor authentication is required for this operation.",
            headers={
                "WWW-Authenticate": f'Bearer error="insufficient_user_authentication", acr_values="mfa", max_age="{settings.max_step_up_mfa_age_s}"'
            },
        )


INTEGRATION_ACTION_TO_SCOPES: dict[str, frozenset[str]] = {
    "case:create": frozenset({"cases:write"}),
    "case:read": frozenset({"cases:read"}),
    "document:upload": frozenset({"documents:upload"}),
    "snapshot:read": frozenset({"snapshots:read"}),
    "job:read": frozenset({"cases:read", "jobs:read"}),
}


def evaluate_policy_local(
    *,
    plane: str,
    action: str,
    actor: ActorPrincipal,
    resource_tenant_slug: str | None = None,
    resource_portfolio_id: str | None = None,
    request_type: str | None = None,
    maker_actor_id: str | None = None,
    bundle_override_actors: list[str] | tuple[str, ...] | None = None,
    correlation_id: str | None = None,
) -> bool:
    """Mirror of infra/local/opa/policy.rego for deterministic unit testing and defense-in-depth."""
    if "ADMIN" in actor.roles and "CREDIT_RISK_OFFICER" in actor.roles:
        return False

    mfa_ok = actor.acr == "mfa" and actor.auth_age_seconds <= settings.max_step_up_mfa_age_s

    if plane == "platform":
        return "PLATFORM_OPERATOR" in actor.roles and mfa_ok

    if resource_tenant_slug is not None and actor.tenant_slug != resource_tenant_slug:
        return False

    portfolio_ok = (
        "AUDITOR" in actor.roles
        or resource_portfolio_id is None
        or resource_portfolio_id in actor.allowed_portfolios
    )
    if not portfolio_ok:
        return False

    if "ADMIN" in actor.roles and action in {
        "onboarding:configure", "dmn:read", "dmn:draft", "dmn:dry_run", "dmn:submit",
        "policy_pack:read", "policy_pack:upload", "policy_rag:search",
        "prompt:read", "prompt:draft", "prompt:eval", "prompt:submit",
        "ai_endpoint:warmup", "security:read", "kpi:read",
        "webhook:read", "machine_client:read", "materiality:read",
    }:
        return True

    # Balanced step-up MFA (H7 Option B): credential/egress/exit-export mutations require fresh MFA
    if "ADMIN" in actor.roles and action in {
        "webhook:manage", "machine_client:manage", "exit_export:request", "config_change:submit",
    }:
        return mfa_ok

    if "FINANCIAL_SPECIALIST" in actor.roles and action in {
        "case:read", "case:create", "document:upload", "document:read",
        "spread:read", "job:read", "job:manage", "row:remap",
        "conflict:resolve", "override:submit", "overlay:toggle", "carry_over:apply",
        "missing_doc:manage", "snapshot:read", "approval:read", "audit:read",
        "materiality:read", "policy_rag:search",
    }:
        return True

    if "FINANCIAL_SPECIALIST" in actor.roles and action == "snapshot:freeze":
        return mfa_ok

    if "CREDIT_RISK_OFFICER" in actor.roles and action in {
        "approval:read", "materiality:read", "dmn:read", "policy_pack:read",
        "prompt:read", "policy_rag:search", "security:read", "kpi:read",
    }:
        return True

    if "INTEGRATION_CLIENT" in actor.roles and (actor.roles & FDI_TENANT_ROLES) == {"INTEGRATION_CLIENT"}:
        needed_scopes = INTEGRATION_ACTION_TO_SCOPES.get(action)
        return bool(needed_scopes is not None and bool(actor.fdi_scopes & needed_scopes))

    bundle_actors = set(bundle_override_actors or ())
    if "FINANCIAL_SPECIALIST" in actor.roles and action == "approval:decide":
        return (
            request_type in {"MATERIAL_OVERRIDE", "TIER1_WAIVER"}
            and actor.sub != maker_actor_id
            and actor.sub not in bundle_actors
            and mfa_ok
        )

    if "CREDIT_RISK_OFFICER" in actor.roles and action == "approval:decide":
        return (
            request_type in {
                "DMN_NEUTRAL_EDIT", "POLICY_PACK_PROMOTE", "PROMPT_PROMOTE",
                "SYNONYM_PROMOTE", "CONFIG_CHANGE", "EXIT_EXPORT", "DESTRUCTIVE_ADMIN",
            }
            and actor.sub != maker_actor_id
            and mfa_ok
        )

    return bool(
        "AUDITOR" in actor.roles
        and action
        in {
            "case:read",
            "spread:read",
            "document:read",
            "job:read",
            "snapshot:read",
            "policy_pack:read",
            "approval:read",
            "audit:read",
            "audit:export",
            "security:read",
            "config:read_redacted",
            "materiality:read",
            "policy_rag:search",
            "kpi:read",
        }
    )


def resolve_host_tenant(request: Request, repo: TenantRepositoryPort) -> TenantContext:
    slug = extract_tenant_slug_from_host(request.headers.get("host", ""))
    if not slug:
        raise FdiProblemError(
            status=400,
            error_code="TENANT_HOST_REQUIRED",
            title="Tenant Subdomain Required",
            detail="Tenant API requests must target a valid tenant subdomain.",
        )
    tenant = repo.resolve_by_slug(slug)
    if tenant is None:
        raise FdiProblemError(
            status=404,
            error_code="RESOURCE_NOT_FOUND",
            title="Not Found",
            detail="Requested resource was not found.",
        )
    return tenant
