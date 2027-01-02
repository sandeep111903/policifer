"""Pydantic v2 strict DTOs (`extra="forbid"`) for Sprint 5 Governance, Baselines, Policy RAG, Prompts & Platform Lifecycle."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictGovernanceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# =============================================================================
# 1. Jurisdiction Baseline Packs (S5-2)
# =============================================================================


class BaselinePackSummary(StrictGovernanceModel):
    template_key: str
    version: int
    release_tag: str
    country_code: str | None = None
    primary_gaap: str
    effective_from: str
    effective_to: str | None = None
    display_name: str
    xml_sha256: str
    source_references: list[dict[str, str]] = Field(default_factory=list)
    synonym_count: int = 0
    regulatory_notes: str = ""


class BaselinePackDetailResponse(BaselinePackSummary):
    dmn_xml: str
    synonym_pack: dict[str, list[str]] = Field(default_factory=dict)


class BaselinePackListResponse(StrictGovernanceModel):
    packs: list[BaselinePackSummary]
    next_cursor: str | None = None


class TenantActiveBaselineResponse(StrictGovernanceModel):
    model_id: str
    model_key: str
    version: int
    xml_sha256: str
    status: str
    platform_template_key: str | None = None
    platform_template_version: int | None = None
    platform_release_tag: str | None = None
    latest_platform_version: int = 1
    latest_platform_release_tag: str = "v1.0.0"
    upgrade_available: bool = False
    diff_preview: dict[str, Any] | None = None


class BaselinePackCloneRequest(StrictGovernanceModel):
    model_key: str | None = Field(default=None, min_length=3, max_length=80)


class BaselinePackUpgradeRequest(StrictGovernanceModel):
    target_template_key: str | None = None
    target_version: int | None = Field(default=None, ge=1)
    rationale: str = Field(min_length=5, max_length=1000)


class BaselinePackUpgradeResponse(StrictGovernanceModel):
    draft_model_id: str
    approval_id: str | None = None
    status: str
    target_template_key: str
    target_version: int
    target_release_tag: str
    diff_summary: dict[str, Any]
    has_conflicts: bool
    preserved_tenant_decisions: list[str] = Field(default_factory=list)
    dry_run_passed: bool = False


class DmnModelSubmitRequest(StrictGovernanceModel):
    rationale: str = Field(min_length=5, max_length=1000)


class DmnModelSubmitResponse(StrictGovernanceModel):
    model_id: str
    approval_id: str
    status: Literal["PENDING_APPROVAL"] = "PENDING_APPROVAL"
    request_type: Literal["DMN_NEUTRAL_EDIT", "POLICY_PACK_PROMOTE"]
    required_checker_role: Literal["CREDIT_RISK_OFFICER"] = "CREDIT_RISK_OFFICER"


# =============================================================================
# 2. Configurable Benchmark Test Cases & Champion-vs-Challenger (S5-3 / §9D)
# =============================================================================

BenchmarkSegment = Literal[
    "SME_GENERAL",
    "FOOD_AGRI",
    "COMMERCIAL_REAL_ESTATE",
    "STARTER",
    "FACTORING",
    "CUSTOM",
]


class BenchmarkSuiteConfigRequest(StrictGovernanceModel):
    target_segments: list[BenchmarkSegment] = Field(min_length=1, max_length=6)
    dry_run_tolerance_pct: str = Field(default="2.0", pattern=r"^\d+(\.\d{1,4})?$")


class BenchmarkProfileCreateRequest(StrictGovernanceModel):
    name: str = Field(min_length=3, max_length=120)
    segment: BenchmarkSegment = "CUSTOM"
    country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    description: str = Field(default="", max_length=500)
    inputs: dict[str, Any]


class BenchmarkSynthesizeRequest(StrictGovernanceModel):
    segment: BenchmarkSegment = "SME_GENERAL"
    country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    scenario_hint: str = Field(default="", max_length=400)
    count: int = Field(default=1, ge=1, le=5)
    auto_pin: bool = False


class BenchmarkPinSnapshotRequest(StrictGovernanceModel):
    snapshot_id: str = Field(min_length=8, max_length=64)
    label: str = Field(default="", max_length=120)


class BenchmarkTestCaseItem(StrictGovernanceModel):
    profile_id: str
    source: Literal["BUILT_IN_GOLDEN", "CUSTOM", "LLM_SYNTHESIZED", "DETERMINISTIC_SYNTHETIC", "PINNED_SNAPSHOT"]
    name: str
    segment: str
    country_code: str | None = None
    checks_passed: bool
    failed_check_ids: list[str] = Field(default_factory=list)
    inputs: dict[str, Any] = Field(default_factory=dict)
    expected_ratios: dict[str, Any] = Field(default_factory=dict)
    snapshot_id: str | None = None
    created_at: str


class BenchmarkSuiteResponse(StrictGovernanceModel):
    target_segments: list[str]
    dry_run_tolerance_pct: str
    auto_assigned_golden_count: int
    profiles: list[BenchmarkTestCaseItem]


class BenchmarkSynthesizeResponse(StrictGovernanceModel):
    candidates: list[BenchmarkTestCaseItem]
    rejected_count: int
    auto_repaired_count: int
    deterministic_engine: str = "kie-dmn-1.5"


# =============================================================================
# 3. Policy Packs & Multilingual Policy RAG (S5-4 / P1-8)
# =============================================================================


class PolicyPackUploadIntentRequest(StrictGovernanceModel):
    pack_code: str = Field(min_length=2, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{1,79}$")
    file_name: str = Field(min_length=3, max_length=240)
    size_bytes: int = Field(ge=1, le=262_144_000)  # <= 250 MiB (P1-8)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    mime_type: Literal["application/pdf"] = "application/pdf"
    document_language: str = Field(default="en", min_length=2, max_length=10)
    effective_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    dmn_xml: str | None = None


class PolicyPackUploadIntentResponse(StrictGovernanceModel):
    policy_pack_id: str
    pack_code: str
    version: int
    storage_object_key: str
    presigned_post: dict[str, Any]
    max_size_bytes: int = 262_144_000
    expires_in_seconds: int = 600


class PolicyPackConfirmRequest(StrictGovernanceModel):
    storage_object_key: str = Field(min_length=5, max_length=500)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    file_name: str = Field(min_length=3, max_length=240)
    dmn_xml: str | None = None
    inline_text_pages: list[str] | None = None


class PolicyPackConfirmResponse(StrictGovernanceModel):
    policy_pack_id: str
    job_id: str
    temporal_workflow_id: str
    status: str
    chunk_count: int = 0
    dmn_model_id: str | None = None


class PolicyPackSummary(StrictGovernanceModel):
    policy_pack_id: str
    pack_code: str
    version: int
    document_language: str
    effective_from: str | None = None
    dmn_model_id: str | None = None
    source_document_uris: list[dict[str, Any]] = Field(default_factory=list)
    chunk_count: int = 0
    status: Literal["DRAFT", "PENDING_APPROVAL", "ACTIVE", "RETIRED"]
    row_version: int = 1
    created_by_actor_id: str | None = None
    approved_by_actor_id: str | None = None


class PolicyPackListResponse(StrictGovernanceModel):
    policy_packs: list[PolicyPackSummary]
    next_cursor: str | None = None


class PolicyPackSubmitRequest(StrictGovernanceModel):
    rationale: str = Field(min_length=5, max_length=1000)


class PolicyPackSubmitResponse(StrictGovernanceModel):
    policy_pack_id: str
    approval_id: str
    status: Literal["PENDING_APPROVAL"] = "PENDING_APPROVAL"
    required_checker_role: Literal["CREDIT_RISK_OFFICER"] = "CREDIT_RISK_OFFICER"


class PolicyRagSearchRequest(StrictGovernanceModel):
    query: str = Field(min_length=2, max_length=500)
    policy_pack_id: str | None = None
    document_language: str | None = None
    include_regulatory_reference: bool = False
    top_k: int = Field(default=10, ge=1, le=50)


class PolicyRagSearchHit(StrictGovernanceModel):
    chunk_id: str
    policy_pack_id: str
    source_file_name: str
    document_language: str
    section_path: str | None = None
    page_no: int | None = None
    chunk_index: int
    score: float
    vector_score: float
    fts_score: float
    snippet: str
    citation_label: str


class PolicyRagSearchResponse(StrictGovernanceModel):
    query: str
    hits: list[PolicyRagSearchHit]
    total_hits: int


# =============================================================================
# 4. Async Policy Overlay Toggle & Recalculation (S5-5)
# =============================================================================


class CaseOverlayPatchRequest(StrictGovernanceModel):
    overlay_enabled: bool
    policy_pack_id: str | None = None
    case_inputs: dict[str, Any] | None = None


class CaseOverlayAcceptedResponse(StrictGovernanceModel):
    status: Literal["ACCEPTED"] = "ACCEPTED"
    case_id: str
    case_row_version: int
    overlay_enabled: bool
    policy_pack_id: str | None = None
    job_id: str
    temporal_workflow_id: str


# =============================================================================
# 5. Immutable DB Prompt Registry & Eval Gate (S5-6)
# =============================================================================


class PromptDraftCreateRequest(StrictGovernanceModel):
    prompt_key: str = Field(min_length=3, max_length=120, pattern=r"^[a-z0-9][a-z0-9._-]{2,119}$")
    tier: Literal["COUNTRY_GAAP", "TENANT_APPENDIX"]
    template_text: str = Field(min_length=10, max_length=16000)


class PromptRecordResponse(StrictGovernanceModel):
    prompt_id: str
    prompt_key: str
    tier: str
    version: int
    template_text: str
    sha256: str
    status: str
    is_platform_locked: bool = False
    row_version: int = 1
    latest_eval: dict[str, Any] | None = None


class PromptListResponse(StrictGovernanceModel):
    locked_prompts: list[PromptRecordResponse]
    tenant_prompts: list[PromptRecordResponse]
    next_cursor: str | None = None


class PromptEvaluateResponse(StrictGovernanceModel):
    eval_id: str
    prompt_id: str
    linter_passed: bool
    linter_errors: list[str] = Field(default_factory=list)
    golden_precision: str
    golden_recall: str
    redteam_passed: bool
    redteam_findings: list[str] = Field(default_factory=list)
    eligible_for_submission: bool
    report: dict[str, Any] = Field(default_factory=dict)


class PromptSubmitRequest(StrictGovernanceModel):
    rationale: str = Field(min_length=5, max_length=1000)


class PromptRollbackRequest(StrictGovernanceModel):
    target_version: int = Field(ge=1)
    rationale: str = Field(min_length=5, max_length=1000)


class PromptGovernanceSubmissionResponse(StrictGovernanceModel):
    prompt_id: str
    approval_id: str
    status: Literal["PENDING_APPROVAL"] = "PENDING_APPROVAL"
    required_checker_role: Literal["CREDIT_RISK_OFFICER"] = "CREDIT_RISK_OFFICER"


# =============================================================================
# 6. Security/SBOM Monitor, KPIs, Audited Export & DORA Exit Export (S5-8)
# =============================================================================


class VulnerabilityItem(StrictGovernanceModel):
    cve_id: str
    component: str
    version: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    sla_days: int
    days_remaining: int
    sla_breached: bool
    status: str


class SecurityVulnerabilitiesResponse(StrictGovernanceModel):
    generated_at: str
    sla_policy: dict[str, int]
    summary: dict[str, int]
    items: list[VulnerabilityItem]
    source_mode: str = "STATIC_BASELINE"
    scanner_connected: bool = False


class SecuritySbomResponse(StrictGovernanceModel):
    bom_format: str = "CycloneDX"
    spec_version: str = "1.5"
    generated_at: str
    components: list[dict[str, Any]]
    ai_bom: list[dict[str, Any]]
    source_mode: str = "STATIC_BASELINE"


class KpiMetricSummary(StrictGovernanceModel):
    metric_name: str
    count: int
    avg_value: str
    min_value: str
    max_value: str
    latest_value: str
    latest_recorded_at: str


class KpiMetricsResponse(StrictGovernanceModel):
    tenant_id: str
    window_days: int
    metrics: list[KpiMetricSummary]
    recent_events: list[dict[str, Any]] = Field(default_factory=list)


class AuditExportResponse(StrictGovernanceModel):
    tenant_id: str
    exported_by: str
    from_utc: str | None = None
    to_utc: str | None = None
    entry_count: int
    chain_verified: bool
    chain_head_hash: str | None = None
    export_sha256: str
    entries: list[dict[str, Any]]


class ExitExportRequest(StrictGovernanceModel):
    rationale: str = Field(min_length=5, max_length=1000)
    include_documents: bool = True
    include_audit_chain: bool = True


class ExitExportResponse(StrictGovernanceModel):
    approval_id: str
    status: Literal["PENDING_APPROVAL"] = "PENDING_APPROVAL"
    required_checker_role: Literal["CREDIT_RISK_OFFICER"] = "CREDIT_RISK_OFFICER"
    request_type: Literal["EXIT_EXPORT"] = "EXIT_EXPORT"


# =============================================================================
# 7. Platform Lifecycle & Break-Glass (P1-5)
# =============================================================================


class TenantLifecycleActionRequest(StrictGovernanceModel):
    rationale: str = Field(min_length=5, max_length=1000)
    second_operator_actor_id: str = Field(min_length=3, max_length=120)


class TenantLifecycleActionResponse(StrictGovernanceModel):
    tenant_id: str
    tenant_slug: str
    status: Literal["SUSPENDED", "OFFBOARDED"]
    previous_status: str
    keycloak_disabled: bool
    dek_crypto_shredded: bool
    crypto_shred_status: str = "PENDING_SPRINT7_TENANT_DEK"
    audit_ref: str


class BreakGlassRequest(StrictGovernanceModel):
    tenant_slug: str = Field(min_length=3, max_length=32)
    rationale: str = Field(min_length=10, max_length=1000)
    co_authorizer_actor_id: str = Field(min_length=3, max_length=120)
    duration_minutes: int = Field(default=30, ge=5, le=120)
    access_mode: Literal["READ_ONLY"] = "READ_ONLY"


class BreakGlassResponse(StrictGovernanceModel):
    session_id: str
    tenant_slug: str
    operator_actor_id: str
    co_authorizer_actor_id: str
    access_mode: Literal["READ_ONLY"] = "READ_ONLY"
    expires_at: str
    auditor_notified: bool


class ConfigChangePendingResponse(StrictGovernanceModel):
    status: Literal["PENDING_APPROVAL"] = "PENDING_APPROVAL"
    approval_id: str
    request_type: Literal["CONFIG_CHANGE"] = "CONFIG_CHANGE"
    required_checker_role: Literal["CREDIT_RISK_OFFICER"] = "CREDIT_RISK_OFFICER"
    target_entity_type: str
    detail: str


# =============================================================================
# 8. Sprint 5.7 Formula Studio & Declarative Policy Rules (G-10, G-11, G-12)
# =============================================================================


class FormulaCatalogItem(StrictGovernanceModel):
    formula_id: str
    category: str
    unit: str
    ifrs_default_expression: str | None = None
    is_customized: bool
    active_feel_snippet: str


class FormulaCatalogResponse(StrictGovernanceModel):
    model_id: str
    model_key: str
    items: list[FormulaCatalogItem]


class FormulaValidateRequest(StrictGovernanceModel):
    formula_id: str = Field(min_length=2, max_length=64)
    expression: str = Field(min_length=1, max_length=1000)
    existing_custom_formulas: dict[str, str] = Field(default_factory=dict)
    custom_units: dict[str, str] = Field(default_factory=dict)


class FormulaValidateResponse(StrictGovernanceModel):
    valid: bool
    formula_id: str
    referenced_identifiers: list[str]
    inferred_unit: str
    feel_expression: str


class FormulaDraftRequest(StrictGovernanceModel):
    formula_id: str = Field(min_length=2, max_length=64)
    expression: str = Field(min_length=1, max_length=1000)
    existing_custom_formulas: dict[str, str] = Field(default_factory=dict)
    custom_units: dict[str, str] = Field(default_factory=dict)
    rationale: str = Field(default="Formula Studio custom calculation draft", min_length=3, max_length=1000)


class FormulaDraftResponse(StrictGovernanceModel):
    model_id: str
    model_key: str
    version: int
    status: str
    xml_sha256: str
    formula_id: str
    inferred_unit: str
    feel_expression: str
    dry_run_passed: bool


class DeclarativeRuleInput(StrictGovernanceModel):
    ratio_id: str = Field(min_length=2, max_length=64)
    formula: str = Field(min_length=1, max_length=1000)
    direction: Literal["HIGHER_IS_BETTER", "LOWER_IS_BETTER"] = "HIGHER_IS_BETTER"
    within_reference_threshold: str | None = None
    advisory_reference_threshold: str | None = None
    exempt_if_field: str | None = Field(default=None, max_length=64)
    exempt_clause: str | None = Field(default=None, max_length=80)
    uwc_clause: str | None = Field(default=None, max_length=80)
    staleness_months: int | None = Field(default=None, ge=1, le=60)
    input_floors: dict[str, str] | None = None


class DeclarativeRulesCompileRequest(StrictGovernanceModel):
    model_name: str = Field(min_length=2, max_length=64)
    rules: list[DeclarativeRuleInput] = Field(min_length=1, max_length=50)
    materiality_threshold_pct: str = "5.0"
    bcr_sensitive_fields: list[str] = Field(
        default_factory=lambda: ["netResult", "depreciation", "interestExpense", "ebitda", "equity"]
    )
    create_draft_model: bool = True


class DeclarativeRulesCompileResponse(StrictGovernanceModel):
    model_name: str
    xml_sha256: str
    decision_count: int
    dmn_xml: str
    draft_model_id: str | None = None


class PolicyPackDiffResponse(StrictGovernanceModel):
    pack_a_id: str
    pack_b_id: str
    pack_a_lifecycle: dict[str, Any]
    pack_b_lifecycle: dict[str, Any]
    added_decisions: list[str]
    removed_decisions: list[str]
    changed_decisions: list[str]
    unchanged_decisions: list[str]
    has_changes: bool
