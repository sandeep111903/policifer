"""FastAPI application factory for Standalone FDI (/fdi-platform/v1 and /fdi-core/v1)."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse

from src.fdi_core.adapters.kie_dmn_adapter import (
    InMemoryDmnModelRepository,
    LocalReferenceDmnAdapter,
    run_golden_dry_run,
    validate_dmn_xml_safe,
)
from src.fdi_core.errors import FdiProblemError, fdi_problem_handler
from src.fdi_core.ports.dmn_port import (
    DecisionAndFormulaPort,
    DmnModelRepositoryPort,
)
from src.fdi_core.ports.interfaces import (
    ActorPrincipal,
    IdempotencyStorePort,
    IdentityProviderPort,
    SecretStorePort,
    StoragePort,
    TenantRepositoryPort,
    WorkflowPort,
)
from src.fdi_core.ports.memory_adapters import (
    InMemoryIdempotencyStore,
    InMemoryIdentityProviderAdapter,
    InMemorySecretStore,
    InMemoryStorageAdapter,
    InMemoryTenantRepository,
    InMemoryWorkflowAdapter,
)
from src.fdi_core.schemas.dmn import (
    CreateDmnDraftRequest,
    DmnDraftResponse,
    DmnDryRunResponse,
    DmnGoldenSummary,
    DmnModelListResponse,
    DmnModelSummary,
    DmnValidationSummary,
)
from src.fdi_core.schemas.onboarding import (
    CreateTenantRequest,
    HealthResponse,
    MeResponse,
    OnboardingActivateResponse,
    OnboardingAiEndpointRequest,
    OnboardingAiEndpointResponse,
    OnboardingDefaultsRequest,
    OnboardingDefaultsResponse,
    OnboardingIdpRequest,
    OnboardingIdpResponse,
    OnboardingStorageRequest,
    OnboardingStorageResponse,
    TenantCreatedResponse,
    TenantLifecycleRequest,
    TenantLifecycleResponse,
)
from src.fdi_core.security.auth import (
    evaluate_policy_local,
    require_step_up_mfa,
    resolve_host_tenant,
)
from src.fdi_core.security.validators import (
    derive_secret_path,
    validate_ai_endpoint_policy,
    validate_egress_url,
    validate_tenant_slug,
)


@dataclass
class AppContainer:
    tenants: TenantRepositoryPort
    secrets: SecretStorePort
    storage: StoragePort
    idp: IdentityProviderPort
    workflow: WorkflowPort
    idempotency: IdempotencyStorePort
    actor_resolver: Callable[[Request], ActorPrincipal]
    dmn_engine: DecisionAndFormulaPort = field(default_factory=LocalReferenceDmnAdapter)
    dmn_models: DmnModelRepositoryPort = field(default_factory=InMemoryDmnModelRepository)


def _hash_payload(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _validate_uuid(value: str | None) -> str:
    if not value:
        raise FdiProblemError(
            status=400,
            error_code="IDEMPOTENCY_KEY_REQUIRED",
            title="Idempotency-Key Required",
            detail="A valid UUIDv4 Idempotency-Key header is required on this endpoint.",
        )
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise FdiProblemError(
            status=400,
            error_code="INVALID_IDEMPOTENCY_KEY",
            title="Invalid Idempotency-Key",
            detail="Idempotency-Key header must be a valid UUID.",
        ) from exc


def _default_actor_resolver(request: Request) -> ActorPrincipal:
    raise FdiProblemError(
        status=401,
        error_code="UNAUTHORIZED",
        title="Unauthorized",
        detail="Valid Keycloak Bearer token is required.",
    )


def _resolve_actor(request: Request) -> ActorPrincipal:
    return request.app.state.container.actor_resolver(request)


ActorDep = Annotated[ActorPrincipal, Depends(_resolve_actor)]
IdemKeyDep = Annotated[str | None, Header(alias="Idempotency-Key")]


def create_app(container: AppContainer | None = None) -> FastAPI:
    if container is None:
        container = AppContainer(
            tenants=InMemoryTenantRepository(),
            secrets=InMemorySecretStore(),
            storage=InMemoryStorageAdapter(),
            idp=InMemoryIdentityProviderAdapter(),
            workflow=InMemoryWorkflowAdapter(),
            idempotency=InMemoryIdempotencyStore(),
            actor_resolver=_default_actor_resolver,
        )

    app = FastAPI(
        title="Standalone FDI (fdi_core) API",
        version="1.0.0",
        description="Sovereign Financial Document Intelligence — Platform Control Plane (/fdi-platform/v1) & Tenant Runtime (/fdi-core/v1).",
    )
    app.state.container = container
    app.add_exception_handler(FdiProblemError, fdi_problem_handler)  # type: ignore[arg-type]

    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        corr_id = request.headers.get("x-correlation-id") or str(uuid.uuid4())
        request.state.correlation_id = corr_id
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = corr_id
        return response

    # =========================================================================
    # Group 9: Health (Public Liveness & Internal-Only Readiness)
    # =========================================================================
    @app.get(
        "/fdi-core/v1/health/live",
        response_model=HealthResponse,
        tags=["Health"],
        openapi_extra={"x-fdi-permission": "public"},
    )
    def health_live() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get(
        "/fdi-core/v1/health/ready",
        response_model=HealthResponse,
        tags=["Health"],
        openapi_extra={"x-fdi-permission": "internal"},
    )
    def health_ready() -> HealthResponse:
        # Deliberately zero dependency internals leaked
        return HealthResponse(status="ok")

    # =========================================================================
    # Group 2: Identity (/fdi-core/v1/me)
    # =========================================================================
    @app.get(
        "/fdi-core/v1/me",
        response_model=MeResponse,
        tags=["Identity"],
        openapi_extra={"x-fdi-permission": "authenticated"},
    )
    def get_me(actor: ActorDep) -> MeResponse:
        return MeResponse(
            sub=actor.sub,
            tenant_slug=actor.tenant_slug,
            roles=sorted(actor.roles),
            allowed_portfolios=sorted(actor.allowed_portfolios),
            mfa_fresh=(actor.acr == "mfa" and actor.auth_age_seconds <= 300),
        )

    # =========================================================================
    # Group 0: Platform Control Plane (/fdi-platform/v1 — PLATFORM_OPERATOR + MFA)
    # =========================================================================
    @app.post(
        "/fdi-platform/v1/tenants",
        response_model=TenantCreatedResponse,
        status_code=201,
        tags=["Platform Control Plane"],
        openapi_extra={"x-fdi-permission": "platform:tenant:create"},
    )
    def create_tenant(
        body: CreateTenantRequest,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        require_step_up_mfa(actor)
        if not evaluate_policy_local(plane="platform", action="tenant:create", actor=actor):
            raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Platform operator role required.")
        key = _validate_uuid(idempotency_key)
        validate_tenant_slug(body.tenant_slug)
        req_hash = _hash_payload(body.model_dump())

        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id="platform", principal=actor.sub, endpoint="POST:/fdi-platform/v1/tenants", key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)

        try:
            ctx = container.tenants.create_tenant(body.model_dump())
            container.idp.provision_realm(ctx.tenant_slug, body.first_admin_email)
            container.workflow.provision_namespace(ctx.temporal_namespace)
            resp = TenantCreatedResponse(
                tenant_id=ctx.tenant_id,
                tenant_slug=ctx.tenant_slug,
                status="ONBOARDING",
                keycloak_realm=ctx.keycloak_realm,
                temporal_namespace=ctx.temporal_namespace,
                first_admin_invite_issued=True,
            ).model_dump()
            container.idempotency.complete(
                tenant_id="platform", principal=actor.sub, endpoint="POST:/fdi-platform/v1/tenants",
                key=key, status_code=201, body=resp,
            )
            return JSONResponse(status_code=201, content=resp)
        except FdiProblemError:
            container.idempotency.release_on_server_error(
                tenant_id="platform", principal=actor.sub, endpoint="POST:/fdi-platform/v1/tenants", key=key
            )
            raise
        except Exception as exc:
            container.idempotency.release_on_server_error(
                tenant_id="platform", principal=actor.sub, endpoint="POST:/fdi-platform/v1/tenants", key=key
            )
            raise FdiProblemError(status=500, error_code="INTERNAL_ERROR", title="Internal Server Error", detail="Tenant provisioning failed.") from exc

    @app.post(
        "/fdi-platform/v1/tenants/{tenant_id}/suspend",
        response_model=TenantLifecycleResponse,
        tags=["Platform Control Plane"],
        openapi_extra={"x-fdi-permission": "platform:tenant:suspend"},
    )
    def suspend_tenant(
        tenant_id: str,
        body: TenantLifecycleRequest,
        actor: ActorDep,
    ) -> TenantLifecycleResponse:
        require_step_up_mfa(actor)
        if not evaluate_policy_local(plane="platform", action="tenant:suspend", actor=actor):
            raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Platform operator role required.")
        updated = container.tenants.update_tenant_status(tenant_id, "SUSPENDED")
        return TenantLifecycleResponse(tenant_id=updated.tenant_id, status="SUSPENDED")

    # =========================================================================
    # Group 1: FDI Control Center 6-Tab Onboarding (/fdi-core/v1/admin/onboarding/*)
    # =========================================================================
    def _require_tenant_admin(request: Request, actor: ActorPrincipal, action: str = "onboarding:configure"):
        tenant = resolve_host_tenant(request, container.tenants)
        if not evaluate_policy_local(
            plane="tenant", action=action, actor=actor, resource_tenant_slug=tenant.tenant_slug
        ):
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        return tenant

    @app.put(
        "/fdi-core/v1/admin/onboarding/idp",
        response_model=OnboardingIdpResponse,
        tags=["FDI Control Center Onboarding"],
        openapi_extra={"x-fdi-permission": "onboarding:configure"},
    )
    def onboarding_tab1_idp(
        request: Request,
        body: OnboardingIdpRequest,
        actor: ActorDep,
    ) -> OnboardingIdpResponse:
        tenant = _require_tenant_admin(request, actor)
        validate_egress_url(body.idp_issuer_url)
        secret_path = derive_secret_path(tenant.tenant_id, "idp", "client_secret")
        secret_ref = container.secrets.put_secret(secret_path, body.client_secret)
        saved = container.tenants.save_idp_config(
            tenant.tenant_id,
            {
                "idp_protocol": body.idp_protocol,
                "idp_issuer_url": body.idp_issuer_url,
                "client_id": body.client_id,
                "client_secret_ref": secret_ref,
                "role_claim_map": body.role_claim_map,
            },
        )
        return OnboardingIdpResponse(idp_config_id=saved["idp_config_id"], idp_protocol=body.idp_protocol)

    @app.put(
        "/fdi-core/v1/admin/onboarding/storage",
        response_model=OnboardingStorageResponse,
        tags=["FDI Control Center Onboarding"],
        openapi_extra={"x-fdi-permission": "onboarding:configure"},
    )
    def onboarding_tab2_storage(
        request: Request,
        body: OnboardingStorageRequest,
        actor: ActorDep,
    ) -> OnboardingStorageResponse:
        tenant = _require_tenant_admin(request, actor)
        if body.endpoint_url:
            validate_egress_url(body.endpoint_url, allow_private_vpc=(tenant.data_residency_mode != "SYNTHETIC_MVP"))
        secret_path = derive_secret_path(tenant.tenant_id, "storage", "credentials")
        cred_ref = container.secrets.put_secret(secret_path, body.credential_secret)
        cfg = body.model_dump(exclude={"credential_secret"}) | {"credential_ref": cred_ref}
        ok = container.storage.test_connection(cfg)
        if not ok:
            raise FdiProblemError(status=422, error_code="STORAGE_PROBE_FAILED", title="Storage Verification Failed", detail="Unable to verify document repository connectivity.")
        saved = container.tenants.save_storage_config(tenant.tenant_id, cfg)
        return OnboardingStorageResponse(
            storage_config_id=saved["storage_config_id"],
            connection_verified=True,
            object_lock_mode=body.object_lock_mode,
        )

    @app.put(
        "/fdi-core/v1/admin/onboarding/ai-endpoints/{role}",
        response_model=OnboardingAiEndpointResponse,
        tags=["FDI Control Center Onboarding"],
        openapi_extra={"x-fdi-permission": "onboarding:configure"},
    )
    def onboarding_tab3_ai_endpoint(
        request: Request,
        role: Literal["PARSER", "LLM", "VLM", "EMBEDDING"],
        body: OnboardingAiEndpointRequest,
        actor: ActorDep,
    ) -> OnboardingAiEndpointResponse:
        tenant = _require_tenant_admin(request, actor)
        validate_ai_endpoint_policy(
            role=role,
            model_id=body.model_id,
            endpoint_url=body.endpoint_url,
            provider_type=body.provider_type,
            data_residency_mode=tenant.data_residency_mode,
        )
        key_ref = container.secrets.put_secret(derive_secret_path(tenant.tenant_id, "ai", f"{role}_api_key"), body.api_key)
        hmac_ref = (
            container.secrets.put_secret(derive_secret_path(tenant.tenant_id, "ai", f"{role}_hmac"), body.hmac_secret)
            if body.hmac_secret
            else None
        )
        saved = container.tenants.save_ai_endpoint(
            tenant.tenant_id,
            role,
            body.model_dump(exclude={"api_key", "hmac_secret"})
            | {"api_key_ref": key_ref, "hmac_secret_ref": hmac_ref, "egress_check_status": "PASSED", "license_check_status": "PASSED"},
        )
        return OnboardingAiEndpointResponse(
            config_id=saved["config_id"],
            endpoint_role=role,
            model_id=body.model_id,
            egress_check="PASSED",
            license_check="APACHE_2_0_OR_MIT",
        )

    @app.put(
        "/fdi-core/v1/admin/onboarding/defaults",
        response_model=OnboardingDefaultsResponse,
        tags=["FDI Control Center Onboarding"],
        openapi_extra={"x-fdi-permission": "onboarding:configure"},
    )
    def onboarding_tab4_defaults(
        request: Request,
        body: OnboardingDefaultsRequest,
        actor: ActorDep,
    ) -> OnboardingDefaultsResponse:
        tenant = _require_tenant_admin(request, actor)
        res = container.tenants.save_defaults(tenant.tenant_id, body.model_dump())
        return OnboardingDefaultsResponse(**res)

    @app.post(
        "/fdi-core/v1/admin/onboarding/activate",
        response_model=OnboardingActivateResponse,
        tags=["FDI Control Center Onboarding"],
        openapi_extra={"x-fdi-permission": "onboarding:configure"},
    )
    def onboarding_tab6_activate(
        request: Request,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        tenant = _require_tenant_admin(request, actor)
        require_step_up_mfa(actor)
        key = _validate_uuid(idempotency_key)
        req_hash = _hash_payload({"tenant_id": tenant.tenant_id, "action": "activate"})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint="POST:/fdi-core/v1/admin/onboarding/activate", key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)

        try:
            res = container.tenants.activate_tenant(tenant.tenant_id)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint="POST:/fdi-core/v1/admin/onboarding/activate",
                key=key, status_code=200, body=res,
            )
            return JSONResponse(status_code=200, content=res)
        except FdiProblemError:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint="POST:/fdi-core/v1/admin/onboarding/activate", key=key
            )
            raise

    # =========================================================================
    # Group 7: FDI Control Center — Neutral DMN Studio (/fdi-core/v1/admin/dmn-models)
    # =========================================================================
    @app.get(
        "/fdi-core/v1/admin/dmn-models",
        response_model=DmnModelListResponse,
        tags=["FDI Control Center DMN Studio"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def list_dmn_models(
        request: Request,
        actor: ActorDep,
    ) -> DmnModelListResponse:
        tenant = _require_tenant_admin(request, actor, action="dmn:draft")
        records = container.dmn_models.list_models(tenant.tenant_id)
        return DmnModelListResponse(
            models=[
                DmnModelSummary(
                    model_id=r.model_id,
                    model_key=r.model_key,
                    layer=r.layer,  # type: ignore[arg-type]
                    version=r.version,
                    status=r.status,  # type: ignore[arg-type]
                    xml_sha256=r.xml_sha256,
                    is_platform_baseline=r.is_platform_baseline,
                    row_version=r.row_version,
                    has_dry_run_report=r.golden_vector_report is not None,
                )
                for r in records
            ]
        )

    @app.post(
        "/fdi-core/v1/admin/dmn-models/draft",
        response_model=DmnDraftResponse,
        status_code=201,
        tags=["FDI Control Center DMN Studio"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def create_dmn_draft(
        request: Request,
        body: CreateDmnDraftRequest,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        tenant = _require_tenant_admin(request, actor, action="dmn:draft")
        key = _validate_uuid(idempotency_key)
        # Validate XXE safety and <= 2 MiB cap before hashing/storing
        xml_sha, _, _, _, _ = validate_dmn_xml_safe(body.dmn_xml)
        req_hash = _hash_payload({"model_key": body.model_key, "layer": body.layer, "xml_sha256": xml_sha})

        endpoint = "POST:/fdi-core/v1/admin/dmn-models/draft"
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)

        try:
            corr_id = getattr(request.state, "correlation_id", None)
            val = container.dmn_engine.validate_dmn(body.dmn_xml, correlation_id=corr_id)
            if not val.valid:
                raise FdiProblemError(
                    status=422,
                    error_code="DMN_VALIDATION_FAILED",
                    title="DMN Validation Failed",
                    detail="Submitted DMN XML failed schema, FEEL, or decision-table validation.",
                )
            rec = container.dmn_models.create_draft(
                tenant.tenant_id,
                model_key=body.model_key,
                layer=body.layer,
                dmn_xml=body.dmn_xml,
                xml_sha256=val.xml_sha256,
                created_by_actor_id=actor.sub,
            )
            resp = DmnDraftResponse(
                model_id=rec.model_id,
                model_key=rec.model_key,
                layer=rec.layer,  # type: ignore[arg-type]
                version=rec.version,
                status="DRAFT",
                xml_sha256=rec.xml_sha256,
                validation=DmnValidationSummary(
                    valid=val.valid,
                    xml_sha256=val.xml_sha256,
                    model_name=val.model_name,
                    model_namespace=val.model_namespace,
                    decision_count=val.decision_count,
                    input_count=val.input_count,
                    errors=list(val.errors),
                    warnings=list(val.warnings),
                ),
            ).model_dump()
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint,
                key=key, status_code=201, body=resp,
            )
            return JSONResponse(status_code=201, content=resp)
        except FdiProblemError:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key
            )
            raise
        except Exception as exc:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key
            )
            raise FdiProblemError(status=500, error_code="INTERNAL_ERROR", title="Internal Server Error", detail="DMN draft creation failed.") from exc

    @app.post(
        "/fdi-core/v1/admin/dmn-models/{model_id}/dry-run",
        response_model=DmnDryRunResponse,
        tags=["FDI Control Center DMN Studio"],
        openapi_extra={"x-fdi-permission": "dmn:dry_run"},
    )
    def dry_run_dmn_model(
        request: Request,
        model_id: str,
        actor: ActorDep,
    ) -> DmnDryRunResponse:
        tenant = _require_tenant_admin(request, actor, action="dmn:dry_run")
        target = container.dmn_models.get_model(tenant.tenant_id, model_id)
        if target is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")

        baseline = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
        corr_id = getattr(request.state, "correlation_id", None)
        report = run_golden_dry_run(
            engine=container.dmn_engine,
            candidate_xml=target.dmn_xml,
            baseline_xml=baseline.dmn_xml,
            correlation_id=corr_id,
        )
        container.dmn_models.save_dry_run_report(tenant.tenant_id, target.model_id, report)

        return DmnDryRunResponse(
            model_id=target.model_id,
            baseline_model_id=baseline.model_id,
            baseline_xml_sha256=baseline.xml_sha256,
            candidate_xml_sha256=target.xml_sha256,
            validation=DmnValidationSummary(**report["validation"]),
            golden_summary=DmnGoldenSummary(**report["golden_summary"]),
            impact_diff=report["impact_diff"],
        )

    return app


app = create_app()
