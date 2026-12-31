"""Pydantic v2 DTO Contracts for Sprint 4/4.5 (Analyst Trust, Overrides, Carry-Over, Snapshots, Machine Auth & Webhooks)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _StrictModel(BaseModel):
    """Base model enforcing strict contract schema (`extra='forbid'`) across all Sprint 4/4.5 DTOs."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Group 5A: Row Viewer, Remap / Split / Combine / Exclude & Synonym Proposal
# ---------------------------------------------------------------------------

RemapAction = Literal["MAP", "SPLIT", "COMBINE", "EXCLUDE"]


class ExtractedRowItem(_StrictModel):
    table_row_id: str
    table_ref: str
    row_ref: str
    label_orig: str
    period_values: dict[str, str]
    bbox: dict[str, Any] | None = None
    mapped_fields: list[dict[str, Any]] = Field(default_factory=list)


class ExtractedRowListResponse(_StrictModel):
    case_id: str
    document_id: str
    rows: list[ExtractedRowItem]
    next_cursor: str | None = None


class RowRemapAllocation(_StrictModel):
    field_id: str = Field(..., min_length=1, max_length=120)
    weight_pct: float = Field(default=100.0, gt=0.0, le=100.0)


class RowRemapRequest(_StrictModel):
    period_label: str = Field(..., min_length=1, max_length=32)
    table_row_ids: list[str] = Field(..., min_length=1)
    action: RemapAction
    allocations: list[RowRemapAllocation] = Field(default_factory=list)
    rationale: str = Field(..., min_length=5, max_length=1000)
    propose_synonym: bool = False
    synonym_label: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def _validate_remap_semantics(self) -> RowRemapRequest:
        if self.action == "MAP":
            if len(self.allocations) != 1:
                raise ValueError("MAP action requires exactly 1 target allocation.")
            if abs(Decimal(str(self.allocations[0].weight_pct)) - Decimal(100)) > Decimal("0.001"):
                raise ValueError("MAP allocation weight_pct must equal 100.0.")
        elif self.action == "COMBINE":
            if len(self.table_row_ids) < 2:
                raise ValueError("COMBINE action requires at least 2 source table_row_ids.")
            if len(self.allocations) != 1:
                raise ValueError("COMBINE action requires exactly 1 target allocation.")
            if abs(Decimal(str(self.allocations[0].weight_pct)) - Decimal(100)) > Decimal("0.001"):
                raise ValueError("COMBINE allocation weight_pct must equal 100.0.")
        elif self.action == "SPLIT":
            if len(self.allocations) < 2:
                raise ValueError("SPLIT action requires at least 2 target allocations.")
            total_pct = sum(Decimal(str(a.weight_pct)) for a in self.allocations)
            if abs(total_pct - Decimal(100)) > Decimal("0.001"):
                raise ValueError(f"SPLIT allocation weights must sum to 100.0%, got {total_pct}%.")
        elif self.action == "EXCLUDE" and self.allocations:
            raise ValueError("EXCLUDE action must not specify target allocations.")
        return self


class RowRemapResponse(_StrictModel):
    case_id: str
    period_label: str
    action: RemapAction
    affected_fields: list[str]
    case_row_version: int
    synonym_approval_id: str | None = None
    recalculated: bool = True
    status: Literal["APPLIED", "PENDING_PEER_APPROVAL"] = "APPLIED"
    materiality_flag: bool = False
    materiality_reasons: list[str] = Field(default_factory=list)
    approval_id: str | None = None


# ---------------------------------------------------------------------------
# Group 5B: Conflict Cards
# ---------------------------------------------------------------------------


class ConflictCandidate(_StrictModel):
    source_document_id: str | None = None
    source_label: str
    value: str
    trust_tier: int = Field(default=3, ge=1, le=5)
    page_no: int | None = None
    reported_date: str | None = None


class ConflictCardResponse(_StrictModel):
    conflict_id: str
    case_id: str
    period_label: str
    field_id: str
    candidates: list[ConflictCandidate]
    recommended_candidate_idx: int | None = None
    status: Literal["OPEN", "RESOLVED"]
    chosen_candidate_idx: int | None = None
    resolution_rationale: str | None = None
    resolved_by_actor_id: str | None = None
    row_version: int = 1
    materiality_flag: bool = False
    materiality_reasons: list[str] = Field(default_factory=list)
    approval_id: str | None = None


