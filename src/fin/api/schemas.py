from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field


class JobSubmitRequest(BaseModel):
    tenant_id: str = Field(default="default", description="Tenant or organization identifier")
    case_id: str = Field(..., description="Unique Case ID (e.g. CASE-101)")
    file_name: str = Field(..., description="File name of the document uploaded to S3")
    s3_bucket: Optional[str] = Field(
        default="policifer-rag-processing-dev",
        description="S3 bucket name where Pega uploads the attachment",
    )
    s3_key: Optional[str] = Field(
        default=None,
        description="Optional S3 object key or prefix. Defaults to 'tenants/<tenant_id>/documents/fin_docs/<file_name>'",
    )
    drive_file_id: Optional[str] = Field(None, description="Optional legacy Google Drive file ID")
    drive_folder_id: Optional[str] = Field(default=None, description="Optional legacy Google Drive folder ID")
    language: Optional[str] = Field(default="nl", description="Expected document language: 'nl' or 'en'")
    period: Optional[str] = Field(default="2025", description="Target fiscal year e.g. '2025' or '2024'")
    webhook_url: Optional[str] = Field(None, description="Webhook endpoint to notify upon job completion")
    webhook_secret: Optional[str] = Field(None, description="Optional secret for HMAC webhook signing")


class StepLogItem(BaseModel):
    step: str
    status: str
    duration_s: Optional[float] = None
    detail: Optional[dict[str, Any]] = None


class CrossDocumentConflictDTO(BaseModel):
    field_id: str
    period: str
    document_value: Optional[float] = None
    conflicting_document_id: str
    conflicting_document_name: Optional[str] = None
    conflicting_document_category: Optional[str] = None
    conflicting_value: Optional[float] = None
    selected_value: Optional[float] = None
    selected_document_id: Optional[str] = None
    resolution: str


class JobResponse(BaseModel):
    job_id: str
    tenant_id: str
    case_id: str
    document_id: Optional[str] = None
    file_name: Optional[str] = None
    status: str
    current_step: str
    progress_pct: int
    periods: list[str] = []
    document_category: Optional[str] = None
    document_category_description: Optional[str] = None
    total_pages: Optional[int] = None
    fields_found_count: int = 0
    fields_found: list[str] = []
    fields_by_period: dict[str, list[str]] = {}
    average_confidence: Optional[float] = None
    has_cross_document_conflict: bool = False
    cross_document_conflicts: list[CrossDocumentConflictDTO] = []
    step_log: list[StepLogItem] = []
    error: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime


class FieldItemDTO(BaseModel):
    field_id: str
    period: str
    value: Optional[float] = None  # null if MISSING
    unit: str = "EUR"
    scale: float = 1.0
    currency: str = "EUR"
    status: str  # "POPULATED" or "MISSING"
    field_type: str = "EXTRACTED"  # "EXTRACTED" or "DERIVED"
    attributes: dict[str, Any] = {}
    provenance: Optional[str] = "EXTRACTED"
    failed_checks: list[str] = []
    narrative: Optional[str] = None
    source_document_id: Optional[str] = None
    source_document_name: Optional[str] = None
    source_page: Optional[int] = None
    bbox: Optional[list[float]] = None
    confidence: Optional[float] = None
    method: Optional[str] = None


class CaseFinancialsResponse(BaseModel):
    tenant_id: str
    case_id: str
    period: str
    populated_count: int
    missing_count: int
    report_narrative: Optional[str] = None
    fields: list[FieldItemDTO]
    derived_fields: list[FieldItemDTO] = []
    consistency_checks: list[dict[str, Any]] = []
    context: dict[str, Any] = {}
    case_inputs: dict[str, Any] = {}


