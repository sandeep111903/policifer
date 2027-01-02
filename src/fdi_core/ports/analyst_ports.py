"""Hexagonal Ports and Domain Records for Sprint 4/4.5 (Analyst Trust, UoW, Approvals, Snapshots & Webhooks)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from src.fdi_core.validation.checks import CHECK_SEVERITY

T = TypeVar("T")

# Fixed MVP platform materiality threshold (5.0%); tenant-configurable Policy Overlay DMN lands in Sprint 5 (A1/Q1).
PLATFORM_DEFAULT_MATERIALITY_PCT: float = 5.0

# Hard double-entry identities (7 blocking Tier-1 checks in checks.py)
TIER1_BLOCKER_CHECK_IDS: frozenset[str] = frozenset(
    cid for cid, tier in CHECK_SEVERITY.items() if tier == "TIER1_BLOCKER"
)

# BCR-anchored P&L, debt-service & adjustment fields (Policy_v1.63 + v2.0 canonical dictionary;
# dynamically sourced from active Policy Overlay DMN in Sprint 5).
BCR_SENSITIVE_FIELD_IDS: frozenset[str] = frozenset({
    "netResult",
    "depreciation",
    "interestExpense",
    "nonRecurringAdjustmentsSum",
    "dividends",
    "otherEquityMovements",
    "currentPortionLongTermDebt",
    "currentPortionLeaseLiabilities",
    "bcr_netOperatingCashflow",
    "bcr_assetSaleProceedsCommitted",
    "bcr_reservesReleased",
    "bcr_payouts",
    "bcr_capitalInjectionCommitted",
    "bcr_requiredRepayments",
    "bcr_assetLeaseRepayments",
    "bcr_otherObligations",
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
class AuditAnchorRecord:
    anchor_id: str
    tenant_id: str
    upto_chain_seq: int
    head_hash: str
    s3_anchor_uri: str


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
    prev_snapshot_sha256: str | None = None
    policy_pack_id: str | None = None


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
    subject_seq: int | None = None


class AnalystTrustRepositoryPort(Protocol):
    """Port for Sprint 4/4.5 analyst-trust persistence with Postgres ACID Unit-of-Work support."""

    # Atomic per-tenant Unit-of-Work runner (shared tx cursor + bounded retry on 40001/40P01)
    def run_in_uow(self, tenant_id: str, fn: Callable[[Any], T], *, max_retries: int = 3) -> T: ...

    # Row mappings
    def save_row_mappings(self, tenant_id: str, records: list[RowMappingRecord], *, tx: Any = None) -> None: ...
    def list_row_mappings(self, tenant_id: str, case_id: str, *, tx: Any = None) -> list[RowMappingRecord]: ...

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
        tx: Any = None,
    ) -> ConflictCardRecord: ...
    def list_conflict_cards(self, tenant_id: str, case_id: str, *, tx: Any = None) -> list[ConflictCardRecord]: ...
    def get_conflict_card(self, tenant_id: str, conflict_id: str, *, tx: Any = None) -> ConflictCardRecord | None: ...
    def resolve_conflict_card(
        self,
        tenant_id: str,
        conflict_id: str,
        *,
        chosen_candidate_idx: int,
        rationale: str,
        actor_id: str,
        expected_row_version: int | None = None,
        tx: Any = None,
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
        tx: Any = None,
    ) -> ApprovalRequestRecord: ...
    def list_approvals(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        required_checker_role: str | None = None,
        allowed_portfolios: frozenset[str] | None = None,
        tx: Any = None,
    ) -> list[ApprovalRequestRecord]: ...
    def get_approval(self, tenant_id: str, approval_id: str, *, tx: Any = None) -> ApprovalRequestRecord | None: ...
    def decide_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        decision: str,
        checker_actor_id: str,
        checker_role: str,
        rationale: str,
        tx: Any = None,
    ) -> ApprovalRequestRecord: ...
    def expire_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        rationale: str,
        tx: Any = None,
    ) -> ApprovalRequestRecord: ...
    def cancel_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        maker_actor_id: str,
        tx: Any = None,
    ) -> ApprovalRequestRecord: ...

    # WORM Hash-Chained Audit Log & S3 Chain Anchors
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
        tx: Any = None,
    ) -> AuditLogRecord: ...
    def list_audit_entries(self, tenant_id: str, *, case_id: str | None = None, tx: Any = None) -> list[AuditLogRecord]: ...
    def verify_audit_chain(self, tenant_id: str, *, tx: Any = None) -> tuple[bool, int, str | None]: ...
    def save_audit_anchor(
        self,
        tenant_id: str,
        *,
        upto_chain_seq: int,
        head_hash: str,
        s3_anchor_uri: str,
        tx: Any = None,
    ) -> AuditAnchorRecord: ...
    def list_audit_anchors(self, tenant_id: str, *, tx: Any = None) -> list[AuditAnchorRecord]: ...

    # Missing-Document Chaser
    def create_missing_doc(
        self,
        tenant_id: str,
        *,
        case_id: str,
        period_label: str | None,
        required_doc_category: str,
        reason: str,
        tx: Any = None,
    ) -> MissingDocRecord: ...
    def get_missing_doc(self, tenant_id: str, missing_doc_id: str, *, tx: Any = None) -> MissingDocRecord | None: ...
    def list_missing_docs(self, tenant_id: str, case_id: str, *, tx: Any = None) -> list[MissingDocRecord]: ...
    def patch_missing_doc(
        self,
        tenant_id: str,
        missing_doc_id: str,
        *,
        status: str,
        resolved_document_id: str | None = None,
        reason: str | None = None,
        tx: Any = None,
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
        prev_snapshot_sha256: str | None = None,
        policy_pack_id: str | None = None,
        tx: Any = None,
    ) -> VerifiedSnapshotRecord: ...
    def get_snapshot(self, tenant_id: str, snapshot_id: str, *, tx: Any = None) -> VerifiedSnapshotRecord | None: ...
    def list_snapshots(
        self,
        tenant_id: str,
        *,
        counterparty_id: str | None = None,
        case_id: str | None = None,
        tx: Any = None,
    ) -> list[VerifiedSnapshotRecord]: ...
    def get_latest_counterparty_snapshot(
        self,
        tenant_id: str,
        counterparty_id: str,
        *,
        tx: Any = None,
    ) -> VerifiedSnapshotRecord | None: ...

    # Webhook Subscriptions & CloudEvents Outbox
    def create_webhook(
        self,
        tenant_id: str,
        *,
        target_url: str,
        event_types: list[str],
        active_secret_ref: str,
        subscription_id: str | None = None,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord: ...
    def get_webhook(self, tenant_id: str, subscription_id: str, *, tx: Any = None) -> WebhookSubscriptionRecord | None: ...
    def list_webhooks(self, tenant_id: str, *, tx: Any = None) -> list[WebhookSubscriptionRecord]: ...
    def deactivate_webhook(self, tenant_id: str, subscription_id: str, *, tx: Any = None) -> WebhookSubscriptionRecord: ...
    def rotate_webhook_secret(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        new_secret_ref: str,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord: ...
    def clear_previous_webhook_secret(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        expected_previous_ref: str,
        tx: Any = None,
    ) -> bool: ...
    def append_outbox_event(
        self,
        tenant_id: str,
        *,
        subject_id: str | None,
        event_type: str,
        correlation_id: str,
        cloudevent: dict[str, Any],
        tx: Any = None,
    ) -> OutboxEventRecord: ...
    def list_outbox_events(self, tenant_id: str, *, status: str | None = None, tx: Any = None) -> list[OutboxEventRecord]: ...
    def get_outbox_event(self, tenant_id: str, event_id: str, *, tx: Any = None) -> OutboxEventRecord | None: ...
    def update_outbox_delivery(
        self,
        tenant_id: str,
        event_id: str,
        *,
        delivery_status: str,
        attempts: int,
        last_error: str | None = None,
        tx: Any = None,
    ) -> OutboxEventRecord: ...


class EventDeliveryPort(Protocol):
    """SSRF-safe IP-pinned Standard Webhooks / CloudEvents v1.0 delivery port."""

    def validate_target_url(self, target_url: str) -> list[str]: ...
    def build_cloudevent(
        self,
        *,
        tenant_slug: str,
        event_type: str,
        subject: str,
        correlation_id: str,
        data: dict[str, Any],
        sequence: int | None = None,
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


class WebhookWorkflowPort(Protocol):
    """Async Temporal relay & secret-grace timer port (zero DDL)."""

    def dispatch_webhook_delivery(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        event_id: str,
        subscription_id: str,
    ) -> str: ...

    def schedule_secret_expiry(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        subscription_id: str,
        previous_secret_ref: str,
        grace_hours: int = 24,
    ) -> str: ...