class ConflictCardListResponse(_StrictModel):
    case_id: str
    conflicts: list[ConflictCardResponse]
    next_cursor: str | None = None


class ConflictResolveRequest(_StrictModel):
    chosen_candidate_idx: int = Field(..., ge=0)
    rationale: str = Field(..., min_length=5, max_length=1000)


# ---------------------------------------------------------------------------
# Group 5C: 5-W Override Lock, Tier-1 Waivers & WORM Audit Trail
# ---------------------------------------------------------------------------


class MaterialityPolicyConfig(_StrictModel):
    """Read-only active materiality policy (fixed 5.0% platform default or governed Policy Overlay DMN)."""

    materiality_threshold_pct: float = Field(default=5.0, ge=0.0, le=100.0)
    require_peer_for_tier1_fields: bool = True
    require_peer_for_bcr_inputs: bool = True
    source: Literal["PLATFORM_DEFAULT_MVP", "POLICY_OVERLAY_DMN"] = "PLATFORM_DEFAULT_MVP"
    bcr_sensitive_fields: list[str] = Field(default_factory=list)


class OverrideCreateRequest(_StrictModel):
    period_label: str = Field(..., min_length=1, max_length=32)
    field_id: str = Field(..., min_length=1, max_length=120)
    new_value: str = Field(..., min_length=1, max_length=64)
    why_rationale: str = Field(..., min_length=10, max_length=1500)
    where_provenance: dict[str, Any] = Field(default_factory=dict)


class OverrideResponse(_StrictModel):
    case_id: str
    period_label: str
    field_id: str
    old_value: str | None
    new_value: str
    status: Literal["APPLIED", "PENDING_PEER_APPROVAL"]
    materiality_flag: bool
    materiality_reasons: list[str] = Field(default_factory=list)
    override_lock_tier: Literal["SPECIALIST", "PEER_DUAL_CONTROL"]
    approval_id: str | None = None
    audit_chain_seq: int
    audit_entry_hash: str
    case_row_version: int


class Tier1WaiverRequest(_StrictModel):
    period_label: str = Field(..., min_length=1, max_length=32)
    check_id: str | None = Field(default=None, pattern=r"^C-(01|03|04|05|08|10|12)$")
    why_rationale: str = Field(..., min_length=10, max_length=1500)
    waiver_document_id: str | None = None
    where_provenance: dict[str, Any] = Field(default_factory=dict)


class Tier1WaiverResponse(_StrictModel):
    case_id: str
    period_label: str
    check_id: str
    status: Literal["PENDING_WAIVER", "WAIVED"]
    approval_id: str
    audit_chain_seq: int
    audit_entry_hash: str


class AuditLogEntryResponse(_StrictModel):
    audit_id: str
    chain_seq: int
    case_id: str | None = None
    entity_type: str
    entity_id: str | None = None
    who_actor_id: str
    who_role: str
    old_value: str | None = None
    new_value: str | None = None
    why_rationale: str
    where_provenance: dict[str, Any] = Field(default_factory=dict)
    materiality_flag: bool = False
    dual_control_approver_actor_id: str | None = None
    prev_hash: str
    entry_hash: str
    when_utc: str


class AuditLogListResponse(_StrictModel):
    entries: list[AuditLogEntryResponse]
    chain_valid: bool = True
    chain_head_hash: str | None = None
    next_cursor: str | None = None


# ---------------------------------------------------------------------------
# Group 8: Peer Financial Specialist & Governance Approval Inbox
# ---------------------------------------------------------------------------


class ApprovalRequestResponse(_StrictModel):
    approval_id: str
    case_id: str | None = None
    portfolio_id: str | None = None
    request_type: str
    required_checker_role: Literal["CREDIT_RISK_OFFICER", "FINANCIAL_SPECIALIST"]
    target_entity_type: str
    target_entity_id: str
    diff_summary: dict[str, Any]
    maker_actor_id: str
    maker_role: str
    status: Literal["PENDING", "APPROVED", "REJECTED", "CANCELLED", "EXPIRED"]
    checker_actor_id: str | None = None
    checker_role: str | None = None
    decision_rationale: str | None = None


