"""Hexagonal Ports and Domain Records for Sprint 4 (Analyst Trust, Approvals, Snapshots & Webhooks)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from src.fdi_core.validation.checks import CHECK_SEVERITY

# Hard double-entry identities (7 blocking Tier-1 checks in checks.py)
TIER1_BLOCKER_CHECK_IDS: frozenset[str] = frozenset(
    cid for cid, tier in CHECK_SEVERITY.items() if tier == "TIER1_BLOCKER"
)

# BCR-anchored P&L / adjustment fields always requiring peer-FS dual control on manual edit
BCR_SENSITIVE_FIELD_IDS: frozenset[str] = frozenset({
    "netResult",
    "depreciation",
    "interestExpense",
    "nonRecurringAdjustmentsSum",
    "dividends",
})


@dataclass
class RowMappingRecord:
    mapping_id: str
    tenant_id: str
    case_id: str
    period_label: str
    table_row_id: str
    field_id: str
    action: str
    weight_pct: float
    contributed_value: str | None
    mapped_by_actor_id: str


@dataclass
class ConflictCardRecord:
    conflict_id: str
    tenant_id: str
    case_id: str
    period_label: str
    field_id: str
    candidates: list[dict[str, Any]]
    recommended_candidate_idx: int | None = None
    status: str = "OPEN"
    chosen_candidate_idx: int | None = None
    resolution_rationale: str | None = None
    resolved_by_actor_id: str | None = None
    row_version: int = 1


@dataclass
class ApprovalRequestRecord:
    approval_id: str
    tenant_id: str
    case_id: str | None
    portfolio_id: str | None
    temporal_workflow_id: str
    request_type: str
    required_checker_role: str
    target_entity_type: str
    target_entity_id: str
    diff_summary: dict[str, Any]
    maker_actor_id: str
    maker_role: str
    status: str = "PENDING"
    checker_actor_id: str | None = None
    checker_role: str | None = None
    decision_rationale: str | None = None
    bundle_override_actors: tuple[str, ...] = ()


@dataclass
class AuditLogRecord:
    audit_id: str
    tenant_id: str
    chain_seq: int
    case_id: str | None
    entity_type: str
    entity_id: str | None
    who_actor_id: str
    who_role: str
    old_value: str | None
    new_value: str | None
    why_rationale: str
    where_provenance: dict[str, Any]
    materiality_flag: bool
    dual_control_approver_actor_id: str | None
    prev_hash: str
    entry_hash: str
    when_utc: str


@dataclass
class MissingDocRecord:
    missing_doc_id: str
    tenant_id: str
    case_id: str
    period_label: str | None
    required_doc_category: str
    reason: str | None
    status: str = "MISSING"
    resolved_document_id: str | None = None


@dataclass
class VerifiedSnapshotRecord:
    snapshot_id: str
    tenant_id: str
    counterparty_id: str
    case_id: str
    portfolio_id: str
    snapshot_version: int
    pinned_case_row_version: int
    periods_covered: list[str]
    neutral_dmn_sha256: str
    payload: dict[str, Any]
    payload_sha256: str
    s3_anchor_uri: str
    retention_until: str
    sealed_by_actor_id: str
    signoff_note: str | None = None


@dataclass
class WebhookSubscriptionRecord:
    subscription_id: str
    tenant_id: str
    target_url: str
    event_types: list[str]
    active_secret_ref: str
    previous_secret_ref: str | None = None
    is_active: bool = True


@dataclass
class OutboxEventRecord:
    event_id: str
    tenant_id: str
    subject_id: str | None
    event_type: str
    correlation_id: str
    cloudevent: dict[str, Any]
    delivery_status: str = "PENDING"
    attempts: int = 0
    last_error: str | None = None


@dataclass
class MachineClientRecord:
    client_id: str
    tenant_id: str
    tenant_slug: str
    public_key_pem: str
    allowed_portfolios: frozenset[str] = field(default_factory=frozenset)
    scopes: tuple[str, ...] = ("cases:write", "cases:read", "documents:upload", "snapshots:read")


class AnalystTrustRepositoryPort(Protocol):
    """Port for Sprint 4 analyst-trust persistence (overrides, conflicts, approvals, snapshots, webhooks, outbox)."""

    # Configurable per-tenant materiality threshold (default 5.0%)
    def get_materiality_threshold_pct(self, tenant_id: str) -> float: ...
    def set_materiality_threshold_pct(self, tenant_id: str, pct: float) -> float: ...

    # Row mappings
    def save_row_mappings(self, tenant_id: str, records: list[RowMappingRecord]) -> None: ...
    def list_row_mappings(self, tenant_id: str, case_id: str) -> list[RowMappingRecord]: ...

    # Conflict cards
    def create_conflict_card(
        self,
        tenant_id: str,
        *,
        case_id: str,
        period_label: str,
        field_id: str,
        candidates: list[dict[str, Any]],
        recommended_candidate_idx: int | None = None,
    ) -> ConflictCardRecord: ...
    def list_conflict_cards(self, tenant_id: str, case_id: str) -> list[ConflictCardRecord]: ...
    def get_conflict_card(self, tenant_id: str, conflict_id: str) -> ConflictCardRecord | None: ...
    def resolve_conflict_card(
        self,
        tenant_id: str,
        conflict_id: str,
        *,
        chosen_candidate_idx: int,
        rationale: str,
        actor_id: str,
    ) -> ConflictCardRecord: ...

    # Approval requests (4-eyes peer FS + CRO)
    def create_approval_request(
        self,
        tenant_id: str,
        *,
        case_id: str | None,
        portfolio_id: str | None,
        request_type: str,
        required_checker_role: str,
        target_entity_type: str,
        target_entity_id: str,
        diff_summary: dict[str, Any],
        maker_actor_id: str,
        maker_role: str,
        bundle_override_actors: tuple[str, ...] = (),
    ) -> ApprovalRequestRecord: ...
    def list_approvals(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        required_checker_role: str | None = None,
        allowed_portfolios: frozenset[str] | None = None,
    ) -> list[ApprovalRequestRecord]: ...
    def get_approval(self, tenant_id: str, approval_id: str) -> ApprovalRequestRecord | None: ...
    def decide_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        decision: str,
        checker_actor_id: str,
        checker_role: str,
        rationale: str,
    ) -> ApprovalRequestRecord: ...
    def cancel_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        maker_actor_id: str,
    ) -> ApprovalRequestRecord: ...

    # WORM Hash-Chained Audit Log
    def append_audit_entry(
        self,
        tenant_id: str,
        *,
        case_id: str | None,
        entity_type: str,
        entity_id: str | None,
        who_actor_id: str,
        who_role: str,
        old_value: str | None,
        new_value: str | None,
        why_rationale: str,
        where_provenance: dict[str, Any],
        materiality_flag: bool = False,
        dual_control_approver_actor_id: str | None = None,
    ) -> AuditLogRecord: ...
    def list_audit_entries(self, tenant_id: str, *, case_id: str | None = None) -> list[AuditLogRecord]: ...
    def verify_audit_chain(self, tenant_id: str) -> tuple[bool, int]: ...

    # Missing-Document Chaser
    def create_missing_doc(
        self,
        tenant_id: str,
        *,
        case_id: str,
        period_label: str | None,
        required_doc_category: str,
        reason: str,
    ) -> MissingDocRecord: ...
    def list_missing_docs(self, tenant_id: str, case_id: str) -> list[MissingDocRecord]: ...
    def patch_missing_doc(
        self,
        tenant_id: str,
        missing_doc_id: str,
        *,
        status: str,
        resolved_document_id: str | None = None,
        reason: str | None = None,
    ) -> MissingDocRecord: ...

    # Verified Snapshots (WORM + S3 Object Lock anchor)
    def save_verified_snapshot(
        self,
        tenant_id: str,
        *,
        counterparty_id: str,
        case_id: str,
        portfolio_id: str,
        pinned_case_row_version: int,
        periods_covered: list[str],
        neutral_dmn_sha256: str,
        payload: dict[str, Any],
        payload_sha256: str,
        s3_anchor_uri: str,
        retention_until: str,
        sealed_by_actor_id: str,
        signoff_note: str | None = None,
    ) -> VerifiedSnapshotRecord: ...
    def get_snapshot(self, tenant_id: str, snapshot_id: str) -> VerifiedSnapshotRecord | None: ...
    def list_snapshots(
        self,
        tenant_id: str,
        *,
        counterparty_id: str | None = None,
        case_id: str | None = None,
    ) -> list[VerifiedSnapshotRecord]: ...
    def get_latest_counterparty_snapshot(
        self,
        tenant_id: str,
        counterparty_id: str,
    ) -> VerifiedSnapshotRecord | None: ...

    # Webhook Subscriptions & CloudEvents Outbox
    def create_webhook(
        self,
        tenant_id: str,
        *,
        target_url: str,
        event_types: list[str],
        active_secret_ref: str,
    ) -> WebhookSubscriptionRecord: ...
    def list_webhooks(self, tenant_id: str) -> list[WebhookSubscriptionRecord]: ...
    def rotate_webhook_secret(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        new_secret_ref: str,
    ) -> WebhookSubscriptionRecord: ...
    def append_outbox_event(
        self,
        tenant_id: str,
        *,
        subject_id: str | None,
        event_type: str,
        correlation_id: str,
        cloudevent: dict[str, Any],
    ) -> OutboxEventRecord: ...
    def list_outbox_events(self, tenant_id: str, *, status: str | None = None) -> list[OutboxEventRecord]: ...
    def get_outbox_event(self, tenant_id: str, event_id: str) -> OutboxEventRecord | None: ...
    def update_outbox_delivery(
        self,
        tenant_id: str,
        event_id: str,
        *,
        delivery_status: str,
        attempts: int,
        last_error: str | None = None,
    ) -> OutboxEventRecord: ...

    # P1-3 Machine Clients (private_key_jwt)
    def save_machine_client(self, record: MachineClientRecord) -> MachineClientRecord: ...
    def get_machine_client(self, tenant_id: str, client_id: str) -> MachineClientRecord | None: ...


class EventDeliveryPort(Protocol):
    """SSRF-safe Standard Webhooks / CloudEvents v1.0 delivery port."""

    def validate_target_url(self, target_url: str) -> list[str]: ...
    def build_cloudevent(
        self,
        *,
        tenant_slug: str,
        event_type: str,
        subject: str,
        correlation_id: str,
        data: dict[str, Any],
    ) -> dict[str, Any]: ...
    def sign_payload(
        self,
        *,
        webhook_id: str,
        timestamp: int,
        body_bytes: bytes,
        secrets: list[str],
    ) -> str: ...
    def deliver(
        self,
        *,
        target_url: str,
        webhook_id: str,
        cloudevent: dict[str, Any],
        secrets: list[str],
    ) -> tuple[bool, int | None, str | None]: ...
