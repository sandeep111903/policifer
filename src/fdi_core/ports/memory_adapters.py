"""In-memory test/dev adapters implementing Hexagonal Ports cleanly (zero vendor SDK coupling)."""

from __future__ import annotations

import uuid
from typing import Any

from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.interfaces import (
    IntegrationClientResult,
    IntegrationClientSpec,
    IntegrationClientSummary,
    TenantContext,
)


class InMemoryTenantRepository:
    def __init__(self) -> None:
        self.tenants_by_slug: dict[str, TenantContext] = {}
        self.tenants_by_id: dict[str, TenantContext] = {}
        self.idp_configs: dict[str, dict[str, Any]] = {}
        self.storage_configs: dict[str, dict[str, Any]] = {}
        self.ai_endpoints: dict[tuple[str, str], dict[str, Any]] = {}
        self.defaults: dict[str, dict[str, Any]] = {}

    def resolve_by_slug(self, slug: str) -> TenantContext | None:
        return self.tenants_by_slug.get(slug)

    def get_by_id(self, tenant_id: str) -> TenantContext | None:
        return self.tenants_by_id.get(tenant_id)

    def list_active_tenants(self) -> list[TenantContext]:
        return [t for t in self.tenants_by_id.values() if t.status == "ACTIVE"]

    def create_tenant(self, data: dict[str, Any]) -> TenantContext:
        slug = data["tenant_slug"]
        if slug in self.tenants_by_slug:
            raise FdiProblemError(
                status=409,
                error_code="TENANT_SLUG_EXISTS",
                title="Conflict",
                detail="A tenant with this slug already exists.",
            )
        ctx = TenantContext(
            tenant_id=str(uuid.uuid4()),
            tenant_slug=slug,
            keycloak_realm=slug,
            temporal_namespace=f"fdi-{slug}",
            status="ONBOARDING",
            data_residency_mode=data["data_residency_mode"],
            portfolio_walls_enabled=data.get("portfolio_walls_enabled", True),
            sod_enforced=data.get("sod_enforced", True),
            default_language=data.get("default_language", "en"),
            supported_languages=tuple(data.get("supported_languages", ["en"])),
            country_code=str(data.get("country_code", "NL")).upper(),
            primary_gaap=str(data.get("primary_gaap", "IFRS")).upper(),
        )
        self.tenants_by_slug[slug] = ctx
        self.tenants_by_id[ctx.tenant_id] = ctx
        return ctx

    def delete_tenant_rollback(self, tenant_id: str) -> None:
        cur = self.tenants_by_id.pop(tenant_id, None)
        if cur is not None:
            self.tenants_by_slug.pop(cur.tenant_slug, None)

    def update_tenant_status(self, tenant_id: str, status: str) -> TenantContext:
        cur = self.tenants_by_id.get(tenant_id)
        if cur is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Tenant not found.")
        updated = TenantContext(**{**cur.__dict__, "status": status})
        self.tenants_by_id[tenant_id] = updated
        self.tenants_by_slug[updated.tenant_slug] = updated
        return updated

    def save_idp_config(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
        rec = {"idp_config_id": str(uuid.uuid4()), **data}
        self.idp_configs[tenant_id] = rec
        return rec

    def save_storage_config(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
        rec = {"storage_config_id": str(uuid.uuid4()), **data}
        self.storage_configs[tenant_id] = rec
        return rec

    def get_storage_config(self, tenant_id: str) -> dict[str, Any] | None:
        return self.storage_configs.get(tenant_id)

    def save_ai_endpoint(self, tenant_id: str, role: str, data: dict[str, Any]) -> dict[str, Any]:
        rec = {"config_id": str(uuid.uuid4()), "endpoint_role": role, **data}
        self.ai_endpoints[(tenant_id, role)] = rec
        return rec

    def list_ai_endpoints(self, tenant_id: str) -> list[dict[str, Any]]:
        return [cfg for (tid, _role), cfg in self.ai_endpoints.items() if tid == tenant_id]

    def save_defaults(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
        from src.fdi_core.validation.baseline_packs import resolve_baseline_pack
        from src.fdi_core.validation.benchmark_and_prompts import (
            auto_assign_golden_vectors,
        )

        self.defaults[tenant_id] = dict(data)
        cur = self.tenants_by_id.get(tenant_id)
        cc = cur.country_code if cur else "NL"
        gaap = str(data.get("primary_gaap", "IFRS")).upper()
        if cur is not None:
            updated = TenantContext(**{**cur.__dict__, "primary_gaap": gaap})
            self.tenants_by_id[tenant_id] = updated
            self.tenants_by_slug[updated.tenant_slug] = updated
        pack = resolve_baseline_pack(cc, gaap)
        assigned = auto_assign_golden_vectors(list(data.get("target_segments") or ["SME_GENERAL"]))
        return {
            "seeded_fields": 53,
            "neutral_dmn_version": pack.version,
            "prompt_pack_version": 1,
            "baseline_pack_key": pack.template_key,
            "baseline_release_tag": pack.release_tag,
            "assigned_golden_vectors": len(assigned),
        }

    def activate_tenant(self, tenant_id: str) -> dict[str, Any]:
        missing: list[str] = []
        if tenant_id not in self.storage_configs:
            missing.append("storage")
        for role in ("PARSER", "LLM", "VLM", "EMBEDDING"):
            if (tenant_id, role) not in self.ai_endpoints:
                missing.append(f"ai_endpoint:{role}")
        if tenant_id not in self.defaults:
            missing.append("defaults")
        if missing:
            raise FdiProblemError(
                status=422,
                error_code="ONBOARDING_INCOMPLETE",
                title="Onboarding Incomplete",
                detail=f"Mandatory onboarding steps incomplete: {', '.join(missing)}.",
            )
        self.update_tenant_status(tenant_id, "ACTIVE")
        return {
            "tenant_id": tenant_id,
            "status": "ACTIVE",
            "checks": {
                "rls_isolation": "PASS",
                "storage_probe": "PASS",
                "neutral_dmn_golden": "PASS",
                "worm_audit": "PASS",
            },
        }


class InMemorySecretStore:
    def __init__(self) -> None:
        self.vault: dict[str, str] = {}

    def put_secret(self, path: str, plaintext: str) -> str:
        self.vault[path] = plaintext
        return path

    def get_secret(self, ref: str) -> str | None:
        return self.vault.get(ref)


class InMemoryStorageAdapter:
    def __init__(self) -> None:
        self.created_buckets: list[str] = []

    def test_connection(self, config: dict[str, Any]) -> bool:
        return bool(config.get("repository_name"))

    def ensure_bucket_and_prefix(self, config: dict[str, Any]) -> bool:
        bucket = str(config.get("repository_name") or "").strip()
        if not bucket:
            return False
        if bucket not in self.created_buckets:
            self.created_buckets.append(bucket)
        return True


class InMemoryIdentityProviderAdapter:
    def __init__(self) -> None:
        self.integration_clients: dict[tuple[str, str], IntegrationClientSpec] = {}
        self.client_enabled: dict[tuple[str, str], bool] = {}
        self.disabled_users: set[tuple[str, str]] = set()
        self.disabled_realms: set[str] = set()
        self.deleted_realms: list[str] = []

    def provision_realm(self, tenant_slug: str, admin_email: str) -> dict[str, str]:
        self.disabled_realms.discard(tenant_slug)
        return {"realm": tenant_slug, "invite_sent_to": admin_email}

    def disable_realm(self, realm: str) -> bool:
        self.disabled_realms.add(realm)
        return True

    def delete_realm_rollback(self, realm: str) -> bool:
        self.deleted_realms.append(realm)
        self.disabled_realms.discard(realm)
        return True

    def upsert_integration_client(
        self,
        spec: IntegrationClientSpec,
        *,
        replace_existing: bool = False,
    ) -> IntegrationClientResult:
        key = (spec.realm, spec.client_id)
        exists = key in self.integration_clients
        if exists and not replace_existing:
            raise FdiProblemError(
                status=409,
                error_code="MACHINE_CLIENT_EXISTS",
                title="Conflict",
                detail="A bank-system client with this client_id already exists; set replace_existing_key=true to rotate its key.",
            )
        self.integration_clients[key] = spec
        self.client_enabled[key] = True
        return IntegrationClientResult(
            client_id=spec.client_id,
            realm=spec.realm,
            created=not exists,
            token_endpoint=f"http://keycloak:8080/realms/{spec.realm}/protocol/openid-connect/token",
        )

    def list_integration_clients(self, realm: str) -> list[IntegrationClientSummary]:
        out: list[IntegrationClientSummary] = []
        for (r, cid), spec in sorted(self.integration_clients.items()):
            if r != realm:
                continue
            out.append(
                IntegrationClientSummary(
                    client_id=cid,
                    enabled=self.client_enabled.get((r, cid), True),
                    signing_alg=spec.signing_alg,
                    allowed_portfolios=spec.allowed_portfolios,
                    scopes=spec.scopes,
                )
            )
        return out

    def disable_integration_client(self, realm: str, client_id: str) -> bool:
        key = (realm, client_id)
        if key not in self.integration_clients:
            raise FdiProblemError(
                status=404,
                error_code="RESOURCE_NOT_FOUND",
                title="Not Found",
                detail="Bank-system client not found.",
            )
        self.client_enabled[key] = False
        return True

    def is_user_active(self, realm: str, user_sub: str) -> bool:
        return (realm, user_sub) not in self.disabled_users


class InMemoryWebhookWorkflowAdapter:
    """In-memory Temporal webhook relay & secret-expiry dispatcher for deterministic unit tests."""

    def __init__(self) -> None:
        self.dispatched_deliveries: list[dict[str, Any]] = []
        self.scheduled_expiries: list[dict[str, Any]] = []

    def dispatch_webhook_delivery(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        event_id: str,
        subscription_id: str,
    ) -> str:
        wf_id = f"fdi-wh-{event_id}-{subscription_id}"
        self.dispatched_deliveries.append({
            "workflow_id": wf_id,
            "tenant_id": tenant_id,
            "temporal_namespace": temporal_namespace,
            "event_id": event_id,
            "subscription_id": subscription_id,
        })
        return wf_id

    def schedule_secret_expiry(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        subscription_id: str,
        previous_secret_ref: str,
        grace_hours: int = 24,
    ) -> str:
        wf_id = f"fdi-wh-expire-{subscription_id}-{abs(hash(previous_secret_ref)) % 1000000}"
        self.scheduled_expiries.append({
            "workflow_id": wf_id,
            "tenant_id": tenant_id,
            "temporal_namespace": temporal_namespace,
            "subscription_id": subscription_id,
            "previous_secret_ref": previous_secret_ref,
            "grace_hours": grace_hours,
        })
        return wf_id


class InMemoryWorkflowAdapter:
    def provision_namespace(self, temporal_namespace: str) -> bool:
        return bool(temporal_namespace)


class InMemoryIdempotencyStore:
    """Scoped (tenant, principal, endpoint, key) store — NEVER caches 5xx responses."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def acquire(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
        request_hash: str,
    ) -> tuple[str, int | None, dict[str, Any] | None]:
        k = (tenant_id, principal, endpoint, key)
        existing = self._records.get(k)
        if existing is None:
            self._records[k] = {"state": "IN_PROGRESS", "request_hash": request_hash}
            return ("ACQUIRED", None, None)
        if existing["request_hash"] != request_hash:
            raise FdiProblemError(
                status=409,
                error_code="IDEMPOTENCY_PAYLOAD_MISMATCH",
                title="Idempotency Conflict",
                detail="Idempotency-Key was already used with a different request payload.",
            )
        if existing["state"] == "IN_PROGRESS":
            raise FdiProblemError(
                status=409,
                error_code="IDEMPOTENCY_IN_PROGRESS",
                title="Request Already In Progress",
                detail="An identical request with this Idempotency-Key is currently processing.",
            )
        return ("REPLAY", existing["status_code"], existing["body"])

    def complete(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
        status_code: int,
        body: dict[str, Any],
    ) -> None:
        if status_code >= 500:
            self.release_on_server_error(tenant_id=tenant_id, principal=principal, endpoint=endpoint, key=key)
            return
        k = (tenant_id, principal, endpoint, key)
        if k in self._records:
            self._records[k].update({"state": "COMPLETED", "status_code": status_code, "body": body})

    def release_on_server_error(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
    ) -> None:
        self._records.pop((tenant_id, principal, endpoint, key), None)