class RatioItemDTO(BaseModel):
    ratio_id: str
    formula_id: Optional[str] = None
    registry_version: Optional[str] = None
    period_id: Optional[str] = None
    period_type: Optional[str] = "FINAL"
    value: Optional[float] = None
    unit: str = "x"
    status: str
    secondary_flags: list[str] = []
    missing_inputs: list[str] = []
    computed_inputs: dict[str, Any] = {}
    input_provenance: dict[str, str] = {}
    failed_checks: list[str] = []
    policy_threshold: Optional[dict[str, Any]] = None
    policy_gap: list[str] = []
    period_basis: Optional[str] = None
    sub_metrics: Optional[dict[str, Any]] = None
    narrative: Optional[str] = None


class CaseRatiosResponse(BaseModel):
    tenant_id: str
    case_id: str
    period: str
    registry_version: Optional[str] = None
    report_narrative: Optional[str] = None
    ratios: list[RatioItemDTO]


class CaseInputsUpdateRequest(BaseModel):
    tenant_id: str = "default"
    period: str = "CASE"
    inputs: dict[str, Any] = Field(default_factory=dict, description="Specialist CASE_INPUT values")
    context_overrides: dict[str, Any] = Field(default_factory=dict, description="Context field overrides")


class CaseSearchRequest(BaseModel):
    tenant_id: str = "default"
    case_id: Optional[str] = None
    query: Optional[str] = Field(None, description="Search query string")
    q: Optional[str] = Field(None, description="Search query alias (q)")
    searchTerm: Optional[str] = Field(None, description="Search term alias (searchTerm)")
    limit: int = Field(default=10, ge=1, le=50)
    document_id: Optional[str] = None
    fiscal_year: Optional[str] = None
    section_type: Optional[str] = None
    linked_field: Optional[str] = None

    @property
    def resolved_query(self) -> Optional[str]:
        val = self.query or self.q or self.searchTerm
        return val.strip() if val else None


class SearchResultItemDTO(BaseModel):
    rank: int
    chunk_id: str
    document_id: str
    section_type: str
    page_start: int
    page_end: int
    body: str
    linked_fields: list[str] = []
    similarity: float


class CanonicalFieldSchemaDTO(BaseModel):
    tenant_id: str = "default"
    field_id: str
    label: str
    field_type: str = "EXTRACTED"
    document_category: str = "Annual accounts"
    definition: str = ""
    sign: str = "positive"
    unit: str = "EUR"
    multi_row: bool = False
    required: bool = False
    used_for: Optional[str] = None
    attributes: dict[str, Any] = {}
    formula: Optional[str] = None
    synonyms_nl: list[str] = []
    synonyms_en: list[str] = []
    is_system: bool = False
    is_active: bool = True
    display_order: int = 100
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class CanonicalFieldCreateRequest(BaseModel):
    tenant_id: str = Field(default="default", description="Tenant identifier")
    field_id: str = Field(..., description="Unique camelCase canonical field ID (e.g. 'orderBacklog')")
    label: Optional[str] = Field(None, description="Human-readable label (e.g. 'Order Backlog')")
    field_type: Optional[str] = Field(
        default=None,
        description="Automatically set to 'DERIVED' if formula is provided, otherwise 'EXTRACTED'",
    )
    document_category: str = Field(
        default="Annual accounts",
        description=(
            "Target document category where the system searches for this field: "
            "'Annual accounts', 'Interim figures', 'Latest estimate', 'Business plan', "
            "'Transaction data', 'FinancialForecast', or 'All'"
        ),
    )
    definition: Optional[str] = Field(
        None, description="Mandatory financial definition/description of the field"
    )
    description: Optional[str] = Field(
        None, description="Alias for definition (mandatory if definition is not provided)"
    )
    sign: str = Field(
        default="positive",
        description="Sign normalization rule: 'positive', 'expense', 'signed', or 'signed_expense'",
    )
    unit: str = Field(default="EUR", description="Unit of measurement (e.g. 'EUR', 'FTE')")
    multi_row: bool = Field(default=False, description="Whether multiple table rows can sum into this field")
    required: bool = Field(default=False, description="Whether this field is required on every statement")
    used_for: Optional[str] = Field(default="Custom Pega extraction", description="Downstream usage description")
    attributes: dict[str, Any] = Field(default_factory=dict)
    formula: Optional[str] = Field(None, description="Optional formula for DERIVED fields")
    synonyms_nl: Optional[list[str] | str] = Field(
        None,
        description="Optional Dutch (NL) extraction synonyms as a list of strings or comma-separated string",
    )
    synonyms_en: Optional[list[str] | str] = Field(
        None,
        description="Optional English (EN) extraction synonyms as a list of strings or comma-separated string",
    )
    is_active: bool = Field(default=True)
    display_order: Optional[int] = Field(None)


