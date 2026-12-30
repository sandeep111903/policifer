"""In-Memory Sprint 4 Analyst-Trust Repository (mirrors Postgres WORM hash chain, SoD, and RLS isolation)."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.analyst_ports import (
    ApprovalRequestRecord,
    AuditLogRecord,
    ConflictCardRecord,
    MachineClientRecord,
    MissingDocRecord,
    OutboxEventRecord,
    RowMappingRecord,
    VerifiedSnapshotRecord,
    WebhookSubscriptionRecord,
)


def compute_audit_entry_hash(
    *,
    tenant_id: str,
    chain_seq: int,
    case_id: str | None,
    entity_type: str,
    entity_id: str | None,
    who_actor_id: str,
    who_role: str,
    old_value: str | None,
    new_value: str | None,
    why_rationale: str,
    where_provenance: dict[str, Any],
    when_utc: str,
    prev_hash: str,
) -> str:
    payload = "|".join([
        tenant_id,
        str(chain_seq),
        case_id or "",
        entity_type,
        entity_id or "",
        who_actor_id,
        who_role,
        old_value or "",
        new_value or "",
        why_rationale,
        json.dumps(where_provenance, sort_keys=True, separators=(",", ":")),
        when_utc,
        prev_hash,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class InMemoryAnalystTrustRepository:
    """Deterministic in-memory repository for Sprint 4 unit & integration tests."""

    def __init__(self) -> None:
        self._materiality_pct: dict[str, float] = {}
        self._row_mappings: dict[tuple[str, str], list[RowMappingRecord]] = {}
        self._conflicts: dict[tuple[str, str], ConflictCardRecord] = {}
        self._approvals: dict[tuple[str, str], ApprovalRequestRecord] = {}
        self._audit_logs: dict[str, list[AuditLogRecord]] = {}
        self._missing_docs: dict[tuple[str, str], MissingDocRecord] = {}
        self._snapshots: dict[tuple[str, str], VerifiedSnapshotRecord] = {}
        self._webhooks: dict[tuple[str, str], WebhookSubscriptionRecord] = {}
        self._outbox: dict[tuple[str, str], OutboxEventRecord] = {}
        self._machine_clients: dict[tuple[str, str], MachineClientRecord] = {}

    def get_materiality_threshold_pct(self, tenant_id: str) -> float:
        return self._materiality_pct.get(tenant_id, 5.0)

    def set_materiality_threshold_pct(self, tenant_id: str, pct: float) -> float:
        val = float(pct)
        self._materiality_pct[tenant_id] = val
        return val

    def save_row_mappings(self, tenant_id: str, records: list[RowMappingRecord]) -> None:
        for rec in records:
            self._row_mappings.setdefault((tenant_id, rec.case_id), []).append(rec)

    def list_row_mappings(self, tenant_id: str, case_id: str) -> list[RowMappingRecord]:
        return list(self._row_mappings.get((tenant_id, case_id), []))

    def create_conflict_card(
        self,
        tenant_id: str,
        *,
        case_id: str,
        period_label: str,
        field_id: str,
        candidates: list[dict[str, Any]],
        recommended_candidate_idx: int | None = None,
    ) -> ConflictCardRecord:
        rec = ConflictCardRecord(
            conflict_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            case_id=case_id,
            period_label=period_label,
            field_id=field_id,
            candidates=list(candidates),
            recommended_candidate_idx=recommended_candidate_idx,
            status="OPEN",
            row_version=1,
        )
        self._conflicts[(tenant_id, rec.conflict_id)] = rec
        return rec

    def list_conflict_cards(self, tenant_id: str, case_id: str) -> list[ConflictCardRecord]:
        return [c for (tid, _), c in self._conflicts.items() if tid == tenant_id and c.case_id == case_id]

    def get_conflict_card(self, tenant_id: str, conflict_id: str) -> ConflictCardRecord | None:
        return self._conflicts.get((tenant_id, conflict_id))

    def resolve_conflict_card(
        self,
        tenant_id: str,
        conflict_id: str,
        *,
        chosen_candidate_idx: int,
        rationale: str,
        actor_id: str,
    ) -> ConflictCardRecord:
        rec = self._conflicts.get((tenant_id, conflict_id))
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Conflict card not found.")
        if rec.status != "OPEN":
            raise FdiProblemError(status=409, error_code="CONFLICT_ALREADY_RESOLVED", title="Conflict", detail="Conflict card is already resolved.")
        if chosen_candidate_idx < 0 or chosen_candidate_idx >= len(rec.candidates):
            raise FdiProblemError(status=422, error_code="INVALID_CANDIDATE_INDEX", title="Validation Error", detail="Chosen candidate index is out of range.")
        rec.status = "RESOLVED"
        rec.chosen_candidate_idx = chosen_candidate_idx
        rec.resolution_rationale = rationale
        rec.resolved_by_actor_id = actor_id
        rec.row_version += 1
        return rec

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
    ) -> ApprovalRequestRecord:
        aid = str(uuid.uuid4())
        rec = ApprovalRequestRecord(
            approval_id=aid,
            tenant_id=tenant_id,
            case_id=case_id,
            portfolio_id=portfolio_id,
            temporal_workflow_id=f"wf-approval-{aid[:8]}",
            request_type=request_type,
            required_checker_role=required_checker_role,
            target_entity_type=target_entity_type,
            target_entity_id=target_entity_id,
            diff_summary=dict(diff_summary),
            maker_actor_id=maker_actor_id,
            maker_role=maker_role,
            status="PENDING",
            bundle_override_actors=bundle_override_actors or (maker_actor_id,),
        )
        self._approvals[(tenant_id, aid)] = rec
        return rec

    def list_approvals(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        required_checker_role: str | None = None,
        allowed_portfolios: frozenset[str] | None = None,
    ) -> list[ApprovalRequestRecord]:
        out: list[ApprovalRequestRecord] = []
        for (tid, _), rec in self._approvals.items():
            if tid != tenant_id:
                continue
            if status is not None and rec.status != status:
                continue
            if required_checker_role is not None and rec.required_checker_role != required_checker_role:
                continue
            if allowed_portfolios is not None and rec.portfolio_id is not None and rec.portfolio_id not in allowed_portfolios:
                continue
            out.append(rec)
        return out

    def get_approval(self, tenant_id: str, approval_id: str) -> ApprovalRequestRecord | None:
        return self._approvals.get((tenant_id, approval_id))

    def decide_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        decision: str,
        checker_actor_id: str,
        checker_role: str,
        rationale: str,
    ) -> ApprovalRequestRecord:
        rec = self._approvals.get((tenant_id, approval_id))
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        if rec.status != "PENDING":
            raise FdiProblemError(status=409, error_code="APPROVAL_NOT_PENDING", title="Conflict", detail="Approval request is no longer pending.")
        if checker_actor_id == rec.maker_actor_id or checker_actor_id in rec.bundle_override_actors:
            raise FdiProblemError(
                status=403,
                error_code="SOD_VIOLATION",
                title="Forbidden",
                detail="Four-eyes Segregation of Duties violation: maker cannot approve own request.",
            )
        rec.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
        rec.checker_actor_id = checker_actor_id
        rec.checker_role = checker_role
        rec.decision_rationale = rationale
        return rec

    def cancel_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        maker_actor_id: str,
    ) -> ApprovalRequestRecord:
        rec = self._approvals.get((tenant_id, approval_id))
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        if rec.maker_actor_id != maker_actor_id:
            raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Only the original maker may cancel a pending approval.")
        if rec.status != "PENDING":
            raise FdiProblemError(status=409, error_code="APPROVAL_NOT_PENDING", title="Conflict", detail="Approval request is no longer pending.")
        rec.status = "CANCELLED"
        return rec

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
    ) -> AuditLogRecord:
        chain = self._audit_logs.setdefault(tenant_id, [])
        if chain:
            seq = chain[-1].chain_seq + 1
            prev_hash = chain[-1].entry_hash
        else:
            seq = 1
            prev_hash = f"GENESIS:{tenant_id}"
        when_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        entry_hash = compute_audit_entry_hash(
            tenant_id=tenant_id,
            chain_seq=seq,
            case_id=case_id,
            entity_type=entity_type,
            entity_id=entity_id,
            who_actor_id=who_actor_id,
            who_role=who_role,
            old_value=old_value,
            new_value=new_value,
            why_rationale=why_rationale,
            where_provenance=where_provenance,
            when_utc=when_utc,
            prev_hash=prev_hash,
        )
        rec = AuditLogRecord(
            audit_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            chain_seq=seq,
            case_id=case_id,
            entity_type=entity_type,
            entity_id=entity_id,
            who_actor_id=who_actor_id,
            who_role=who_role,
            old_value=old_value,
            new_value=new_value,
            why_rationale=why_rationale,
            where_provenance=dict(where_provenance),
            materiality_flag=materiality_flag,
            dual_control_approver_actor_id=dual_control_approver_actor_id,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            when_utc=when_utc,
        )
        chain.append(rec)
        return rec

    def list_audit_entries(self, tenant_id: str, *, case_id: str | None = None) -> list[AuditLogRecord]:
        chain = self._audit_logs.get(tenant_id, [])
        if case_id is None:
            return list(chain)
        return [e for e in chain if e.case_id == case_id]

    def verify_audit_chain(self, tenant_id: str) -> tuple[bool, int]:
        chain = self._audit_logs.get(tenant_id, [])
        expected_prev = f"GENESIS:{tenant_id}"
        for idx, e in enumerate(chain, start=1):
            if e.chain_seq != idx or e.prev_hash != expected_prev:
                return False, len(chain)
            recomputed = compute_audit_entry_hash(
                tenant_id=e.tenant_id,
                chain_seq=e.chain_seq,
                case_id=e.case_id,
                entity_type=e.entity_type,
                entity_id=e.entity_id,
                who_actor_id=e.who_actor_id,
                who_role=e.who_role,
                old_value=e.old_value,
                new_value=e.new_value,
                why_rationale=e.why_rationale,
                where_provenance=e.where_provenance,
                when_utc=e.when_utc,
                prev_hash=e.prev_hash,
            )
            if recomputed != e.entry_hash:
                return False, len(chain)
            expected_prev = e.entry_hash
        return True, len(chain)

    def create_missing_doc(
        self,
        tenant_id: str,
        *,
        case_id: str,
        period_label: str | None,
        required_doc_category: str,
        reason: str,
    ) -> MissingDocRecord:
        rec = MissingDocRecord(
            missing_doc_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            case_id=case_id,
            period_label=period_label,
            required_doc_category=required_doc_category,
            reason=reason,
            status="MISSING",
        )
        self._missing_docs[(tenant_id, rec.missing_doc_id)] = rec
        return rec

    def list_missing_docs(self, tenant_id: str, case_id: str) -> list[MissingDocRecord]:
        return [m for (tid, _), m in self._missing_docs.items() if tid == tenant_id and m.case_id == case_id]

    def patch_missing_doc(
        self,
        tenant_id: str,
        missing_doc_id: str,
        *,
        status: str,
        resolved_document_id: str | None = None,
        reason: str | None = None,
    ) -> MissingDocRecord:
        rec = self._missing_docs.get((tenant_id, missing_doc_id))
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Missing document record not found.")
        rec.status = status
        if resolved_document_id is not None:
            rec.resolved_document_id = resolved_document_id
        if reason is not None:
            rec.reason = reason
        return rec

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
    ) -> VerifiedSnapshotRecord:
        existing_vers = [
            s.snapshot_version
            for (tid, _), s in self._snapshots.items()
            if tid == tenant_id and s.counterparty_id == counterparty_id
        ]
        next_ver = max(existing_vers, default=0) + 1
        rec = VerifiedSnapshotRecord(
            snapshot_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            counterparty_id=counterparty_id,
            case_id=case_id,
            portfolio_id=portfolio_id,
            snapshot_version=next_ver,
            pinned_case_row_version=pinned_case_row_version,
            periods_covered=list(periods_covered),
            neutral_dmn_sha256=neutral_dmn_sha256,
            payload=json.loads(json.dumps(payload)),
            payload_sha256=payload_sha256,
            s3_anchor_uri=s3_anchor_uri,
            retention_until=retention_until,
            sealed_by_actor_id=sealed_by_actor_id,
            signoff_note=signoff_note,
        )
        self._snapshots[(tenant_id, rec.snapshot_id)] = rec
        return rec

    def get_snapshot(self, tenant_id: str, snapshot_id: str) -> VerifiedSnapshotRecord | None:
        return self._snapshots.get((tenant_id, snapshot_id))

    def list_snapshots(
        self,
        tenant_id: str,
        *,
        counterparty_id: str | None = None,
        case_id: str | None = None,
    ) -> list[VerifiedSnapshotRecord]:
        out: list[VerifiedSnapshotRecord] = []
        for (tid, _), s in self._snapshots.items():
            if tid != tenant_id:
                continue
            if counterparty_id is not None and s.counterparty_id != counterparty_id:
                continue
            if case_id is not None and s.case_id != case_id:
                continue
            out.append(s)
        return sorted(out, key=lambda x: x.snapshot_version, reverse=True)

    def get_latest_counterparty_snapshot(
        self,
        tenant_id: str,
        counterparty_id: str,
    ) -> VerifiedSnapshotRecord | None:
        snaps = self.list_snapshots(tenant_id, counterparty_id=counterparty_id)
        return snaps[0] if snaps else None

    def create_webhook(
        self,
        tenant_id: str,
        *,
        target_url: str,
        event_types: list[str],
        active_secret_ref: str,
    ) -> WebhookSubscriptionRecord:
        rec = WebhookSubscriptionRecord(
            subscription_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            target_url=target_url,
            event_types=list(event_types),
            active_secret_ref=active_secret_ref,
            previous_secret_ref=None,
            is_active=True,
        )
        self._webhooks[(tenant_id, rec.subscription_id)] = rec
        return rec

    def list_webhooks(self, tenant_id: str) -> list[WebhookSubscriptionRecord]:
        return [w for (tid, _), w in self._webhooks.items() if tid == tenant_id]

    def rotate_webhook_secret(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        new_secret_ref: str,
    ) -> WebhookSubscriptionRecord:
        rec = self._webhooks.get((tenant_id, subscription_id))
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
        rec.previous_secret_ref = rec.active_secret_ref
        rec.active_secret_ref = new_secret_ref
        return rec

    def append_outbox_event(
        self,
        tenant_id: str,
        *,
        subject_id: str | None,
        event_type: str,
        correlation_id: str,
        cloudevent: dict[str, Any],
    ) -> OutboxEventRecord:
        rec = OutboxEventRecord(
            event_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            subject_id=subject_id,
            event_type=event_type,
            correlation_id=correlation_id,
            cloudevent=dict(cloudevent),
            delivery_status="PENDING",
            attempts=0,
        )
        self._outbox[(tenant_id, rec.event_id)] = rec
        return rec

    def list_outbox_events(self, tenant_id: str, *, status: str | None = None) -> list[OutboxEventRecord]:
        return [
            e
            for (tid, _), e in self._outbox.items()
            if tid == tenant_id and (status is None or e.delivery_status == status)
        ]

    def get_outbox_event(self, tenant_id: str, event_id: str) -> OutboxEventRecord | None:
        return self._outbox.get((tenant_id, event_id))

    def update_outbox_delivery(
        self,
        tenant_id: str,
        event_id: str,
        *,
        delivery_status: str,
        attempts: int,
        last_error: str | None = None,
    ) -> OutboxEventRecord:
        rec = self._outbox.get((tenant_id, event_id))
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Outbox event not found.")
        rec.delivery_status = delivery_status
        rec.attempts = attempts
        rec.last_error = last_error
        return rec

    def save_machine_client(self, record: MachineClientRecord) -> MachineClientRecord:
        self._machine_clients[(record.tenant_id, record.client_id)] = record
        return record

    def get_machine_client(self, tenant_id: str, client_id: str) -> MachineClientRecord | None:
        return self._machine_clients.get((tenant_id, client_id))