class ApprovalListResponse(_StrictModel):
    approvals: list[ApprovalRequestResponse]
    next_cursor: str | None = None


class ApprovalDecisionRequest(_StrictModel):
    decision: Literal["APPROVE", "REJECT"]
    rationale: str = Field(..., min_length=5, max_length=1500)


# ---------------------------------------------------------------------------
# Group 2B & 3B: Counterparty Carry-Over, Missing-Doc Chaser & PDF Viewer
# ---------------------------------------------------------------------------


class CarryOverPeriodCandidate(_StrictModel):
    period_label: str
    source_snapshot_id: str
    source_snapshot_version: int
    field_count: int
    currency: str
    already_present_in_case: bool


class CarryOverPreviewResponse(_StrictModel):
    case_id: str
    counterparty_id: str
    latest_snapshot_id: str | None = None
    available_periods: list[CarryOverPeriodCandidate] = Field(default_factory=list)


class CarryOverApplyRequest(_StrictModel):
    periods: list[str] = Field(..., min_length=1)
    overwrite_existing: bool = False


class CarryOverApplyResponse(_StrictModel):
    case_id: str
    source_snapshot_id: str
    carried_periods: list[str]
    fields_copied: int
    case_row_version: int


class MissingDocCreateRequest(_StrictModel):
    period_label: str | None = Field(default=None, max_length=32)
    required_doc_category: Literal[
        "CAT1_STATUTORY_ACCOUNTS",
        "CAT2_INTERIM_FORECAST",
        "CAT3_BANK_CASHFLOW",
        "CAT4_TAX_REGISTRY",
        "CAT5_RISK_COLLATERAL",
    ]
    reason: str = Field(..., min_length=5, max_length=500)


class MissingDocPatchRequest(_StrictModel):
    status: Literal["MISSING", "REQUESTED", "RECEIVED", "WAIVED"]
    resolved_document_id: str | None = None
    reason: str | None = Field(default=None, max_length=500)


class MissingDocResponse(_StrictModel):
    missing_doc_id: str
    case_id: str
    period_label: str | None = None
    required_doc_category: str
    reason: str | None = None
    status: Literal["MISSING", "REQUESTED", "RECEIVED", "WAIVED"]
    resolved_document_id: str | None = None


class MissingDocListResponse(_StrictModel):
    case_id: str
    missing_documents: list[MissingDocResponse]
    next_cursor: str | None = None


class DocumentViewerUrlResponse(_StrictModel):
    document_id: str
    viewer_url: str
    expires_in_s: int
    mime_type: str


# ---------------------------------------------------------------------------
# Group 6: Verified Snapshot Freeze (S3 Object Lock GOVERNANCE 1y) & Export
# ---------------------------------------------------------------------------


class SnapshotFreezeRequest(_StrictModel):
    signoff_note: str = Field(..., min_length=5, max_length=1500)


class SnapshotResponse(_StrictModel):
    snapshot_id: str
    case_id: str
    counterparty_id: str
    portfolio_id: str
    snapshot_version: int
    pinned_case_row_version: int
    periods_covered: list[str]
    neutral_dmn_sha256: str
    payload_sha256: str
    prev_snapshot_sha256: str | None = None
    s3_anchor_uri: str
    object_lock_mode: Literal["GOVERNANCE"] = "GOVERNANCE"
    retention_until: str
    sealed_by_actor_id: str
    signoff_note: str | None = None


class SnapshotListResponse(_StrictModel):
    snapshots: list[SnapshotResponse]
    next_cursor: str | None = None


class SnapshotExportResponse(_StrictModel):
    snapshot_id: str
    export_format: Literal["JSON", "XLSX"]
    download_url: str
    expires_in_s: int
    sha256: str
    size_bytes: int


# ---------------------------------------------------------------------------
# Group 1B / EventDeliveryPort: SSRF-Safe Standard Webhooks & Outbox DLQ
# ---------------------------------------------------------------------------


class WebhookCreateRequest(_StrictModel):
    target_url: str = Field(..., min_length=10, max_length=1024)
    event_types: list[str] = Field(..., min_length=1)
    signing_secret: str = Field(..., min_length=16, max_length=256)


