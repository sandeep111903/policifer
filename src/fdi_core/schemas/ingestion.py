"""Strict Pydantic DTOs (extra='forbid') for Sprint 3: Counterparties, Cases, Presigned S3 Intake,
Jobs, Financials, Case Search, and Manual On-Demand AI Warmup."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- Counterparties (Group 2 — Corporate Only) ----
class CreateCounterpartyRequest(StrictModel):
    legal_name: str = Field(min_length=2, max_length=200)
    entity_type: Literal["CORPORATE"] = "CORPORATE"
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    portfolio_id: str = Field(min_length=1, max_length=64)
    external_ref: str | None = Field(default=None, max_length=128)
    registration_number: str | None = Field(default=None, max_length=64)
    company_registration_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    nace_code: str | None = Field(default=None, max_length=16)


class CounterpartyResponse(StrictModel):
    counterparty_id: str
    legal_name: str
    entity_type: Literal["CORPORATE"]
    country_code: str
    portfolio_id: str
    external_ref: str | None = None
    registration_number: str | None = None
    company_registration_date: str | None = None
    nace_code: str | None = None


class CounterpartyListResponse(StrictModel):
    counterparties: list[CounterpartyResponse]
    next_cursor: str | None = None


# ---- Cases (Group 3) ----
class CreateCaseRequest(StrictModel):
    counterparty_id: str
    external_case_ref: str | None = Field(default=None, max_length=128)
    requested_periods: list[str] = Field(default_factory=list, max_length=10)


class CaseResponse(StrictModel):
    case_id: str
    counterparty_id: str
    portfolio_id: str
    status: str
    external_case_ref: str | None = None
    requested_periods: list[str]
    overlay_enabled: bool
    row_version: int


class CaseListResponse(StrictModel):
    cases: list[CaseResponse]
    next_cursor: str | None = None


# ---- Direct-to-S3 Presigned POST Document Intake (Group 3) ----
class UploadIntentRequest(StrictModel):
    file_name: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(ge=1, le=100 * 1024 * 1024)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    mime_type: Literal[
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "text/csv",
    ] = "application/pdf"
    doc_category: Literal[
        "CAT1_STATUTORY_ACCOUNTS",
        "CAT2_INTERIM_FORECAST",
        "CAT3_BANK_CASHFLOW",
        "CAT4_TAX_REGISTRY",
        "CAT5_RISK_COLLATERAL",
    ] = "CAT1_STATUTORY_ACCOUNTS"
    doc_class: Literal[
        "ANNUAL_REPORT",
        "MGMT_ACCOUNTS",
        "LE",
        "PROJECTION",
        "BUSINESS_PLAN",
        "TRANSACTION_DATA",
        "TAX_RETURN",
        "SUPPORTING_DOCUMENT",
    ] | None = None
    scenario: Literal["ACTUAL", "INTERIM", "FORECAST", "PRO_FORMA"] = "ACTUAL"
    assurance_type: Literal["AUDITED", "REVIEWED", "COMPILED", "UNAUDITED", "INTERNAL"] | None = None


class UploadIntentResponse(StrictModel):
    document_id: str
    reused_failed_document: bool
    upload_url: str
    upload_fields: dict[str, str]
    max_bytes: int
    expires_in_s: int


class ConfirmUploadResponse(StrictModel):
    document_id: str
    upload_status: str
    job_id: str
    job_status: str
    temporal_workflow_id: str


class DocumentSummary(StrictModel):
    document_id: str
    original_file_name: str
    size_bytes: int
    sha256: str
    mime_type: str
    upload_status: str
    doc_category: str | None = None
    doc_class: str | None = None
    scenario: str | None = None
    assurance_type: str | None = None
    page_count: int | None = None
    integrity_status: str


class DocumentListResponse(StrictModel):
    documents: list[DocumentSummary]
    next_cursor: str | None = None


class ViewerUrlResponse(StrictModel):
    document_id: str
    viewer_url: str
    expires_in_s: int


# ---- Durable Jobs (Group 3) ----
class JobStepResponse(StrictModel):
    step_seq: int
    step_name: str
    status: str
    duration_ms: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class JobResponse(StrictModel):
    job_id: str
    job_type: str
    case_id: str | None = None
    document_id: str | None = None
    temporal_workflow_id: str
    correlation_id: str
    status: str
    current_step: str
    progress_pct: int
    heartbeat_at: str | None = None
    error_code: str | None = None
    error_summary: str | None = None
    steps: list[JobStepResponse] = Field(default_factory=list)


class JobListResponse(StrictModel):
    jobs: list[JobResponse]
    next_cursor: str | None = None


# ---- Financial Spread & Case Search (Group 4) ----
class PeriodFinancialsResponse(StrictModel):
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
    policy_overlay_ratios: dict[str, Any] = Field(default_factory=dict)


class CaseFinancialsResponse(StrictModel):
    case_id: str
    row_version: int
    overlay_enabled: bool
    periods: list[PeriodFinancialsResponse]


class CaseSearchRequest(StrictModel):
    query: str = Field(min_length=2, max_length=500)
    top_k: int = Field(default=10, ge=1, le=50)


class CaseSearchHit(StrictModel):
    chunk_id: str
    document_id: str
    page_no: int
    chunk_index: int
    score: float
    vector_score: float
    fts_score: float
    snippet: str


class CaseSearchResponse(StrictModel):
    case_id: str
    embedding_model: str
    hits: list[CaseSearchHit]


# ---- Manual On-Demand AI Warmup & Status (Group 9 — NEVER Scheduled) ----
class EndpointReadinessItem(StrictModel):
    role: Literal["PARSER", "LLM", "VLM", "EMBEDDING"]
    model_id: str
    readiness: Literal["COLD", "WARMING", "READY", "ERROR"]
    last_warmed_at: str | None = None
    last_latency_ms: float | None = None
    last_error: str | None = None


class WarmupAcceptedResponse(StrictModel):
    status: Literal["ACCEPTED"] = "ACCEPTED"
    mode: Literal["ON_DEMAND_MANUAL"] = "ON_DEMAND_MANUAL"
    triggered_roles: list[Literal["PARSER", "LLM", "VLM", "EMBEDDING"]]
    endpoints: list[EndpointReadinessItem]


class EndpointStatusListResponse(StrictModel):
    endpoints: list[EndpointReadinessItem]
