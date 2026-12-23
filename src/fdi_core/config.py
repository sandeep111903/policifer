"""Runtime configuration for Standalone FDI (fdi_core)."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FDI_", extra="ignore")

    env_name: str = "mvp1"
    api_host_suffix: str = ".api.localhost"
    keycloak_internal_base_url: str = "http://keycloak:8080"
    opa_url: str = "http://opa:8181/v1/data/fdi/authz/allow"
    dmn_service_url: str = "http://dmn-service:8090"
    dmn_timeout_s: float = 15.0
    jwt_audience: str = "fdi-core"
    allowed_jwt_algorithms: tuple[str, ...] = ("RS256", "ES256")
    max_step_up_mfa_age_s: int = 300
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
