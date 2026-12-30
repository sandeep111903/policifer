"""Strict Pydantic DTOs (extra='forbid') for Group 7 Neutral DMN Studio APIs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DmnModelSummary(StrictModel):
    model_id: str
    model_key: str
    layer: Literal["NEUTRAL_HEALTH", "POLICY_OVERLAY"]
    version: int
    status: Literal["PLATFORM_BASELINE", "DRAFT", "PENDING_APPROVAL", "ACTIVE", "RETIRED"]
    xml_sha256: str
    is_platform_baseline: bool
    row_version: int
    has_dry_run_report: bool


class DmnModelListResponse(StrictModel):
    models: list[DmnModelSummary]
    next_cursor: str | None = None


class CreateDmnDraftRequest(StrictModel):
    model_key: str = Field(default="neutral-health-ifrs", pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    layer: Literal["NEUTRAL_HEALTH", "POLICY_OVERLAY"] = "NEUTRAL_HEALTH"
    dmn_xml: str = Field(min_length=20)


class DmnValidationSummary(StrictModel):
    valid: bool
    xml_sha256: str
    model_name: str | None = None
    model_namespace: str | None = None
    decision_count: int = 0
    input_count: int = 0
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DmnDraftResponse(StrictModel):
    model_id: str
    model_key: str
    layer: Literal["NEUTRAL_HEALTH", "POLICY_OVERLAY"]
    version: int
    status: Literal["DRAFT"]
    xml_sha256: str
    validation: DmnValidationSummary


class DmnGoldenSummary(StrictModel):
    total_vectors: int
    passed_vectors: int
    failed_vectors: int
    parity_pct: str
    max_elapsed_ms: float
    failures: list[dict[str, Any]] = Field(default_factory=list)


class DmnDryRunResponse(StrictModel):
    model_id: str
    baseline_model_id: str
    baseline_xml_sha256: str
    candidate_xml_sha256: str
    validation: DmnValidationSummary
    golden_summary: DmnGoldenSummary
    impact_diff: list[dict[str, Any]] = Field(default_factory=list)
