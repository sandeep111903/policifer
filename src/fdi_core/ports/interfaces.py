"""Hexagonal Port protocols (zero vendor SDK imports in core domain/API)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class TenantContext:
    tenant_id: str
    tenant_slug: str
    keycloak_realm: str
    temporal_namespace: str
    status: str
    data_residency_mode: str
    portfolio_walls_enabled: bool = True
    sod_enforced: bool = True
    default_language: str = "en"
    supported_languages: tuple[str, ...] = ("en",)
    country_code: str = "NL"
    primary_gaap: str = "IFRS"


@dataclass(frozen=True)
class ActorPrincipal:
    sub: str
    tenant_slug: str | None
    roles: frozenset[str]
    acr: str = "pwd"
    auth_age_seconds: int = 9999
    allowed_portfolios: frozenset[str] = field(default_factory=frozenset)
    fdi_scopes: frozenset[str] = field(default_factory=frozenset)


class TenantRepositoryPort(Protocol):
    def resolve_by_slug(self, slug: str) -> TenantContext | None: ...
    def get_by_id(self, tenant_id: str) -> TenantContext | None: ...
    def list_active_tenants(self) -> list[TenantContext]: ...
    def create_tenant(self, data: dict[str, Any]) -> TenantContext: ...
    def delete_tenant_rollback(self, tenant_id: str) -> None: ...
    def update_tenant_status(self, tenant_id: str, status: str) -> TenantContext: ...
    def save_idp_config(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]: ...
    def save_storage_config(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]: ...
    def get_storage_config(self, tenant_id: str) -> dict[str, Any] | None: ...
    def save_ai_endpoint(self, tenant_id: str, role: str, data: dict[str, Any]) -> dict[str, Any]: ...
    def list_ai_endpoints(self, tenant_id: str) -> list[dict[str, Any]]: ...
    def save_defaults(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]: ...
    def activate_tenant(self, tenant_id: str) -> dict[str, Any]: ...


class SecretStorePort(Protocol):
    """Write-only secret storage under server-derived /fdi/<env>/tenants/<id>/... paths."""

    def put_secret(self, path: str, plaintext: str) -> str: ...
    def get_secret(self, ref: str) -> str | None: ...


class StoragePort(Protocol):
    def test_connection(self, config: dict[str, Any]) -> bool: ...
    def ensure_bucket_and_prefix(self, config: dict[str, Any]) -> bool: ...


@dataclass(frozen=True)
class IntegrationClientSpec:
    """Bank-system (`INTEGRATION_CLIENT`) confidential client provisioned in the tenant's Keycloak realm.

    Supports either SPKI PEM public keys (`public_key_spki_b64`) OR SSRF-validated HTTPS `jwks_url`.
    """

    realm: str
    tenant_slug: str
    client_id: str
    signing_alg: str
    allowed_portfolios: tuple[str, ...]
    scopes: tuple[str, ...]
    public_key_spki_b64: str | None = None
    jwks_url: str | None = None
    access_token_lifespan_s: int = 300


@dataclass(frozen=True)
class IntegrationClientResult:
    client_id: str
    realm: str
    created: bool
    token_endpoint: str


@dataclass(frozen=True)
class IntegrationClientSummary:
    client_id: str
    enabled: bool
    signing_alg: str
    allowed_portfolios: tuple[str, ...]
    scopes: tuple[str, ...]


class IdentityProviderPort(Protocol):
    def provision_realm(self, tenant_slug: str, admin_email: str) -> dict[str, str]: ...
    def disable_realm(self, realm: str) -> bool: ...
    def delete_realm_rollback(self, realm: str) -> bool: ...

    def upsert_integration_client(
        self,
        spec: IntegrationClientSpec,
        *,
        replace_existing: bool = False,
    ) -> IntegrationClientResult: ...

    def list_integration_clients(self, realm: str) -> list[IntegrationClientSummary]: ...

    def disable_integration_client(self, realm: str, client_id: str) -> bool: ...

    def is_user_active(self, realm: str, user_sub: str) -> bool: ...


class WorkflowPort(Protocol):
    def provision_namespace(self, temporal_namespace: str) -> bool: ...


class IdempotencyStorePort(Protocol):
    def acquire(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
        request_hash: str,
    ) -> tuple[str, int | None, dict[str, Any] | None]: ...

    def complete(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
        status_code: int,
        body: dict[str, Any],
    ) -> None: ...

    def release_on_server_error(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
    ) -> None: ...
