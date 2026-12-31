"""Hexagonal Composition Root (`memory` vs `live` runtime wiring) for Standalone FDI (`fdi_core`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.fdi_core.adapters.kie_dmn_adapter import (
    ApacheKieDmnAdapter,
    InMemoryDmnModelRepository,
    LocalReferenceDmnAdapter,
)
from src.fdi_core.adapters.live_infra_adapters import (
    AwsS3StorageProbeAdapter,
    AwsSsmSecretStoreAdapter,
    KeycloakAdminRealmAdapter,
    TemporalClientWorkflowAdapter,
)
from src.fdi_core.adapters.memory_analyst_repo import InMemoryAnalystTrustRepository
from src.fdi_core.adapters.memory_case_repo import InMemoryCaseRuntimeRepository
from src.fdi_core.adapters.memory_governance_repo import InMemoryGovernanceRepository
from src.fdi_core.adapters.postgres_analyst_repo import PostgresAnalystTrustRepository
from src.fdi_core.adapters.postgres_governance_repo import PostgresGovernanceRepository
from src.fdi_core.adapters.postgres_repos import (
    PostgresCaseRuntimeRepository,
    PostgresDmnModelRepository,
    PostgresIdempotencyStore,
    PostgresTenantRepository,
)
from src.fdi_core.adapters.presigned_storage import (
    AwsS3PresignedStorageAdapter,
    InMemoryPresignedStorageAdapter,
)
from src.fdi_core.adapters.webhooks import StandardWebhookEventDeliveryAdapter
from src.fdi_core.config import Settings, settings
from src.fdi_core.ports.memory_adapters import (
    InMemoryIdempotencyStore,
    InMemoryIdentityProviderAdapter,
    InMemorySecretStore,
    InMemoryStorageAdapter,
    InMemoryTenantRepository,
    InMemoryWebhookWorkflowAdapter,
    InMemoryWorkflowAdapter,
)
from src.fdi_core.security.auth import evaluate_policy_local
from src.fdi_core.security.live_auth import HttpOpaAuthorizer, KeycloakJwksActorResolver
from src.fdi_core.workflows.activities import InMemoryIngestionWorkflowAdapter
from src.fdi_core.workflows.governance_workflows import (
    GovernanceActivities,
    InMemoryGovernanceWorkflowAdapter,
)

if TYPE_CHECKING:
    from src.fdi_core.main import AppContainer


def build_memory_container() -> AppContainer:
    """Build deterministic zero-network in-memory container for fast offline unit tests."""
    from src.fdi_core.main import AppContainer, _default_actor_resolver

    tenants_repo = InMemoryTenantRepository()
    cases_repo = InMemoryCaseRuntimeRepository()
    analyst_repo = InMemoryAnalystTrustRepository(case_repo=cases_repo)
    dmn_models_repo = InMemoryDmnModelRepository()
    dmn_engine = LocalReferenceDmnAdapter()
    presigned_storage = InMemoryPresignedStorageAdapter()
    gov_repo = InMemoryGovernanceRepository(
        dmn_models=dmn_models_repo,
        cases=cases_repo,
        analyst=analyst_repo,
    )
    gov_acts = GovernanceActivities(
        tenants=tenants_repo,
        cases=cases_repo,
        analyst=analyst_repo,
        governance=gov_repo,
        dmn_engine=dmn_engine,
        presigned_storage=presigned_storage,
        bucket_resolver=lambda tid: (
            str((tenants_repo.get_storage_config(tid) or {}).get("repository_name") or settings.s3_default_bucket)
        ),
    )
    gov_wf = InMemoryGovernanceWorkflowAdapter(activities=gov_acts)

    return AppContainer(
        tenants=tenants_repo,
        secrets=InMemorySecretStore(),
        storage=InMemoryStorageAdapter(),
        idp=InMemoryIdentityProviderAdapter(),
        workflow=InMemoryWorkflowAdapter(),
        idempotency=InMemoryIdempotencyStore(),
        actor_resolver=_default_actor_resolver,
        policy_authorizer=evaluate_policy_local,
        dmn_engine=dmn_engine,
        dmn_models=dmn_models_repo,
        cases=cases_repo,
        presigned_storage=presigned_storage,
        ingestion_workflow=InMemoryIngestionWorkflowAdapter(),
        default_bucket=settings.s3_default_bucket,
        analyst=analyst_repo,
        events=StandardWebhookEventDeliveryAdapter(),
        webhook_workflow=InMemoryWebhookWorkflowAdapter(),
        governance=gov_repo,
        governance_workflow=gov_wf,
    )


def build_live_container(cfg: Settings | None = None) -> AppContainer:
    """Build production/AWS live container wired to Postgres FORCE RLS, Keycloak JWKS, OPA, KIE DMN, S3, SSM, and Temporal."""
    from src.fdi_core.main import AppContainer

    active_cfg = cfg or settings
    if not active_cfg.database_app_url or not active_cfg.database_onboarding_url:
        raise RuntimeError(
            "FDI_DATABASE_APP_URL and FDI_DATABASE_ONBOARDING_URL are required when FDI_RUNTIME_MODE=live."
        )

    storage_probe = AwsS3StorageProbeAdapter(default_region=active_cfg.aws_region)
    dmn_engine = ApacheKieDmnAdapter(
        base_url=active_cfg.dmn_service_url,
        timeout_s=active_cfg.dmn_timeout_s,
    )
    tenant_repo = PostgresTenantRepository(
        app_dsn=active_cfg.database_app_url,
        onboarding_dsn=active_cfg.database_onboarding_url,
        storage_port=storage_probe,
        dmn_engine=dmn_engine,
    )
    temporal_adapter = TemporalClientWorkflowAdapter(
        temporal_address=active_cfg.temporal_address,
        task_queue=active_cfg.temporal_task_queue,
    )

    return AppContainer(
        tenants=tenant_repo,
        secrets=AwsSsmSecretStoreAdapter(
            region_name=active_cfg.aws_region,
            kms_key_id=active_cfg.ssm_kms_key_id,
        ),
        storage=storage_probe,
        idp=KeycloakAdminRealmAdapter(
            base_url=active_cfg.keycloak_internal_base_url,
            admin_user=active_cfg.keycloak_admin_user,
            admin_password=active_cfg.keycloak_admin_password,
        ),
        workflow=temporal_adapter,
        idempotency=PostgresIdempotencyStore(
            app_dsn=active_cfg.database_app_url,
            ttl_hours=active_cfg.idempotency_ttl_hours,
        ),
        actor_resolver=KeycloakJwksActorResolver(
            tenant_repo=tenant_repo,
            keycloak_base_url=active_cfg.keycloak_internal_base_url,
            platform_realm=active_cfg.platform_keycloak_realm,
            cache_ttl_s=active_cfg.jwks_cache_ttl_s,
        ),
        policy_authorizer=HttpOpaAuthorizer(opa_url=active_cfg.opa_url),
        dmn_engine=dmn_engine,
        dmn_models=PostgresDmnModelRepository(app_dsn=active_cfg.database_app_url),
        cases=PostgresCaseRuntimeRepository(app_dsn=active_cfg.database_app_url),
        presigned_storage=AwsS3PresignedStorageAdapter(region_name=active_cfg.aws_region),
        ingestion_workflow=temporal_adapter,
        default_bucket=active_cfg.s3_default_bucket,
        analyst=PostgresAnalystTrustRepository(app_dsn=active_cfg.database_app_url),
        events=StandardWebhookEventDeliveryAdapter(),
        webhook_workflow=temporal_adapter,
        governance=PostgresGovernanceRepository(app_dsn=active_cfg.database_app_url),
        governance_workflow=temporal_adapter,
    )
