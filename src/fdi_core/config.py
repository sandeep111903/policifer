"""Runtime configuration for Standalone FDI (fdi_core)."""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FDI_", extra="ignore")

    runtime_mode: Literal["memory", "live"] = "memory"
    env_name: str = "mvp1"
    api_host_suffix: str = ".api.localhost"
    keycloak_internal_base_url: str = "http://keycloak:8080"
    keycloak_issuer_base_url: str = ""
    platform_keycloak_realm: str = "platform"
    keycloak_admin_user: str = "kcadmin"
    keycloak_admin_password: str = ""
    jwks_cache_ttl_s: int = 300
    opa_url: str = "http://opa:8181/v1/data/fdi/authz/allow"
    dmn_service_url: str = "http://dmn-service:8090"
    dmn_timeout_s: float = 15.0
    temporal_address: str = "temporal:7233"
    temporal_task_queue: str = "fdi-ingestion"
    embedded_worker_enabled: bool = False
    aws_region: str = "eu-central-1"
    s3_default_bucket: str = "fdi-mvp1-documents"
    ssm_kms_key_id: str = ""
    jwt_audience: str = "fdi-core"
    allowed_jwt_algorithms: tuple[str, ...] = ("RS256", "ES256")
    max_step_up_mfa_age_s: int = 300
    active_user_cache_ttl_s: int = 60
    webhook_secret_grace_hours: int = 24
    worm_envelope_encryption_enabled: bool = False
    idempotency_ttl_hours: int = 24
    database_app_url: str = ""
    database_onboarding_url: str = ""

    # Commercial-safe OSI-permissive model allow-list (blocks CC-BY-NC Jina v3 & non-Apache Qwen sizes)
    allowed_models_by_role: dict[str, tuple[str, ...]] = {
        "PARSER": ("docling-rapidocr", "docling-v2"),
        "LLM": ("Mistral-Small-3.2-24B-Instruct", "mistralai/Mistral-Small-3.2-24B-Instruct-2506"),
        "VLM": ("Qwen/Qwen2.5-VL-7B-Instruct", "Qwen/Qwen2.5-VL-32B-Instruct"),
        "EMBEDDING": ("BAAI/bge-m3",),
    }


settings = Settings()