class WebhookRotateSecretRequest(_StrictModel):
    new_signing_secret: str = Field(..., min_length=16, max_length=256)


class WebhookResponse(_StrictModel):
    subscription_id: str
    target_url: str
    event_types: list[str]
    active_secret_ref: str
    previous_secret_ref: str | None = None
    is_active: bool = True


class WebhookListResponse(_StrictModel):
    subscriptions: list[WebhookResponse]
    next_cursor: str | None = None


class WebhookDeleteResponse(_StrictModel):
    subscription_id: str
    is_active: bool = False
    audit_chain_seq: int


class WebhookTestPingResponse(_StrictModel):
    subscription_id: str
    delivered: bool
    http_status: int | None = None
    error: str | None = None


class OutboxEventResponse(_StrictModel):
    event_id: str
    event_type: str
    subject_id: str | None = None
    subject_seq: int | None = None
    correlation_id: str
    delivery_status: Literal["PENDING", "DELIVERED", "DEAD_LETTER"]
    attempts: int
    last_error: str | None = None
    cloudevent: dict[str, Any]


class OutboxListResponse(_StrictModel):
    events: list[OutboxEventResponse]
    next_cursor: str | None = None


class OutboxRedeliverResponse(_StrictModel):
    event_id: str
    delivery_status: Literal["PENDING", "DELIVERED", "DEAD_LETTER"]
    attempts: int
    http_status: int | None = None
    last_error: str | None = None


# ---------------------------------------------------------------------------
# P1-3: INTEGRATION_CLIENT bank-system clients (per-tenant Keycloak, PEM-only `private_key_jwt`)
# ---------------------------------------------------------------------------


class MachineClientCreateRequest(_StrictModel):
    """Register a bank system (e.g. Pega / LOS) as a confidential client in the tenant's Keycloak realm.

    Accepts either an inline SPKI PEM public key (`public_key_pem`) OR an SSRF-validated HTTPS
    `jwks_url` (mutually exclusive).
    """

    client_id: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    signing_alg: Literal["RS256", "ES256"] = "RS256"
    public_key_pem: str | None = Field(default=None, min_length=32, max_length=8192)
    jwks_url: str | None = Field(default=None, min_length=12, max_length=1024)
    allowed_portfolios: list[str] = Field(..., min_length=1, max_length=100)
    scopes: list[str] = Field(
        default_factory=lambda: ["cases:write", "cases:read", "documents:upload", "snapshots:read"]
    )
    replace_existing_key: bool = False

    @model_validator(mode="after")
    def _require_exclusive_key_source(self) -> MachineClientCreateRequest:
        has_pem = bool(self.public_key_pem and self.public_key_pem.strip())
        has_jwks = bool(self.jwks_url and self.jwks_url.strip())
        if has_pem == has_jwks:
            raise ValueError("Provide exactly one of public_key_pem or jwks_url.")
        return self


class MachineClientResponse(_StrictModel):
    client_id: str
    tenant_slug: str
    realm: str
    role: Literal["INTEGRATION_CLIENT"] = "INTEGRATION_CLIENT"
    client_authentication: Literal["private_key_jwt"] = "private_key_jwt"
    signing_alg: Literal["RS256", "ES256"]
    key_source: Literal["PUBLIC_KEY"] = "PUBLIC_KEY"
    key_resolution_mode: Literal["INLINE_SPKI_PEM", "REMOTE_JWKS_URL"] = "INLINE_SPKI_PEM"
    jwks_url: str | None = None
    allowed_portfolios: list[str]
    scopes: list[str]
    token_endpoint: str
    access_token_lifespan_s: int
    created: bool
    audit_chain_seq: int


class MachineClientListItem(_StrictModel):
    client_id: str
    enabled: bool
    signing_alg: str
    allowed_portfolios: list[str]
    scopes: list[str]


class MachineClientListResponse(_StrictModel):
    realm: str
    clients: list[MachineClientListItem]
    next_cursor: str | None = None


class MachineClientDisableResponse(_StrictModel):
    client_id: str
    realm: str
    enabled: bool = False
    audit_chain_seq: int
