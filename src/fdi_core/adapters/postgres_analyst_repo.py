"""PostgreSQL 16 FORCE-RLS Repository for Sprint 4/4.5 Analyst Trust (ACID UoW, Atomic SoD, WORM Chain & Anchors)."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any, TypeVar

import psycopg
from psycopg.types.json import Jsonb

from src.fdi_core.adapters.postgres_repos import run_in_tenant_uow, use_tenant_cursor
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


def _as_uuid(val: str) -> str:
    return str(uuid.UUID(str(val)))


def _is_uuid(val: str | None) -> bool:
    if not val:
        return False
    try:
        uuid.UUID(str(val))
        return True
    except ValueError:
        return False


class PostgresAnalystTrustRepository:
    """Live PostgreSQL 16 FORCE-RLS implementation of `AnalystTrustRepositoryPort` with ACID UoW."""

    def __init__(self, *, app_dsn: str) -> None:
        self.app_dsn = app_dsn

    def run_in_uow(self, tenant_id: str, fn: Callable[[Any], _T], *, max_retries: int = 3) -> _T:
        return run_in_tenant_uow(self.app_dsn, tenant_id, fn, max_retries=max_retries)

    # ------------------------------------------------------------------
    # Row mappings (H8: strict financial_state_id + real table_row_id UUID)
    # ------------------------------------------------------------------

    def save_row_mappings(
        self,
        tenant_id: str,
        records: list[RowMappingRecord],
        *,
        tx: Any = None,
    ) -> None:
        if not records:
            return
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            for rec in records:
                cid = _as_uuid(rec.case_id)
                cur.execute(
                    """
                    SELECT fs.id AS fs_id
                    FROM fdi_core.financial_states fs
                    JOIN fdi_core.financial_periods fp
                      ON fp.tenant_id = fs.tenant_id AND fp.case_id = fs.case_id AND fp.id = fs.period_id
                    WHERE fs.tenant_id = %s AND fs.case_id = %s
                      AND fp.period_label = %s AND fs.field_id = %s
                    LIMIT 1
                    """,
                    (tenant_id, cid, rec.period_label, rec.field_id),
                )
                fs_row = cur.fetchone()
                if fs_row is None:
                    raise FdiProblemError(
                        status=422,
                        error_code="FINANCIAL_STATE_NOT_FOUND",
                        title="Validation Error",
                        detail=f"Cannot record row mapping: financial state '{rec.period_label}:{rec.field_id}' does not exist.",
                    )
                cur.execute(
                    """
                    INSERT INTO fdi_core.row_mappings (
                        tenant_id, financial_state_id, table_row_id, action,
                        weight_pct, contributed_value, is_manual_remap, mapped_by_actor_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, TRUE, %s)
                    """,
                    (
                        tenant_id,
                        fs_row["fs_id"],
                        _as_uuid(rec.table_row_id) if _is_uuid(rec.table_row_id) else None,
                        rec.action,
                        Decimal(str(rec.weight_pct)),
                        Decimal(rec.contributed_value) if rec.contributed_value is not None else None,
                        rec.mapped_by_actor_id,
                    ),
                )

    def list_row_mappings(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[RowMappingRecord]:
        cid = _as_uuid(case_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT rm.id, rm.table_row_id, rm.action, rm.weight_pct, rm.contributed_value,
                       rm.mapped_by_actor_id, fs.field_id, fp.period_label
                FROM fdi_core.row_mappings rm
                JOIN fdi_core.financial_states fs
                  ON fs.tenant_id = rm.tenant_id AND fs.id = rm.financial_state_id
                JOIN fdi_core.financial_periods fp
                  ON fp.tenant_id = fs.tenant_id AND fp.id = fs.period_id
                WHERE rm.tenant_id = %s AND fs.case_id = %s
                ORDER BY rm.created_at ASC
                """,
                (tenant_id, cid),
            )
            return [
                RowMappingRecord(
                    mapping_id=str(r["id"]),
                    tenant_id=tenant_id,
                    case_id=cid,
                    period_label=str(r["period_label"]),
                    table_row_id=str(r["table_row_id"] or ""),
                    field_id=str(r["field_id"]),
                    action=str(r["action"]),
                    weight_pct=float(r["weight_pct"]),
                    contributed_value=None if r["contributed_value"] is None else str(r["contributed_value"]),
                    mapped_by_actor_id=str(r["mapped_by_actor_id"] or ""),
                )
                for r in cur.fetchall()
            ]

    # ------------------------------------------------------------------
    # Conflict cards (H2 atomic state + row_version guard)
    # ------------------------------------------------------------------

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
        cid = _as_uuid(case_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT id FROM fdi_core.financial_periods
                WHERE tenant_id = %s AND case_id = %s AND period_label = %s
                LIMIT 1
                """,
                (tenant_id, cid, period_label),
            )
            fp = cur.fetchone()
            if fp is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Financial period not found.")
            try:
                cur.execute(
                    """
                    INSERT INTO fdi_core.conflict_cards (
                        tenant_id, case_id, period_id, field_id, candidates, recommended_candidate_idx
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id, row_version
                    """,
                    (tenant_id, cid, fp["id"], field_id, Jsonb(candidates), recommended_candidate_idx),
                )
                row = cur.fetchone()
                assert row is not None
                return ConflictCardRecord(
                    conflict_id=str(row["id"]),
                    tenant_id=tenant_id,
                    case_id=cid,
                    period_label=period_label,
                    field_id=field_id,
                    candidates=list(candidates),
                    recommended_candidate_idx=recommended_candidate_idx,
                    status="OPEN",
                    row_version=int(row["row_version"]),
                )
            except psycopg.errors.UniqueViolation:
                # An OPEN conflict card already exists for this cell — append/update candidates on it.
                cur.execute(
                    """
                    UPDATE fdi_core.conflict_cards
                    SET candidates = %s, recommended_candidate_idx = %s
                    WHERE tenant_id = %s AND case_id = %s AND period_id = %s
                      AND field_id = %s AND status = 'OPEN'
                    RETURNING *, %s::text AS period_label
                    """,
                    (Jsonb(candidates), recommended_candidate_idx, tenant_id, cid, fp["id"], field_id, period_label),
                )
                upd = cur.fetchone()
                assert upd is not None
                return self._row_to_conflict(tenant_id, upd)

    def list_conflict_cards(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[ConflictCardRecord]:
        cid = _as_uuid(case_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT cc.*, fp.period_label
                FROM fdi_core.conflict_cards cc
                JOIN fdi_core.financial_periods fp
                  ON fp.tenant_id = cc.tenant_id AND fp.id = cc.period_id
                WHERE cc.tenant_id = %s AND cc.case_id = %s
                ORDER BY cc.created_at ASC
                """,
                (tenant_id, cid),
            )
            return [self._row_to_conflict(tenant_id, r) for r in cur.fetchall()]

    def get_conflict_card(
        self,
        tenant_id: str,
        conflict_id: str,
        *,
        tx: Any = None,
    ) -> ConflictCardRecord | None:
        if not _is_uuid(conflict_id):
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT cc.*, fp.period_label
                FROM fdi_core.conflict_cards cc
                JOIN fdi_core.financial_periods fp
                  ON fp.tenant_id = cc.tenant_id AND fp.id = cc.period_id
                WHERE cc.tenant_id = %s AND cc.id = %s
                """,
                (tenant_id, conflict_id),
            )
            row = cur.fetchone()
            return self._row_to_conflict(tenant_id, row) if row is not None else None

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
        if not _is_uuid(conflict_id):
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Conflict card not found.")
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT cc.*, fp.period_label
                FROM fdi_core.conflict_cards cc
                JOIN fdi_core.financial_periods fp
                  ON fp.tenant_id = cc.tenant_id AND fp.id = cc.period_id
                WHERE cc.tenant_id = %s AND cc.id = %s
                FOR UPDATE OF cc
                """,
                (tenant_id, conflict_id),
            )
            existing_row = cur.fetchone()
            if existing_row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Conflict card not found.")
            existing = self._row_to_conflict(tenant_id, existing_row)
            if existing.status != "OPEN":
                raise FdiProblemError(status=409, error_code="CONFLICT_ALREADY_RESOLVED", title="Conflict", detail="Conflict card is already resolved.")
            if expected_row_version is not None and existing.row_version != expected_row_version:
                raise FdiProblemError(status=412, error_code="PRECONDITION_FAILED", title="Precondition Failed", detail="Conflict card version changed; reload and retry.")
            if chosen_candidate_idx < 0 or chosen_candidate_idx >= len(existing.candidates):
                raise FdiProblemError(status=422, error_code="INVALID_CANDIDATE_INDEX", title="Validation Error", detail="Chosen candidate index is out of range.")
            params: list[Any] = [chosen_candidate_idx, rationale, actor_id, tenant_id, conflict_id]
            ver_clause = ""
            if expected_row_version is not None:
                ver_clause = " AND row_version = %s"
                params.append(expected_row_version)
            cur.execute(
                f"""
                UPDATE fdi_core.conflict_cards
                SET status = 'RESOLVED',
                    chosen_candidate_idx = %s,
                    resolution_rationale = %s,
                    resolved_by_actor_id = %s,
                    resolved_at = now()
                WHERE tenant_id = %s AND id = %s AND status = 'OPEN'{ver_clause}
                RETURNING row_version
                """,
                tuple(params),
            )
            upd = cur.fetchone()
            if upd is None:
                raise FdiProblemError(status=409, error_code="CONFLICT_ALREADY_RESOLVED", title="Conflict", detail="Conflict card was concurrently updated.")
            existing.status = "RESOLVED"
            existing.chosen_candidate_idx = chosen_candidate_idx
            existing.resolution_rationale = rationale
            existing.resolved_by_actor_id = actor_id
            existing.row_version = int(upd["row_version"])
            return existing

    # ------------------------------------------------------------------
    # Approval requests (H2 atomic conditional UPDATE, H1/R1 expire)
    # ------------------------------------------------------------------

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
        wf_id = f"wf-approval-{uuid.uuid4().hex[:10]}"
        target_uuid = target_entity_id if _is_uuid(target_entity_id) else str(uuid.uuid5(uuid.NAMESPACE_URL, target_entity_id))
        summary = dict(diff_summary)
        summary["bundle_override_actors"] = list(bundle_override_actors or (maker_actor_id,))
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.approval_requests (
                    tenant_id, case_id, portfolio_id, temporal_workflow_id,
                    request_type, required_checker_role, target_entity_type,
                    target_entity_id, diff_summary, maker_actor_id, maker_role
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    tenant_id,
                    _as_uuid(case_id) if case_id else None,
                    portfolio_id,
                    wf_id,
                    request_type,
                    required_checker_role,
                    target_entity_type,
                    target_uuid,
                    Jsonb(summary),
                    maker_actor_id,
                    maker_role,
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return self._row_to_approval(tenant_id, row)

    def list_approvals(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        required_checker_role: str | None = None,
        allowed_portfolios: frozenset[str] | None = None,
        tx: Any = None,
    ) -> list[ApprovalRequestRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            clauses = ["tenant_id = %s"]
            params: list[Any] = [tenant_id]
            if status is not None:
                clauses.append("status = %s")
                params.append(status)
            if required_checker_role is not None:
                clauses.append("required_checker_role = %s")
                params.append(required_checker_role)
            if allowed_portfolios is not None:
                clauses.append("(portfolio_id IS NULL OR portfolio_id = ANY(%s))")
                params.append(sorted(allowed_portfolios))
            sql = f"SELECT * FROM fdi_core.approval_requests WHERE {' AND '.join(clauses)} ORDER BY created_at DESC"
            cur.execute(sql, tuple(params))
            return [self._row_to_approval(tenant_id, r) for r in cur.fetchall()]

    def get_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        tx: Any = None,
    ) -> ApprovalRequestRecord | None:
        if not _is_uuid(approval_id):
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.approval_requests WHERE tenant_id = %s AND id = %s",
                (tenant_id, approval_id),
            )
            row = cur.fetchone()
            return self._row_to_approval(tenant_id, row) if row is not None else None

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
        if not _is_uuid(approval_id):
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        new_status = "APPROVED" if decision == "APPROVE" else "REJECTED"
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.approval_requests WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, approval_id),
            )
            locked = cur.fetchone()
            if locked is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
            existing = self._row_to_approval(tenant_id, locked)
            if existing.status != "PENDING":
                raise FdiProblemError(status=409, error_code="ALREADY_DECIDED", title="Conflict", detail="Approval request is no longer pending.")
            if checker_actor_id == existing.maker_actor_id or checker_actor_id in existing.bundle_override_actors:
                raise FdiProblemError(status=403, error_code="SOD_VIOLATION", title="Forbidden", detail="Maker cannot approve own request.")
            cur.execute(
                """
                UPDATE fdi_core.approval_requests
                SET status = %s, checker_actor_id = %s, checker_role = %s,
                    decision_rationale = %s, decided_at = now()
                WHERE tenant_id = %s AND id = %s AND status = 'PENDING' AND maker_actor_id <> %s
                RETURNING *
                """,
                (new_status, checker_actor_id, checker_role, rationale, tenant_id, approval_id, checker_actor_id),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=409, error_code="ALREADY_DECIDED", title="Conflict", detail="Approval request was already decided concurrently.")
            return self._row_to_approval(tenant_id, row)

    def expire_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        rationale: str,
        tx: Any = None,
    ) -> ApprovalRequestRecord:
        if not _is_uuid(approval_id):
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.approval_requests
                SET status = 'EXPIRED', decision_rationale = %s, decided_at = now()
                WHERE tenant_id = %s AND id = %s AND status = 'PENDING'
                RETURNING *
                """,
                (rationale, tenant_id, approval_id),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=409, error_code="ALREADY_DECIDED", title="Conflict", detail="Approval request is no longer pending.")
            return self._row_to_approval(tenant_id, row)

    def cancel_approval(
        self,
        tenant_id: str,
        approval_id: str,
        *,
        maker_actor_id: str,
        tx: Any = None,
    ) -> ApprovalRequestRecord:
        if not _is_uuid(approval_id):
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.approval_requests WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, approval_id),
            )
            locked = cur.fetchone()
            if locked is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
            existing = self._row_to_approval(tenant_id, locked)
            if existing.maker_actor_id != maker_actor_id:
                raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Only the maker may cancel.")
            if existing.status != "PENDING":
                raise FdiProblemError(status=409, error_code="ALREADY_DECIDED", title="Conflict", detail="Approval request is no longer pending.")
            cur.execute(
                """
                UPDATE fdi_core.approval_requests
                SET status = 'CANCELLED', decided_at = now()
                WHERE tenant_id = %s AND id = %s AND status = 'PENDING' AND maker_actor_id = %s
                RETURNING *
                """,
                (tenant_id, approval_id, maker_actor_id),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=409, error_code="ALREADY_DECIDED", title="Conflict", detail="Approval request is no longer pending.")
            return self._row_to_approval(tenant_id, row)

    # ------------------------------------------------------------------
    # WORM Hash-Chained Audit Log (M8 SHA-256 recomputation) & Anchors (Q7)
    # ------------------------------------------------------------------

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
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.override_audit_log (
                    tenant_id, chain_seq, case_id, entity_type, entity_id,
                    who_actor_id, who_role, what_old_value_enc, what_new_value_enc,
                    why_rationale, where_provenance, materiality_flag,
                    dual_control_approver_actor_id, prev_hash, entry_hash
                ) VALUES (
                    %s, 0, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, '', ''
                )
                RETURNING id, chain_seq, case_id, entity_type, entity_id, who_actor_id, who_role,
                          what_old_value_enc, what_new_value_enc, why_rationale, where_provenance,
                          materiality_flag, dual_control_approver_actor_id, prev_hash, entry_hash,
                          to_char(when_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS when_utc
                """,
                (
                    tenant_id,
                    _as_uuid(case_id) if case_id else None,
                    entity_type,
                    _as_uuid(entity_id) if entity_id and _is_uuid(entity_id) else None,
                    who_actor_id,
                    who_role,
                    old_value.encode("utf-8") if old_value is not None else None,
                    new_value.encode("utf-8") if new_value is not None else None,
                    why_rationale,
                    Jsonb(where_provenance),
                    materiality_flag,
                    dual_control_approver_actor_id,
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return self._row_to_audit(tenant_id, row)

    def list_audit_entries(
        self,
        tenant_id: str,
        *,
        case_id: str | None = None,
        tx: Any = None,
    ) -> list[AuditLogRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            if case_id is not None:
                cur.execute(
                    """
                    SELECT id, chain_seq, case_id, entity_type, entity_id, who_actor_id, who_role,
                           what_old_value_enc, what_new_value_enc, why_rationale, where_provenance,
                           materiality_flag, dual_control_approver_actor_id, prev_hash, entry_hash,
                           to_char(when_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS when_utc
                    FROM fdi_core.override_audit_log
                    WHERE tenant_id = %s AND case_id = %s
                    ORDER BY chain_seq ASC
                    """,
                    (tenant_id, _as_uuid(case_id)),
                )
            else:
                cur.execute(
                    """
                    SELECT id, chain_seq, case_id, entity_type, entity_id, who_actor_id, who_role,
                           what_old_value_enc, what_new_value_enc, why_rationale, where_provenance,
                           materiality_flag, dual_control_approver_actor_id, prev_hash, entry_hash,
                           to_char(when_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS when_utc
                    FROM fdi_core.override_audit_log
                    WHERE tenant_id = %s
                    ORDER BY chain_seq ASC
                    """,
                    (tenant_id,),
                )
            return [self._row_to_audit(tenant_id, r) for r in cur.fetchall()]

    def verify_audit_chain(
        self,
        tenant_id: str,
        *,
        tx: Any = None,
    ) -> tuple[bool, int, str | None]:
        """Verify continuity AND recompute exact `compute_audit_chain()` SHA-256 digest on every row (M8)."""
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT tenant_id::text AS tenant_id,
                       chain_seq,
                       coalesce(case_id::text, '') AS case_id_s,
                       entity_type,
                       coalesce(entity_id::text, '') AS entity_id_s,
                       who_actor_id,
                       who_role,
                       coalesce(encode(what_old_value_enc, 'hex'), '') AS old_hex,
                       coalesce(encode(what_new_value_enc, 'hex'), '') AS new_hex,
                       why_rationale,
                       where_provenance::text AS prov_text,
                       to_char(when_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS when_s,
                       prev_hash,
                       entry_hash
                FROM fdi_core.override_audit_log
                WHERE tenant_id = %s
                ORDER BY chain_seq ASC
                """,
                (tenant_id,),
            )
            rows = cur.fetchall()
        expected_prev = f"GENESIS:{tenant_id}"
        head_hash: str | None = None
        for idx, r in enumerate(rows, start=1):
            if int(r["chain_seq"]) != idx or str(r["prev_hash"]) != expected_prev:
                return False, len(rows), head_hash
            payload = "|".join([
                str(r["tenant_id"]),
                str(r["chain_seq"]),
                str(r["case_id_s"]),
                str(r["entity_type"]),
                str(r["entity_id_s"]),
                str(r["who_actor_id"]),
                str(r["who_role"]),
                str(r["old_hex"]),
                str(r["new_hex"]),
                str(r["why_rationale"]),
                str(r["prov_text"]),
                str(r["when_s"]),
                str(r["prev_hash"]),
            ])
            recomputed = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            if recomputed != str(r["entry_hash"]):
                return False, len(rows), head_hash
            expected_prev = str(r["entry_hash"])
            head_hash = expected_prev
        return True, len(rows), head_hash

    def save_audit_anchor(
        self,
        tenant_id: str,
        *,
        upto_chain_seq: int,
        head_hash: str,
        s3_anchor_uri: str,
        tx: Any = None,
    ) -> AuditAnchorRecord:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.audit_anchors (
                    tenant_id, upto_chain_seq, head_hash, s3_anchor_uri
                ) VALUES (%s, %s, %s, %s)
                ON CONFLICT (tenant_id, upto_chain_seq) DO NOTHING
                RETURNING id::text AS anchor_id, upto_chain_seq, head_hash, s3_anchor_uri
                """,
                (tenant_id, int(upto_chain_seq), head_hash, s3_anchor_uri),
            )
            row = cur.fetchone()
            if row is None:
                cur.execute(
                    """
                    SELECT id::text AS anchor_id, upto_chain_seq, head_hash, s3_anchor_uri
                    FROM fdi_core.audit_anchors
                    WHERE tenant_id = %s AND upto_chain_seq = %s
                    """,
                    (tenant_id, int(upto_chain_seq)),
                )
                row = cur.fetchone()
            assert row is not None
            return AuditAnchorRecord(
                anchor_id=str(row["anchor_id"]),
                tenant_id=tenant_id,
                upto_chain_seq=int(row["upto_chain_seq"]),
                head_hash=str(row["head_hash"]),
                s3_anchor_uri=str(row["s3_anchor_uri"]),
            )

    def list_audit_anchors(self, tenant_id: str, *, tx: Any = None) -> list[AuditAnchorRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT id::text AS anchor_id, upto_chain_seq, head_hash, s3_anchor_uri
                FROM fdi_core.audit_anchors
                WHERE tenant_id = %s
                ORDER BY upto_chain_seq DESC
                """,
                (tenant_id,),
            )
            return [
                AuditAnchorRecord(
                    anchor_id=str(r["anchor_id"]),
                    tenant_id=tenant_id,
                    upto_chain_seq=int(r["upto_chain_seq"]),
                    head_hash=str(r["head_hash"]),
                    s3_anchor_uri=str(r["s3_anchor_uri"]),
                )
                for r in cur.fetchall()
            ]

    # ------------------------------------------------------------------
    # Missing-Document Chaser
    # ------------------------------------------------------------------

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
        cid = _as_uuid(case_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.case_missing_docs (
                    tenant_id, case_id, period_label, required_doc_category, reason, status
                ) VALUES (%s, %s, %s, %s, %s, 'MISSING')
                RETURNING *
                """,
                (tenant_id, cid, period_label, required_doc_category, reason),
            )
            row = cur.fetchone()
            assert row is not None
            return self._row_to_missing_doc(tenant_id, row)

    def get_missing_doc(
        self,
        tenant_id: str,
        missing_doc_id: str,
        *,
        tx: Any = None,
    ) -> MissingDocRecord | None:
        if not _is_uuid(missing_doc_id):
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.case_missing_docs WHERE tenant_id = %s AND id = %s",
                (tenant_id, missing_doc_id),
            )
            row = cur.fetchone()
            return self._row_to_missing_doc(tenant_id, row) if row is not None else None

    def list_missing_docs(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[MissingDocRecord]:
        cid = _as_uuid(case_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.case_missing_docs WHERE tenant_id = %s AND case_id = %s ORDER BY created_at ASC",
                (tenant_id, cid),
            )
            return [self._row_to_missing_doc(tenant_id, r) for r in cur.fetchall()]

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
        if not _is_uuid(missing_doc_id):
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Missing document record not found.")
        res_doc_uuid: str | None = None
        if resolved_document_id is not None:
            if not _is_uuid(resolved_document_id):
                raise FdiProblemError(status=422, error_code="INVALID_DOCUMENT_REFERENCE", title="Validation Error", detail="resolved_document_id must be a valid UUID.")
            res_doc_uuid = _as_uuid(resolved_document_id)
        try:
            with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
                cur.execute(
                    """
                    UPDATE fdi_core.case_missing_docs
                    SET status = %s,
                        resolved_document_id = COALESCE(%s, resolved_document_id),
                        reason = COALESCE(%s, reason),
                        requested_at = CASE WHEN %s = 'REQUESTED' THEN COALESCE(requested_at, now()) ELSE requested_at END
                    WHERE tenant_id = %s AND id = %s
                    RETURNING *
                    """,
                    (status, res_doc_uuid, reason, status, tenant_id, missing_doc_id),
                )
                row = cur.fetchone()
                if row is None:
                    raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Missing document record not found.")
                return self._row_to_missing_doc(tenant_id, row)
        except psycopg.errors.ForeignKeyViolation as exc:
            raise FdiProblemError(
                status=422,
                error_code="INVALID_DOCUMENT_REFERENCE",
                title="Validation Error",
                detail="Referenced resolved_document_id does not exist in this tenant.",
            ) from exc

    # ------------------------------------------------------------------
    # Verified Snapshots (M6 serialized version + prev_snapshot_sha256)
    # ------------------------------------------------------------------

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
        cp_id = _as_uuid(counterparty_id)
        cid = _as_uuid(case_id)
        pp_id = _as_uuid(policy_pack_id) if (policy_pack_id and _is_uuid(policy_pack_id)) else None
        payload_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        try:
            with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('snap:' || %s || ':' || %s, 0))",
                    (tenant_id, cp_id),
                )
                cur.execute(
                    "SELECT COALESCE(MAX(snapshot_version), 0) AS max_ver FROM fdi_core.verified_snapshots WHERE tenant_id = %s AND counterparty_id = %s",
                    (tenant_id, cp_id),
                )
                next_ver = int((cur.fetchone() or {"max_ver": 0})["max_ver"]) + 1
                cur.execute(
                    """
                    INSERT INTO fdi_core.verified_snapshots (
                        tenant_id, counterparty_id, case_id, portfolio_id, snapshot_version,
                        pinned_case_row_version, periods_covered, neutral_dmn_sha256, policy_pack_id,
                        payload_enc, payload_sha256, signoff_note, sealed_by_actor_id, retention_until
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::date)
                    RETURNING id
                    """,
                    (
                        tenant_id, cp_id, cid, portfolio_id, next_ver,
                        pinned_case_row_version, list(periods_covered), neutral_dmn_sha256, pp_id,
                        payload_bytes, payload_sha256, signoff_note, sealed_by_actor_id, retention_until,
                    ),
                )
                snap_id = str((cur.fetchone() or {})["id"])
                cur.execute(
                    """
                    INSERT INTO fdi_core.snapshot_anchors (snapshot_id, tenant_id, s3_anchor_uri)
                    VALUES (%s, %s, %s)
                    """,
                    (snap_id, tenant_id, s3_anchor_uri),
                )
                return VerifiedSnapshotRecord(
                    snapshot_id=snap_id,
                    tenant_id=tenant_id,
                    counterparty_id=cp_id,
                    case_id=cid,
                    portfolio_id=portfolio_id,
                    snapshot_version=next_ver,
                    pinned_case_row_version=pinned_case_row_version,
                    periods_covered=list(periods_covered),
                    neutral_dmn_sha256=neutral_dmn_sha256,
                    payload=payload,
                    payload_sha256=payload_sha256,
                    s3_anchor_uri=s3_anchor_uri,
                    retention_until=retention_until,
                    sealed_by_actor_id=sealed_by_actor_id,
                    signoff_note=signoff_note,
                    prev_snapshot_sha256=prev_snapshot_sha256 or payload.get("prev_snapshot_sha256"),
                    policy_pack_id=pp_id or payload.get("pinned_policy_pack_id"),
                )
        except psycopg.errors.UniqueViolation as exc:
            raise FdiProblemError(
                status=409,
                error_code="SNAPSHOT_VERSION_CONFLICT",
                title="Conflict",
                detail="Concurrent snapshot freeze conflicted on counterparty snapshot version; retry.",
            ) from exc

    def get_snapshot(
        self,
        tenant_id: str,
        snapshot_id: str,
        *,
        tx: Any = None,
    ) -> VerifiedSnapshotRecord | None:
        if not _is_uuid(snapshot_id):
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT vs.*, sa.s3_anchor_uri
                FROM fdi_core.verified_snapshots vs
                LEFT JOIN fdi_core.snapshot_anchors sa
                  ON sa.tenant_id = vs.tenant_id AND sa.snapshot_id = vs.id
                WHERE vs.tenant_id = %s AND vs.id = %s
                """,
                (tenant_id, snapshot_id),
            )
            row = cur.fetchone()
            return self._row_to_snapshot(tenant_id, row) if row is not None else None

    def list_snapshots(
        self,
        tenant_id: str,
        *,
        counterparty_id: str | None = None,
        case_id: str | None = None,
        tx: Any = None,
    ) -> list[VerifiedSnapshotRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            clauses = ["vs.tenant_id = %s"]
            params: list[Any] = [tenant_id]
            if counterparty_id is not None:
                clauses.append("vs.counterparty_id = %s")
                params.append(_as_uuid(counterparty_id))
            if case_id is not None:
                clauses.append("vs.case_id = %s")
                params.append(_as_uuid(case_id))
            sql = (
                "SELECT vs.*, sa.s3_anchor_uri FROM fdi_core.verified_snapshots vs "
                "LEFT JOIN fdi_core.snapshot_anchors sa ON sa.tenant_id = vs.tenant_id AND sa.snapshot_id = vs.id "
                f"WHERE {' AND '.join(clauses)} ORDER BY vs.snapshot_version DESC"
            )
            cur.execute(sql, tuple(params))
            return [self._row_to_snapshot(tenant_id, r) for r in cur.fetchall()]

    def get_latest_counterparty_snapshot(
        self,
        tenant_id: str,
        counterparty_id: str,
        *,
        tx: Any = None,
    ) -> VerifiedSnapshotRecord | None:
        snaps = self.list_snapshots(tenant_id, counterparty_id=counterparty_id, tx=tx)
        return snaps[0] if snaps else None

    # ------------------------------------------------------------------
    # Webhooks & Transactional Outbox (R2, R3, M4, R7 subject_seq)
    # ------------------------------------------------------------------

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
        sub_uuid = _as_uuid(subscription_id) if subscription_id else str(uuid.uuid4())
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.webhook_subscriptions (
                    id, tenant_id, target_url, event_types, active_secret_ref, is_active
                ) VALUES (%s, %s, %s, %s, %s, TRUE)
                RETURNING *
                """,
                (sub_uuid, tenant_id, target_url, list(event_types), active_secret_ref),
            )
            row = cur.fetchone()
            assert row is not None
            return self._row_to_webhook(tenant_id, row)

    def get_webhook(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord | None:
        if not _is_uuid(subscription_id):
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.webhook_subscriptions WHERE tenant_id = %s AND id = %s",
                (tenant_id, subscription_id),
            )
            row = cur.fetchone()
            return self._row_to_webhook(tenant_id, row) if row is not None else None

    def list_webhooks(self, tenant_id: str, *, tx: Any = None) -> list[WebhookSubscriptionRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.webhook_subscriptions WHERE tenant_id = %s ORDER BY created_at DESC",
                (tenant_id,),
            )
            return [self._row_to_webhook(tenant_id, r) for r in cur.fetchall()]

    def deactivate_webhook(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord:
        if not _is_uuid(subscription_id):
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.webhook_subscriptions
                SET is_active = FALSE
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (tenant_id, subscription_id),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
            return self._row_to_webhook(tenant_id, row)

    def rotate_webhook_secret(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        new_secret_ref: str,
        tx: Any = None,
    ) -> WebhookSubscriptionRecord:
        if not _is_uuid(subscription_id):
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.webhook_subscriptions
                SET previous_secret_ref = active_secret_ref,
                    active_secret_ref = %s
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (new_secret_ref, tenant_id, subscription_id),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
            return self._row_to_webhook(tenant_id, row)

    def clear_previous_webhook_secret(
        self,
        tenant_id: str,
        subscription_id: str,
        *,
        expected_previous_ref: str,
        tx: Any = None,
    ) -> bool:
        if not _is_uuid(subscription_id):
            return False
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.webhook_subscriptions
                SET previous_secret_ref = NULL
                WHERE tenant_id = %s AND id = %s AND previous_secret_ref = %s
                RETURNING id
                """,
                (tenant_id, subscription_id, expected_previous_ref),
            )
            return cur.fetchone() is not None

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
        subj_key = subject_id or "__tenant__"
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('outbox:' || %s || ':' || %s, 0))",
                (tenant_id, subj_key),
            )
            cur.execute(
                """
                SELECT COALESCE(MAX(subject_seq), 0) AS max_seq
                FROM fdi_core.outbox_events
                WHERE tenant_id = %s AND COALESCE(subject_id, '__tenant__') = %s
                """,
                (tenant_id, subj_key),
            )
            next_seq = int((cur.fetchone() or {"max_seq": 0})["max_seq"]) + 1
            ce_with_seq = dict(cloudevent)
            ce_with_seq["sequence"] = next_seq
            cur.execute(
                """
                INSERT INTO fdi_core.outbox_events (
                    tenant_id, subject_id, subject_seq, event_type, correlation_id,
                    cloudevent_json, delivery_status, attempts
                ) VALUES (%s, %s, %s, %s, %s, %s, 'PENDING', 0)
                RETURNING *
                """,
                (tenant_id, subject_id, next_seq, event_type, correlation_id, Jsonb(ce_with_seq)),
            )
            row = cur.fetchone()
            assert row is not None
            return self._row_to_outbox(tenant_id, row)

    def list_outbox_events(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        tx: Any = None,
    ) -> list[OutboxEventRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            if status is not None:
                cur.execute(
                    "SELECT * FROM fdi_core.outbox_events WHERE tenant_id = %s AND delivery_status = %s ORDER BY created_at DESC",
                    (tenant_id, status),
                )
            else:
                cur.execute(
                    "SELECT * FROM fdi_core.outbox_events WHERE tenant_id = %s ORDER BY created_at DESC",
                    (tenant_id,),
                )
            return [self._row_to_outbox(tenant_id, r) for r in cur.fetchall()]

    def get_outbox_event(
        self,
        tenant_id: str,
        event_id: str,
        *,
        tx: Any = None,
    ) -> OutboxEventRecord | None:
        if not _is_uuid(event_id):
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.outbox_events WHERE tenant_id = %s AND id = %s",
                (tenant_id, event_id),
            )
            row = cur.fetchone()
            return self._row_to_outbox(tenant_id, row) if row is not None else None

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
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.outbox_events
                SET delivery_status = %s,
                    attempts = %s,
                    last_error = %s,
                    delivered_at = CASE WHEN %s = 'DELIVERED' THEN now() ELSE delivered_at END
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (delivery_status, attempts, last_error, delivery_status, tenant_id, _as_uuid(event_id)),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Outbox event not found.")
            return self._row_to_outbox(tenant_id, row)

    # ------------------------------------------------------------------
    # Row Hydration Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_conflict(tenant_id: str, row: dict[str, Any]) -> ConflictCardRecord:
        return ConflictCardRecord(
            conflict_id=str(row["id"]),
            tenant_id=tenant_id,
            case_id=str(row["case_id"]),
            period_label=str(row.get("period_label", "")),
            field_id=str(row["field_id"]),
            candidates=list(row.get("candidates") or []),
            recommended_candidate_idx=row.get("recommended_candidate_idx"),
            status=str(row["status"]),
            chosen_candidate_idx=row.get("chosen_candidate_idx"),
            resolution_rationale=row.get("resolution_rationale"),
            resolved_by_actor_id=row.get("resolved_by_actor_id"),
            row_version=int(row.get("row_version", 1)),
        )

    @staticmethod
    def _row_to_approval(tenant_id: str, row: dict[str, Any]) -> ApprovalRequestRecord:
        summary = dict(row.get("diff_summary") or {})
        actors = tuple(str(a) for a in (summary.get("bundle_override_actors") or [row["maker_actor_id"]]))
        return ApprovalRequestRecord(
            approval_id=str(row["id"]),
            tenant_id=tenant_id,
            case_id=str(row["case_id"]) if row.get("case_id") else None,
            portfolio_id=row.get("portfolio_id"),
            temporal_workflow_id=str(row["temporal_workflow_id"]),
            request_type=str(row["request_type"]),
            required_checker_role=str(row["required_checker_role"]),
            target_entity_type=str(row["target_entity_type"]),
            target_entity_id=str(row["target_entity_id"]),
            diff_summary=summary,
            maker_actor_id=str(row["maker_actor_id"]),
            maker_role=str(row["maker_role"]),
            status=str(row["status"]),
            checker_actor_id=row.get("checker_actor_id"),
            checker_role=row.get("checker_role"),
            decision_rationale=row.get("decision_rationale"),
            bundle_override_actors=actors,
        )

    @staticmethod
    def _row_to_audit(tenant_id: str, row: dict[str, Any]) -> AuditLogRecord:
        old_b = row.get("what_old_value_enc")
        new_b = row.get("what_new_value_enc")
        old_s = bytes(old_b).decode("utf-8", errors="replace") if old_b is not None else None
        new_s = bytes(new_b).decode("utf-8", errors="replace") if new_b is not None else None
        return AuditLogRecord(
            audit_id=str(row["id"]),
            tenant_id=tenant_id,
            chain_seq=int(row["chain_seq"]),
            case_id=str(row["case_id"]) if row.get("case_id") else None,
            entity_type=str(row["entity_type"]),
            entity_id=str(row["entity_id"]) if row.get("entity_id") else None,
            who_actor_id=str(row["who_actor_id"]),
            who_role=str(row["who_role"]),
            old_value=old_s,
            new_value=new_s,
            why_rationale=str(row["why_rationale"]),
            where_provenance=dict(row.get("where_provenance") or {}),
            materiality_flag=bool(row.get("materiality_flag", False)),
            dual_control_approver_actor_id=row.get("dual_control_approver_actor_id"),
            prev_hash=str(row["prev_hash"]),
            entry_hash=str(row["entry_hash"]),
            when_utc=str(row.get("when_utc") or ""),
        )

    @staticmethod
    def _row_to_missing_doc(tenant_id: str, row: dict[str, Any]) -> MissingDocRecord:
        return MissingDocRecord(
            missing_doc_id=str(row["id"]),
            tenant_id=tenant_id,
            case_id=str(row["case_id"]),
            period_label=row.get("period_label"),
            required_doc_category=str(row["required_doc_category"]),
            reason=row.get("reason"),
            status=str(row["status"]),
            resolved_document_id=str(row["resolved_document_id"]) if row.get("resolved_document_id") else None,
        )

    @staticmethod
    def _row_to_snapshot(tenant_id: str, row: dict[str, Any]) -> VerifiedSnapshotRecord:
        raw_payload = row.get("payload_enc")
        payload_dict = json.loads(bytes(raw_payload).decode("utf-8")) if raw_payload else {}
        ret = row.get("retention_until")
        return VerifiedSnapshotRecord(
            snapshot_id=str(row["id"]),
            tenant_id=tenant_id,
            counterparty_id=str(row["counterparty_id"]),
            case_id=str(row["case_id"]),
            portfolio_id=str(row["portfolio_id"]),
            snapshot_version=int(row["snapshot_version"]),
            pinned_case_row_version=int(row["pinned_case_row_version"]),
            periods_covered=list(row.get("periods_covered") or []),
            neutral_dmn_sha256=str(row["neutral_dmn_sha256"]),
            payload=payload_dict,
            payload_sha256=str(row["payload_sha256"]),
            s3_anchor_uri=str(row.get("s3_anchor_uri") or ""),
            retention_until=ret.isoformat() if (ret is not None and hasattr(ret, "isoformat")) else str(ret),
            sealed_by_actor_id=str(row["sealed_by_actor_id"]),
            signoff_note=row.get("signoff_note"),
            prev_snapshot_sha256=payload_dict.get("prev_snapshot_sha256"),
            policy_pack_id=str(row["policy_pack_id"]) if row.get("policy_pack_id") else payload_dict.get("pinned_policy_pack_id"),
        )

    @staticmethod
    def _row_to_webhook(tenant_id: str, row: dict[str, Any]) -> WebhookSubscriptionRecord:
        return WebhookSubscriptionRecord(
            subscription_id=str(row["id"]),
            tenant_id=tenant_id,
            target_url=str(row["target_url"]),
            event_types=list(row.get("event_types") or []),
            active_secret_ref=str(row["active_secret_ref"]),
            previous_secret_ref=row.get("previous_secret_ref"),
            is_active=bool(row.get("is_active", True)),
        )

    @staticmethod
    def _row_to_outbox(tenant_id: str, row: dict[str, Any]) -> OutboxEventRecord:
        return OutboxEventRecord(
            event_id=str(row["id"]),
            tenant_id=tenant_id,
            subject_id=row.get("subject_id"),
            event_type=str(row["event_type"]),
            correlation_id=str(row["correlation_id"]),
            cloudevent=dict(row.get("cloudevent_json") or {}),
            delivery_status=str(row["delivery_status"]),
            attempts=int(row.get("attempts", 0)),
            last_error=row.get("last_error"),
            subject_seq=int(row["subject_seq"]) if row.get("subject_seq") is not None else None,
        )
