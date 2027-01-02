"""FastAPI application factory for Standalone FDI (/fdi-platform/v1 and /fdi-core/v1)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse

from src.fdi_core.adapters.ai_http_adapters import (
    HttpsDoclingParserAdapter,
    HttpsEmbeddingGateway,
    HttpsLlmGateway,
    HttpsVlmGateway,
    deterministic_hash_embedding,
)
from src.fdi_core.adapters.cold_start import ColdStartCoordinator
from src.fdi_core.adapters.kie_dmn_adapter import (
    InMemoryDmnModelRepository,
    LocalReferenceDmnAdapter,
    run_golden_dry_run,
    validate_dmn_xml_safe,
)
from src.fdi_core.adapters.memory_analyst_repo import InMemoryAnalystTrustRepository
from src.fdi_core.adapters.memory_case_repo import InMemoryCaseRuntimeRepository
from src.fdi_core.adapters.memory_governance_repo import InMemoryGovernanceRepository
from src.fdi_core.adapters.presigned_storage import (
    MAX_CASE_DOCUMENT_BYTES,
    InMemoryPresignedStorageAdapter,
)
from src.fdi_core.adapters.webhooks import StandardWebhookEventDeliveryAdapter
from src.fdi_core.errors import FdiProblemError, fdi_problem_handler
from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    DocumentParserPort,
    EmbeddingProviderPort,
    EndpointRole,
    LLMProviderPort,
    VLMProviderPort,
)
from src.fdi_core.ports.analyst_ports import (
    AnalystTrustRepositoryPort,
    EventDeliveryPort,
    WebhookWorkflowPort,
)
from src.fdi_core.ports.case_ports import (
    CaseRuntimeRepositoryPort,
    IngestionWorkflowPort,
    PresignedStoragePort,
)
from src.fdi_core.ports.dmn_port import (
    DecisionAndFormulaPort,
    DmnModelRepositoryPort,
)
from src.fdi_core.ports.governance_ports import (
    GovernanceRepositoryPort,
    GovernanceWorkflowPort,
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
from src.fdi_core.ports.memory_adapters import InMemoryWebhookWorkflowAdapter
from src.fdi_core.schemas.dmn import (
    CreateDmnDraftRequest,
    DmnDraftResponse,
    DmnDryRunResponse,
    DmnGoldenSummary,
    DmnModelListResponse,
    DmnModelSummary,
    DmnValidationSummary,
)
from src.fdi_core.schemas.ingestion import (
    CaseFinancialsResponse,
    CaseListResponse,
    CaseResponse,
    CaseSearchHit,
    CaseSearchRequest,
    CaseSearchResponse,
    ConfirmUploadResponse,
    CounterpartyListResponse,
    CounterpartyResponse,
    CreateCaseRequest,
    CreateCounterpartyRequest,
    DocumentListResponse,
    DocumentSummary,
    EndpointReadinessItem,
    EndpointStatusListResponse,
    JobListResponse,
    JobResponse,
    JobStepResponse,
    PeriodFinancialsResponse,
    UploadIntentRequest,
    UploadIntentResponse,
    ViewerUrlResponse,
    WarmupAcceptedResponse,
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
from src.fdi_core.security.http_guards import paginate_items
from src.fdi_core.security.validators import (
    derive_secret_path,
    validate_ai_endpoint_policy,
    validate_egress_url,
    validate_tenant_slug,
)
from src.fdi_core.workflows.activities import InMemoryIngestionWorkflowAdapter
from src.fdi_core.workflows.governance_workflows import (
    GovernanceActivities,
    InMemoryGovernanceWorkflowAdapter,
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
    policy_authorizer: Callable[..., bool] = evaluate_policy_local
    dmn_engine: DecisionAndFormulaPort = field(default_factory=LocalReferenceDmnAdapter)
    dmn_models: DmnModelRepositoryPort = field(default_factory=InMemoryDmnModelRepository)
    cases: CaseRuntimeRepositoryPort = field(default_factory=InMemoryCaseRuntimeRepository)
    presigned_storage: PresignedStoragePort = field(default_factory=InMemoryPresignedStorageAdapter)
    ingestion_workflow: IngestionWorkflowPort = field(default_factory=InMemoryIngestionWorkflowAdapter)
    cold_start: ColdStartCoordinator = field(default_factory=ColdStartCoordinator)
    parser: DocumentParserPort = field(default_factory=HttpsDoclingParserAdapter)
    llm: LLMProviderPort = field(default_factory=HttpsLlmGateway)
    vlm: VLMProviderPort = field(default_factory=HttpsVlmGateway)
    embedder: EmbeddingProviderPort = field(default_factory=HttpsEmbeddingGateway)
    endpoint_configs: dict[tuple[str, EndpointRole], AiEndpointConfig] = field(default_factory=dict)
    default_bucket: str = "fdi-mvp1-documents"
    analyst: AnalystTrustRepositoryPort = field(default_factory=InMemoryAnalystTrustRepository)
    events: EventDeliveryPort = field(default_factory=StandardWebhookEventDeliveryAdapter)
    webhook_workflow: WebhookWorkflowPort = field(default_factory=InMemoryWebhookWorkflowAdapter)
    governance: GovernanceRepositoryPort = field(default=None)  # type: ignore[assignment]
    governance_workflow: GovernanceWorkflowPort = field(default=None)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.governance is None:
            if (
                isinstance(self.dmn_models, InMemoryDmnModelRepository)
                and isinstance(self.cases, InMemoryCaseRuntimeRepository)
                and isinstance(self.analyst, InMemoryAnalystTrustRepository)
            ):
                self.governance = InMemoryGovernanceRepository(
                    dmn_models=self.dmn_models,
                    cases=self.cases,
                    analyst=self.analyst,
                )
            else:
                self.governance = InMemoryGovernanceRepository(
                    dmn_models=InMemoryDmnModelRepository(),
                    cases=InMemoryCaseRuntimeRepository(),
                    analyst=InMemoryAnalystTrustRepository(),
                )
        if self.governance_workflow is None:
            acts = GovernanceActivities(
                tenants=self.tenants,
                cases=self.cases,
                analyst=self.analyst,
                governance=self.governance,
                dmn_engine=self.dmn_engine,
                presigned_storage=self.presigned_storage,
                bucket_resolver=lambda tid: str(
                    (self.tenants.get_storage_config(tid) or {}).get("repository_name") or self.default_bucket
                ),
            )
            self.governance_workflow = InMemoryGovernanceWorkflowAdapter(activities=acts)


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
    container: AppContainer = request.app.state.container
    return container.actor_resolver(request)


ActorDep = Annotated[ActorPrincipal, Depends(_resolve_actor)]
IdemKeyDep = Annotated[str | None, Header(alias="Idempotency-Key")]


def create_app(container: AppContainer | None = None) -> FastAPI:
    from src.fdi_core.config import settings
    from src.fdi_core.workflows.worker_main import EmbeddedTemporalWorkerRegistry

    if container is None:
        from src.fdi_core.runtime import build_live_container, build_memory_container

        container = (
            build_live_container(settings)
            if settings.runtime_mode == "live"
            else build_memory_container()
        )

    embedded_workers = (
        EmbeddedTemporalWorkerRegistry(
            container=container,
            temporal_address=settings.temporal_address,
            task_queue=settings.temporal_task_queue,
        )
        if settings.embedded_worker_enabled
        else None
    )

    @contextlib.asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if embedded_workers is not None:
            with contextlib.suppress(Exception):
                embedded_workers.start_for_active_tenants()
        try:
            yield
        finally:
            if embedded_workers is not None:
                embedded_workers.shutdown()

    app = FastAPI(
        title="Standalone FDI (fdi_core) API",
        version="1.0.0",
        description="Sovereign Financial Document Intelligence — Platform Control Plane (/fdi-platform/v1) & Tenant Runtime (/fdi-core/v1).",
        lifespan=_lifespan,
    )
    app.state.container = container
    app.state.embedded_workers = embedded_workers
    app.add_exception_handler(FdiProblemError, fdi_problem_handler)  # type: ignore[arg-type]

    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        corr_id = request.headers.get("x-correlation-id") or str(uuid.uuid4())
        traceparent = request.headers.get("traceparent")
        request.state.correlation_id = corr_id
        request.state.traceparent = traceparent
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = corr_id
        if traceparent:
            response.headers["traceparent"] = traceparent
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
        request: Request,
        body: CreateTenantRequest,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        require_step_up_mfa(actor)
        if not container.policy_authorizer(
            plane="platform",
            action="tenant:create",
            actor=actor,
            correlation_id=getattr(request.state, "correlation_id", None),
        ):
            raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Platform operator role required.")
        key = _validate_uuid(idempotency_key)
        validate_tenant_slug(body.tenant_slug)
        if not settings.worm_envelope_encryption_enabled and body.data_residency_mode != "SYNTHETIC_MVP":
            raise FdiProblemError(
                status=422,
                error_code="ENCRYPTION_REQUIRED_FOR_REAL_DATA",
                title="Envelope Encryption Required",
                detail="Only SYNTHETIC_MVP tenants are permitted until Sprint 7 WORM envelope encryption is active.",
            )
        req_hash = _hash_payload(body.model_dump())

        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id="platform", principal=actor.sub, endpoint="POST:/fdi-platform/v1/tenants", key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)

        created_tenant = None
        realm_created = False
        try:
            ctx = container.tenants.create_tenant(body.model_dump())
            created_tenant = ctx
            container.idp.provision_realm(ctx.tenant_slug, body.first_admin_email)
            realm_created = True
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
            if realm_created and created_tenant is not None:
                with contextlib.suppress(Exception):
                    container.idp.delete_realm_rollback(created_tenant.keycloak_realm)
            if created_tenant is not None:
                with contextlib.suppress(Exception):
                    container.tenants.delete_tenant_rollback(created_tenant.tenant_id)
            container.idempotency.release_on_server_error(
                tenant_id="platform", principal=actor.sub, endpoint="POST:/fdi-platform/v1/tenants", key=key
            )
            raise
        except Exception as exc:
            if realm_created and created_tenant is not None:
                with contextlib.suppress(Exception):
                    container.idp.delete_realm_rollback(created_tenant.keycloak_realm)
            if created_tenant is not None:
                with contextlib.suppress(Exception):
                    container.tenants.delete_tenant_rollback(created_tenant.tenant_id)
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
        request: Request,
        tenant_id: str,
        body: TenantLifecycleRequest,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        require_step_up_mfa(actor)
        if not container.policy_authorizer(
            plane="platform",
            action="tenant:suspend",
            actor=actor,
            correlation_id=getattr(request.state, "correlation_id", None),
        ):
            raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Platform operator role required.")
        endpoint = f"POST:/fdi-platform/v1/tenants/{tenant_id}/suspend"
        idem_k = _validate_uuid(idempotency_key) if idempotency_key is not None else None
        if idem_k is not None:
            state, cached_status, cached_body = container.idempotency.acquire(
                tenant_id="platform", principal=actor.sub, endpoint=endpoint, key=idem_k, request_hash=_hash_payload(body.model_dump())
            )
            if state == "REPLAY" and cached_status is not None and cached_body is not None:
                return JSONResponse(status_code=cached_status, content=cached_body)
        try:
            if body.second_operator_actor_id and body.second_operator_actor_id == actor.sub:
                raise FdiProblemError(
                    status=403,
                    error_code="FOUR_EYES_SOD_VIOLATION",
                    title="Separation of Duties Violation",
                    detail="second_operator_actor_id must differ from executing operator.",
                )
            cur = container.tenants.get_by_id(tenant_id)
            if cur is not None:
                with contextlib.suppress(Exception):
                    container.idp.disable_realm(cur.keycloak_realm)
            updated = container.tenants.update_tenant_status(tenant_id, "SUSPENDED")
            with contextlib.suppress(Exception):
                container.analyst.append_audit_entry(
                    updated.tenant_id,
                    case_id=None,
                    entity_type="TENANT_SUSPENDED",
                    entity_id=updated.tenant_id,
                    who_actor_id=actor.sub,
                    who_role="PLATFORM_OPERATOR",
                    old_value=cur.status if cur else None,
                    new_value="SUSPENDED",
                    why_rationale=body.rationale,
                    where_provenance={"second_operator_actor_id": body.second_operator_actor_id},
                    materiality_flag=True,
                    dual_control_approver_actor_id=body.second_operator_actor_id,
                )
            resp = TenantLifecycleResponse(tenant_id=updated.tenant_id, status="SUSPENDED").model_dump()
            if idem_k is not None:
                container.idempotency.complete(
                    tenant_id="platform", principal=actor.sub, endpoint=endpoint, key=idem_k, status_code=200, body=resp
                )
            return JSONResponse(status_code=200, content=resp)
        except Exception:
            if idem_k is not None:
                container.idempotency.release_on_server_error(
                    tenant_id="platform", principal=actor.sub, endpoint=endpoint, key=idem_k
                )
            raise

    # =========================================================================
    # Group 1: FDI Control Center 6-Tab Onboarding (/fdi-core/v1/admin/onboarding/*)
    # =========================================================================
    def _require_tenant_admin(request: Request, actor: ActorPrincipal, action: str = "onboarding:configure"):
        tenant = resolve_host_tenant(request, container.tenants)
        if not container.policy_authorizer(
            plane="tenant",
            action=action,
            actor=actor,
            resource_tenant_slug=tenant.tenant_slug,
            correlation_id=getattr(request.state, "correlation_id", None),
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
        if body.provision_mode == "AUTO_CREATE" and not container.storage.ensure_bucket_and_prefix(cfg):
            raise FdiProblemError(status=422, error_code="STORAGE_PROVISION_FAILED", title="Storage Provisioning Failed", detail="Unable to auto-create tenant bucket or prefix.")
        ok = container.storage.test_connection(cfg)
        if not ok:
            raise FdiProblemError(status=422, error_code="STORAGE_PROBE_FAILED", title="Storage Verification Failed", detail="Unable to verify document repository connectivity.")
        if tenant.status == "ACTIVE" and tenant.sod_enforced:
            appr = container.analyst.create_approval_request(
                tenant.tenant_id,
                case_id=None,
                portfolio_id=None,
                request_type="CONFIG_CHANGE",
                required_checker_role="CREDIT_RISK_OFFICER",
                target_entity_type="STORAGE_CONFIG",
                target_entity_id=str(uuid.uuid4()),
                diff_summary={"target_entity_type": "STORAGE_CONFIG", "action": "UPSERT", "payload": cfg},
                maker_actor_id=actor.sub,
                maker_role="ADMIN",
            )
            return JSONResponse(
                status_code=202,
                content={
                    "status": "PENDING_APPROVAL",
                    "approval_id": appr.approval_id,
                    "request_type": "CONFIG_CHANGE",
                    "required_checker_role": "CREDIT_RISK_OFFICER",
                    "target_entity_type": "STORAGE_CONFIG",
                    "detail": "Post-go-live storage change staged for Credit Risk Officer 4-eyes approval.",
                },
            )  # type: ignore[return-value]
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
            zero_retention_attested=body.zero_retention_attested,
            eu_region_verified=body.eu_region_verified,
        )
        key_ref = container.secrets.put_secret(derive_secret_path(tenant.tenant_id, "ai", f"{role}_api_key"), body.api_key)
        hmac_ref = (
            container.secrets.put_secret(derive_secret_path(tenant.tenant_id, "ai", f"{role}_hmac"), body.hmac_secret)
            if body.hmac_secret
            else None
        )
        ai_payload = (
            body.model_dump(exclude={"api_key", "hmac_secret"})
            | {"api_key_ref": key_ref, "hmac_secret_ref": hmac_ref, "egress_check_status": "PASSED", "license_check_status": "PASSED"}
        )
        if tenant.status == "ACTIVE" and tenant.sod_enforced:
            appr = container.analyst.create_approval_request(
                tenant.tenant_id,
                case_id=None,
                portfolio_id=None,
                request_type="CONFIG_CHANGE",
                required_checker_role="CREDIT_RISK_OFFICER",
                target_entity_type="AI_ENDPOINT",
                target_entity_id=str(uuid.uuid4()),
                diff_summary={"target_entity_type": "AI_ENDPOINT", "action": "UPSERT", "role": role, "payload": ai_payload},
                maker_actor_id=actor.sub,
                maker_role="ADMIN",
            )
            return JSONResponse(
                status_code=202,
                content={
                    "status": "PENDING_APPROVAL",
                    "approval_id": appr.approval_id,
                    "request_type": "CONFIG_CHANGE",
                    "required_checker_role": "CREDIT_RISK_OFFICER",
                    "target_entity_type": "AI_ENDPOINT",
                    "detail": f"Post-go-live AI endpoint ({role}) change staged for Credit Risk Officer 4-eyes approval.",
                },
            )  # type: ignore[return-value]
        saved = container.tenants.save_ai_endpoint(
            tenant.tenant_id,
            role,
            ai_payload,
        )
        ep_cfg = AiEndpointConfig(
            tenant_id=tenant.tenant_id,
            endpoint_role=role,
            provider_type=body.provider_type,
            endpoint_url=body.endpoint_url,
            model_id=body.model_id,
            api_key=body.api_key,
            hmac_secret=body.hmac_secret,
            timeout_s=body.timeout_s,
            max_cold_start_wait_s=body.max_cold_start_wait_s,
        )
        container.endpoint_configs[(tenant.tenant_id, role)] = ep_cfg
        container.cold_start.register_endpoint(ep_cfg, initial_state="COLD")
        return OnboardingAiEndpointResponse(
            config_id=saved["config_id"],
            endpoint_role=role,
            model_id=body.model_id,
            egress_check="PASSED",
            license_check="APACHE_2_0_OR_MIT",
            zero_retention_attested=body.zero_retention_attested,
            eu_region_verified=body.eu_region_verified,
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
        res = container.tenants.save_defaults(
            tenant.tenant_id, {**body.model_dump(), "country_code": tenant.country_code}
        )
        assert container.governance is not None
        pack_key = str(res.get("baseline_pack_key") or "neutral-health-ifrs")
        if isinstance(container.dmn_models, InMemoryDmnModelRepository):
            tpl = container.governance.get_platform_template(pack_key)
            if tpl is not None:
                draft = container.governance.create_dmn_draft_with_lineage(
                    tenant.tenant_id,
                    model_key=tpl.template_key,
                    layer="NEUTRAL_HEALTH",
                    dmn_xml=tpl.dmn_xml,
                    xml_sha256=tpl.xml_sha256,
                    created_by_actor_id="platform:seed",
                    platform_template_key=tpl.template_key,
                    platform_template_version=tpl.version,
                    platform_release_tag=tpl.release_tag,
                )
                container.governance.activate_dmn_model(
                    tenant.tenant_id, draft.model_id, approved_by_actor_id="platform:seed"
                )
        suite = container.governance.get_benchmark_suite(tenant.tenant_id)
        suite["target_segments"] = list(body.target_segments)
        suite["dry_run_tolerance_pct"] = str(body.dry_run_tolerance_pct)
        container.governance.save_benchmark_suite(tenant.tenant_id, suite)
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
        if not settings.worm_envelope_encryption_enabled and tenant.data_residency_mode != "SYNTHETIC_MVP":
            raise FdiProblemError(
                status=422,
                error_code="ENCRYPTION_REQUIRED_FOR_REAL_DATA",
                title="Envelope Encryption Required",
                detail="Only SYNTHETIC_MVP tenants may be activated until Sprint 7 WORM envelope encryption is active.",
            )
        key = _validate_uuid(idempotency_key)
        req_hash = _hash_payload({"tenant_id": tenant.tenant_id, "action": "activate"})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint="POST:/fdi-core/v1/admin/onboarding/activate", key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)

        try:
            assert container.governance_workflow is not None
            corr_id = str(getattr(request.state, "correlation_id", str(uuid.uuid4())))
            _wf_id, res = container.governance_workflow.start_go_live_workflow(
                tenant_id=tenant.tenant_id,
                tenant_slug=tenant.tenant_slug,
                correlation_id=corr_id,
            )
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
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> DmnModelListResponse:
        tenant = _require_tenant_admin(request, actor, action="dmn:draft")
        records = container.dmn_models.list_models(tenant.tenant_id)
        page, next_cursor = paginate_items(records, limit=limit, cursor=cursor)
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
                for r in page
            ],
            next_cursor=next_cursor,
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
        assert container.governance is not None
        suite = container.governance.get_benchmark_suite(tenant.tenant_id)
        if suite.get("profiles") and report["validation"]["valid"]:
            from src.fdi_core.validation.benchmark_and_prompts import (
                run_champion_vs_challenger,
            )

            champ_xml = baseline.dmn_xml
            if target.layer == "POLICY_OVERLAY":
                act_ovl = container.governance.get_active_policy_overlay_dmn(tenant.tenant_id)
                if act_ovl is not None:
                    champ_xml = act_ovl.dmn_xml
            report["benchmark_diff"] = run_champion_vs_challenger(
                champion_xml=champ_xml,
                challenger_xml=target.dmn_xml,
                dmn_engine=container.dmn_engine,
                profiles=list(suite["profiles"]),
                tolerance_pct=str(suite.get("dry_run_tolerance_pct") or "2.0"),
                layer=target.layer,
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

    # =========================================================================
    # Group 2 & 3: Corporate Counterparties, Cases, Presigned S3 Intake & Jobs
    # =========================================================================
    def _authorize_tenant_action(
        request: Request,
        actor: ActorPrincipal,
        action: str,
        *,
        portfolio_id: str | None = None,
    ):
        tenant = resolve_host_tenant(request, container.tenants)
        # Q6: Uniform 404 on object-level tenant/portfolio wall mismatch; 403 on role/scope/SoD denies
        if actor.tenant_slug != tenant.tenant_slug:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        if portfolio_id is not None and "AUDITOR" not in actor.roles and portfolio_id not in actor.allowed_portfolios:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        if not container.policy_authorizer(
            plane="tenant",
            action=action,
            actor=actor,
            resource_tenant_slug=tenant.tenant_slug,
            resource_portfolio_id=portfolio_id,
            correlation_id=getattr(request.state, "correlation_id", None),
        ):
            raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Insufficient role or scope for this action.")
        return tenant

    def _allowed_portfolios(actor: ActorPrincipal) -> frozenset[str] | None:
        return None if "AUDITOR" in actor.roles else actor.allowed_portfolios

    def _tenant_bucket(tenant_id: str) -> str:
        cfg = container.tenants.get_storage_config(tenant_id)
        if cfg and cfg.get("repository_name"):
            return str(cfg["repository_name"])
        return container.default_bucket

    def _hydrate_tenant_ai_endpoints(tenant_id: str) -> None:
        has_any = any(tid == tenant_id for (tid, _r) in container.endpoint_configs)
        if has_any:
            return
        for row in container.tenants.list_ai_endpoints(tenant_id):
            r_role: EndpointRole = row["endpoint_role"]
            api_key = container.secrets.get_secret(str(row["api_key_ref"])) or ""
            hmac_ref = row.get("hmac_secret_ref")
            hmac_sec = container.secrets.get_secret(str(hmac_ref)) if hmac_ref else None
            ep_cfg = AiEndpointConfig(
                tenant_id=tenant_id,
                endpoint_role=r_role,
                provider_type=str(row["provider_type"]),
                endpoint_url=str(row["endpoint_url"]),
                model_id=str(row["model_id"]),
                api_key=api_key,
                hmac_secret=hmac_sec,
                timeout_s=int(row.get("timeout_s", 120)),
                max_cold_start_wait_s=int(row.get("max_cold_start_wait_s", 180)),
            )
            container.endpoint_configs[(tenant_id, r_role)] = ep_cfg
            container.cold_start.register_endpoint(ep_cfg, initial_state="COLD")

    def _to_job_response(j) -> JobResponse:
        return JobResponse(
            job_id=j.job_id,
            job_type=j.job_type,
            case_id=j.case_id,
            document_id=j.document_id,
            temporal_workflow_id=j.temporal_workflow_id,
            correlation_id=j.correlation_id,
            status=j.status,
            current_step=j.current_step,
            progress_pct=j.progress_pct,
            heartbeat_at=j.heartbeat_at,
            error_code=j.error_code,
            error_summary=j.error_summary,
            steps=[
                JobStepResponse(
                    step_seq=s.step_seq,
                    step_name=s.step_name,
                    status=s.status,
                    duration_ms=s.duration_ms,
                    metadata=dict(s.metadata),
                )
                for s in j.steps
            ],
        )

    @app.get(
        "/fdi-core/v1/counterparties",
        response_model=CounterpartyListResponse,
        tags=["Counterparties & Cases"],
        openapi_extra={"x-fdi-permission": "case:read"},
    )
    def list_counterparties(
        request: Request,
        actor: ActorDep,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> CounterpartyListResponse:
        tenant = _authorize_tenant_action(request, actor, "case:read")
        items = container.cases.list_counterparties(tenant.tenant_id, _allowed_portfolios(actor))
        page, next_cursor = paginate_items(items, limit=limit, cursor=cursor)
        return CounterpartyListResponse(
            counterparties=[
                CounterpartyResponse(
                    counterparty_id=c.counterparty_id,
                    legal_name=c.legal_name,
                    entity_type=c.entity_type,
                    country_code=c.country_code,
                    portfolio_id=c.portfolio_id,
                    external_ref=c.external_ref,
                    registration_number=c.registration_number,
                    company_registration_date=c.company_registration_date,
                    nace_code=c.nace_code,
                )
                for c in page
            ],
            next_cursor=next_cursor,
        )

    @app.post(
        "/fdi-core/v1/counterparties",
        response_model=CounterpartyResponse,
        status_code=201,
        tags=["Counterparties & Cases"],
        openapi_extra={"x-fdi-permission": "case:create"},
    )
    def create_counterparty(
        request: Request,
        body: CreateCounterpartyRequest,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        tenant = _authorize_tenant_action(request, actor, "case:create", portfolio_id=body.portfolio_id)
        key = _validate_uuid(idempotency_key)
        endpoint = "POST:/fdi-core/v1/counterparties"
        req_hash = _hash_payload(body.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)
        try:
            rec = container.cases.create_counterparty(tenant.tenant_id, body.model_dump())
            resp = CounterpartyResponse(
                counterparty_id=rec.counterparty_id,
                legal_name=rec.legal_name,
                entity_type=rec.entity_type,
                country_code=rec.country_code,
                portfolio_id=rec.portfolio_id,
                external_ref=rec.external_ref,
                registration_number=rec.registration_number,
                company_registration_date=rec.company_registration_date,
                nace_code=rec.nace_code,
            ).model_dump()
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, status_code=201, body=resp
            )
            return JSONResponse(status_code=201, content=resp)
        except Exception:
            container.idempotency.release_on_server_error(tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key)
            raise

    @app.get(
        "/fdi-core/v1/cases",
        response_model=CaseListResponse,
        tags=["Counterparties & Cases"],
        openapi_extra={"x-fdi-permission": "case:read"},
    )
    def list_cases(
        request: Request,
        actor: ActorDep,
        external_case_ref: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> CaseListResponse:
        tenant = _authorize_tenant_action(request, actor, "case:read")
        items = container.cases.list_cases(tenant.tenant_id, _allowed_portfolios(actor), external_case_ref=external_case_ref)
        page, next_cursor = paginate_items(items, limit=limit, cursor=cursor)
        return CaseListResponse(
            cases=[
                CaseResponse(
                    case_id=c.case_id,
                    counterparty_id=c.counterparty_id,
                    portfolio_id=c.portfolio_id,
                    status=c.status,
                    external_case_ref=c.external_case_ref,
                    requested_periods=list(c.requested_periods),
                    overlay_enabled=c.overlay_enabled,
                    row_version=c.row_version,
                )
                for c in page
            ],
            next_cursor=next_cursor,
        )

    @app.post(
        "/fdi-core/v1/cases",
        response_model=CaseResponse,
        status_code=201,
        tags=["Counterparties & Cases"],
        openapi_extra={"x-fdi-permission": "case:create"},
    )
    def create_case(
        request: Request,
        body: CreateCaseRequest,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        tenant = _authorize_tenant_action(request, actor, "case:create")
        cp = container.cases.get_counterparty(tenant.tenant_id, body.counterparty_id)
        if cp is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        _authorize_tenant_action(request, actor, "case:create", portfolio_id=cp.portfolio_id)
        key = _validate_uuid(idempotency_key)
        endpoint = "POST:/fdi-core/v1/cases"
        req_hash = _hash_payload(body.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)
        try:
            case_payload = body.model_dump()
            # G-13: Automatically pin the tenant's single ACTIVE policy pack at case creation
            if container.governance is not None:
                active_pp = container.governance.get_active_policy_pack(tenant.tenant_id)
                if active_pp is not None:
                    case_payload["pinned_policy_pack_id"] = active_pp.policy_pack_id
            rec = container.cases.create_case(tenant.tenant_id, case_payload, created_by=actor.sub)
            resp = CaseResponse(
                case_id=rec.case_id,
                counterparty_id=rec.counterparty_id,
                portfolio_id=rec.portfolio_id,
                status=rec.status,
                external_case_ref=rec.external_case_ref,
                requested_periods=list(rec.requested_periods),
                overlay_enabled=rec.overlay_enabled,
                row_version=rec.row_version,
            ).model_dump()
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, status_code=201, body=resp
            )
            return JSONResponse(status_code=201, content=resp)
        except Exception:
            container.idempotency.release_on_server_error(tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key)
            raise

    @app.post(
        "/fdi-core/v1/cases/{case_id}/documents/upload-intent",
        response_model=UploadIntentResponse,
        status_code=201,
        tags=["Document Intake"],
        openapi_extra={"x-fdi-permission": "document:upload"},
    )
    def create_document_upload_intent(
        request: Request,
        case_id: str,
        body: UploadIntentRequest,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        tenant = _authorize_tenant_action(request, actor, "document:upload")
        case = container.cases.get_case(tenant.tenant_id, case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        _authorize_tenant_action(request, actor, "document:upload", portfolio_id=case.portfolio_id)

        key = _validate_uuid(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/documents/upload-intent"
        req_hash = _hash_payload(body.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)

        try:
            from src.fdi_core.extraction.doc_metadata import classify_doc_class

            resolved_doc_class = body.doc_class or classify_doc_class(body.file_name)
            doc, reused = container.cases.create_or_reuse_document_intent(
                tenant.tenant_id,
                tenant_slug=tenant.tenant_slug,
                case=case,
                original_file_name=body.file_name,
                size_bytes=body.size_bytes,
                sha256=body.sha256,
                mime_type=body.mime_type,
                doc_category=body.doc_category,
                doc_class=resolved_doc_class,
                scenario=body.scenario,
                assurance_type=body.assurance_type,
            )
            policy = container.presigned_storage.create_presigned_post(
                bucket=_tenant_bucket(tenant.tenant_id),
                object_key=doc.storage_object_key,
                content_type=doc.mime_type,
                max_bytes=MAX_CASE_DOCUMENT_BYTES,
                sha256_hex=doc.sha256,
                expires_in_s=600,
            )
            resp = UploadIntentResponse(
                document_id=doc.document_id,
                reused_failed_document=reused,
                upload_url=policy.url,
                upload_fields=policy.fields,
                max_bytes=policy.max_bytes,
                expires_in_s=policy.expires_in_s,
            ).model_dump()
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, status_code=201, body=resp
            )
            return JSONResponse(status_code=201, content=resp)
        except Exception:
            container.idempotency.release_on_server_error(tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key)
            raise

    @app.post(
        "/fdi-core/v1/cases/{case_id}/documents/{document_id}/confirm",
        response_model=ConfirmUploadResponse,
        status_code=202,
        tags=["Document Intake"],
        openapi_extra={"x-fdi-permission": "document:upload"},
    )
    def confirm_document_upload(
        request: Request,
        case_id: str,
        document_id: str,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        tenant = _authorize_tenant_action(request, actor, "document:upload")
        case = container.cases.get_case(tenant.tenant_id, case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        _authorize_tenant_action(request, actor, "document:upload", portfolio_id=case.portfolio_id)
        doc = container.cases.get_document(tenant.tenant_id, case_id, document_id)
        if doc is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")

        key = _validate_uuid(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/documents/{document_id}/confirm"
        req_hash = _hash_payload({"case_id": case_id, "document_id": document_id})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)

        try:
            meta = container.presigned_storage.inspect_uploaded_object(
                bucket=_tenant_bucket(tenant.tenant_id),
                object_key=doc.storage_object_key,
            )
            if not meta.exists:
                raise FdiProblemError(
                    status=422,
                    error_code="UPLOAD_OBJECT_MISSING",
                    title="Upload Incomplete",
                    detail="Uploaded document object was not found in quarantine storage.",
                )
            if meta.size_bytes > MAX_CASE_DOCUMENT_BYTES:
                raise FdiProblemError(
                    status=413,
                    error_code="OBJECT_TOO_LARGE",
                    title="Payload Too Large",
                    detail="Uploaded file exceeds the 100 MiB document limit.",
                )
            if meta.sha256_hex and meta.sha256_hex.lower() != doc.sha256.lower():
                container.cases.update_document_status(tenant.tenant_id, doc.document_id, upload_status="QUARANTINED")
                raise FdiProblemError(
                    status=422,
                    error_code="UPLOAD_SHA256_MISMATCH",
                    title="Integrity Verification Failed",
                    detail="Uploaded file SHA-256 digest does not match declared upload intent.",
                )

            container.cases.update_document_status(
                tenant.tenant_id, doc.document_id, upload_status="UPLOADED", size_bytes=meta.size_bytes
            )
            corr_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
            provisional_job = container.cases.create_job(
                tenant.tenant_id,
                job_type="CASE_DOCUMENT",
                case_id=case_id,
                document_id=doc.document_id,
                temporal_workflow_id="pending",
                correlation_id=corr_id,
                created_by=actor.sub,
            )
            if embedded_workers is not None:
                embedded_workers.ensure_namespace_worker(tenant.temporal_namespace)
            wf_id = container.ingestion_workflow.start_document_ingestion(
                tenant_id=tenant.tenant_id,
                temporal_namespace=tenant.temporal_namespace,
                case_id=case_id,
                document_id=doc.document_id,
                job_id=provisional_job.job_id,
                correlation_id=corr_id,
            )
            provisional_job = container.cases.update_job(
                tenant.tenant_id,
                provisional_job.job_id,
                status=provisional_job.status,
                current_step=provisional_job.current_step,
                progress_pct=provisional_job.progress_pct,
                temporal_workflow_id=wf_id,
            )

            resp = ConfirmUploadResponse(
                document_id=doc.document_id,
                upload_status="UPLOADED",
                job_id=provisional_job.job_id,
                job_status="QUEUED",
                temporal_workflow_id=wf_id,
            ).model_dump()
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, status_code=202, body=resp
            )
            return JSONResponse(status_code=202, content=resp)
        except Exception:
            container.idempotency.release_on_server_error(tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key)
            raise

    @app.get(
        "/fdi-core/v1/cases/{case_id}/documents",
        response_model=DocumentListResponse,
        tags=["Document Intake"],
        openapi_extra={"x-fdi-permission": "document:read"},
    )
    def list_case_documents(
        request: Request,
        case_id: str,
        actor: ActorDep,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> DocumentListResponse:
        tenant = _authorize_tenant_action(request, actor, "document:read")
        case = container.cases.get_case(tenant.tenant_id, case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        _authorize_tenant_action(request, actor, "document:read", portfolio_id=case.portfolio_id)
        docs = container.cases.list_documents(tenant.tenant_id, case_id)
        page, next_cursor = paginate_items(docs, limit=limit, cursor=cursor)
        return DocumentListResponse(
            documents=[
                DocumentSummary(
                    document_id=d.document_id,
                    original_file_name=d.original_file_name,
                    size_bytes=d.size_bytes,
                    sha256=d.sha256,
                    mime_type=d.mime_type,
                    upload_status=d.upload_status,
                    doc_category=d.doc_category,
                    doc_class=d.doc_class,
                    scenario=d.scenario,
                    assurance_type=d.assurance_type,
                    page_count=d.page_count,
                    integrity_status=d.integrity_status,
                )
                for d in page
            ],
            next_cursor=next_cursor,
        )

    @app.get(
        "/fdi-core/v1/cases/{case_id}/documents/{document_id}/viewer-url",
        response_model=ViewerUrlResponse,
        tags=["Document Intake"],
        openapi_extra={"x-fdi-permission": "document:read"},
    )
    def get_document_viewer_url(request: Request, case_id: str, document_id: str, actor: ActorDep) -> ViewerUrlResponse:
        tenant = _authorize_tenant_action(request, actor, "document:read")
        case = container.cases.get_case(tenant.tenant_id, case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        _authorize_tenant_action(request, actor, "document:read", portfolio_id=case.portfolio_id)
        doc = container.cases.get_document(tenant.tenant_id, case_id, document_id)
        if doc is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        url = container.presigned_storage.create_presigned_viewer_url(
            bucket=_tenant_bucket(tenant.tenant_id),
            object_key=doc.storage_object_key,
            expires_in_s=300,
        )
        return ViewerUrlResponse(document_id=doc.document_id, viewer_url=url, expires_in_s=300)

    @app.get(
        "/fdi-core/v1/jobs",
        response_model=JobListResponse,
        tags=["Durable Jobs"],
        openapi_extra={"x-fdi-permission": "job:read"},
    )
    def list_jobs(
        request: Request,
        actor: ActorDep,
        case_id: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> JobListResponse:
        tenant = _authorize_tenant_action(request, actor, "job:read")
        if case_id is not None:
            case = container.cases.get_case(tenant.tenant_id, case_id)
            if case is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
            _authorize_tenant_action(request, actor, "job:read", portfolio_id=case.portfolio_id)
        jobs = container.cases.list_jobs(tenant.tenant_id, case_id=case_id)
        page, next_cursor = paginate_items(jobs, limit=limit, cursor=cursor)
        return JobListResponse(jobs=[_to_job_response(j) for j in page], next_cursor=next_cursor)

    @app.get(
        "/fdi-core/v1/jobs/{job_id}",
        response_model=JobResponse,
        tags=["Durable Jobs"],
        openapi_extra={"x-fdi-permission": "job:read"},
    )
    def get_job(request: Request, job_id: str, actor: ActorDep) -> JobResponse:
        tenant = _authorize_tenant_action(request, actor, "job:read")
        job = container.cases.get_job(tenant.tenant_id, job_id)
        if job is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        if job.case_id:
            case = container.cases.get_case(tenant.tenant_id, job.case_id)
            if case is not None:
                _authorize_tenant_action(request, actor, "job:read", portfolio_id=case.portfolio_id)
        return _to_job_response(job)

    @app.post(
        "/fdi-core/v1/jobs/{job_id}/retry",
        response_model=JobResponse,
        status_code=202,
        tags=["Durable Jobs"],
        openapi_extra={"x-fdi-permission": "job:manage"},
    )
    def retry_job(
        request: Request,
        job_id: str,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        tenant = _authorize_tenant_action(request, actor, "job:manage")
        orig = container.cases.get_job(tenant.tenant_id, job_id)
        if orig is None or orig.case_id is None or orig.document_id is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        case = container.cases.get_case(tenant.tenant_id, orig.case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        _authorize_tenant_action(request, actor, "job:manage", portfolio_id=case.portfolio_id)
        if orig.status not in {"FAILED", "CANCELLED"}:
            raise FdiProblemError(
                status=409,
                error_code="JOB_NOT_RETRYABLE",
                title="Conflict",
                detail="Only FAILED or CANCELLED jobs may be retried.",
            )

        key = _validate_uuid(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/jobs/{job_id}/retry"
        req_hash = _hash_payload({"retry_of": job_id})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, request_hash=req_hash
        )
        if state == "REPLAY" and cached_status is not None and cached_body is not None:
            return JSONResponse(status_code=cached_status, content=cached_body)

        try:
            corr_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
            new_job = container.cases.create_job(
                tenant.tenant_id,
                job_type=orig.job_type,
                case_id=orig.case_id,
                document_id=orig.document_id,
                temporal_workflow_id="pending",
                correlation_id=corr_id,
                created_by=actor.sub,
            )
            if embedded_workers is not None:
                embedded_workers.ensure_namespace_worker(tenant.temporal_namespace)
            wf_id = container.ingestion_workflow.start_document_ingestion(
                tenant_id=tenant.tenant_id,
                temporal_namespace=tenant.temporal_namespace,
                case_id=orig.case_id,
                document_id=orig.document_id,
                job_id=new_job.job_id,
                correlation_id=corr_id,
            )
            new_job = container.cases.update_job(
                tenant.tenant_id,
                new_job.job_id,
                status=new_job.status,
                current_step=new_job.current_step,
                progress_pct=new_job.progress_pct,
                temporal_workflow_id=wf_id,
            )
            resp = _to_job_response(new_job).model_dump()
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key, status_code=202, body=resp
            )
            return JSONResponse(status_code=202, content=resp)
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=key
            )
            raise

    @app.post(
        "/fdi-core/v1/jobs/{job_id}/cancel",
        response_model=JobResponse,
        tags=["Durable Jobs"],
        openapi_extra={"x-fdi-permission": "job:manage"},
    )
    def cancel_job(
        request: Request,
        job_id: str,
        actor: ActorDep,
        idempotency_key: IdemKeyDep = None,
    ) -> JSONResponse:
        tenant = _authorize_tenant_action(request, actor, "job:manage")
        job = container.cases.get_job(tenant.tenant_id, job_id)
        if job is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        if job.case_id:
            case = container.cases.get_case(tenant.tenant_id, job.case_id)
            if case is not None:
                _authorize_tenant_action(request, actor, "job:manage", portfolio_id=case.portfolio_id)
        endpoint = f"POST:/fdi-core/v1/jobs/{job_id}/cancel"
        idem_k = _validate_uuid(idempotency_key) if idempotency_key is not None else None
        if idem_k is not None:
            state, cached_status, cached_body = container.idempotency.acquire(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem_k, request_hash=_hash_payload({"job_id": job_id})
            )
            if state == "REPLAY" and cached_status is not None and cached_body is not None:
                return JSONResponse(status_code=cached_status, content=cached_body)
        try:
            container.ingestion_workflow.cancel_workflow(
                temporal_namespace=tenant.temporal_namespace,
                workflow_id=job.temporal_workflow_id,
            )
            updated = container.cases.update_job(
                tenant.tenant_id, job_id, status="CANCELLED", current_step="cancelled", progress_pct=job.progress_pct
            )
            resp = _to_job_response(updated).model_dump()
            if idem_k is not None:
                container.idempotency.complete(
                    tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem_k, status_code=200, body=resp
                )
            return JSONResponse(status_code=200, content=resp)
        except Exception:
            if idem_k is not None:
                container.idempotency.release_on_server_error(
                    tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem_k
                )
            raise

    # =========================================================================
    # Group 4: Multi-Period Financials & Exact-KNN Case Search
    # =========================================================================
    @app.get(
        "/fdi-core/v1/cases/{case_id}/financials",
        response_model=CaseFinancialsResponse,
        tags=["Financial Spread & Search"],
        openapi_extra={"x-fdi-permission": "spread:read"},
    )
    def get_case_financials(
        request: Request,
        case_id: str,
        actor: ActorDep,
        response: Response,
    ) -> CaseFinancialsResponse:
        tenant = _authorize_tenant_action(request, actor, "spread:read")
        case = container.cases.get_case(tenant.tenant_id, case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        _authorize_tenant_action(request, actor, "spread:read", portfolio_id=case.portfolio_id)
        response.headers["ETag"] = f'"{case.row_version}"'
        periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
        return CaseFinancialsResponse(
            case_id=case.case_id,
            row_version=case.row_version,
            overlay_enabled=case.overlay_enabled,
            periods=[
                PeriodFinancialsResponse(
                    period_label=p.period_label,
                    scenario=p.scenario,
                    currency=p.currency,
                    scale=p.scale,
                    extracted_fields=p.extracted_fields,
                    field_bboxes=p.field_bboxes,
                    derived_fields=p.derived_fields,
                    ratios=p.ratios,
                    validation_report=p.validation_report,
                    dmn_model_name=p.dmn_model_name,
                    dmn_xml_sha256=p.dmn_xml_sha256,
                    narrative_brief=p.narrative_brief,
                    policy_overlay_ratios=dict(getattr(p, "policy_overlay_ratios", {}) or {}),
                )
                for p in periods
            ],
        )

    @app.post(
        "/fdi-core/v1/cases/{case_id}/search",
        response_model=CaseSearchResponse,
        tags=["Financial Spread & Search"],
        openapi_extra={"x-fdi-permission": "spread:read"},
    )
    def search_case(
        request: Request,
        case_id: str,
        body: CaseSearchRequest,
        actor: ActorDep,
    ) -> CaseSearchResponse:
        tenant = _authorize_tenant_action(request, actor, "spread:read")
        case = container.cases.get_case(tenant.tenant_id, case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        _authorize_tenant_action(request, actor, "spread:read", portfolio_id=case.portfolio_id)

        # Cold-Start Control #4: synchronous search returns 503 + Retry-After when EMBEDDING endpoint is cold!
        _hydrate_tenant_ai_endpoints(tenant.tenant_id)
        container.cold_start.require_sync_ready(tenant.tenant_id, "EMBEDDING")

        emb_cfg = container.endpoint_configs.get((tenant.tenant_id, "EMBEDDING"))
        model_id = emb_cfg.model_id if emb_cfg else "BAAI/bge-m3"
        if emb_cfg is not None and not isinstance(container.embedder, HttpsEmbeddingGateway):
            emb_res = container.embedder.embed_texts(
                emb_cfg, texts=[body.query], correlation_id=getattr(request.state, "correlation_id", None)
            )
            q_vec = emb_res.vectors[0]
        else:
            q_vec = deterministic_hash_embedding(body.query, dim=1024)

        hits = container.cases.search_case_chunks(
            tenant.tenant_id,
            case_id,
            query_text=body.query,
            query_embedding=q_vec,
            top_k=body.top_k,
        )
        return CaseSearchResponse(
            case_id=case_id,
            embedding_model=model_id,
            hits=[CaseSearchHit(**h) for h in hits],
        )

    # =========================================================================
    # Group 9: Strictly Manual On-Demand AI Warmup & Status (NEVER Scheduled)
    # =========================================================================
    def _probe_for_role(role: EndpointRole):
        if role == "PARSER":
            return lambda cfg: container.parser.probe_health(cfg)
        if role == "LLM":
            return lambda cfg: container.llm.probe_health(cfg)
        if role == "VLM":
            return lambda cfg: container.vlm.probe_health(cfg)
        return lambda cfg: container.embedder.probe_health(cfg)

    @app.post(
        "/fdi-core/v1/admin/ai-endpoints/warmup",
        response_model=WarmupAcceptedResponse,
        status_code=202,
        tags=["AI Endpoints & Warmup"],
        openapi_extra={"x-fdi-permission": "ai_endpoint:warmup"},
    )
    def trigger_ai_warmup(
        request: Request,
        actor: ActorDep,
    ) -> WarmupAcceptedResponse:
        tenant = _require_tenant_admin(request, actor, action="ai_endpoint:warmup")
        _hydrate_tenant_ai_endpoints(tenant.tenant_id)
        configs = [
            cfg
            for (tid, _role), cfg in container.endpoint_configs.items()
            if tid == tenant.tenant_id
        ]
        if not configs:
            raise FdiProblemError(
                status=422,
                error_code="AI_ENDPOINTS_UNCONFIGURED",
                title="AI Endpoints Not Configured",
                detail="Configure at least one AI endpoint in Tab 3 before triggering manual warmup.",
            )
        triggered = container.cold_start.trigger_manual_parallel_warmup(
            tenant.tenant_id,
            configs,
            _probe_for_role,
        )
        statuses = container.cold_start.list_statuses(tenant.tenant_id)
        return WarmupAcceptedResponse(
            triggered_roles=triggered,
            endpoints=[
                EndpointReadinessItem(
                    role=s.role,
                    model_id=s.model_id,
                    readiness=s.readiness,
                    last_warmed_at=s.last_warmed_at,
                    last_latency_ms=s.last_latency_ms,
                    last_error=s.last_error,
                )
                for s in statuses
            ],
        )

    @app.get(
        "/fdi-core/v1/admin/ai-endpoints/status",
        response_model=EndpointStatusListResponse,
        tags=["AI Endpoints & Warmup"],
        openapi_extra={"x-fdi-permission": "ai_endpoint:warmup"},
    )
    def get_ai_endpoints_status(
        request: Request,
        actor: ActorDep,
    ) -> EndpointStatusListResponse:
        tenant = _require_tenant_admin(request, actor, action="ai_endpoint:warmup")
        _hydrate_tenant_ai_endpoints(tenant.tenant_id)
        statuses = container.cold_start.list_statuses(tenant.tenant_id)
        return EndpointStatusListResponse(
            endpoints=[
                EndpointReadinessItem(
                    role=s.role,
                    model_id=s.model_id,
                    readiness=s.readiness,
                    last_warmed_at=s.last_warmed_at,
                    last_latency_ms=s.last_latency_ms,
                    last_error=s.last_error,
                )
                for s in statuses
            ]
        )

    from src.fdi_core.routes_sprint4 import register_sprint4_routes
    from src.fdi_core.routes_sprint5 import register_sprint5_routes
    from src.fdi_core.routes_sprint57 import register_sprint57_routes

    register_sprint4_routes(app, container)
    register_sprint5_routes(app, container)
    register_sprint57_routes(app, container)
    return app


def _build_default_app() -> FastAPI:
    import os

    from src.fdi_core.config import settings
    from src.fdi_core.runtime import build_memory_container

    if settings.runtime_mode == "live" and (not settings.database_app_url or not settings.database_onboarding_url):
        if os.getenv("FDI_ALLOW_OFFLINE_IMPORT") == "1":
            return create_app(build_memory_container())
        raise RuntimeError(
            "FDI_DATABASE_APP_URL and FDI_DATABASE_ONBOARDING_URL are required when FDI_RUNTIME_MODE=live "
            "(fail-fast guard G-22; set FDI_ALLOW_OFFLINE_IMPORT=1 only for offline tooling)."
        )
    return create_app()


app = _build_default_app()
