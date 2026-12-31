"""Hexagonal Port protocols for DMN 1.5 Decision & Formula Engine and Model Repository."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class DmnValidationResult:
    valid: bool
    xml_sha256: str
    model_name: str | None = None
    model_namespace: str | None = None
    decision_count: int = 0
    input_count: int = 0
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class DmnEvaluationResult:
    status: str
    model_name: str
    model_namespace: str
    xml_sha256: str
    derived: dict[str, Any]
    ratios: dict[str, Any]
    input_trace: dict[str, Any]
    elapsed_ms: float
    messages: tuple[str, ...] = ()
    regulatory_metadata: dict[str, Any] = field(default_factory=dict)
    governance: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DmnModelRecord:
    model_id: str
    tenant_id: str | None  # None => immutable platform baseline
    model_key: str
    layer: str  # NEUTRAL_HEALTH | POLICY_OVERLAY
    version: int
    dmn_xml: str
    xml_sha256: str
    status: str  # PLATFORM_BASELINE | DRAFT | PENDING_APPROVAL | ACTIVE | RETIRED
    is_platform_baseline: bool = False
    created_by_actor_id: str | None = None
    golden_vector_report: dict[str, Any] | None = None
    row_version: int = 1
    platform_template_key: str | None = None
    platform_template_version: int | None = None
    platform_release_tag: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class DecisionAndFormulaPort(Protocol):
    """Engine-agnostic port for DMN 1.5 validation and FEEL BigDecimal evaluation."""

    def validate_dmn(
        self,
        dmn_xml: str,
        *,
        correlation_id: str | None = None,
    ) -> DmnValidationResult: ...

    def evaluate_dmn(
        self,
        *,
        inputs: dict[str, Any],
        model_key: str | None = None,
        dmn_xml: str | None = None,
        correlation_id: str | None = None,
    ) -> DmnEvaluationResult: ...

    def evaluate_policy_overlay(
        self,
        *,
        inputs: dict[str, Any],
        dmn_xml: str | None = None,
        model_key: str = "policy-overlay-template",
        correlation_id: str | None = None,
    ) -> DmnEvaluationResult: ...


class DmnModelRepositoryPort(Protocol):
    """Repository port for platform baseline + tenant versioned DMN models."""

    def list_models(self, tenant_id: str) -> list[DmnModelRecord]: ...

    def get_model(self, tenant_id: str, model_id: str) -> DmnModelRecord | None: ...

    def get_active_neutral_baseline(self, tenant_id: str) -> DmnModelRecord: ...

    def create_draft(
        self,
        tenant_id: str,
        *,
        model_key: str,
        layer: str,
        dmn_xml: str,
        xml_sha256: str,
        created_by_actor_id: str,
    ) -> DmnModelRecord: ...

    def save_dry_run_report(
        self,
        tenant_id: str,
        model_id: str,
        report: dict[str, Any],
    ) -> DmnModelRecord: ...
