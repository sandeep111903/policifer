"""Hexagonal Port protocols for Presigned S3 Storage, Cases, Documents, Jobs, and Ingestion Workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from src.fdi_core.ports.ai_ports import ParsedDocumentAST, ParsedTable

JobStatus = Literal[
    "QUEUED",
    "WARMING_UP",
    "PARSING",
    "EXTRACTING",
    "MAPPING",
    "VALIDATING",
    "NARRATIVE",
    "COMPLETED",
    "NEEDS_REVIEW",
    "FAILED",
    "CANCELLED",
]
UploadStatus = Literal["PENDING_UPLOAD", "UPLOADED", "VERIFIED", "QUARANTINED", "FAILED"]


@dataclass(frozen=True)
class PresignedPostPolicy:
    url: str
    fields: dict[str, str]
    object_key: str
    bucket: str
    max_bytes: int
    expires_in_s: int


@dataclass(frozen=True)
class UploadedObjectMeta:
    exists: bool
    size_bytes: int = 0
    sha256_hex: str | None = None
    content_type: str | None = None


@dataclass(frozen=True)
class CounterpartyRecord:
    counterparty_id: str
    tenant_id: str
    legal_name: str
    entity_type: Literal["CORPORATE"]
    country_code: str
    portfolio_id: str
    external_ref: str | None = None
    registration_number: str | None = None
    company_registration_date: str | None = None
    nace_code: str | None = None


@dataclass(frozen=True)
class CaseRecord:
    case_id: str
    tenant_id: str
    counterparty_id: str
    portfolio_id: str
    status: str
    requested_periods: tuple[str, ...]
    external_case_ref: str | None = None
    overlay_enabled: bool = False
    row_version: int = 1
    created_by_actor_id: str = ""
    pinned_policy_pack_id: str | None = None
    case_inputs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DocumentRecord:
    document_id: str
    tenant_id: str
    case_id: str
    counterparty_id: str
    portfolio_id: str
    original_file_name: str
    storage_object_key: str
    size_bytes: int
    sha256: str
    mime_type: str
    upload_status: UploadStatus
    doc_category: str | None = None
    doc_class: str | None = None
    scenario: str | None = None
    assurance_type: str | None = None
    page_count: int | None = None
    integrity_status: str = "CLEAN"


@dataclass(frozen=True)
class JobStepRecord:
    step_seq: int
    step_name: str
    status: str
    duration_ms: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class JobRecord:
    job_id: str
    tenant_id: str
    job_type: str
    case_id: str | None
    document_id: str | None
    temporal_workflow_id: str
    correlation_id: str
    status: JobStatus
    current_step: str
    progress_pct: int
    heartbeat_at: str | None = None
    error_code: str | None = None
    error_summary: str | None = None
    created_by_actor_id: str | None = None
    steps: tuple[JobStepRecord, ...] = ()


@dataclass(frozen=True)
class FieldProvenanceMeta:
    """Persistent lineage & override-lock metadata mapped 1:1 to `fdi_core.financial_states` columns."""

    financial_state_id: str | None = None
    status: str = "POPULATED"  # POPULATED | MISSING | CONFLICT | OVERRIDDEN
    field_type: str = "EXTRACTED"  # EXTRACTED | DERIVED | MANUAL | CARRIED_OVER
    provenance_type: str = "DOCUMENT"  # DOCUMENT | CARRIED_SNAPSHOT | DMN_DERIVED | SPECIALIST_OVERRIDE
    carried_from_snapshot_id: str | None = None
    source_document_id: str | None = None
    is_override_locked: bool = False
    override_lock_tier: str = "NONE"  # NONE | SPECIALIST | PEER_DUAL_CONTROL
    pending_approval_id: str | None = None
    conflict_state: str = "NONE"  # NONE | OPEN | RESOLVED
    confidence: float | None = None
    confidence_band: str = "TIER3_HIGH"  # TIER1_LOW (<0.70) | TIER2_MEDIUM (0.70-0.89) | TIER3_HIGH (>=0.90)
    mapping_method: str | None = None  # SYNONYM | LLM | MANUAL


@dataclass(frozen=True)
class PeriodFinancialState:
    period_label: str
    scenario: str
    currency: str
    scale: str
    extracted_fields: dict[str, str]
    field_bboxes: dict[str, dict[str, Any]]
    derived_fields: dict[str, str | None]
    ratios: dict[str, Any]
    validation_report: dict[str, Any]
    dmn_model_name: str
    dmn_xml_sha256: str
    narrative_brief: str | None = None
    field_provenance: dict[str, FieldProvenanceMeta] = field(default_factory=dict)
    policy_overlay_ratios: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CaseChunkRecord:
    chunk_id: str
    tenant_id: str
    case_id: str
    document_id: str
    page_no: int
    chunk_index: int
    body: str
    embedding: tuple[float, ...]


class PresignedStoragePort(Protocol):
    def create_presigned_post(
        self,
        *,
        bucket: str,
        object_key: str,
        content_type: str,
        max_bytes: int,
        sha256_hex: str,
        expires_in_s: int = 600,
    ) -> PresignedPostPolicy: ...

    def inspect_uploaded_object(self, *, bucket: str, object_key: str) -> UploadedObjectMeta: ...

    def get_object_bytes(self, *, bucket: str, object_key: str) -> bytes: ...

    def create_presigned_viewer_url(
        self,
        *,
        bucket: str,
        object_key: str,
        expires_in_s: int = 300,
    ) -> str: ...

    def put_object_lock_anchor(
        self,
        *,
        bucket: str,
        object_key: str,
        payload_bytes: bytes,
        mode: str = "GOVERNANCE",
        retain_days: int = 365,
    ) -> str: ...

    def put_export_object(
        self,
        *,
        bucket: str,
        object_key: str,
        payload_bytes: bytes,
        content_type: str,
    ) -> str: ...

    def create_presigned_download_url(
        self,
        *,
        bucket: str,
        object_key: str,
        filename: str,
        expires_in_s: int = 300,
    ) -> str: ...


class IngestionWorkflowPort(Protocol):
    def start_document_ingestion(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        case_id: str,
        document_id: str,
        job_id: str,
        correlation_id: str,
    ) -> str: ...

    def cancel_workflow(self, *, temporal_namespace: str, workflow_id: str) -> bool: ...


class CaseRuntimeRepositoryPort(Protocol):
    def create_counterparty(self, tenant_id: str, data: dict[str, Any]) -> CounterpartyRecord: ...
    def list_counterparties(self, tenant_id: str, allowed_portfolios: frozenset[str] | None) -> list[CounterpartyRecord]: ...
    def get_counterparty(self, tenant_id: str, counterparty_id: str) -> CounterpartyRecord | None: ...

    def create_case(self, tenant_id: str, data: dict[str, Any], created_by: str) -> CaseRecord: ...
    def list_cases(self, tenant_id: str, allowed_portfolios: frozenset[str] | None, external_case_ref: str | None = None) -> list[CaseRecord]: ...
    def get_case(self, tenant_id: str, case_id: str, *, tx: Any = None) -> CaseRecord | None: ...
    def lock_case_for_update(self, tenant_id: str, case_id: str, *, tx: Any = None) -> CaseRecord | None: ...
    def set_case_status(self, tenant_id: str, case_id: str, status: str, *, tx: Any = None) -> CaseRecord: ...
    def bump_case_row_version(self, tenant_id: str, case_id: str, *, tx: Any = None) -> int: ...

    def create_or_reuse_document_intent(
        self,
        tenant_id: str,
        *,
        tenant_slug: str,
        case: CaseRecord,
        original_file_name: str,
        size_bytes: int,
        sha256: str,
        mime_type: str,
        doc_category: str | None,
        scenario: str | None,
        doc_class: str | None = None,
        assurance_type: str | None = None,
    ) -> tuple[DocumentRecord, bool]: ...

    def get_document(self, tenant_id: str, case_id: str, document_id: str) -> DocumentRecord | None: ...
    def list_documents(self, tenant_id: str, case_id: str) -> list[DocumentRecord]: ...
    def update_document_status(
        self,
        tenant_id: str,
        document_id: str,
        *,
        upload_status: UploadStatus,
        size_bytes: int | None = None,
        page_count: int | None = None,
        integrity_status: str | None = None,
    ) -> DocumentRecord: ...

    def create_job(
        self,
        tenant_id: str,
        *,
        job_type: str,
        case_id: str | None,
        document_id: str | None,
        temporal_workflow_id: str,
        correlation_id: str,
        created_by: str | None,
    ) -> JobRecord: ...

    def get_job(self, tenant_id: str, job_id: str) -> JobRecord | None: ...
    def list_jobs(self, tenant_id: str, case_id: str | None = None) -> list[JobRecord]: ...
    def update_job(
        self,
        tenant_id: str,
        job_id: str,
        *,
        status: JobStatus,
        current_step: str,
        progress_pct: int,
        heartbeat_at: str | None = None,
        error_code: str | None = None,
        error_summary: str | None = None,
        append_step: JobStepRecord | None = None,
        temporal_workflow_id: str | None = None,
    ) -> JobRecord: ...

    def save_parsed_ast(
        self,
        tenant_id: str,
        case_id: str,
        document_id: str,
        ast: ParsedDocumentAST,
    ) -> None: ...

    def get_parsed_tables(self, tenant_id: str, document_id: str) -> list[ParsedTable]: ...

    def get_pending_case_chunks(self, tenant_id: str, document_id: str) -> list[CaseChunkRecord]: ...

    def record_mapping_run(
        self,
        tenant_id: str,
        document_id: str,
        *,
        prompt_sha256: str,
        model_id: str,
        input_hash: str,
        validated_output: dict[str, Any],
    ) -> None: ...

    def save_extracted_periods(
        self,
        tenant_id: str,
        case_id: str,
        document_id: str,
        periods_map: dict[str, dict[str, Any]],
        *,
        scenario: str = "ACTUAL",
    ) -> None: ...

    def get_extracted_periods(self, tenant_id: str, case_id: str) -> dict[str, dict[str, Any]]: ...

    def save_period_financials(
        self,
        tenant_id: str,
        case_id: str,
        periods: list[PeriodFinancialState],
        *,
        tx: Any = None,
    ) -> None: ...
    def get_case_financials(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[PeriodFinancialState]: ...
    def set_field_pending_approval(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        field_id: str,
        approval_id: str | None,
        *,
        tx: Any = None,
    ) -> str | None: ...
    def set_field_conflict_state(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        field_id: str,
        *,
        conflict_state: str,
        status: str | None = None,
        tx: Any = None,
    ) -> str | None: ...
    def find_validation_result_id(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        check_id: str,
        *,
        tx: Any = None,
    ) -> str | None: ...
    def insert_canonical_field_draft(
        self,
        tenant_id: str,
        *,
        base_field_id: str,
        proposed_synonym: str,
        rationale: str,
        actor_id: str,
        tx: Any = None,
    ) -> str: ...

    def save_case_chunks(self, tenant_id: str, case_id: str, chunks: list[CaseChunkRecord]) -> None: ...
    def search_case_chunks(
        self,
        tenant_id: str,
        case_id: str,
        *,
        query_text: str,
        query_embedding: tuple[float, ...],
        top_k: int,
    ) -> list[dict[str, Any]]: ...