class CanonicalFieldUpdateRequest(BaseModel):
    tenant_id: str = Field(default="default")
    label: Optional[str] = None
    document_category: Optional[str] = None
    definition: Optional[str] = None
    description: Optional[str] = None
    sign: Optional[str] = None
    unit: Optional[str] = None
    multi_row: Optional[bool] = None
    required: Optional[bool] = None
    used_for: Optional[str] = None
    attributes: Optional[dict[str, Any]] = None
    formula: Optional[str] = None
    synonyms_nl: Optional[list[str] | str] = None
    synonyms_en: Optional[list[str] | str] = None
    is_active: Optional[bool] = None
    display_order: Optional[int] = None


class GenerateSynonymsRequest(BaseModel):
    field_id: str = Field(..., description="Canonical field ID (e.g. 'marketingExpenses')")
    definition: Optional[str] = Field(None, description="Mandatory definition/description of the field")
    description: Optional[str] = Field(None, description="Alias for definition")
    document_category: str = Field(
        default="Annual accounts",
        description=(
            "Target document category: 'Annual accounts', 'Interim figures', 'Latest estimate', "
            "'Business plan', 'Transaction data', or 'FinancialForecast'"
        ),
    )
    label: Optional[str] = Field(None, description="Optional human-readable label")


class GenerateSynonymsResponse(BaseModel):
    synonyms_nl: list[str]
    synonyms_en: list[str]


class ValidateFormulaRequest(BaseModel):
    tenant_id: str = Field(default="default", description="Tenant identifier")
    formula: str = Field(
        ...,
        description="Mathematical formula or natural-language expression (e.g. 'ebitda - marketingExpenses' or 'EBITDA minus marketing expenses')",
    )
    field_id: Optional[str] = Field(
        None,
        description="Optional canonical field_id being created/updated (used to detect circular self-references)",
    )


class ValidateFormulaResponse(BaseModel):
    is_valid: bool
    field_type: str
    original_formula: str
    normalized_formula: Optional[str] = None
    referenced_fields: list[str] = []
    unknown_fields: list[str] = []
    suggestions: dict[str, list[str]] = {}
    error_type: Optional[str] = None
    message: str


class CanonicalFieldBulkSyncRequest(BaseModel):
    tenant_id: str = Field(default="default")
    fields: list[dict[str, Any]] = Field(
        ..., description="List of canonical field definitions pushed from Pega UI"
    )


class CanonicalSchemaResponse(BaseModel):
    tenant_id: str = "default"
    version: str = "2.0"
    total_count: int
    extracted_count: int
    derived_count: int
    custom_count: int
    fields: list[CanonicalFieldSchemaDTO]


class FieldOverrideItem(BaseModel):
    period: str = Field(..., description="Fiscal year e.g. '2025'")
    field_id: str = Field(..., description="Canonical field ID e.g. 'ebitda'")
    value: float = Field(..., description="Specialist overridden numeric value")
    unit: str = Field(default="EUR")
    scale: float = Field(default=1.0)
    override_reason_code: str = Field(..., description="Mandatory override reason code")
    comment: Optional[str] = Field(None, description="Optional specialist comment")


class CaseFieldOverrideRequest(BaseModel):
    tenant_id: str = Field(default="default")
    updated_by: Optional[str] = Field(default="specialist")
    approval_status: Optional[str] = Field(default="OVERRIDDEN")
    overrides: list[FieldOverrideItem] = Field(..., description="List of specialist inline overrides")

