"""In-Memory Sprint 4/4.5 Analyst-Trust Repository (mirrors Postgres ACID UoW, Atomic SoD, WORM Chain & Anchors)."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.analyst_ports import (
    ApprovalRequestRecord,
    AuditAnchorRecord,
    AuditLogRecord,
    ConflictCardRecord,
    MissingDocRecord,
    OutboxEventRecord,
    RowMappingRecord,
    VerifiedSnapshotRecord,
    WebhookSubscriptionRecord,
)

_T = TypeVar("_T")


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
        old_value.encode("utf-8").hex() if old_value is not None else "",
        new_value.encode("utf-8").hex() if new_value is not None else "",
        why_rationale,
        json.dumps(where_provenance, sort_keys=True, separators=(",", ":")),
        when_utc,
        prev_hash,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class InMemoryAnalystTrustRepository:
    """Deterministic in-memory repository mirroring Postgres UoW rollback, atomic SoD, and WORM integrity."""

    def __init__(self, *, case_repo: Any = None) -> None:
        self._lock = threading.RLock()
        self._case_repo = case_repo
        self._row_mappings: dict[tuple[str, str], list[RowMappingRecord]] = {}
        self._conflicts: dict[tuple[str, str], ConflictCardRecord] = {}
        self._approvals: dict[tuple[str, str], ApprovalRequestRecord] = {}
        self._audit_logs: dict[str, list[AuditLogRecord]] = {}
        self._audit_anchors: dict[str, list[AuditAnchorRecord]] = {}
        self._missing_docs: dict[tuple[str, str], MissingDocRecord] = {}
        self._snapshots: dict[tuple[str, str], VerifiedSnapshotRecord] = {}
        self._webhooks: dict[tuple[str, str], WebhookSubscriptionRecord] = {}
        self._outbox: dict[tuple[str, str], OutboxEventRecord] = {}
        self._outbox_seqs: dict[tuple[str, str], int] = {}

    def bind_case_repo(self, case_repo: Any) -> None:
        """Bind companion InMemoryCaseRuntimeRepository so `run_in_uow` rolls back both repos together."""
        self._case_repo = case_repo

    def run_in_uow(self, tenant_id: str, fn: Callable[[Any], _T], *, max_retries: int = 3) -> _T:
        with self._lock:
            snap_self = copy.deepcopy({
                "_row_mappings": self._row_mappings,
                "_conflicts": self._conflicts,
                "_approvals": self._approvals,
                "_audit_logs": self._audit_logs,
                "_audit_anchors": self._audit_anchors,
                "_missing_docs": self._missing_docs,
                "_snapshots": self._snapshots,
                "_webhooks": self._webhooks,
                "_outbox": self._outbox,
                "_outbox_seqs": self._outbox_seqs,
            })
            snap_cases = (
                copy.deepcopy({
                    "_cases": self._case_repo._cases,
                    "_financials": self._case_repo._financials,
                    "_canonical_field_drafts": getattr(self._case_repo, "_canonical_field_drafts", {}),
                })
                if self._case_repo is not None and hasattr(self._case_repo, "_cases")
                else None
            )
            try:
                return fn(object())
            except Exception:
                for k, v in snap_self.items():
                    setattr(self, k, v)
                if snap_cases is not None and self._case_repo is not None:
                    self._case_repo._cases = snap_cases["_cases"]
                    self._case_repo._financials = snap_cases["_financials"]
                    if hasattr(self._case_repo, "_canonical_field_drafts"):
                        self._case_repo._canonical_field_drafts = snap_cases["_canonical_field_drafts"]
                raise

    def save_row_mappings(
        self,
        tenant_id: str,
        records: list[RowMappingRecord],
        *,
        tx: Any = None,
    ) -> None:
        with self._lock:
            for rec in records:
                if not rec.field_id:
                    raise FdiProblemError(
                        status=422,
                        error_code="FINANCIAL_STATE_NOT_FOUND",
                        title="Validation Error",
                        detail="Cannot record row mapping without a target field_id.",
                    )
                self._row_mappings.setdefault((tenant_id, rec.case_id), []).append(rec)

    def list_row_mappings(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[RowMappingRecord]:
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
        tx: Any = None,
    ) -> ConflictCardRecord:
        with self._lock:
            for (tid, _), existing in self._conflicts.items():
                if (
                    tid == tenant_id
                    and existing.case_id == case_id
                    and existing.period_label == period_label
                    and existing.field_id == field_id
                    and existing.status == "OPEN"
                ):
                    existing.candidates = list(candidates)
                    existing.recommended_candidate_idx = recommended_candidate_idx
                    existing.row_version += 1
                    return existing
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

    def list_conflict_cards(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[ConflictCardRecord]:
        return [c for (tid, _), c in self._conflicts.items() if tid == tenant_id and c.case_id == case_id]

    def get_conflict_card(
        self,
        tenant_id: str,
        conflict_id: str,
        *,
        tx: Any = None,
    ) -> ConflictCardRecord | None:
        return self._conflicts.get((tenant_id, conflict_id))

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
    ) -> ConflictCardRecord:
        with self._lock:
            rec = self._conflicts.get((tenant_id, conflict_id))
            if rec is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Conflict card not found.")
            if rec.status != "OPEN":
                raise FdiProblemError(status=409, error_code="CONFLICT_ALREADY_RESOLVED", title="Conflict", detail="Conflict card is already resolved.")
            if expected_row_version is not None and rec.row_version != expected_row_version:
                raise FdiProblemError(status=412, error_code="PRECONDITION_FAILED", title="Precondition Failed", detail="Conflict card version changed; reload and retry.")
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
        tx: Any = None,
    ) -> ApprovalRequestRecord:
        with self._lock:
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
        tx: Any = None,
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

    def get_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        tx: Any = None,
    ) -> ApprovalRequestRecord | None:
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
        tx: Any = None,
    ) -> ApprovalRequestRecord:
        with self._lock:
            rec = self._approvals.get((tenant_id, approval_id))
            if rec is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
            if rec.status != "PENDING":
                raise FdiProblemError(status=409, error_code="ALREADY_DECIDED", title="Conflict", detail="Approval request is no longer pending.")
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

    def expire_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        rationale: str,
        tx: Any = None,
    ) -> ApprovalRequestRecord:
        with self._lock:
            rec = self._approvals.get((tenant_id, approval_id))
            if rec is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
            if rec.status != "PENDING":
                raise FdiProblemError(status=409, error_code="ALREADY_DECIDED", title="Conflict", detail="Approval request is no longer pending.")
            rec.status = "EXPIRED"
            rec.decision_rationale = rationale
            return rec

    def cancel_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        maker_actor_id: str,
        tx: Any = None,
    ) -> ApprovalRequestRecord:
        with self._lock:
            rec = self._approvals.get((tenant_id, approval_id))
            if rec is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
            if rec.maker_actor_id != maker_actor_id:
                raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Only the original maker may cancel a pending approval.")
            if rec.status != "PENDING":
                raise FdiProblemError(status=409, error_code="ALREADY_DECIDED", title="Conflict", detail="Approval request is no longer pending.")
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
        tx: Any = None,
    ) -> AuditLogRecord:
        with self._lock:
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

    def list_audit_entries(
        self,
        tenant_id: str,
        *,
        case_id: str | None = None,
        tx: Any = None,
    ) -> list[AuditLogRecord]:
        chain = self._audit_logs.get(tenant_id, [])
        if case_id is None:
            return list(chain)
        return [e for e in chain if e.case_id == case_id]

    def verify_audit_chain(
        self,
        tenant_id: str,
        *,
        tx: Any = None,
    ) -> tuple[bool, int, str | None]:
        chain = self._audit_logs.get(tenant_id, [])
        expected_prev = f"GENESIS:{tenant_id}"
        head_hash: str | None = None
        for idx, e in enumerate(chain, start=1):
            if e.chain_seq != idx or e.prev_hash != expected_prev:
                return False, len(chain), head_hash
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
                return False, len(chain), head_hash
            expected_prev = e.entry_hash
            head_hash = e.entry_hash
        return True, len(chain), head_hash

    def save_audit_anchor(
        self,
        tenant_id: str,
        *,
        upto_chain_seq: int,
        head_hash: str,
        s3_anchor_uri: str,
        tx: Any = None,
    ) -> AuditAnchorRecord:
        with self._lock:
            anchors = self._audit_anchors.setdefault(tenant_id, [])
            for a in anchors:
                if a.upto_chain_seq == upto_chain_seq:
                    return a
            rec = AuditAnchorRecord(
                anchor_id=str(uuid.uuid4()),
                tenant_id=tenant_id,
                upto_chain_seq=upto_chain_seq,
                head_hash=head_hash,
                s3_anchor_uri=s3_anchor_uri,
            )
            anchors.append(rec)
            return rec

    def list_audit_anchors(self, tenant_id: str, *, tx: Any = None) -> list[AuditAnchorRecord]:
        return sorted(self._audit_anchors.get(tenant_id, []), key=lambda a: a.upto_chain_seq, reverse=True)

    def create_missing_doc(
        self,
        tenant_id: str,
        *,
        case_id: str,
        period_label: str | None,
        required_doc_category: str,
        reason: str,
        tx: Any = None,
    ) -> MissingDocRecord:
        with self._lock:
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

    def get_missing_doc(
        self,
        tenant_id: str,
        missing_doc_id: str,
        *,
        tx: Any = None,
    ) -> MissingDocRecord | None:
        return self._missing_docs.get((tenant_id, missing_doc_id))

    def list_missing_docs(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[MissingDocRecord]:
        return [m for (tid, _), m in self._missing_docs.items() if tid == tenant_id and m.case_id == case_id]

    def patch_missing_doc(
        self,
        tenant_id: str,
        missing_doc_id: str,
        *,
        status: str,
        resolved_document_id: str | None = None,
        reason: str | None = None,
        tx: Any = None,
    ) -> MissingDocRecord:
        with self._lock:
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
        prev_snapshot_sha256: str | None = None,
        policy_pack_id: str | None = None,
        tx: Any = None,
    ) -> VerifiedSnapshotRecord:
        with self._lock:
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
                prev_snapshot_sha256=prev_snapshot_sha256 or payload.get("prev_snapshot_sha256"),
                policy_pack_id=policy_pack_id or payload.get("pinned_policy_pack_id"),
            )
            self._snapshots[(tenant_id, rec.snapshot_id)] = rec
            return rec

    def get_snapshot(
        self,
        tenant_id: str,
        snapshot_id: str,
        *,
        tx: Any = None,
    ) -> VerifiedSnapshotRecord | None:
        return self._snapshots.get((tenant_id, snapshot_id))

    def list_snapshots(
        self,
        tenant_id: str,
        *,
        counterparty_id: str | None = None,
        case_id: str | None = None,
        tx: Any = None,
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
        *,
        tx: Any = None,
    ) -> VerifiedSnapshotRecord | None:
        snaps = self.list_snapshots(tenant_id, counterparty_id=counterparty_id, tx=tx)
        return snaps[0] if snaps else None

    def create_webhook(
        self,
        tenant_id: str,
        *,
        target_url: str,
        event_types: list[str],
        active_secret_ref: str,
        subscription_id: str | None = None,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord:
        with self._lock:
            rec = WebhookSubscriptionRecord(
                subscription_id=subscription_id or str(uuid.uuid4()),
                tenant_id=tenant_id,
                target_url=target_url,
                event_types=list(event_types),
                active_secret_ref=active_secret_ref,
                previous_secret_ref=None,
                is_active=True,
            )
            self._webhooks[(tenant_id, rec.subscription_id)] = rec
            return rec

    def get_webhook(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord | None:
        return self._webhooks.get((tenant_id, subscription_id))

    def list_webhooks(self, tenant_id: str, *, tx: Any = None) -> list[WebhookSubscriptionRecord]:
        return [w for (tid, _), w in self._webhooks.items() if tid == tenant_id]

    def deactivate_webhook(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord:
        with self._lock:
            rec = self._webhooks.get((tenant_id, subscription_id))
            if rec is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
            rec.is_active = False
            return rec

    def rotate_webhook_secret(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        new_secret_ref: str,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord:
        with self._lock:
            rec = self._webhooks.get((tenant_id, subscription_id))
            if rec is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
            rec.previous_secret_ref = rec.active_secret_ref
            rec.active_secret_ref = new_secret_ref
            return rec

    def clear_previous_webhook_secret(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        expected_previous_ref: str,
        tx: Any = None,
    ) -> bool:
        with self._lock:
            rec = self._webhooks.get((tenant_id, subscription_id))
            if rec is None or rec.previous_secret_ref != expected_previous_ref:
                return False
            rec.previous_secret_ref = None
            return True

    def append_outbox_event(
        self,
        tenant_id: str,
        *,
        subject_id: str | None,
        event_type: str,
        correlation_id: str,
        cloudevent: dict[str, Any],
        tx: Any = None,
    ) -> OutboxEventRecord:
        with self._lock:
            subj_key = (tenant_id, subject_id or "__tenant__")
            next_seq = self._outbox_seqs.get(subj_key, 0) + 1
            self._outbox_seqs[subj_key] = next_seq
            ce_with_seq = dict(cloudevent)
            ce_with_seq["sequence"] = next_seq
            rec = OutboxEventRecord(
                event_id=str(uuid.uuid4()),
                tenant_id=tenant_id,
                subject_id=subject_id,
                subject_seq=next_seq,
                event_type=event_type,
                correlation_id=correlation_id,
                cloudevent=ce_with_seq,
                delivery_status="PENDING",
                attempts=0,
            )
            self._outbox[(tenant_id, rec.event_id)] = rec
            return rec

    def list_outbox_events(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        tx: Any = None,
    ) -> list[OutboxEventRecord]:
        return [
            e
            for (tid, _), e in self._outbox.items()
            if tid == tenant_id and (status is None or e.delivery_status == status)
        ]

    def get_outbox_event(
        self,
        tenant_id: str,
        event_id: str,
        *,
        tx: Any = None,
    ) -> OutboxEventRecord | None:
        return self._outbox.get((tenant_id, event_id))

    def update_outbox_delivery(
        self,
        tenant_id: str,
        event_id: str,
        *,
        delivery_status: str,
        attempts: int,
        last_error: str | None = None,
        tx: Any = None,
    ) -> OutboxEventRecord:
        with self._lock:
            rec = self._outbox.get((tenant_id, event_id))
            if rec is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Outbox event not found.")
            rec.delivery_status = delivery_status
            rec.attempts = attempts
            rec.last_error = last_error
            return rec
