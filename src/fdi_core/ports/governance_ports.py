"""Hexagonal Ports & Domain Records for Sprint 5 Governance, Policy RAG, Prompts, KPIs & Workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class PlatformTemplateRecord:
    template_key: str
    version: int
    release_tag: str
    country_code: str | None
    primary_gaap: str
    effective_from: str
    effective_to: str | None
    dmn_xml: str
    xml_sha256: str
    source_references: list[dict[str, str]] = field(default_factory=list)
    synonym_pack: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class PolicyPackRecord:
    policy_pack_id: str
    tenant_id: str
    pack_code: str
    version: int
    document_language: str
    effective_from: str | None
    dmn_model_id: str | None
    source_document_uris: list[dict[str, Any]]
    status: str  # DRAFT | PENDING_APPROVAL | ACTIVE | RETIRED
    row_version: int = 1
    created_by_actor_id: str | None = None
    approved_by_actor_id: str | None = None
    chunk_count: int = 0


@dataclass(frozen=True)
class PolicyRagChunkRecord:
    chunk_id: str
    tenant_id: str
    policy_pack_id: str
    source_file_name: str
    document_language: str
    section_path: str | None
    page_no: int | None
    chunk_index: int
    body: str
    embedding: tuple[float, ...] | None = None
    embedding_model_version: str = "BAAI/bge-m3"


@dataclass(frozen=True)
class PolicyRagHitRecord:
    chunk_id: str
    policy_pack_id: str
    source_file_name: str
    document_language: str
    section_path: str | None
    page_no: int | None
    chunk_index: int
    score: float
    vector_score: float
    fts_score: float
    snippet: str


@dataclass(frozen=True)
class PromptRegistryRecord:
    prompt_id: str
    tenant_id: str | None  # None => fdi_platform.locked_prompts
    prompt_key: str
    tier: str  # PLATFORM_LOCKED | COUNTRY_GAAP | TENANT_APPENDIX
    version: int
    template_text: str
    sha256: str
    status: str  # PLATFORM_LOCKED | DRAFT | PENDING_APPROVAL | ACTIVE | RETIRED
    row_version: int = 1
    created_by_actor_id: str | None = None
    approved_by_actor_id: str | None = None
    latest_eval: dict[str, Any] | None = None


@dataclass(frozen=True)
class PromptEvalRecord:
    eval_id: str
    tenant_id: str
    prompt_id: str
    golden_precision: str
    golden_recall: str
    redteam_passed: bool
    report: dict[str, Any]
    created_at: str


@dataclass(frozen=True)
class KpiEventRecord:
    event_id: str
    tenant_id: str
    case_id: str | None
    metric_name: str
    metric_value: str
    dimensions: dict[str, Any]
    recorded_at: str


class GovernanceRepositoryPort(Protocol):
    """Repository port for baseline packs, policy packs/RAG, prompts, benchmark suites, KPIs & CRO activations."""

    # --- Platform Baseline Packs & Tenant DMN Lifecycle ---
    def list_platform_templates(self) -> list[PlatformTemplateRecord]: ...

    def get_platform_template(
        self, template_key: str, *, version: int | None = None
    ) -> PlatformTemplateRecord | None: ...

    def create_dmn_draft_with_lineage(
        self,
        tenant_id: str,
        *,
        model_key: str,
        layer: str,
        dmn_xml: str,
        xml_sha256: str,
        created_by_actor_id: str,
        platform_template_key: str | None = None,
        platform_template_version: int | None = None,
        platform_release_tag: str | None = None,
        tx: Any = None,
    ) -> Any: ...

    def set_dmn_model_status(
        self,
        tenant_id: str,
        model_id: str,
        *,
        status: str,
        approved_by_actor_id: str | None = None,
        tx: Any = None,
    ) -> Any: ...

    def activate_dmn_model(
        self,
        tenant_id: str,
        model_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> Any: ...

    def get_active_policy_overlay_dmn(
        self, tenant_id: str, *, policy_pack_id: str | None = None, tx: Any = None
    ) -> Any: ...

    # --- Configurable Benchmark Suite (§9D) ---
    def get_benchmark_suite(self, tenant_id: str, *, tx: Any = None) -> dict[str, Any]: ...

    def save_benchmark_suite(self, tenant_id: str, suite: dict[str, Any], *, tx: Any = None) -> dict[str, Any]: ...

    # --- Policy Packs & Policy RAG ---
    def create_policy_pack(
        self,
        tenant_id: str,
        *,
        pack_code: str,
        document_language: str,
        effective_from: str | None,
        dmn_model_id: str | None,
        source_document_uris: list[dict[str, Any]],
        created_by_actor_id: str,
        tx: Any = None,
    ) -> PolicyPackRecord: ...

    def get_policy_pack(self, tenant_id: str, policy_pack_id: str, *, tx: Any = None) -> PolicyPackRecord | None: ...

    def list_policy_packs(self, tenant_id: str, *, tx: Any = None) -> list[PolicyPackRecord]: ...

    def get_active_policy_pack(self, tenant_id: str, *, tx: Any = None) -> PolicyPackRecord | None: ...

    def update_policy_pack_dmn_and_uris(
        self,
        tenant_id: str,
        policy_pack_id: str,
        *,
        dmn_model_id: str | None = None,
        source_document_uris: list[dict[str, Any]] | None = None,
        status: str | None = None,
        tx: Any = None,
    ) -> PolicyPackRecord: ...

    def activate_policy_pack(
        self,
        tenant_id: str,
        policy_pack_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> PolicyPackRecord: ...

    def replace_policy_rag_chunks(
        self,
        tenant_id: str,
        policy_pack_id: str,
        chunks: list[PolicyRagChunkRecord],
        *,
        tx: Any = None,
    ) -> int: ...

    def search_policy_rag_chunks(
        self,
        tenant_id: str,
        *,
        query: str,
        query_embedding: tuple[float, ...] | None = None,
        policy_pack_id: str | None = None,
        document_language: str | None = None,
        top_k: int = 10,
    ) -> list[PolicyRagHitRecord]: ...

    # --- Case Overlay Ratios & State ---
    def update_case_overlay_state(
        self,
        tenant_id: str,
        case_id: str,
        *,
        overlay_enabled: bool,
        pinned_policy_pack_id: str | None = None,
        case_inputs: dict[str, Any] | None = None,
        expected_row_version: int | None = None,
        tx: Any = None,
    ) -> Any: ...

    def save_policy_overlay_ratios(
        self,
        tenant_id: str,
        case_id: str,
        *,
        period_ratios: dict[str, dict[str, Any]],
        dmn_model_id: str,
        dmn_xml_sha256: str,
        tx: Any = None,
    ) -> int: ...

    # --- Prompt Registry & Eval Runs ---
    def list_locked_prompts(self) -> list[PromptRegistryRecord]: ...

    def list_tenant_prompts(self, tenant_id: str, *, tx: Any = None) -> list[PromptRegistryRecord]: ...

    def get_prompt(self, tenant_id: str, prompt_id: str, *, tx: Any = None) -> PromptRegistryRecord | None: ...

    def create_prompt_draft(
        self,
        tenant_id: str,
        *,
        prompt_key: str,
        tier: str,
        template_text: str,
        sha256: str,
        created_by_actor_id: str,
        tx: Any = None,
    ) -> PromptRegistryRecord: ...

    def save_prompt_eval(
        self,
        tenant_id: str,
        *,
        prompt_id: str,
        golden_precision: str,
        golden_recall: str,
        redteam_passed: bool,
        report: dict[str, Any],
        tx: Any = None,
    ) -> PromptEvalRecord: ...

    def set_prompt_status(
        self,
        tenant_id: str,
        prompt_id: str,
        *,
        status: str,
        tx: Any = None,
    ) -> PromptRegistryRecord: ...

    def activate_prompt(
        self,
        tenant_id: str,
        prompt_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> PromptRegistryRecord: ...

    # --- Canonical Synonym Activation (Q3/A2) ---
    def activate_canonical_field_draft(
        self,
        tenant_id: str,
        draft_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> dict[str, Any]: ...

    # --- KPI Events & Retention / Offboard Checks ---
    def record_kpi_event(
        self,
        tenant_id: str,
        *,
        metric_name: str,
        metric_value: str,
        case_id: str | None = None,
        dimensions: dict[str, Any] | None = None,
        tx: Any = None,
    ) -> KpiEventRecord: ...

    def list_kpi_events(
        self, tenant_id: str, *, window_days: int = 30, limit: int = 200
    ) -> list[KpiEventRecord]: ...

    def count_active_retention_snapshots(self, tenant_id: str) -> int: ...


class GovernanceWorkflowPort(Protocol):
    """Port for durable Temporal workflows introduced in Sprint 5."""

    def start_policy_rag_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        policy_pack_id: str,
        job_id: str,
        storage_object_key: str,
        file_name: str,
        document_language: str,
        correlation_id: str,
        inline_text_pages: list[str] | None = None,
    ) -> str: ...

    def start_overlay_recalc_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        case_id: str,
        job_id: str,
        overlay_enabled: bool,
        policy_pack_id: str | None,
        correlation_id: str,
    ) -> str: ...

    def start_go_live_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        correlation_id: str,
    ) -> tuple[str, dict[str, Any]]: ...

    def start_exit_export_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        approval_id: str,
        job_id: str,
        include_documents: bool,
        include_audit_chain: bool,
        correlation_id: str,
    ) -> str: ...
