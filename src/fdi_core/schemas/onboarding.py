"""Strict Pydantic v2 DTOs (extra='forbid') for /fdi-platform/v1 and /fdi-core/v1."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False)


# --- Group 0: Platform Control Plane (/fdi-platform/v1) ---

class CreateTenantRequest(StrictModel):
    tenant_slug: str = Field(..., min_length=3, max_length=32, pattern=r"^[a-z0-9][a-z0-9-]{2,31}$")
    legal_name: str = Field(..., min_length=2, max_length=200)
    country_code: str = Field(..., pattern=r"^[A-Z]{2}$")
    default_language: str = Field(default="en", min_length=2, max_length=10)
    supported_languages: list[str] = Field(default_factory=lambda: ["en"], min_length=1, max_length=12)
    data_residency_mode: Literal["SYNTHETIC_MVP", "EU_VPC_ONLY", "BYOC"] = "SYNTHETIC_MVP"
    sod_enforced: bool = True
    portfolio_walls_enabled: bool = True
    first_admin_email: str = Field(..., min_length=5, max_length=254)


class TenantCreatedResponse(StrictModel):
    tenant_id: str
    tenant_slug: str
    status: Literal["ONBOARDING", "ACTIVE", "SUSPENDED", "OFFBOARDED"]
    keycloak_realm: str
    temporal_namespace: str
    first_admin_invite_issued: bool


class TenantLifecycleRequest(StrictModel):
    rationale: str = Field(..., min_length=10, max_length=1000)
    second_operator_actor_id: str | None = Field(default=None, min_length=3, max_length=120)


class TenantLifecycleResponse(StrictModel):
    tenant_id: str
    status: Literal["ONBOARDING", "ACTIVE", "SUSPENDED", "OFFBOARDED"]


# --- Group 1: FDI Control Center 6-Tab Onboarding (/fdi-core/v1/admin/onboarding/...) ---

class OnboardingIdpRequest(StrictModel):
    idp_protocol: Literal["OIDC", "SAML"]
    idp_issuer_url: str = Field(..., min_length=8, max_length=500)
    client_id: str = Field(..., min_length=2, max_length=200)
    client_secret: str = Field(..., min_length=8, max_length=500, description="Write-only; vaulted server-side")
    role_claim_map: dict[str, str] = Field(default_factory=dict)


class OnboardingIdpResponse(StrictModel):
    idp_config_id: str
    idp_protocol: Literal["OIDC", "SAML"]
    secret_stored: bool = True


class OnboardingStorageRequest(StrictModel):
    provision_mode: Literal["AUTO_CREATE", "CONNECT_EXISTING"]
    provider: Literal["AWS_S3", "S3_COMPAT", "AZURE_BLOB"]
    repository_name: str = Field(..., min_length=3, max_length=128)
    region: str = Field(..., min_length=2, max_length=40)
    endpoint_url: str | None = None
    base_prefix: str = Field(..., min_length=1, max_length=128)
    kms_key_arn: str | None = None
    object_lock_mode: Literal["NONE", "GOVERNANCE"] = "GOVERNANCE"
    credential_secret: str = Field(..., min_length=8, max_length=1000, description="Write-only; vaulted server-side")


class OnboardingStorageResponse(StrictModel):
    storage_config_id: str
    connection_verified: bool
    object_lock_mode: Literal["NONE", "GOVERNANCE"]


class OnboardingAiEndpointRequest(StrictModel):
    provider_type: Literal["MODAL_HTTPS", "AWS_VPC_VLLM", "BEDROCK_EU", "BYOC_HTTPS"]
    endpoint_url: str = Field(..., min_length=8, max_length=500)
    model_id: str = Field(..., min_length=2, max_length=200)
    compute_tier: str = Field(default="GPU", max_length=40)
    timeout_s: int = Field(default=120, ge=5, le=900)
    max_cold_start_wait_s: int = Field(default=180, ge=10, le=600)
    options: dict[str, object] = Field(default_factory=dict)
    api_key: str = Field(..., min_length=8, max_length=500, description="Write-only; vaulted server-side")
    hmac_secret: str | None = Field(default=None, min_length=16, max_length=500)
    zero_retention_attested: bool = True
    eu_region_verified: bool = True


class OnboardingAiEndpointResponse(StrictModel):
    config_id: str
    endpoint_role: Literal["PARSER", "LLM", "VLM", "EMBEDDING"]
    model_id: str
    egress_check: Literal["PASSED"]
    license_check: Literal["APACHE_2_0_OR_MIT"]
    zero_retention_attested: bool = True
    eu_region_verified: bool = True


class OnboardingDefaultsRequest(StrictModel):
    primary_gaap: Literal["DUTCH_GAAP", "IFRS", "UK_GAAP", "HGB"] = "IFRS"
    default_currency: str = Field(default="EUR", pattern=r"^[A-Z]{3}$")
    fiscal_year_convention: Literal["CALENDAR", "CUSTOM"] = "CALENDAR"
    target_segments: list[str] = Field(default_factory=lambda: ["SME_GENERAL"], min_length=1, max_length=6)
    dry_run_tolerance_pct: str = Field(default="2.0", pattern=r"^\d+(\.\d{1,4})?$")


class OnboardingDefaultsResponse(StrictModel):
    seeded_fields: int
    neutral_dmn_version: int
    prompt_pack_version: int
    baseline_pack_key: str = "neutral-health-ifrs"
    baseline_release_tag: str = "v1.0.0"
    assigned_golden_vectors: int = 22


class OnboardingActivateResponse(StrictModel):
    tenant_id: str
    status: Literal["ACTIVE"]
    checks: dict[str, Literal["PASS"]]
    temporal_workflow_id: str | None = None


# --- Identity & Health ---

class MeResponse(StrictModel):
    sub: str
    tenant_slug: str | None
    roles: list[str]
    allowed_portfolios: list[str]
    mfa_fresh: bool


class HealthResponse(StrictModel):
    status: Literal["ok"]
