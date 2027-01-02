"""Sprint 4 / 4.5 Hardened FastAPI Routes: Analyst Trust, ACID UoW, Approvals, Snapshots, Webhooks & Machine Auth."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse

from src.fdi_core.adapters.webhooks import render_snapshot_xlsx
from src.fdi_core.config import settings
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.analyst_ports import (
    BCR_SENSITIVE_FIELD_IDS,
    PLATFORM_DEFAULT_MATERIALITY_PCT,
    TIER1_BLOCKER_CHECK_IDS,
    ApprovalRequestRecord,
    AuditLogRecord,
    ConflictCardRecord,
    MissingDocRecord,
    OutboxEventRecord,
    RowMappingRecord,
    VerifiedSnapshotRecord,
    WebhookSubscriptionRecord,
)
from src.fdi_core.ports.case_ports import FieldProvenanceMeta, PeriodFinancialState
from src.fdi_core.ports.interfaces import (
    ActorPrincipal,
    IntegrationClientSpec,
    TenantContext,
)
from src.fdi_core.schemas.analyst_trust import (
    ApprovalDecisionRequest,
    ApprovalListResponse,
    ApprovalRequestResponse,
    AuditLogEntryResponse,
    AuditLogListResponse,
    CarryOverApplyRequest,
    CarryOverApplyResponse,
    CarryOverPeriodCandidate,
    CarryOverPreviewResponse,
    ConflictCandidate,
    ConflictCardListResponse,
    ConflictCardResponse,
    ConflictResolveRequest,
    ExtractedRowItem,
    ExtractedRowListResponse,
    MachineClientCreateRequest,
    MachineClientDisableResponse,
    MachineClientListItem,
    MachineClientListResponse,
    MachineClientResponse,
    MaterialityPolicyConfig,
    MissingDocCreateRequest,
    MissingDocListResponse,
    MissingDocPatchRequest,
    MissingDocResponse,
    OutboxEventResponse,
    OutboxListResponse,
    OutboxRedeliverResponse,
    OverrideCreateRequest,
    OverrideResponse,
    RowRemapRequest,
    RowRemapResponse,
    SnapshotExportResponse,
    SnapshotFreezeRequest,
    SnapshotListResponse,
    SnapshotResponse,
    Tier1WaiverRequest,
    Tier1WaiverResponse,
    WebhookCreateRequest,
    WebhookDeleteResponse,
    WebhookListResponse,
    WebhookResponse,
    WebhookRotateSecretRequest,
    WebhookTestPingResponse,
)
from src.fdi_core.security.auth import require_step_up_mfa, resolve_host_tenant
from src.fdi_core.security.http_guards import paginate_items, require_if_match_version
from src.fdi_core.security.validators import derive_secret_path
from src.fdi_core.validation.checks import LockedAccountingValidator

if TYPE_CHECKING:
    from src.fdi_core.main import AppContainer

SNAPSHOT_OBJECT_LOCK_MODE: Literal["GOVERNANCE"] = "GOVERNANCE"
SNAPSHOT_RETENTION_DAYS = 365
_TIER1_CHECK_RE = re.compile(r"^C-(01|03|04|05|08|10|12)$")

_ALLOWED_MISSING_DOC_TRANSITIONS: dict[str, frozenset[str]] = {
    "MISSING": frozenset({"MISSING", "REQUESTED", "RECEIVED", "WAIVED"}),
    "REQUESTED": frozenset({"REQUESTED", "RECEIVED", "WAIVED"}),
    "RECEIVED": frozenset({"RECEIVED"}),
    "WAIVED": frozenset({"WAIVED"}),
}


def _parse_decimal(val: str, *, field_label: str = "value") -> Decimal:
    try:
        return Decimal(val.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise FdiProblemError(
            status=422,
            error_code="INVALID_DECIMAL_VALUE",
            title="Validation Error",
            detail=f"Invalid decimal string for {field_label}: {val!r}",
        ) from exc


def _fmt_dec(val: Decimal) -> str:
    s = format(val.normalize(), "f")
    return "0" if s == "-0" else s


def _actor_role_for(actor: ActorPrincipal, preferred: tuple[str, ...]) -> str:
    """Return the actor's actual matching role rather than a hardcoded placeholder (§4.3 / Low)."""
    for r in preferred:
        if r in actor.roles:
            return r
    return min(actor.roles) if actor.roles else preferred[0]


def resolve_active_materiality_policy(
    container: AppContainer,
    tenant_id: str,
) -> tuple[float, frozenset[str], Literal["PLATFORM_DEFAULT_MVP", "POLICY_OVERLAY_DMN"], bool]:
    """Read materiality threshold & BCR-sensitive fields from active Policy Overlay DMN (Q1/A1 + M5).

    Fail-closed rule: if a tenant has an active POLICY_OVERLAY DMN whose evaluation/parsing fails,
    return `(0.0, ..., 'POLICY_OVERLAY_DMN', True)` so EVERY manual edit requires peer review!
    """
    from src.fdi_core.validation.baseline_packs import (
        extract_governance_config_from_xml,
    )

    gov_repo = getattr(container, "governance", None)
    if gov_repo is None:
        return (PLATFORM_DEFAULT_MATERIALITY_PCT, BCR_SENSITIVE_FIELD_IDS, "PLATFORM_DEFAULT_MVP", False)

    overlay_dmn = gov_repo.get_active_policy_overlay_dmn(tenant_id)
    if overlay_dmn is None:
        return (PLATFORM_DEFAULT_MATERIALITY_PCT, BCR_SENSITIVE_FIELD_IDS, "PLATFORM_DEFAULT_MVP", False)

    try:
        ev = container.dmn_engine.evaluate_policy_overlay(inputs={}, dmn_xml=overlay_dmn.dmn_xml)
        gov_cfg = dict(ev.governance or {})
        if "materiality_threshold_pct" not in gov_cfg:
            parsed = extract_governance_config_from_xml(overlay_dmn.dmn_xml)
            gov_cfg = {
                "materiality_threshold_pct": str(parsed["materiality_threshold_pct"]),
                "bcr_sensitive_fields": list(parsed["bcr_sensitive_fields"]),
            }
        pct = float(Decimal(str(gov_cfg["materiality_threshold_pct"])))
        bcr_fields = frozenset(str(x) for x in (gov_cfg.get("bcr_sensitive_fields") or ())) | BCR_SENSITIVE_FIELD_IDS
        return (pct, bcr_fields, "POLICY_OVERLAY_DMN", False)
    except Exception:  # noqa: BLE001
        # Fail closed when active Policy Overlay DMN is unavailable or invalid
        return (0.0, BCR_SENSITIVE_FIELD_IDS, "POLICY_OVERLAY_DMN", True)


def evaluate_override_materiality(
    *,
    field_id: str,
    old_value: str | None,
    new_value: str,
    failed_tier1_affected_fields: set[str],
    threshold_pct: float = PLATFORM_DEFAULT_MATERIALITY_PCT,
    bcr_sensitive_fields: frozenset[str] = BCR_SENSITIVE_FIELD_IDS,
    fail_closed: bool = False,
) -> tuple[bool, list[str]]:
    """Determine if a manual figure change requires peer Financial Specialist 4-eyes approval."""
    reasons: list[str] = []
    if fail_closed:
        reasons.append("OVERLAY_DMN_UNAVAILABLE_FAIL_CLOSED")
    if field_id in failed_tier1_affected_fields:
        reasons.append("FIELD_FEEDS_TIER1_CHECK")
    if field_id in bcr_sensitive_fields:
        reasons.append("BCR_SENSITIVE_INPUT")
    new_dec = _parse_decimal(new_value, field_label="new_value")
    if old_value is None:
        if new_dec != Decimal(0):
            reasons.append("POPULATING_MISSING_FIELD")
    else:
        old_dec = _parse_decimal(old_value, field_label="old_value")
        if old_dec == Decimal(0):
            if new_dec != Decimal(0):
                reasons.append(f"DELTA_EXCEEDS_{threshold_pct:g}_PCT")
        else:
            pct_diff = (abs(new_dec - old_dec) / abs(old_dec)) * Decimal(100)
            if pct_diff > Decimal(str(threshold_pct)):
                reasons.append(f"DELTA_EXCEEDS_{threshold_pct:g}_PCT")
    return bool(reasons), reasons


def _period_checks(period: PeriodFinancialState) -> list[dict[str, Any]]:
    raw = period.validation_report.get("checks") if isinstance(period.validation_report, dict) else []
    return list(raw) if isinstance(raw, list) else []


def _tier1_protected_fields(period: PeriodFinancialState) -> set[str]:
    """Return fields feeding any FAILED, PENDING_WAIVER, or WAIVED Tier-1 check (§4.7)."""
    affected: set[str] = set()
    for chk in _period_checks(period):
        if chk.get("check_id") in TIER1_BLOCKER_CHECK_IDS and chk.get("status") in {
            "FAILED",
            "PENDING_WAIVER",
            "WAIVED",
        }:
            affected.update(str(f) for f in (chk.get("affected_fields") or []))
    return affected


def _snapshot_check_inputs(period: PeriodFinancialState, chk: dict[str, Any]) -> dict[str, str | None]:
    return {str(f): period.extracted_fields.get(str(f)) for f in sorted(set(chk.get("affected_fields") or []))}


def _compute_recalculated_periods(
    container: AppContainer,
    source_periods: list[PeriodFinancialState],
) -> list[PeriodFinancialState]:
    """Run C-01..C-14 + DMN 1.5 strictly OUTSIDE DB transactions (H3), preserving valid waivers (§4.6) & provenance (B4)."""
    if not source_periods:
        return []
    validator = LockedAccountingValidator()
    prior_map: dict[str, str] | None = None
    updated_periods: list[PeriodFinancialState] = []

    for period in sorted(source_periods, key=lambda p: p.period_label):
        prev_waivers = {
            str(c["check_id"]): c
            for c in _period_checks(period)
            if isinstance(c, dict) and c.get("status") in {"WAIVED", "PENDING_WAIVER"}
        }
        report = validator.run_all_checks(period.extracted_fields, prior_values=prior_map)
        merged_checks: list[dict[str, Any]] = []
        for item in report.checks:
            cd = item.to_dict()
            cid = str(cd["check_id"])
            if cid in prev_waivers and cd["status"] == "FAILED":
                prev = prev_waivers[cid]
                # §4.6: Waiver remains valid ONLY if residual and input values are unchanged
                prev_res = prev.get("waived_residual", prev.get("residual"))
                prev_inputs = prev.get("waived_input_values")
                cur_inputs = _snapshot_check_inputs(period, cd)
                residual_same = str(prev_res) == str(cd.get("residual"))
                inputs_same = prev_inputs is None or prev_inputs == cur_inputs
                if residual_same and inputs_same:
                    cd["status"] = prev["status"]
                    cd["waiver_rationale"] = prev.get("waiver_rationale")
                    cd["waived_by_actor_id"] = prev.get("waived_by_actor_id")
                    cd["waiver_document_id"] = prev.get("waiver_document_id")
                    cd["waived_at"] = prev.get("waived_at")
                    cd["waived_residual"] = prev_res
                    cd["waived_input_values"] = prev_inputs if prev_inputs is not None else cur_inputs
            merged_checks.append(cd)

        dmn_inputs: dict[str, Any] = dict(period.extracted_fields)
        if prior_map:
            for k, v in prior_map.items():
                dmn_inputs[f"prior_{k}"] = v
        dmn_eval = container.dmn_engine.evaluate_dmn(model_key="neutral-health-ifrs", inputs=dmn_inputs)
        val_report = report.to_dict()
        val_report["checks"] = merged_checks

        new_state = PeriodFinancialState(
            period_label=period.period_label,
            scenario=period.scenario,
            currency=period.currency,
            scale=period.scale,
            extracted_fields=dict(period.extracted_fields),
            field_bboxes=dict(period.field_bboxes),
            derived_fields=dict(dmn_eval.derived),
            ratios=dict(dmn_eval.ratios),
            validation_report=val_report,
            dmn_model_name=dmn_eval.model_name,
            dmn_xml_sha256=dmn_eval.xml_sha256,
            narrative_brief=period.narrative_brief,
            field_provenance=dict(period.field_provenance),
        )
        updated_periods.append(new_state)
        prior_map = dict(period.extracted_fields)

    return updated_periods


def _queue_outbox_event_in_tx(
    container: AppContainer,
    tenant: TenantContext,
    *,
    event_type: str,
    subject_id: str,
    correlation_id: str,
    data: dict[str, Any],
    tx: Any,
) -> OutboxEventRecord:
    """Insert CloudEvent v1.0 into `outbox_events` INSIDE the caller's ACID UoW transaction (H3/H6/R7)."""
    ce = container.events.build_cloudevent(
        tenant_slug=tenant.tenant_slug,
        event_type=event_type,
        subject=subject_id,
        correlation_id=correlation_id,
        data=data,
    )
    return container.analyst.append_outbox_event(
        tenant.tenant_id,
        subject_id=subject_id,
        event_type=event_type,
        correlation_id=correlation_id,
        cloudevent=ce,
        tx=tx,
    )


def _dispatch_outbox_after_commit(
    container: AppContainer,
    tenant: TenantContext,
    events: list[OutboxEventRecord],
) -> None:
    """Trigger async Temporal `WebhookDeliveryWorkflow` per matching active subscription AFTER commit (H6/R2)."""
    if not events:
        return
    subs = [s for s in container.analyst.list_webhooks(tenant.tenant_id) if s.is_active]
    if not subs:
        return
    for ev in events:
        for sub in subs:
            if ev.event_type in sub.event_types or "*" in sub.event_types:
                container.webhook_workflow.dispatch_webhook_delivery(
                    tenant_id=tenant.tenant_id,
                    temporal_namespace=tenant.temporal_namespace,
                    event_id=ev.event_id,
                    subscription_id=sub.subscription_id,
                )


def _to_conflict_dto(c: ConflictCardRecord) -> ConflictCardResponse:
    return ConflictCardResponse(
        conflict_id=c.conflict_id,
        case_id=c.case_id,
        period_label=c.period_label,
        field_id=c.field_id,
        candidates=[ConflictCandidate(**cand) for cand in c.candidates],
        recommended_candidate_idx=c.recommended_candidate_idx,
        status=c.status,  # type: ignore[arg-type]
        chosen_candidate_idx=c.chosen_candidate_idx,
        resolution_rationale=c.resolution_rationale,
        resolved_by_actor_id=c.resolved_by_actor_id,
        row_version=c.row_version,
    )


def _to_approval_dto(a: ApprovalRequestRecord) -> ApprovalRequestResponse:
    return ApprovalRequestResponse(
        approval_id=a.approval_id,
        case_id=a.case_id,
        portfolio_id=a.portfolio_id,
        request_type=a.request_type,
        required_checker_role=a.required_checker_role,  # type: ignore[arg-type]
        target_entity_type=a.target_entity_type,
        target_entity_id=a.target_entity_id,
        diff_summary=a.diff_summary,
        maker_actor_id=a.maker_actor_id,
        maker_role=a.maker_role,
        status=a.status,  # type: ignore[arg-type]
        checker_actor_id=a.checker_actor_id,
        checker_role=a.checker_role,
        decision_rationale=a.decision_rationale,
    )


def _to_audit_dto(e: AuditLogRecord) -> AuditLogEntryResponse:
    return AuditLogEntryResponse(
        audit_id=e.audit_id,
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
        materiality_flag=e.materiality_flag,
        dual_control_approver_actor_id=e.dual_control_approver_actor_id,
        prev_hash=e.prev_hash,
        entry_hash=e.entry_hash,
        when_utc=e.when_utc,
    )


def _to_missing_dto(m: MissingDocRecord) -> MissingDocResponse:
    return MissingDocResponse(
        missing_doc_id=m.missing_doc_id,
        case_id=m.case_id,
        period_label=m.period_label,
        required_doc_category=m.required_doc_category,
        reason=m.reason,
        status=m.status,  # type: ignore[arg-type]
        resolved_document_id=m.resolved_document_id,
    )


def _to_snapshot_dto(s: VerifiedSnapshotRecord) -> SnapshotResponse:
    return SnapshotResponse(
        snapshot_id=s.snapshot_id,
        case_id=s.case_id,
        counterparty_id=s.counterparty_id,
        portfolio_id=s.portfolio_id,
        snapshot_version=s.snapshot_version,
        pinned_case_row_version=s.pinned_case_row_version,
        periods_covered=s.periods_covered,
        neutral_dmn_sha256=s.neutral_dmn_sha256,
        payload_sha256=s.payload_sha256,
        prev_snapshot_sha256=s.prev_snapshot_sha256,
        s3_anchor_uri=s.s3_anchor_uri,
        object_lock_mode=SNAPSHOT_OBJECT_LOCK_MODE,
        retention_until=s.retention_until,
        sealed_by_actor_id=s.sealed_by_actor_id,
        signoff_note=s.signoff_note,
    )


def _to_webhook_dto(w: WebhookSubscriptionRecord) -> WebhookResponse:
    return WebhookResponse(
        subscription_id=w.subscription_id,
        target_url=w.target_url,
        event_types=w.event_types,
        active_secret_ref=w.active_secret_ref,
        previous_secret_ref=w.previous_secret_ref,
        is_active=w.is_active,
    )


def _to_outbox_dto(o: OutboxEventRecord) -> OutboxEventResponse:
    return OutboxEventResponse(
        event_id=o.event_id,
        event_type=o.event_type,
        subject_id=o.subject_id,
        subject_seq=o.subject_seq,
        correlation_id=o.correlation_id,
        delivery_status=o.delivery_status,  # type: ignore[arg-type]
        attempts=o.attempts,
        last_error=o.last_error,
        cloudevent=o.cloudevent,
    )


def _authorize(
    container: AppContainer,
    *,
    plane: str,
    action: str,
    actor: ActorPrincipal,
    tenant_slug: str | None = None,
    portfolio_id: str | None = None,
    request_type: str | None = None,
    maker_actor_id: str | None = None,
    bundle_override_actors: list[str] | tuple[str, ...] | None = None,
    correlation_id: str | None = None,
) -> None:
    """Enforce OPA + uniform 404 on object-level denies vs 403 on role/SoD denies (Q6)."""
    # Object-level tenant or portfolio wall mismatch -> uniform 404 (prevents BOLA/IDOR existence leaks)
    if tenant_slug is not None and actor.tenant_slug != tenant_slug:
        raise FdiProblemError(
            status=404,
            error_code="RESOURCE_NOT_FOUND",
            title="Not Found",
            detail="Requested resource was not found.",
        )
    if portfolio_id is not None and "AUDITOR" not in actor.roles and portfolio_id not in actor.allowed_portfolios:
        raise FdiProblemError(
            status=404,
            error_code="RESOURCE_NOT_FOUND",
            title="Not Found",
            detail="Requested resource was not found.",
        )

    authz_kwargs: dict[str, Any] = {
        "plane": plane,
        "action": action,
        "actor": actor,
        "resource_tenant_slug": tenant_slug,
        "resource_portfolio_id": portfolio_id,
        "request_type": request_type,
        "maker_actor_id": maker_actor_id,
        "correlation_id": correlation_id,
    }
    if bundle_override_actors is not None:
        authz_kwargs["bundle_override_actors"] = list(bundle_override_actors)

    allowed = container.policy_authorizer(**authz_kwargs)
    if not allowed:
        raise FdiProblemError(
            status=403,
            error_code="FORBIDDEN",
            title="Forbidden",
            detail="You are not authorized to perform this action.",
        )


def _require_active_user(container: AppContainer, tenant: TenantContext, actor: ActorPrincipal) -> None:
    """Verify human actor is still active in Keycloak on binding transitions (§4.1)."""
    if not container.idp.is_user_active(tenant.keycloak_realm, actor.sub):
        raise FdiProblemError(
            status=401,
            error_code="USER_INACTIVE",
            title="Unauthorized",
            detail="Actor account is disabled or no longer active in the identity provider.",
        )


def _set_replay_etag(response: Response, cached_body: dict[str, Any]) -> None:
    ver = cached_body.get("case_row_version") or cached_body.get("row_version")
    if isinstance(ver, int):
        response.headers["ETag"] = f'"{ver}"'


def _assert_no_duplicate_pending_cell(
    container: AppContainer,
    tenant_id: str,
    case_id: str,
    period_label: str,
    field_ids: list[str],
    *,
    tx: Any = None,
) -> None:
    """Enforce max 1 PENDING approval per (case, period, field) (§4.5)."""
    want = set(field_ids)
    for appr in container.analyst.list_approvals(tenant_id, status="PENDING", tx=tx):
        if appr.case_id != case_id or appr.request_type != "MATERIAL_OVERRIDE":
            continue
        diff = appr.diff_summary
        if diff.get("period_label") != period_label:
            continue
        existing_fields: set[str] = set()
        if diff.get("field_id"):
            existing_fields.add(str(diff["field_id"]))
        for chg in diff.get("field_changes") or []:
            if chg.get("field_id"):
                existing_fields.add(str(chg["field_id"]))
        overlap = sorted(want & existing_fields)
        if overlap:
            raise FdiProblemError(
                status=409,
                error_code="PENDING_APPROVAL_EXISTS",
                title="Conflict",
                detail=f"A pending peer approval already exists for {period_label}:{','.join(overlap)}.",
            )


def _assert_case_mutable(case: Any) -> None:
    if case.status == "FROZEN":
        raise FdiProblemError(
            status=409,
            error_code="CASE_ALREADY_FROZEN",
            title="Conflict",
            detail="Case is frozen and cannot be modified.",
        )


def _updated_provenance(
    period: PeriodFinancialState,
    field_id: str,
    *,
    status: str,
    field_type: str,
    provenance_type: str,
    is_override_locked: bool,
    override_lock_tier: str,
    pending_approval_id: str | None = None,
    conflict_state: str | None = None,
    carried_from_snapshot_id: str | None = None,
) -> FieldProvenanceMeta:
    prev = period.field_provenance.get(field_id)
    return FieldProvenanceMeta(
        financial_state_id=prev.financial_state_id if prev is not None else None,
        status=status,
        field_type=field_type,
        provenance_type=provenance_type,
        carried_from_snapshot_id=carried_from_snapshot_id or (prev.carried_from_snapshot_id if prev else None),
        source_document_id=prev.source_document_id if prev is not None else None,
        is_override_locked=is_override_locked,
        override_lock_tier=override_lock_tier,
        pending_approval_id=pending_approval_id,
        conflict_state=conflict_state if conflict_state is not None else (prev.conflict_state if prev else "NONE"),
    )


def register_sprint4_routes(app: FastAPI, container: AppContainer) -> None:
    """Mount all Sprint 4/4.5 Analyst Trust, Carry-Over, Snapshot, Machine Auth & Webhook routes."""
    from src.fdi_core.main import _hash_payload as _canonical_hash
    from src.fdi_core.main import _validate_uuid as _require_idempotency_key

    def _resolve_actor(request: Request) -> ActorPrincipal:
        return container.actor_resolver(request)

    def _load_case_or_404(tenant_id: str, case_id: str, *, tx: Any = None) -> Any:
        rec = container.cases.get_case(tenant_id, case_id, tx=tx)
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
        return rec

    # =========================================================================
    # GROUP 5A: ROW VIEWER & ROW REMAP / SPLIT / COMBINE / EXCLUDE
    # =========================================================================

    @app.get(
        "/fdi-core/v1/cases/{case_id}/documents/{doc_id}/rows",
        response_model=ExtractedRowListResponse,
        tags=["Analyst Trust"],
        openapi_extra={"x-fdi-permission": "spread:read"},
    )
    def list_document_rows(
        case_id: str,
        doc_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> ExtractedRowListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="spread:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        doc = container.cases.get_document(tenant.tenant_id, case_id, doc_id)
        if doc is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Document not found.")

        mappings = container.analyst.list_row_mappings(tenant.tenant_id, case_id)
        by_row: dict[str, list[dict[str, Any]]] = {}
        for m in mappings:
            by_row.setdefault(m.table_row_id, []).append({
                "field_id": m.field_id,
                "action": m.action,
                "weight_pct": m.weight_pct,
                "contributed_value": m.contributed_value,
            })

        items: list[ExtractedRowItem] = []
        for tbl in container.cases.get_parsed_tables(tenant.tenant_id, doc.document_id):
            for row in tbl.rows:
                # H8/R6: expose real fin_table_rows.id UUID
                row_uuid = row.table_row_id or str(
                    uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant.tenant_id}:{doc.document_id}:{tbl.table_ref}:{row.row_ref}")
                )
                bbox_dict = None
                if row.bbox is not None:
                    bbox_dict = {
                        "page_no": row.bbox.page_no,
                        "x0": row.bbox.x0,
                        "y0": row.bbox.y0,
                        "x1": row.bbox.x1,
                        "y1": row.bbox.y1,
                    }
                items.append(
                    ExtractedRowItem(
                        table_row_id=row_uuid,
                        table_ref=tbl.table_ref,
                        row_ref=row.row_ref,
                        label_orig=row.label_orig,
                        period_values=dict(row.period_values),
                        bbox=bbox_dict,
                        mapped_fields=by_row.get(row_uuid, by_row.get(row.row_ref, [])),
                    )
                )
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return ExtractedRowListResponse(case_id=case_id, document_id=doc_id, rows=page, next_cursor=next_cur)

    @app.post(
        "/fdi-core/v1/cases/{case_id}/rows/remap",
        response_model=RowRemapResponse,
        tags=["Analyst Trust"],
        openapi_extra={"x-fdi-permission": "row:remap"},
    )
    def remap_case_rows(
        case_id: str,
        payload: RowRemapRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        if_match: str | None = Header(default=None, alias="If-Match"),
    ) -> RowRemapResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="row:remap",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        # Sec M1: Check Idempotency-Key replay BEFORE If-Match so retries of succeeded mutations never 412
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/rows/remap"
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            _set_replay_etag(response, cached_body)
            return RowRemapResponse(**cached_body)

        try:
            _assert_case_mutable(case)
            require_if_match_version(if_match, case.row_version)

            # Resolve row values & real UUIDs from parsed tables
            row_values: dict[str, Decimal] = {}
            row_labels: dict[str, str] = {}
            canonical_row_ids: dict[str, str] = {}
            for doc in container.cases.list_documents(tenant.tenant_id, case_id):
                for tbl in container.cases.get_parsed_tables(tenant.tenant_id, doc.document_id):
                    for r in tbl.rows:
                        row_uuid = r.table_row_id or str(
                            uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant.tenant_id}:{doc.document_id}:{tbl.table_ref}:{r.row_ref}")
                        )
                        legacy_rk = f"{doc.document_id}:{tbl.table_ref}:{r.row_ref}"
                        raw_v = r.period_values.get(payload.period_label)
                        for alias in (row_uuid, legacy_rk, r.row_ref):
                            canonical_row_ids[alias] = row_uuid
                            row_labels[alias] = r.label_orig
                            if raw_v is not None:
                                row_values[alias] = _parse_decimal(raw_v, field_label=r.row_ref)

            resolved_row_ids = [canonical_row_ids.get(rid, rid) for rid in payload.table_row_ids]
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            target_period = next((p for p in periods if p.period_label == payload.period_label), None)
            if target_period is None:
                raise FdiProblemError(
                    status=404,
                    error_code="PERIOD_NOT_FOUND",
                    title="Not Found",
                    detail=f"Period '{payload.period_label}' not found in case.",
                )

            affected_fields: list[str] = []
            mapping_recs: list[RowMappingRecord] = []
            proposed_changes: list[dict[str, Any]] = []
            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST",))

            if payload.action == "EXCLUDE":
                # H8: Deduct prior contributed_value from mapped financial_state_id; audit unmapped exclusions cleanly
                existing_maps = container.analyst.list_row_mappings(tenant.tenant_id, case_id)
                deductions_by_field: dict[str, Decimal] = {}
                excluded_rows_by_field: dict[str, list[tuple[str, Decimal]]] = {}
                for rid in resolved_row_ids:
                    prior_for_row = [
                        m
                        for m in existing_maps
                        if m.period_label == payload.period_label
                        and m.action != "EXCLUDE"
                        and m.table_row_id == rid
                        and m.contributed_value is not None
                    ]
                    if prior_for_row:
                        latest_m = prior_for_row[-1]
                        c_dec = _parse_decimal(str(latest_m.contributed_value), field_label="contributed_value")
                        deductions_by_field[latest_m.field_id] = deductions_by_field.get(latest_m.field_id, Decimal(0)) + c_dec
                        excluded_rows_by_field.setdefault(latest_m.field_id, []).append((rid, c_dec))

                for fid, ded in deductions_by_field.items():
                    old_val_str = target_period.extracted_fields.get(fid)
                    old_dec = _parse_decimal(old_val_str, field_label=fid) if old_val_str is not None else Decimal(0)
                    new_val_str = _fmt_dec(old_dec - ded)
                    proposed_changes.append({"field_id": fid, "old_value": old_val_str, "new_value": new_val_str})
                    affected_fields.append(fid)
                    for rid, c_dec in excluded_rows_by_field.get(fid, []):
                        mapping_recs.append(
                            RowMappingRecord(
                                mapping_id="",
                                tenant_id=tenant.tenant_id,
                                case_id=case_id,
                                period_label=payload.period_label,
                                table_row_id=rid,
                                field_id=fid,
                                action="EXCLUDE",
                                weight_pct=100.0,
                                contributed_value=_fmt_dec(-c_dec),
                                mapped_by_actor_id=actor.sub,
                            )
                        )
            else:
                combined_source = sum((row_values.get(rid, Decimal(0)) for rid in payload.table_row_ids), Decimal(0))
                for alloc in payload.allocations:
                    contrib = (combined_source * Decimal(str(alloc.weight_pct)) / Decimal(100)).quantize(Decimal("0.01"))
                    new_val_str = _fmt_dec(contrib)
                    old_val_str = target_period.extracted_fields.get(alloc.field_id)
                    proposed_changes.append({"field_id": alloc.field_id, "old_value": old_val_str, "new_value": new_val_str})
                    affected_fields.append(alloc.field_id)
                    for rid in resolved_row_ids:
                        mapping_recs.append(
                            RowMappingRecord(
                                mapping_id="",
                                tenant_id=tenant.tenant_id,
                                case_id=case_id,
                                period_label=payload.period_label,
                                table_row_id=rid,
                                field_id=alloc.field_id,
                                action=payload.action,
                                weight_pct=alloc.weight_pct,
                                contributed_value=new_val_str,
                                mapped_by_actor_id=actor.sub,
                            )
                        )

            protected_t1 = _tier1_protected_fields(target_period)
            all_reasons: list[str] = []
            mat_pct, bcr_fields, _mat_src, fail_closed = resolve_active_materiality_policy(container, tenant.tenant_id)
            for chg in proposed_changes:
                is_mat, f_reasons = evaluate_override_materiality(
                    field_id=str(chg["field_id"]),
                    old_value=chg["old_value"],
                    new_value=str(chg["new_value"]),
                    failed_tier1_affected_fields=protected_t1,
                    threshold_pct=mat_pct,
                    bcr_sensitive_fields=bcr_fields,
                    fail_closed=fail_closed,
                )
                if is_mat:
                    for rsn in f_reasons:
                        if rsn not in all_reasons:
                            all_reasons.append(rsn)

            syn_lbl = payload.synonym_label or (
                row_labels.get(payload.table_row_ids[0], payload.table_row_ids[0]) if payload.table_row_ids else None
            )

            # Pre-compute recalculated periods OUTSIDE DB transaction for non-material direct apply (H3)
            recalc_periods: list[PeriodFinancialState] | None = None
            if not all_reasons and proposed_changes:
                for chg in proposed_changes:
                    fid = str(chg["field_id"])
                    target_period.extracted_fields[fid] = str(chg["new_value"])
                    target_period.field_provenance[fid] = _updated_provenance(
                        target_period,
                        fid,
                        status="OVERRIDDEN",
                        field_type="MANUAL",
                        provenance_type="SPECIALIST_OVERRIDE",
                        is_override_locked=True,
                        override_lock_tier="SPECIALIST",
                        pending_approval_id=None,
                    )
                recalc_periods = _compute_recalculated_periods(container, periods)

            def _uow_remap(tx: Any) -> tuple[RowRemapResponse, int, int, list[OutboxEventRecord]]:
                outbox_batch: list[OutboxEventRecord] = []
                if affected_fields:
                    _assert_no_duplicate_pending_cell(container, tenant.tenant_id, case_id, payload.period_label, affected_fields, tx=tx)

                if all_reasons:
                    first_fs_id = (
                        target_period.field_provenance[affected_fields[0]].financial_state_id
                        if affected_fields and affected_fields[0] in target_period.field_provenance
                        else None
                    )
                    appr = container.analyst.create_approval_request(
                        tenant.tenant_id,
                        case_id=case_id,
                        portfolio_id=case.portfolio_id,
                        request_type="MATERIAL_OVERRIDE",
                        required_checker_role="FINANCIAL_SPECIALIST",
                        target_entity_type="ROW_REMAP",
                        target_entity_id=first_fs_id or case_id,
                        diff_summary={
                            "source_action": "ROW_REMAP",
                            "period_label": payload.period_label,
                            "remap_action": payload.action,
                            "table_row_ids": resolved_row_ids,
                            "field_changes": proposed_changes,
                            "mappings": [
                                {
                                    "period_label": m.period_label,
                                    "table_row_id": m.table_row_id,
                                    "field_id": m.field_id,
                                    "action": m.action,
                                    "weight_pct": m.weight_pct,
                                    "contributed_value": m.contributed_value,
                                    "mapped_by_actor_id": m.mapped_by_actor_id,
                                }
                                for m in mapping_recs
                            ],
                            "why_rationale": payload.rationale,
                            "materiality_reasons": all_reasons,
                            "propose_synonym": payload.propose_synonym,
                            "synonym_label": syn_lbl,
                            "old_value": json.dumps({c["field_id"]: c["old_value"] for c in proposed_changes}),
                            "new_value": json.dumps({c["field_id"]: c["new_value"] for c in proposed_changes}),
                        },
                        maker_actor_id=actor.sub,
                        maker_role=who_role,
                        bundle_override_actors=(actor.sub,),
                        tx=tx,
                    )
                    for fid in affected_fields:
                        container.cases.set_field_pending_approval(
                            tenant.tenant_id, case_id, payload.period_label, fid, appr.approval_id, tx=tx
                        )
                    container.analyst.append_audit_entry(
                        tenant.tenant_id,
                        case_id=case_id,
                        entity_type="ROW_REMAP",
                        entity_id=appr.approval_id,
                        who_actor_id=actor.sub,
                        who_role=who_role,
                        old_value=json.dumps({c["field_id"]: c["old_value"] for c in proposed_changes}),
                        new_value=json.dumps({c["field_id"]: c["new_value"] for c in proposed_changes}),
                        why_rationale=payload.rationale,
                        where_provenance={
                            "period_label": payload.period_label,
                            "table_row_ids": resolved_row_ids,
                            "status": "PENDING_PEER_APPROVAL",
                            "reasons": all_reasons,
                        },
                        materiality_flag=True,
                        tx=tx,
                    )
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.requested",
                            subject_id=case_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": appr.approval_id, "request_type": "MATERIAL_OVERRIDE", "source_action": "ROW_REMAP"},
                            tx=tx,
                        )
                    )
                    dto = RowRemapResponse(
                        case_id=case_id,
                        period_label=payload.period_label,
                        action=payload.action,
                        affected_fields=affected_fields,
                        case_row_version=case.row_version,
                        synonym_approval_id=None,
                        recalculated=False,
                        status="PENDING_PEER_APPROVAL",
                        materiality_flag=True,
                        materiality_reasons=all_reasons,
                        approval_id=appr.approval_id,
                    )
                    return dto, 202, case.row_version, outbox_batch

                if recalc_periods is not None:
                    container.cases.save_period_financials(tenant.tenant_id, case_id, recalc_periods, tx=tx)
                    case_after = container.cases.get_case(tenant.tenant_id, case_id, tx=tx)
                    new_ver = case_after.row_version if case_after is not None else case.row_version + 1
                else:
                    new_ver = container.cases.bump_case_row_version(tenant.tenant_id, case_id, tx=tx)

                if mapping_recs:
                    container.analyst.save_row_mappings(tenant.tenant_id, mapping_recs, tx=tx)

                syn_approval_id: str | None = None
                if payload.propose_synonym and affected_fields:
                    draft_id = container.cases.insert_canonical_field_draft(
                        tenant.tenant_id,
                        base_field_id=affected_fields[0],
                        proposed_synonym=str(syn_lbl or affected_fields[0]),
                        rationale=payload.rationale,
                        actor_id=actor.sub,
                        tx=tx,
                    )
                    syn_req = container.analyst.create_approval_request(
                        tenant.tenant_id,
                        case_id=case_id,
                        portfolio_id=case.portfolio_id,
                        request_type="SYNONYM_PROMOTE",
                        required_checker_role="CREDIT_RISK_OFFICER",
                        target_entity_type="CANONICAL_SYNONYM",
                        target_entity_id=draft_id,
                        diff_summary={
                            "canonical_field_draft_id": draft_id,
                            "field_id": affected_fields[0],
                            "proposed_synonym": syn_lbl,
                            "rationale": payload.rationale,
                        },
                        maker_actor_id=actor.sub,
                        maker_role=who_role,
                        tx=tx,
                    )
                    syn_approval_id = syn_req.approval_id
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.requested",
                            subject_id=case_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": syn_req.approval_id, "request_type": "SYNONYM_PROMOTE"},
                            tx=tx,
                        )
                    )

                entity_t = "ROW_EXCLUSION" if payload.action == "EXCLUDE" and not affected_fields else "ROW_REMAP"
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type=entity_t,
                    entity_id=case_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value=json.dumps({c["field_id"]: c["old_value"] for c in proposed_changes}) if proposed_changes else None,
                    new_value=json.dumps({"action": payload.action, "fields": affected_fields, "rows": resolved_row_ids}),
                    why_rationale=payload.rationale,
                    where_provenance={"period_label": payload.period_label, "table_row_ids": resolved_row_ids},
                    tx=tx,
                )
                if proposed_changes:
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.override.applied",
                            subject_id=case_id,
                            correlation_id=request.state.correlation_id,
                            data={"source_action": "ROW_REMAP", "period_label": payload.period_label, "affected_fields": affected_fields},
                            tx=tx,
                        )
                    )
                dto = RowRemapResponse(
                    case_id=case_id,
                    period_label=payload.period_label,
                    action=payload.action,
                    affected_fields=affected_fields,
                    case_row_version=new_ver,
                    synonym_approval_id=syn_approval_id,
                    recalculated=bool(recalc_periods is not None),
                    status="APPLIED",
                    materiality_flag=False,
                )
                return dto, 200, new_ver, outbox_batch

            out, http_code, new_ver, outbox_batch = container.analyst.run_in_uow(tenant.tenant_id, _uow_remap)
            _dispatch_outbox_after_commit(container, tenant, outbox_batch)

            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=http_code,
                body=out.model_dump(),
            )
            response.status_code = http_code
            response.headers["ETag"] = f'"{new_ver}"'
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    # =========================================================================
    # GROUP 5B: CONFLICT CARDS
    # =========================================================================

    @app.get(
        "/fdi-core/v1/cases/{case_id}/conflicts",
        response_model=ConflictCardListResponse,
        tags=["Analyst Trust"],
        openapi_extra={"x-fdi-permission": "spread:read"},
    )
    def list_case_conflicts(
        case_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> ConflictCardListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="spread:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        cards = [_to_conflict_dto(c) for c in container.analyst.list_conflict_cards(tenant.tenant_id, case_id)]
        page, next_cur = paginate_items(cards, limit=limit, cursor=cursor)
        return ConflictCardListResponse(case_id=case_id, conflicts=page, next_cursor=next_cur)

    @app.post(
        "/fdi-core/v1/cases/{case_id}/conflicts/{conflict_id}/resolve",
        response_model=ConflictCardResponse,
        tags=["Analyst Trust"],
        openapi_extra={"x-fdi-permission": "conflict:resolve"},
    )
    def resolve_case_conflict(
        case_id: str,
        conflict_id: str,
        payload: ConflictResolveRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        if_match: str | None = Header(default=None, alias="If-Match"),
    ) -> ConflictCardResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="conflict:resolve",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/conflicts/{conflict_id}/resolve"
        req_hash = _canonical_hash({"conflict_id": conflict_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            _set_replay_etag(response, cached_body)
            return ConflictCardResponse(**cached_body)

        try:
            _assert_case_mutable(case)
            card = container.analyst.get_conflict_card(tenant.tenant_id, conflict_id)
            if card is None or card.case_id != case_id:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Conflict card not found.")
            require_if_match_version(if_match, card.row_version)
            if card.status != "OPEN":
                raise FdiProblemError(status=409, error_code="CONFLICT_ALREADY_RESOLVED", title="Conflict", detail="Conflict card has already been resolved.")
            if payload.chosen_candidate_idx >= len(card.candidates):
                raise FdiProblemError(status=422, error_code="INVALID_CANDIDATE_INDEX", title="Validation Error", detail="chosen_candidate_idx is out of range.")

            chosen = card.candidates[payload.chosen_candidate_idx]
            new_val = str(chosen["value"])
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            target_p = next((p for p in periods if p.period_label == card.period_label), None)
            old_val = target_p.extracted_fields.get(card.field_id) if target_p is not None else None
            protected_t1 = _tier1_protected_fields(target_p) if target_p is not None else set()
            mat_pct, bcr_fields, _mat_src, fail_closed = resolve_active_materiality_policy(container, tenant.tenant_id)
            is_material, reasons = evaluate_override_materiality(
                field_id=card.field_id,
                old_value=old_val,
                new_value=new_val,
                failed_tier1_affected_fields=protected_t1,
                threshold_pct=mat_pct,
                bcr_sensitive_fields=bcr_fields,
                fail_closed=fail_closed,
            )
            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST",))

            recalc_periods: list[PeriodFinancialState] | None = None
            if not is_material and target_p is not None:
                target_p.extracted_fields[card.field_id] = new_val
                target_p.field_provenance[card.field_id] = _updated_provenance(
                    target_p,
                    card.field_id,
                    status="OVERRIDDEN",
                    field_type="MANUAL",
                    provenance_type="SPECIALIST_OVERRIDE",
                    is_override_locked=True,
                    override_lock_tier="SPECIALIST",
                    pending_approval_id=None,
                    conflict_state="RESOLVED",
                )
                recalc_periods = _compute_recalculated_periods(container, periods)

            def _uow_resolve(tx: Any) -> tuple[ConflictCardResponse, int, int, list[OutboxEventRecord]]:
                outbox_batch: list[OutboxEventRecord] = []
                _assert_no_duplicate_pending_cell(container, tenant.tenant_id, case_id, card.period_label, [card.field_id], tx=tx)
                if is_material:
                    appr = container.analyst.create_approval_request(
                        tenant.tenant_id,
                        case_id=case_id,
                        portfolio_id=case.portfolio_id,
                        request_type="MATERIAL_OVERRIDE",
                        required_checker_role="FINANCIAL_SPECIALIST",
                        target_entity_type="CONFLICT_CARD",
                        target_entity_id=conflict_id,
                        diff_summary={
                            "source_action": "CONFLICT_RESOLUTION",
                            "conflict_id": conflict_id,
                            "chosen_candidate_idx": payload.chosen_candidate_idx,
                            "period_label": card.period_label,
                            "field_id": card.field_id,
                            "old_value": old_val,
                            "new_value": new_val,
                            "why_rationale": payload.rationale,
                            "materiality_reasons": reasons,
                        },
                        maker_actor_id=actor.sub,
                        maker_role=who_role,
                        bundle_override_actors=(actor.sub,),
                        tx=tx,
                    )
                    container.cases.set_field_pending_approval(
                        tenant.tenant_id, case_id, card.period_label, card.field_id, appr.approval_id, tx=tx
                    )
                    container.analyst.append_audit_entry(
                        tenant.tenant_id,
                        case_id=case_id,
                        entity_type="CONFLICT_RESOLUTION",
                        entity_id=conflict_id,
                        who_actor_id=actor.sub,
                        who_role=who_role,
                        old_value=old_val,
                        new_value=new_val,
                        why_rationale=payload.rationale,
                        where_provenance={
                            "period_label": card.period_label,
                            "field_id": card.field_id,
                            "chosen_candidate_idx": payload.chosen_candidate_idx,
                            "status": "PENDING_PEER_APPROVAL",
                            "reasons": reasons,
                        },
                        materiality_flag=True,
                        tx=tx,
                    )
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.requested",
                            subject_id=case_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": appr.approval_id, "request_type": "MATERIAL_OVERRIDE", "conflict_id": conflict_id},
                            tx=tx,
                        )
                    )
                    dto = _to_conflict_dto(card).model_copy(
                        update={"materiality_flag": True, "materiality_reasons": reasons, "approval_id": appr.approval_id}
                    )
                    return dto, 202, card.row_version, outbox_batch

                resolved = container.analyst.resolve_conflict_card(
                    tenant.tenant_id,
                    conflict_id,
                    chosen_candidate_idx=payload.chosen_candidate_idx,
                    rationale=payload.rationale,
                    actor_id=actor.sub,
                    expected_row_version=card.row_version,
                    tx=tx,
                )
                if recalc_periods is not None:
                    container.cases.save_period_financials(tenant.tenant_id, case_id, recalc_periods, tx=tx)
                else:
                    container.cases.bump_case_row_version(tenant.tenant_id, case_id, tx=tx)
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="CONFLICT_RESOLUTION",
                    entity_id=conflict_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value=old_val,
                    new_value=new_val,
                    why_rationale=payload.rationale,
                    where_provenance={"period_label": resolved.period_label, "field_id": resolved.field_id, "chosen_candidate_idx": payload.chosen_candidate_idx},
                    tx=tx,
                )
                outbox_batch.append(
                    _queue_outbox_event_in_tx(
                        container,
                        tenant,
                        event_type="fdi.override.applied",
                        subject_id=case_id,
                        correlation_id=request.state.correlation_id,
                        data={"source_action": "CONFLICT_RESOLUTION", "conflict_id": conflict_id, "field_id": resolved.field_id},
                        tx=tx,
                    )
                )
                return _to_conflict_dto(resolved), 200, resolved.row_version, outbox_batch

            out, http_code, etag_ver, outbox_batch = container.analyst.run_in_uow(tenant.tenant_id, _uow_resolve)
            _dispatch_outbox_after_commit(container, tenant, outbox_batch)

            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=http_code,
                body=out.model_dump(),
            )
            response.status_code = http_code
            response.headers["ETag"] = f'"{etag_ver}"'
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    # =========================================================================
    # GROUP 5C: READ-ONLY MATERIALITY POLICY, 5-W OVERRIDES, TIER-1 WAIVERS & AUDIT TRAIL
    # (H4/A1: standalone PUT /admin/materiality-policy removed; Sprint 5 Policy Overlay DMN owns config)
    # =========================================================================

    @app.get(
        "/fdi-core/v1/admin/materiality-policy",
        response_model=MaterialityPolicyConfig,
        tags=["Governance"],
        openapi_extra={"x-fdi-permission": "materiality:read"},
    )
    def get_materiality_policy(request: Request) -> MaterialityPolicyConfig:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="materiality:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        mat_pct, bcr_fields, mat_src, _fc = resolve_active_materiality_policy(container, tenant.tenant_id)
        return MaterialityPolicyConfig(
            materiality_threshold_pct=mat_pct,
            require_peer_for_tier1_fields=True,
            require_peer_for_bcr_inputs=True,
            source=mat_src,
            bcr_sensitive_fields=sorted(bcr_fields),
        )

    @app.post(
        "/fdi-core/v1/cases/{case_id}/overrides",
        response_model=OverrideResponse,
        tags=["Analyst Trust"],
        openapi_extra={"x-fdi-permission": "override:submit"},
    )
    def submit_case_override(
        case_id: str,
        payload: OverrideCreateRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        if_match: str | None = Header(default=None, alias="If-Match"),
    ) -> OverrideResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="override:submit",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/overrides"
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            _set_replay_etag(response, cached_body)
            return OverrideResponse(**cached_body)

        try:
            _assert_case_mutable(case)
            require_if_match_version(if_match, case.row_version)
            _parse_decimal(payload.new_value, field_label="new_value")
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            target_p = next((p for p in periods if p.period_label == payload.period_label), None)
            if target_p is None:
                raise FdiProblemError(status=404, error_code="PERIOD_NOT_FOUND", title="Not Found", detail=f"Period '{payload.period_label}' not found.")

            old_val = target_p.extracted_fields.get(payload.field_id)
            protected_t1 = _tier1_protected_fields(target_p)
            mat_pct, bcr_fields, _mat_src, fail_closed = resolve_active_materiality_policy(container, tenant.tenant_id)
            is_material, reasons = evaluate_override_materiality(
                field_id=payload.field_id,
                old_value=old_val,
                new_value=payload.new_value,
                failed_tier1_affected_fields=protected_t1,
                threshold_pct=mat_pct,
                bcr_sensitive_fields=bcr_fields,
                fail_closed=fail_closed,
            )
            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST",))

            recalc_periods: list[PeriodFinancialState] | None = None
            if not is_material:
                target_p.extracted_fields[payload.field_id] = payload.new_value
                target_p.field_provenance[payload.field_id] = _updated_provenance(
                    target_p,
                    payload.field_id,
                    status="OVERRIDDEN",
                    field_type="MANUAL",
                    provenance_type="SPECIALIST_OVERRIDE",
                    is_override_locked=True,
                    override_lock_tier="SPECIALIST",
                    pending_approval_id=None,
                )
                recalc_periods = _compute_recalculated_periods(container, periods)

            def _uow_override(tx: Any) -> tuple[OverrideResponse, int, int, list[OutboxEventRecord]]:
                outbox_batch: list[OutboxEventRecord] = []
                _assert_no_duplicate_pending_cell(container, tenant.tenant_id, case_id, payload.period_label, [payload.field_id], tx=tx)
                existing_meta = target_p.field_provenance.get(payload.field_id)
                real_fs_id = existing_meta.financial_state_id if existing_meta else None

                approval_id: str | None = None
                status_out: Literal["APPLIED", "PENDING_PEER_APPROVAL"]
                lock_tier: Literal["SPECIALIST", "PEER_DUAL_CONTROL"]

                if is_material:
                    appr = container.analyst.create_approval_request(
                        tenant.tenant_id,
                        case_id=case_id,
                        portfolio_id=case.portfolio_id,
                        request_type="MATERIAL_OVERRIDE",
                        required_checker_role="FINANCIAL_SPECIALIST",
                        target_entity_type="FINANCIAL_STATE",
                        target_entity_id=real_fs_id or f"{case_id}:{payload.period_label}:{payload.field_id}",
                        diff_summary={
                            "period_label": payload.period_label,
                            "field_id": payload.field_id,
                            "old_value": old_val,
                            "new_value": payload.new_value,
                            "why_rationale": payload.why_rationale,
                            "materiality_reasons": reasons,
                            "where_provenance": payload.where_provenance,
                        },
                        maker_actor_id=actor.sub,
                        maker_role=who_role,
                        bundle_override_actors=(actor.sub,),
                        tx=tx,
                    )
                    approval_id = appr.approval_id
                    container.cases.set_field_pending_approval(
                        tenant.tenant_id, case_id, payload.period_label, payload.field_id, approval_id, tx=tx
                    )
                    status_out = "PENDING_PEER_APPROVAL"
                    lock_tier = "PEER_DUAL_CONTROL"
                    new_case_ver = case.row_version
                    http_code = 202
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.requested",
                            subject_id=case_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": approval_id, "request_type": "MATERIAL_OVERRIDE", "field_id": payload.field_id},
                            tx=tx,
                        )
                    )
                else:
                    assert recalc_periods is not None
                    container.cases.save_period_financials(tenant.tenant_id, case_id, recalc_periods, tx=tx)
                    case_after = container.cases.get_case(tenant.tenant_id, case_id, tx=tx)
                    new_case_ver = case_after.row_version if case_after is not None else case.row_version + 1
                    status_out = "APPLIED"
                    lock_tier = "SPECIALIST"
                    http_code = 200
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.override.applied",
                            subject_id=case_id,
                            correlation_id=request.state.correlation_id,
                            data={"period_label": payload.period_label, "field_id": payload.field_id, "new_value": payload.new_value},
                            tx=tx,
                        )
                    )

                audit = container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="FIELD_OVERRIDE",
                    entity_id=approval_id or real_fs_id or case_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value=old_val,
                    new_value=payload.new_value,
                    why_rationale=payload.why_rationale,
                    where_provenance={"period_label": payload.period_label, "field_id": payload.field_id, "reasons": reasons, **payload.where_provenance},
                    materiality_flag=is_material,
                    tx=tx,
                )
                dto = OverrideResponse(
                    case_id=case_id,
                    period_label=payload.period_label,
                    field_id=payload.field_id,
                    old_value=old_val,
                    new_value=payload.new_value,
                    status=status_out,
                    materiality_flag=is_material,
                    materiality_reasons=reasons,
                    override_lock_tier=lock_tier,
                    approval_id=approval_id,
                    audit_chain_seq=audit.chain_seq,
                    audit_entry_hash=audit.entry_hash,
                    case_row_version=new_case_ver,
                )
                return dto, http_code, new_case_ver, outbox_batch

            out, http_code, new_case_ver, outbox_batch = container.analyst.run_in_uow(tenant.tenant_id, _uow_override)
            _dispatch_outbox_after_commit(container, tenant, outbox_batch)

            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=http_code,
                body=out.model_dump(),
            )
            response.status_code = http_code
            response.headers["ETag"] = f'"{new_case_ver}"'
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.post(
        "/fdi-core/v1/cases/{case_id}/exceptions/{check_id}/waive",
        response_model=Tier1WaiverResponse,
        status_code=202,
        tags=["Analyst Trust"],
        openapi_extra={"x-fdi-permission": "override:submit"},
    )
    def submit_tier1_waiver(
        case_id: str,
        check_id: str,
        payload: Tier1WaiverRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        if_match: str | None = Header(default=None, alias="If-Match"),
    ) -> Tier1WaiverResponse:
        # Balanced H7 Option B: Maker waiver submission runs on normal session; Peer Checker uses MFA on /decide
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="override:submit",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        if not _TIER1_CHECK_RE.fullmatch(check_id):
            raise FdiProblemError(
                status=422,
                error_code="INVALID_TIER1_CHECK_ID",
                title="Validation Error",
                detail=f"Check '{check_id}' is not a waivable Tier-1 blocker check.",
            )
        if payload.check_id is not None and payload.check_id != check_id:
            raise FdiProblemError(
                status=422,
                error_code="CHECK_ID_MISMATCH",
                title="Validation Error",
                detail="Body check_id must match path check_id.",
            )

        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/exceptions/{check_id}/waive"
        req_hash = _canonical_hash({"case_id": case_id, "check_id": check_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return Tier1WaiverResponse(**cached_body)

        try:
            _assert_case_mutable(case)
            require_if_match_version(if_match, case.row_version)
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            target_p = next((p for p in periods if p.period_label == payload.period_label), None)
            if target_p is None:
                raise FdiProblemError(status=404, error_code="PERIOD_NOT_FOUND", title="Not Found", detail=f"Period '{payload.period_label}' not found.")
            checks_list = _period_checks(target_p)
            target_chk = next((c for c in checks_list if c.get("check_id") == check_id), None)
            if target_chk is None or target_chk.get("status") != "FAILED":
                raise FdiProblemError(status=409, error_code="CHECK_NOT_FAILED", title="Conflict", detail=f"Tier-1 check {check_id} is not currently FAILED.")

            waiver_residual = target_chk.get("residual")
            waiver_inputs = _snapshot_check_inputs(target_p, target_chk)
            target_chk["status"] = "PENDING_WAIVER"
            target_chk["waiver_document_id"] = payload.waiver_document_id
            target_chk["waiver_rationale"] = payload.why_rationale
            target_chk["waived_residual"] = waiver_residual
            target_chk["waived_input_values"] = waiver_inputs
            target_p.validation_report["checks"] = checks_list
            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST",))

            def _uow_waive(tx: Any) -> tuple[Tier1WaiverResponse, list[OutboxEventRecord]]:
                vr_id = container.cases.find_validation_result_id(
                    tenant.tenant_id, case_id, payload.period_label, check_id, tx=tx
                )
                container.cases.save_period_financials(tenant.tenant_id, case_id, periods, tx=tx)
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=case_id,
                    portfolio_id=case.portfolio_id,
                    request_type="TIER1_WAIVER",
                    required_checker_role="FINANCIAL_SPECIALIST",
                    target_entity_type="VALIDATION_CHECK",
                    target_entity_id=vr_id or f"{case_id}:{payload.period_label}:{check_id}",
                    diff_summary={
                        "period_label": payload.period_label,
                        "check_id": check_id,
                        "expected_residual": str(waiver_residual),
                        "expected_input_values": waiver_inputs,
                        "why_rationale": payload.why_rationale,
                        "waiver_document_id": payload.waiver_document_id,
                        "where_provenance": payload.where_provenance,
                    },
                    maker_actor_id=actor.sub,
                    maker_role=who_role,
                    bundle_override_actors=(actor.sub,),
                    tx=tx,
                )
                audit = container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="TIER1_WAIVER_REQUEST",
                    entity_id=appr.approval_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value="FAILED",
                    new_value="PENDING_WAIVER",
                    why_rationale=payload.why_rationale,
                    where_provenance={"period_label": payload.period_label, "check_id": check_id, **payload.where_provenance},
                    materiality_flag=True,
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.approval.requested",
                    subject_id=case_id,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": appr.approval_id, "request_type": "TIER1_WAIVER", "check_id": check_id},
                    tx=tx,
                )
                dto = Tier1WaiverResponse(
                    case_id=case_id,
                    period_label=payload.period_label,
                    check_id=check_id,
                    status="PENDING_WAIVER",
                    approval_id=appr.approval_id,
                    audit_chain_seq=audit.chain_seq,
                    audit_entry_hash=audit.entry_hash,
                )
                return dto, [ev]

            out, outbox_batch = container.analyst.run_in_uow(tenant.tenant_id, _uow_waive)
            _dispatch_outbox_after_commit(container, tenant, outbox_batch)

            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=202,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.get(
        "/fdi-core/v1/cases/{case_id}/audit-trail",
        response_model=AuditLogListResponse,
        tags=["Analyst Trust"],
        openapi_extra={"x-fdi-permission": "audit:read"},
    )
    def list_case_audit_trail(
        case_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> AuditLogListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="audit:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        entries = [_to_audit_dto(e) for e in container.analyst.list_audit_entries(tenant.tenant_id, case_id=case_id)]
        valid, _cnt, head_hash = container.analyst.verify_audit_chain(tenant.tenant_id)
        page, next_cur = paginate_items(entries, limit=limit, cursor=cursor)
        return AuditLogListResponse(entries=page, chain_valid=valid, chain_head_hash=head_hash, next_cursor=next_cur)

    # =========================================================================
    # GROUP 8: UNIFIED 4-EYES APPROVAL INBOX (PEER-FS & CRO)
    # =========================================================================

    @app.get(
        "/fdi-core/v1/approvals/pending",
        response_model=ApprovalListResponse,
        tags=["Approvals"],
        openapi_extra={"x-fdi-permission": "approval:read"},
    )
    def list_pending_approvals(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> ApprovalListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="approval:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        role_filter: str | None = None
        portfolios_filter: frozenset[str] | None = None
        if "FINANCIAL_SPECIALIST" in actor.roles and "AUDITOR" not in actor.roles:
            role_filter = "FINANCIAL_SPECIALIST"
            portfolios_filter = actor.allowed_portfolios
        elif "CREDIT_RISK_OFFICER" in actor.roles and "AUDITOR" not in actor.roles:
            role_filter = "CREDIT_RISK_OFFICER"
        items = [
            _to_approval_dto(a)
            for a in container.analyst.list_approvals(
                tenant.tenant_id,
                status="PENDING",
                required_checker_role=role_filter,
                allowed_portfolios=portfolios_filter,
            )
        ]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return ApprovalListResponse(approvals=page, next_cursor=next_cur)

    @app.get(
        "/fdi-core/v1/approvals/{approval_id}",
        response_model=ApprovalRequestResponse,
        tags=["Approvals"],
        openapi_extra={"x-fdi-permission": "approval:read"},
    )
    def get_approval_detail(approval_id: str, request: Request) -> ApprovalRequestResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        appr = container.analyst.get_approval(tenant.tenant_id, approval_id)
        if appr is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        _authorize(
            container,
            plane="tenant",
            action="approval:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=appr.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        return _to_approval_dto(appr)

    @app.post(
        "/fdi-core/v1/approvals/{approval_id}/decide",
        response_model=ApprovalRequestResponse,
        tags=["Approvals"],
        openapi_extra={"x-fdi-permission": "approval:decide"},
    )
    def decide_approval_request(
        approval_id: str,
        payload: ApprovalDecisionRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> ApprovalRequestResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _require_active_user(container, tenant, actor)

        appr = container.analyst.get_approval(tenant.tenant_id, approval_id)
        if appr is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        _authorize(
            container,
            plane="tenant",
            action="approval:decide",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=appr.portfolio_id,
            request_type=appr.request_type,
            maker_actor_id=appr.maker_actor_id,
            bundle_override_actors=appr.bundle_override_actors,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/approvals/{approval_id}/decide"
        req_hash = _canonical_hash({"approval_id": approval_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return ApprovalRequestResponse(**cached_body)

        try:
            checker_role = _actor_role_for(actor, (appr.required_checker_role, "FINANCIAL_SPECIALIST", "CREDIT_RISK_OFFICER"))

            # Pre-load case state & check H1/R1 staleness BEFORE DB mutation (DMN calc runs outside tx — H3)
            diff = appr.diff_summary
            stale_info: dict[str, Any] | None = None
            recalc_periods: list[PeriodFinancialState] | None = None
            case_obj = container.cases.get_case(tenant.tenant_id, appr.case_id) if appr.case_id else None
            periods = container.cases.get_case_financials(tenant.tenant_id, appr.case_id) if appr.case_id else []
            target_p = next((p for p in periods if p.period_label == diff.get("period_label")), None)

            if payload.decision == "APPROVE" and appr.case_id is not None:
                if case_obj is None or case_obj.status == "FROZEN":
                    stale_info = {
                        "reason": "CASE_FROZEN",
                        "current_value": None,
                        "expected_old_value": diff.get("old_value"),
                        "current_case_row_version": case_obj.row_version if case_obj else 0,
                        "refresh_required": True,
                    }
                elif appr.request_type == "MATERIAL_OVERRIDE" and target_p is not None:
                    src_act = diff.get("source_action")
                    if src_act == "ROW_REMAP":
                        for chg in diff.get("field_changes") or []:
                            fid = str(chg["field_id"])
                            live_v = target_p.extracted_fields.get(fid)
                            if live_v != chg.get("old_value"):
                                stale_info = {
                                    "reason": "FIELD_CHANGED_SINCE_REQUEST",
                                    "field_id": fid,
                                    "current_value": live_v,
                                    "expected_old_value": chg.get("old_value"),
                                    "current_case_row_version": case_obj.row_version,
                                    "refresh_required": True,
                                }
                                break
                        if stale_info is None:
                            for chg in diff.get("field_changes") or []:
                                fid = str(chg["field_id"])
                                target_p.extracted_fields[fid] = str(chg["new_value"])
                                target_p.field_provenance[fid] = _updated_provenance(
                                    target_p,
                                    fid,
                                    status="OVERRIDDEN",
                                    field_type="MANUAL",
                                    provenance_type="SPECIALIST_OVERRIDE",
                                    is_override_locked=True,
                                    override_lock_tier="PEER_DUAL_CONTROL",
                                    pending_approval_id=None,
                                )
                            recalc_periods = _compute_recalculated_periods(container, periods)
                    elif src_act == "CONFLICT_RESOLUTION":
                        cid_str = str(diff["conflict_id"])
                        c_card = container.analyst.get_conflict_card(tenant.tenant_id, cid_str)
                        fid = str(diff["field_id"])
                        live_v = target_p.extracted_fields.get(fid)
                        if c_card is None or c_card.status != "OPEN" or live_v != diff.get("old_value"):
                            stale_info = {
                                "reason": "CONFLICT_OR_FIELD_CHANGED_SINCE_REQUEST",
                                "field_id": fid,
                                "current_value": live_v,
                                "expected_old_value": diff.get("old_value"),
                                "current_case_row_version": case_obj.row_version,
                                "refresh_required": True,
                            }
                        else:
                            target_p.extracted_fields[fid] = str(diff["new_value"])
                            target_p.field_provenance[fid] = _updated_provenance(
                                target_p,
                                fid,
                                status="OVERRIDDEN",
                                field_type="MANUAL",
                                provenance_type="SPECIALIST_OVERRIDE",
                                is_override_locked=True,
                                override_lock_tier="PEER_DUAL_CONTROL",
                                pending_approval_id=None,
                                conflict_state="RESOLVED",
                            )
                            recalc_periods = _compute_recalculated_periods(container, periods)
                    else:
                        fid = str(diff["field_id"])
                        live_v = target_p.extracted_fields.get(fid)
                        if live_v != diff.get("old_value"):
                            stale_info = {
                                "reason": "FIELD_CHANGED_SINCE_REQUEST",
                                "field_id": fid,
                                "current_value": live_v,
                                "expected_old_value": diff.get("old_value"),
                                "current_case_row_version": case_obj.row_version,
                                "refresh_required": True,
                            }
                        else:
                            target_p.extracted_fields[fid] = str(diff["new_value"])
                            target_p.field_provenance[fid] = _updated_provenance(
                                target_p,
                                fid,
                                status="OVERRIDDEN",
                                field_type="MANUAL",
                                provenance_type="SPECIALIST_OVERRIDE",
                                is_override_locked=True,
                                override_lock_tier="PEER_DUAL_CONTROL",
                                pending_approval_id=None,
                            )
                            recalc_periods = _compute_recalculated_periods(container, periods)
                elif appr.request_type == "TIER1_WAIVER" and target_p is not None:
                    checks_list = _period_checks(target_p)
                    chk = next((c for c in checks_list if c.get("check_id") == diff.get("check_id")), None)
                    exp_res = diff.get("expected_residual")
                    exp_inputs = diff.get("expected_input_values")
                    cur_inputs = _snapshot_check_inputs(target_p, chk) if chk is not None else {}
                    if (
                        chk is None
                        or chk.get("status") not in {"FAILED", "PENDING_WAIVER"}
                        or (exp_res is not None and str(chk.get("residual")) != str(exp_res))
                        or (exp_inputs is not None and cur_inputs != exp_inputs)
                    ):
                        stale_info = {
                            "reason": "WAIVER_CHECK_CHANGED_SINCE_REQUEST",
                            "check_id": diff.get("check_id"),
                            "current_value": str(chk.get("residual")) if chk is not None else None,
                            "expected_old_value": exp_res,
                            "current_case_row_version": case_obj.row_version,
                            "refresh_required": True,
                        }
                    else:
                        chk["status"] = "WAIVED"
                        chk["waived_by_actor_id"] = actor.sub
                        chk["waiver_rationale"] = payload.rationale
                        chk["waiver_document_id"] = diff.get("waiver_document_id")
                        chk["waived_at"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                        chk["waived_residual"] = chk.get("residual")
                        chk["waived_input_values"] = cur_inputs
                        target_p.validation_report["checks"] = checks_list

            # H1/R1: On staleness, atomically EXPIRE approval & clear pending_approval_id so freeze is never wedged!
            if stale_info is not None:
                def _uow_expire(tx: Any) -> list[OutboxEventRecord]:
                    container.analyst.expire_approval(
                        tenant.tenant_id,
                        approval_id,
                        rationale=f"Auto-expired on stale decide: {stale_info['reason']}",
                        tx=tx,
                    )
                    if appr.case_id is not None and diff.get("period_label"):
                        plabel = str(diff["period_label"])
                        fids_to_clear: list[str] = []
                        if diff.get("field_id"):
                            fids_to_clear.append(str(diff["field_id"]))
                        for chg in diff.get("field_changes") or []:
                            if chg.get("field_id"):
                                fids_to_clear.append(str(chg["field_id"]))
                        for fid in fids_to_clear:
                            container.cases.set_field_pending_approval(tenant.tenant_id, appr.case_id, plabel, fid, None, tx=tx)
                        if appr.request_type == "TIER1_WAIVER" and target_p is not None:
                            for chk in _period_checks(target_p):
                                if chk.get("check_id") == diff.get("check_id") and chk.get("status") == "PENDING_WAIVER":
                                    chk["status"] = "FAILED"
                            container.cases.save_period_financials(tenant.tenant_id, appr.case_id, periods, tx=tx)
                    container.analyst.append_audit_entry(
                        tenant.tenant_id,
                        case_id=appr.case_id,
                        entity_type="APPROVAL_EXPIRED_STALE",
                        entity_id=approval_id,
                        who_actor_id=actor.sub,
                        who_role=checker_role,
                        old_value=str(stale_info.get("expected_old_value")),
                        new_value=str(stale_info.get("current_value")),
                        why_rationale="Approval request auto-expired because underlying case data changed since submission.",
                        where_provenance=dict(stale_info),
                        materiality_flag=True,
                        tx=tx,
                    )
                    return [
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.decided",
                            subject_id=appr.case_id or approval_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": approval_id, "status": "EXPIRED", "reason": stale_info["reason"]},
                            tx=tx,
                        )
                    ]

                exp_events = container.analyst.run_in_uow(tenant.tenant_id, _uow_expire)
                _dispatch_outbox_after_commit(container, tenant, exp_events)
                raise FdiProblemError(
                    status=409,
                    error_code="STALE_APPROVAL",
                    title="Stale Approval Request",
                    detail="Underlying case values changed after this request was created; approval has been marked EXPIRED. Refresh the case and re-submit if still needed.",
                    extensions=stale_info,
                )

            def _uow_decide(tx: Any) -> tuple[ApprovalRequestRecord, list[OutboxEventRecord]]:
                outbox_batch: list[OutboxEventRecord] = []
                decided = container.analyst.decide_approval(
                    tenant.tenant_id,
                    approval_id,
                    decision=payload.decision,
                    checker_actor_id=actor.sub,
                    checker_role=checker_role,
                    rationale=payload.rationale,
                    tx=tx,
                )

                if decided.status == "APPROVED" and decided.case_id is not None:
                    if decided.request_type == "MATERIAL_OVERRIDE" and target_p is not None:
                        src_act = diff.get("source_action")
                        if src_act == "ROW_REMAP":
                            assert recalc_periods is not None
                            container.cases.save_period_financials(tenant.tenant_id, decided.case_id, recalc_periods, tx=tx)
                            recs = [
                                RowMappingRecord(
                                    mapping_id="",
                                    tenant_id=tenant.tenant_id,
                                    case_id=decided.case_id,
                                    period_label=str(m["period_label"]),
                                    table_row_id=str(m["table_row_id"]),
                                    field_id=str(m["field_id"]),
                                    action=str(m["action"]),
                                    weight_pct=float(m["weight_pct"]),
                                    contributed_value=str(m["contributed_value"]),
                                    mapped_by_actor_id=str(m["mapped_by_actor_id"]),
                                )
                                for m in (diff.get("mappings") or [])
                            ]
                            if recs:
                                container.analyst.save_row_mappings(tenant.tenant_id, recs, tx=tx)
                            if diff.get("propose_synonym") and (diff.get("field_changes") or []):
                                first_fid = str(diff["field_changes"][0]["field_id"])
                                draft_id = container.cases.insert_canonical_field_draft(
                                    tenant.tenant_id,
                                    base_field_id=first_fid,
                                    proposed_synonym=str(diff.get("synonym_label") or first_fid),
                                    rationale=str(diff.get("why_rationale") or payload.rationale),
                                    actor_id=decided.maker_actor_id,
                                    tx=tx,
                                )
                                container.analyst.create_approval_request(
                                    tenant.tenant_id,
                                    case_id=decided.case_id,
                                    portfolio_id=decided.portfolio_id,
                                    request_type="SYNONYM_PROMOTE",
                                    required_checker_role="CREDIT_RISK_OFFICER",
                                    target_entity_type="CANONICAL_SYNONYM",
                                    target_entity_id=draft_id,
                                    diff_summary={
                                        "canonical_field_draft_id": draft_id,
                                        "field_id": first_fid,
                                        "proposed_synonym": diff.get("synonym_label"),
                                        "rationale": diff.get("why_rationale"),
                                    },
                                    maker_actor_id=decided.maker_actor_id,
                                    maker_role=decided.maker_role,
                                    tx=tx,
                                )
                        elif src_act == "CONFLICT_RESOLUTION":
                            container.analyst.resolve_conflict_card(
                                tenant.tenant_id,
                                str(diff["conflict_id"]),
                                chosen_candidate_idx=int(diff["chosen_candidate_idx"]),
                                rationale=str(diff.get("why_rationale") or payload.rationale),
                                actor_id=decided.maker_actor_id,
                                tx=tx,
                            )
                            assert recalc_periods is not None
                            container.cases.save_period_financials(tenant.tenant_id, decided.case_id, recalc_periods, tx=tx)
                        else:
                            assert recalc_periods is not None
                            container.cases.save_period_financials(tenant.tenant_id, decided.case_id, recalc_periods, tx=tx)
                    elif decided.request_type == "TIER1_WAIVER" and target_p is not None:
                        container.cases.save_period_financials(tenant.tenant_id, decided.case_id, periods, tx=tx)

                    container.analyst.append_audit_entry(
                        tenant.tenant_id,
                        case_id=decided.case_id,
                        entity_type=f"{decided.request_type}_APPROVED",
                        entity_id=decided.approval_id,
                        who_actor_id=decided.maker_actor_id,
                        who_role=decided.maker_role,
                        old_value=str(diff.get("old_value")) if diff.get("old_value") is not None else None,
                        new_value=str(diff.get("new_value") or "WAIVED"),
                        why_rationale=payload.rationale,
                        where_provenance={"approval_id": decided.approval_id, "request_type": decided.request_type},
                        materiality_flag=True,
                        dual_control_approver_actor_id=actor.sub,
                        tx=tx,
                    )
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.decided",
                            subject_id=decided.case_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": decided.approval_id, "decision": "APPROVED", "checker": actor.sub},
                            tx=tx,
                        )
                    )
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.override.applied" if decided.request_type == "MATERIAL_OVERRIDE" else "fdi.waiver.decided",
                            subject_id=decided.case_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": decided.approval_id, "request_type": decided.request_type, "decision": "APPROVED", "checker": actor.sub},
                            tx=tx,
                        )
                    )
                elif decided.status == "APPROVED" and decided.request_type in {
                    "DMN_NEUTRAL_EDIT",
                    "POLICY_PACK_PROMOTE",
                    "PROMPT_PROMOTE",
                    "SYNONYM_PROMOTE",
                    "CONFIG_CHANGE",
                    "EXIT_EXPORT",
                }:
                    # S5-7 / Q3 / Item 5: Unified CRO 4-eyes governance activations inside the same ACID UoW!
                    assert container.governance is not None
                    activated_info: dict[str, Any] = {"request_type": decided.request_type, "target_entity_id": decided.target_entity_id}
                    if decided.request_type == "DMN_NEUTRAL_EDIT":
                        act_dmn = container.governance.activate_dmn_model(
                            tenant.tenant_id, decided.target_entity_id, approved_by_actor_id=actor.sub, tx=tx
                        )
                        activated_info["activated_version"] = act_dmn.version
                    elif decided.request_type == "POLICY_PACK_PROMOTE":
                        if decided.target_entity_type == "DMN_MODEL":
                            act_dmn = container.governance.activate_dmn_model(
                                tenant.tenant_id, decided.target_entity_id, approved_by_actor_id=actor.sub, tx=tx
                            )
                            activated_info["activated_version"] = act_dmn.version
                        else:
                            act_pp = container.governance.activate_policy_pack(
                                tenant.tenant_id, decided.target_entity_id, approved_by_actor_id=actor.sub, tx=tx
                            )
                            activated_info["activated_version"] = act_pp.version
                    elif decided.request_type == "PROMPT_PROMOTE":
                        act_pr = container.governance.activate_prompt(
                            tenant.tenant_id, decided.target_entity_id, approved_by_actor_id=actor.sub, tx=tx
                        )
                        activated_info["activated_version"] = act_pr.version
                    elif decided.request_type == "SYNONYM_PROMOTE":
                        act_syn = container.governance.activate_canonical_field_draft(
                            tenant.tenant_id, decided.target_entity_id, approved_by_actor_id=actor.sub, tx=tx
                        )
                        activated_info["field_id"] = act_syn.get("field_id")
                    elif decided.request_type == "CONFIG_CHANGE":
                        cfg_type = str(diff.get("target_entity_type") or decided.target_entity_type)
                        cfg_act = str(diff.get("action") or "UPSERT")
                        cfg_pay = dict(diff.get("payload") or {})
                        if cfg_type == "STORAGE_CONFIG" and cfg_pay:
                            container.tenants.save_storage_config(tenant.tenant_id, cfg_pay)
                        elif cfg_type == "AI_ENDPOINT" and (diff.get("role") or cfg_pay.get("role")) and cfg_pay:
                            role_key = str(diff.get("role") or cfg_pay.get("role"))
                            container.tenants.save_ai_endpoint(tenant.tenant_id, role_key, cfg_pay)
                        elif cfg_type == "WEBHOOK_SUBSCRIPTION":
                            if cfg_act in {"UPSERT", "CREATE"} and cfg_pay:
                                sub = container.analyst.create_webhook(
                                    tenant.tenant_id,
                                    target_url=str(cfg_pay["target_url"]),
                                    event_types=list(cfg_pay.get("event_types") or ["*"]),
                                    active_secret_ref=str(cfg_pay["active_secret_ref"]),
                                    subscription_id=str(cfg_pay.get("subscription_id") or diff.get("target_id") or uuid.uuid4()),
                                    tx=tx,
                                )
                                activated_info["subscription_id"] = sub.subscription_id
                            elif cfg_act == "ROTATE_SECRET" and diff.get("target_id") and cfg_pay.get("new_secret_ref"):
                                sub = container.analyst.rotate_webhook_secret(
                                    tenant.tenant_id,
                                    str(diff["target_id"]),
                                    new_secret_ref=str(cfg_pay["new_secret_ref"]),
                                    tx=tx,
                                )
                                activated_info["subscription_id"] = sub.subscription_id
                                activated_info["previous_secret_ref"] = sub.previous_secret_ref
                            elif cfg_act == "DELETE" and diff.get("target_id"):
                                container.analyst.deactivate_webhook(tenant.tenant_id, str(diff["target_id"]), tx=tx)
                        elif cfg_type == "MACHINE_CLIENT":
                            if cfg_act in {"UPSERT", "CREATE"} and cfg_pay:
                                spec = IntegrationClientSpec(
                                    realm=tenant.keycloak_realm,
                                    tenant_slug=tenant.tenant_slug,
                                    client_id=str(cfg_pay["client_id"]),
                                    signing_alg=str(cfg_pay.get("signing_alg") or "RS256"),  # type: ignore[arg-type]
                                    allowed_portfolios=tuple(cfg_pay.get("allowed_portfolios") or ()),
                                    scopes=tuple(cfg_pay.get("scopes") or ("cases:read",)),
                                    public_key_spki_b64=cfg_pay.get("public_key_spki_b64"),
                                    jwks_url=cfg_pay.get("jwks_url"),
                                )
                                mc_res = container.idp.upsert_integration_client(
                                    spec, replace_existing=bool(cfg_pay.get("replace_existing_key", False))
                                )
                                activated_info["client_id"] = mc_res.client_id
                            elif cfg_act == "DISABLE" and diff.get("target_id"):
                                container.idp.disable_integration_client(tenant.keycloak_realm, str(diff["target_id"]))
                        activated_info["config_applied"] = f"{cfg_type}:{cfg_act}"
                    elif decided.request_type == "EXIT_EXPORT":
                        exit_job = container.cases.create_job(
                            tenant.tenant_id,
                            job_type="EXIT_EXPORT",
                            case_id=None,
                            document_id=None,
                            temporal_workflow_id="pending",
                            correlation_id=request.state.correlation_id,
                            created_by=decided.maker_actor_id,
                        )
                        activated_info["exit_export_job_id"] = exit_job.job_id

                    container.analyst.append_audit_entry(
                        tenant.tenant_id,
                        case_id=decided.case_id,
                        entity_type=f"{decided.request_type}_APPROVED",
                        entity_id=decided.approval_id,
                        who_actor_id=decided.maker_actor_id,
                        who_role=decided.maker_role,
                        old_value="PENDING_APPROVAL",
                        new_value="ACTIVE",
                        why_rationale=payload.rationale,
                        where_provenance=activated_info,
                        materiality_flag=True,
                        dual_control_approver_actor_id=actor.sub,
                        tx=tx,
                    )
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.decided",
                            subject_id=decided.target_entity_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": decided.approval_id, "decision": "APPROVED", "checker": actor.sub, **activated_info},
                            tx=tx,
                        )
                    )
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.config.activated",
                            subject_id=decided.target_entity_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": decided.approval_id, "checker": actor.sub, **activated_info},
                            tx=tx,
                        )
                    )
                elif decided.status == "REJECTED" and decided.request_type in {
                    "DMN_NEUTRAL_EDIT",
                    "POLICY_PACK_PROMOTE",
                    "PROMPT_PROMOTE",
                    "SYNONYM_PROMOTE",
                    "CONFIG_CHANGE",
                    "EXIT_EXPORT",
                }:
                    assert container.governance is not None
                    if decided.request_type == "DMN_NEUTRAL_EDIT" or (
                        decided.request_type == "POLICY_PACK_PROMOTE" and decided.target_entity_type == "DMN_MODEL"
                    ):
                        container.governance.set_dmn_model_status(
                            tenant.tenant_id, decided.target_entity_id, status="DRAFT", tx=tx
                        )
                    elif decided.request_type == "POLICY_PACK_PROMOTE":
                        container.governance.update_policy_pack_dmn_and_uris(
                            tenant.tenant_id, decided.target_entity_id, status="DRAFT", tx=tx
                        )
                    elif decided.request_type == "PROMPT_PROMOTE":
                        container.governance.set_prompt_status(
                            tenant.tenant_id, decided.target_entity_id, status="DRAFT", tx=tx
                        )
                    container.analyst.append_audit_entry(
                        tenant.tenant_id,
                        case_id=decided.case_id,
                        entity_type=f"{decided.request_type}_REJECTED",
                        entity_id=decided.approval_id,
                        who_actor_id=actor.sub,
                        who_role=checker_role,
                        old_value="PENDING_APPROVAL",
                        new_value="REJECTED",
                        why_rationale=payload.rationale,
                        where_provenance={"approval_id": decided.approval_id, "request_type": decided.request_type},
                        materiality_flag=True,
                        dual_control_approver_actor_id=actor.sub,
                        tx=tx,
                    )
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.decided",
                            subject_id=decided.target_entity_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": decided.approval_id, "decision": "REJECTED", "checker": actor.sub},
                            tx=tx,
                        )
                    )
                elif decided.status == "REJECTED" and decided.case_id is not None:
                    plabel = str(diff.get("period_label") or "")
                    if plabel:
                        for fid in ([str(diff["field_id"])] if diff.get("field_id") else []) + [
                            str(c["field_id"]) for c in (diff.get("field_changes") or []) if c.get("field_id")
                        ]:
                            container.cases.set_field_pending_approval(tenant.tenant_id, decided.case_id, plabel, fid, None, tx=tx)
                    if decided.request_type == "TIER1_WAIVER" and target_p is not None:
                        for chk in _period_checks(target_p):
                            if chk.get("check_id") == diff.get("check_id") and chk.get("status") == "PENDING_WAIVER":
                                chk["status"] = "FAILED"
                        container.cases.save_period_financials(tenant.tenant_id, decided.case_id, periods, tx=tx)
                    container.analyst.append_audit_entry(
                        tenant.tenant_id,
                        case_id=decided.case_id,
                        entity_type=f"{decided.request_type}_REJECTED",
                        entity_id=decided.approval_id,
                        who_actor_id=actor.sub,
                        who_role=checker_role,
                        old_value=str(diff.get("old_value")) if diff.get("old_value") is not None else None,
                        new_value="REJECTED",
                        why_rationale=payload.rationale,
                        where_provenance={"approval_id": decided.approval_id, "request_type": decided.request_type},
                        materiality_flag=True,
                        dual_control_approver_actor_id=actor.sub,
                        tx=tx,
                    )
                    outbox_batch.append(
                        _queue_outbox_event_in_tx(
                            container,
                            tenant,
                            event_type="fdi.approval.decided",
                            subject_id=decided.case_id,
                            correlation_id=request.state.correlation_id,
                            data={"approval_id": decided.approval_id, "decision": "REJECTED", "checker": actor.sub},
                            tx=tx,
                        )
                    )
                    if decided.request_type == "TIER1_WAIVER":
                        outbox_batch.append(
                            _queue_outbox_event_in_tx(
                                container,
                                tenant,
                                event_type="fdi.waiver.decided",
                                subject_id=decided.case_id,
                                correlation_id=request.state.correlation_id,
                                data={"approval_id": decided.approval_id, "decision": "REJECTED", "checker": actor.sub},
                                tx=tx,
                            )
                        )
                return decided, outbox_batch

            decided, outbox_batch = container.analyst.run_in_uow(tenant.tenant_id, _uow_decide)
            _dispatch_outbox_after_commit(container, tenant, outbox_batch)

            # Launch ExitExportWorkflow asynchronously after commit on CRO EXIT_EXPORT approval
            if decided.status == "APPROVED" and decided.request_type == "EXIT_EXPORT" and container.governance_workflow is not None:
                exit_job_id: str | None = None
                for ev in outbox_batch:
                    ev_data = ev.cloudevent.get("data") or {}
                    if ev_data.get("exit_export_job_id"):
                        exit_job_id = str(ev_data["exit_export_job_id"])
                        break
                if exit_job_id:
                    container.governance_workflow.start_exit_export_workflow(
                        tenant_id=tenant.tenant_id,
                        tenant_slug=tenant.tenant_slug,
                        approval_id=decided.approval_id,
                        job_id=exit_job_id,
                        include_documents=bool(diff.get("include_documents", True)),
                        include_audit_chain=bool(diff.get("include_audit_chain", True)),
                        correlation_id=request.state.correlation_id,
                    )

            out = _to_approval_dto(decided)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.post(
        "/fdi-core/v1/approvals/{approval_id}/cancel",
        response_model=ApprovalRequestResponse,
        tags=["Approvals"],
        openapi_extra={"x-fdi-permission": "approval:read"},
    )
    def cancel_approval_request(
        approval_id: str,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> ApprovalRequestResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        appr = container.analyst.get_approval(tenant.tenant_id, approval_id)
        if appr is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        _authorize(
            container,
            plane="tenant",
            action="approval:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=appr.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/approvals/{approval_id}/cancel"
        req_hash = _canonical_hash({"approval_id": approval_id, "action": "cancel"})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return ApprovalRequestResponse(**cached_body)

        try:
            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST", "ADMIN"))

            def _uow_cancel(tx: Any) -> ApprovalRequestRecord:
                cancelled = container.analyst.cancel_approval(tenant.tenant_id, approval_id, maker_actor_id=actor.sub, tx=tx)
                diff = cancelled.diff_summary
                if cancelled.case_id is not None and diff.get("period_label"):
                    plabel = str(diff["period_label"])
                    for fid in ([str(diff["field_id"])] if diff.get("field_id") else []) + [
                        str(c["field_id"]) for c in (diff.get("field_changes") or []) if c.get("field_id")
                    ]:
                        container.cases.set_field_pending_approval(tenant.tenant_id, cancelled.case_id, plabel, fid, None, tx=tx)
                    if cancelled.request_type == "TIER1_WAIVER":
                        ps = container.cases.get_case_financials(tenant.tenant_id, cancelled.case_id, tx=tx)
                        tp = next((p for p in ps if p.period_label == plabel), None)
                        if tp is not None:
                            for chk in _period_checks(tp):
                                if chk.get("check_id") == diff.get("check_id") and chk.get("status") == "PENDING_WAIVER":
                                    chk["status"] = "FAILED"
                            container.cases.save_period_financials(tenant.tenant_id, cancelled.case_id, ps, tx=tx)
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=cancelled.case_id,
                    entity_type="APPROVAL_CANCELLED",
                    entity_id=cancelled.approval_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value="PENDING",
                    new_value="CANCELLED",
                    why_rationale="Maker cancelled pending approval request.",
                    where_provenance={"approval_id": cancelled.approval_id},
                    tx=tx,
                )
                return cancelled

            cancelled = container.analyst.run_in_uow(tenant.tenant_id, _uow_cancel)
            out = _to_approval_dto(cancelled)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    # =========================================================================
    # GROUP 2B & 3B: COUNTERPARTY CARRY-OVER & MISSING-DOC CHASER
    # =========================================================================

    def _get_authorized_latest_snapshot(
        tenant_id: str,
        case: Any,
        actor: ActorPrincipal,
    ) -> VerifiedSnapshotRecord | None:
        """M2: Enforce portfolio wall on carry-over source snapshot."""
        latest = container.analyst.get_latest_counterparty_snapshot(tenant_id, case.counterparty_id)
        if latest is None:
            return None
        if latest.portfolio_id != case.portfolio_id:
            return None
        if "AUDITOR" not in actor.roles and latest.portfolio_id not in actor.allowed_portfolios:
            return None
        return latest

    @app.get(
        "/fdi-core/v1/cases/{case_id}/carry-over/preview",
        response_model=CarryOverPreviewResponse,
        tags=["Carry-Over"],
        openapi_extra={"x-fdi-permission": "case:read"},
    )
    def preview_carry_over(case_id: str, request: Request) -> CarryOverPreviewResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="case:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        latest = _get_authorized_latest_snapshot(tenant.tenant_id, case, actor)
        if latest is None:
            return CarryOverPreviewResponse(case_id=case_id, counterparty_id=case.counterparty_id)
        existing_labels = {p.period_label for p in container.cases.get_case_financials(tenant.tenant_id, case_id)}
        candidates: list[CarryOverPeriodCandidate] = []
        for p in latest.payload.get("periods", []):
            plabel = str(p.get("period_label", ""))
            candidates.append(
                CarryOverPeriodCandidate(
                    period_label=plabel,
                    source_snapshot_id=latest.snapshot_id,
                    source_snapshot_version=latest.snapshot_version,
                    field_count=len(p.get("extracted_fields") or {}),
                    currency=str(p.get("currency", "EUR")),
                    already_present_in_case=plabel in existing_labels,
                )
            )
        return CarryOverPreviewResponse(
            case_id=case_id,
            counterparty_id=case.counterparty_id,
            latest_snapshot_id=latest.snapshot_id,
            available_periods=candidates,
        )

    @app.post(
        "/fdi-core/v1/cases/{case_id}/carry-over/apply",
        response_model=CarryOverApplyResponse,
        tags=["Carry-Over"],
        openapi_extra={"x-fdi-permission": "carry_over:apply"},
    )
    def apply_carry_over(
        case_id: str,
        payload: CarryOverApplyRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        if_match: str | None = Header(default=None, alias="If-Match"),
    ) -> CarryOverApplyResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="carry_over:apply",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/carry-over/apply"
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            _set_replay_etag(response, cached_body)
            return CarryOverApplyResponse(**cached_body)

        try:
            _assert_case_mutable(case)
            require_if_match_version(if_match, case.row_version)
            latest = _get_authorized_latest_snapshot(tenant.tenant_id, case, actor)
            if latest is None:
                raise FdiProblemError(status=404, error_code="NO_VERIFIED_SNAPSHOT", title="Not Found", detail="No prior Verified Snapshot exists for this counterparty in your portfolio.")

            existing_periods = {p.period_label: p for p in container.cases.get_case_financials(tenant.tenant_id, case_id)}
            snap_periods = {str(p["period_label"]): p for p in latest.payload.get("periods", [])}
            carried: list[str] = []
            fields_copied = 0

            for plabel in payload.periods:
                if plabel not in snap_periods:
                    raise FdiProblemError(status=404, error_code="SNAPSHOT_PERIOD_NOT_FOUND", title="Not Found", detail=f"Period '{plabel}' not present in latest Verified Snapshot.")
                if plabel in existing_periods and not payload.overwrite_existing:
                    continue
                sp = snap_periods[plabel]
                ext = dict(sp.get("extracted_fields") or {})
                fields_copied += len(ext)
                # B4: Explicit CARRIED_OVER / CARRIED_SNAPSHOT / carried_from_snapshot_id lineage!
                carried_prov = {
                    fid: FieldProvenanceMeta(
                        status="POPULATED",
                        field_type="CARRIED_OVER",
                        provenance_type="CARRIED_SNAPSHOT",
                        carried_from_snapshot_id=latest.snapshot_id,
                        is_override_locked=False,
                        override_lock_tier="NONE",
                    )
                    for fid in ext
                }
                existing_periods[plabel] = PeriodFinancialState(
                    period_label=plabel,
                    scenario=str(sp.get("scenario", "ACTUAL")),
                    currency=str(sp.get("currency", "EUR")),
                    scale=str(sp.get("scale", "1")),
                    extracted_fields=ext,
                    field_bboxes=dict(sp.get("field_bboxes") or {}),
                    derived_fields=dict(sp.get("derived_fields") or {}),
                    ratios=dict(sp.get("ratios") or {}),
                    validation_report=dict(sp.get("validation_report") or {"checks": list(sp.get("checks") or [])}),
                    dmn_model_name=str(sp.get("dmn_model_name") or "neutral-health-ifrs"),
                    dmn_xml_sha256=str(sp.get("dmn_xml_sha256") or latest.neutral_dmn_sha256),
                    narrative_brief=sp.get("narrative_brief"),
                    field_provenance=carried_prov,
                )
                carried.append(plabel)

            recalc_periods = _compute_recalculated_periods(container, list(existing_periods.values())) if carried else None
            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST",))

            def _uow_carry(tx: Any) -> tuple[CarryOverApplyResponse, int, list[OutboxEventRecord]]:
                if recalc_periods is not None:
                    container.cases.save_period_financials(tenant.tenant_id, case_id, recalc_periods, tx=tx)
                    case_after = container.cases.get_case(tenant.tenant_id, case_id, tx=tx)
                    new_ver = case_after.row_version if case_after is not None else case.row_version + 1
                else:
                    new_ver = container.cases.bump_case_row_version(tenant.tenant_id, case_id, tx=tx)
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="CARRY_OVER",
                    entity_id=latest.snapshot_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value=None,
                    new_value=json.dumps({"periods": carried, "fields_copied": fields_copied}),
                    why_rationale=f"Carried over verified historical periods {carried} from snapshot v{latest.snapshot_version}.",
                    where_provenance={"source_snapshot_id": latest.snapshot_id, "periods": carried},
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.case.carry_over_applied",
                    subject_id=case_id,
                    correlation_id=request.state.correlation_id,
                    data={"case_id": case_id, "source_snapshot_id": latest.snapshot_id, "periods": carried},
                    tx=tx,
                )
                dto = CarryOverApplyResponse(
                    case_id=case_id,
                    source_snapshot_id=latest.snapshot_id,
                    carried_periods=carried,
                    fields_copied=fields_copied,
                    case_row_version=new_ver,
                )
                return dto, new_ver, [ev]

            out, new_ver, outbox_batch = container.analyst.run_in_uow(tenant.tenant_id, _uow_carry)
            _dispatch_outbox_after_commit(container, tenant, outbox_batch)

            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            response.headers["ETag"] = f'"{new_ver}"'
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.get(
        "/fdi-core/v1/cases/{case_id}/missing-documents",
        response_model=MissingDocListResponse,
        tags=["Documents"],
        openapi_extra={"x-fdi-permission": "case:read"},
    )
    def list_missing_documents(
        case_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> MissingDocListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="case:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        items = [_to_missing_dto(m) for m in container.analyst.list_missing_docs(tenant.tenant_id, case_id)]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return MissingDocListResponse(case_id=case_id, missing_documents=page, next_cursor=next_cur)

    @app.post(
        "/fdi-core/v1/cases/{case_id}/missing-documents",
        response_model=MissingDocResponse,
        status_code=201,
        tags=["Documents"],
        openapi_extra={"x-fdi-permission": "missing_doc:manage"},
    )
    def create_missing_document(
        case_id: str,
        payload: MissingDocCreateRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> MissingDocResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="missing_doc:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/missing-documents"
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return MissingDocResponse(**cached_body)

        try:
            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST",))

            def _uow_md_create(tx: Any) -> MissingDocRecord:
                rec = container.analyst.create_missing_doc(
                    tenant.tenant_id,
                    case_id=case_id,
                    period_label=payload.period_label,
                    required_doc_category=payload.required_doc_category,
                    reason=payload.reason,
                    tx=tx,
                )
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="MISSING_DOCUMENT_LOGGED",
                    entity_id=rec.missing_doc_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value=None,
                    new_value=payload.required_doc_category,
                    why_rationale=payload.reason,
                    where_provenance={"period_label": payload.period_label, "status": "MISSING"},
                    tx=tx,
                )
                return rec

            rec = container.analyst.run_in_uow(tenant.tenant_id, _uow_md_create)
            out = _to_missing_dto(rec)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=201,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.patch(
        "/fdi-core/v1/cases/{case_id}/missing-documents/{missing_doc_id}",
        response_model=MissingDocResponse,
        tags=["Documents"],
        openapi_extra={"x-fdi-permission": "missing_doc:manage"},
    )
    def patch_missing_document(
        case_id: str,
        missing_doc_id: str,
        payload: MissingDocPatchRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> MissingDocResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(
            container,
            plane="tenant",
            action="missing_doc:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"PATCH:/fdi-core/v1/cases/{case_id}/missing-documents/{missing_doc_id}"
        req_hash = _canonical_hash({"case_id": case_id, "missing_doc_id": missing_doc_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return MissingDocResponse(**cached_body)

        try:
            existing = container.analyst.get_missing_doc(tenant.tenant_id, missing_doc_id)
            if existing is None or existing.case_id != case_id:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Missing document record not found.")
            allowed_next = _ALLOWED_MISSING_DOC_TRANSITIONS.get(existing.status, frozenset())
            if payload.status not in allowed_next:
                raise FdiProblemError(
                    status=409,
                    error_code="INVALID_STATUS_TRANSITION",
                    title="Conflict",
                    detail=f"Cannot transition missing document from {existing.status} to {payload.status}.",
                )
            if payload.resolved_document_id is not None:
                doc = container.cases.get_document(tenant.tenant_id, case_id, payload.resolved_document_id)
                if doc is None:
                    raise FdiProblemError(
                        status=422,
                        error_code="INVALID_DOCUMENT_REFERENCE",
                        title="Validation Error",
                        detail="resolved_document_id does not belong to this case.",
                    )

            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST",))

            def _uow_md_patch(tx: Any) -> MissingDocRecord:
                rec = container.analyst.patch_missing_doc(
                    tenant.tenant_id,
                    missing_doc_id,
                    status=payload.status,
                    resolved_document_id=payload.resolved_document_id,
                    reason=payload.reason,
                    tx=tx,
                )
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="MISSING_DOCUMENT_UPDATED",
                    entity_id=rec.missing_doc_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value=existing.status,
                    new_value=payload.status,
                    why_rationale=payload.reason or f"Updated missing document status to {payload.status}.",
                    where_provenance={"resolved_document_id": payload.resolved_document_id},
                    tx=tx,
                )
                return rec

            rec = container.analyst.run_in_uow(tenant.tenant_id, _uow_md_patch)
            out = _to_missing_dto(rec)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    # =========================================================================
    # GROUP 6: VERIFIED SNAPSHOT FREEZE (S3 OBJECT LOCK GOVERNANCE 1Y) & EXPORT
    # =========================================================================

    @app.post(
        "/fdi-core/v1/cases/{case_id}/snapshots/freeze",
        response_model=SnapshotResponse,
        status_code=201,
        tags=["Snapshots"],
        openapi_extra={"x-fdi-permission": "snapshot:freeze"},
    )
    def freeze_verified_snapshot(
        case_id: str,
        payload: SnapshotFreezeRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        if_match: str | None = Header(default=None, alias="If-Match"),
    ) -> SnapshotResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        require_step_up_mfa(actor)
        _require_active_user(container, tenant, actor)
        _authorize(
            container,
            plane="tenant",
            action="snapshot:freeze",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/cases/{case_id}/snapshots/freeze"
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return SnapshotResponse(**cached_body)

        try:
            _assert_case_mutable(case)
            require_if_match_version(if_match, case.row_version)
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            if not periods:
                raise FdiProblemError(status=409, error_code="NO_FINANCIAL_PERIODS", title="Conflict", detail="Cannot freeze a Verified Snapshot without calculated financial periods.")

            # Verified Snapshot Exit Rule: 0 unwaived Tier-1 blockers, 0 OPEN conflicts, 0 PENDING approvals
            open_blockers: list[str] = []
            for p in periods:
                for chk in _period_checks(p):
                    if chk.get("check_id") in TIER1_BLOCKER_CHECK_IDS and chk.get("status") in {"FAILED", "PENDING_WAIVER"}:
                        open_blockers.append(f"{p.period_label}:{chk['check_id']}")
            if open_blockers:
                raise FdiProblemError(
                    status=409,
                    error_code="TIER1_BLOCKERS_UNRESOLVED",
                    title="Conflict",
                    detail=f"Cannot freeze snapshot with unresolved Tier-1 blockers: {', '.join(open_blockers)}",
                )

            open_conflicts = [c for c in container.analyst.list_conflict_cards(tenant.tenant_id, case_id) if c.status == "OPEN"]
            if open_conflicts:
                raise FdiProblemError(status=409, error_code="OPEN_CONFLICTS_REMAIN", title="Conflict", detail=f"{len(open_conflicts)} unresolved conflict cards block snapshot freeze.")

            pending_approvals = [
                a for a in container.analyst.list_approvals(tenant.tenant_id, status="PENDING")
                if a.case_id == case_id and a.request_type in {"MATERIAL_OVERRIDE", "TIER1_WAIVER"}
            ]
            if pending_approvals:
                raise FdiProblemError(status=409, error_code="PENDING_APPROVALS_REMAIN", title="Conflict", detail="Pending peer Financial Specialist approvals block snapshot freeze.")

            # G-04: Block Verified Snapshot freeze if any extracted field has < 0.70 confidence without specialist confirmation/override
            low_conf_fields: list[str] = []
            for p in periods:
                for fid, meta in p.field_provenance.items():
                    if (
                        meta.confidence is not None
                        and meta.confidence < 0.70
                        and meta.status != "OVERRIDDEN"
                        and not meta.is_override_locked
                    ):
                        low_conf_fields.append(f"{p.period_label}:{fid}({meta.confidence:.2f})")
            if low_conf_fields:
                raise FdiProblemError(
                    status=409,
                    error_code="LOW_CONFIDENCE_FIELDS_UNRESOLVED",
                    title="Low Confidence Fields Block Freeze",
                    detail=f"Cannot freeze snapshot while required fields have confidence < 0.70 without specialist review: {', '.join(low_conf_fields)}",
                )

            prev_snap = container.analyst.get_latest_counterparty_snapshot(tenant.tenant_id, case.counterparty_id)
            prev_snap_sha = prev_snap.payload_sha256 if prev_snap is not None else None
            dmn_sha = str(periods[-1].dmn_xml_sha256 or container.dmn_models.get_active_neutral_baseline(tenant.tenant_id).xml_sha256)
            pinned_pp_id = case.pinned_policy_pack_id
            overlay_dmn_model_id: str | None = None
            overlay_dmn_sha: str | None = None
            if container.governance is not None and (case.overlay_enabled or pinned_pp_id):
                ov_dmn = container.governance.get_active_policy_overlay_dmn(
                    tenant.tenant_id, policy_pack_id=pinned_pp_id
                )
                if ov_dmn is None and pinned_pp_id is not None:
                    # Allow cases pinned to a previously-ACTIVE (now RETIRED) CRO-approved pack to freeze reproducibly
                    pinned_pack = container.governance.get_policy_pack(tenant.tenant_id, pinned_pp_id)
                    if pinned_pack is not None and pinned_pack.status in {"ACTIVE", "RETIRED"} and pinned_pack.dmn_model_id:
                        ov_dmn = container.dmn_models.get_model(tenant.tenant_id, pinned_pack.dmn_model_id)
                if ov_dmn is not None:
                    overlay_dmn_model_id = ov_dmn.model_id
                    overlay_dmn_sha = ov_dmn.xml_sha256
            case_docs = sorted(
                container.cases.list_documents(tenant.tenant_id, case_id),
                key=lambda d: (d.document_id, d.sha256),
            )
            source_documents = [
                {
                    "document_id": d.document_id,
                    "original_file_name": d.original_file_name,
                    "sha256": d.sha256,
                    "upload_status": d.upload_status,
                }
                for d in case_docs
            ]
            snap_payload: dict[str, Any] = {
                "case_id": case_id,
                "counterparty_id": case.counterparty_id,
                "portfolio_id": case.portfolio_id,
                "pinned_case_row_version": case.row_version,
                "neutral_dmn_sha256": dmn_sha,
                "overlay_enabled": bool(case.overlay_enabled),
                "pinned_policy_pack_id": pinned_pp_id,
                "overlay_dmn_model_id": overlay_dmn_model_id,
                "overlay_dmn_sha256": overlay_dmn_sha,
                "source_documents": source_documents,
                "prev_snapshot_sha256": prev_snap_sha,
                "sealed_by_actor_id": actor.sub,
                "signoff_note": payload.signoff_note,
                "periods": [
                    {
                        "period_label": p.period_label,
                        "scenario": p.scenario,
                        "currency": p.currency,
                        "scale": p.scale,
                        "extracted_fields": p.extracted_fields,
                        "derived_fields": p.derived_fields,
                        "checks": _period_checks(p),
                        "validation_report": p.validation_report,
                        "ratios": p.ratios,
                        "policy_overlay_ratios": p.policy_overlay_ratios,
                        "field_bboxes": p.field_bboxes,
                        "field_provenance": {k: v.__dict__ for k, v in p.field_provenance.items()},
                        "dmn_model_name": p.dmn_model_name,
                        "dmn_xml_sha256": p.dmn_xml_sha256,
                        "narrative_brief": p.narrative_brief,
                    }
                    for p in periods
                ],
            }
            payload_bytes = json.dumps(snap_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
            payload_sha = hashlib.sha256(payload_bytes).hexdigest()
            retention_until = (datetime.now(UTC) + timedelta(days=SNAPSHOT_RETENTION_DAYS)).date().isoformat()

            # Write S3 Object Lock anchor FIRST, strictly OUTSIDE Postgres transaction (H3)
            cfg = container.tenants.get_storage_config(tenant.tenant_id)
            bucket = str(cfg.get("repository_name")) if cfg and cfg.get("repository_name") else container.default_bucket
            anchor_key = f"{tenant.tenant_slug}/snapshots/{case.counterparty_id}/{case_id}/{payload_sha[:16]}.json"
            anchor_uri = container.presigned_storage.put_object_lock_anchor(
                bucket=bucket,
                object_key=anchor_key,
                payload_bytes=payload_bytes,
                mode=SNAPSHOT_OBJECT_LOCK_MODE,
                retain_days=SNAPSHOT_RETENTION_DAYS,
            )
            who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST",))

            def _uow_freeze(tx: Any) -> tuple[VerifiedSnapshotRecord, list[OutboxEventRecord]]:
                # M6: Lock case row FOR UPDATE and re-verify row_version + FROZEN state inside UoW
                locked_case = container.cases.lock_case_for_update(tenant.tenant_id, case_id, tx=tx)
                if locked_case is None:
                    raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
                _assert_case_mutable(locked_case)
                require_if_match_version(if_match, locked_case.row_version)

                snap = container.analyst.save_verified_snapshot(
                    tenant.tenant_id,
                    counterparty_id=locked_case.counterparty_id,
                    case_id=case_id,
                    portfolio_id=locked_case.portfolio_id,
                    pinned_case_row_version=locked_case.row_version,
                    periods_covered=[p.period_label for p in periods],
                    neutral_dmn_sha256=dmn_sha,
                    payload=snap_payload,
                    payload_sha256=payload_sha,
                    s3_anchor_uri=anchor_uri,
                    retention_until=retention_until,
                    sealed_by_actor_id=actor.sub,
                    signoff_note=payload.signoff_note,
                    prev_snapshot_sha256=prev_snap_sha,
                    policy_pack_id=pinned_pp_id,
                    tx=tx,
                )
                container.cases.set_case_status(tenant.tenant_id, case_id, "FROZEN", tx=tx)
                audit = container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="VERIFIED_SNAPSHOT_FROZEN",
                    entity_id=snap.snapshot_id,
                    who_actor_id=actor.sub,
                    who_role=who_role,
                    old_value=prev_snap_sha,
                    new_value=payload_sha,
                    why_rationale=payload.signoff_note,
                    where_provenance={"s3_anchor_uri": anchor_uri, "object_lock_mode": SNAPSHOT_OBJECT_LOCK_MODE, "retention_until": retention_until},
                    tx=tx,
                )
                # Q7: Anchor WORM audit chain head atomically at every snapshot freeze
                container.analyst.save_audit_anchor(
                    tenant.tenant_id,
                    upto_chain_seq=audit.chain_seq,
                    head_hash=audit.entry_hash,
                    s3_anchor_uri=anchor_uri,
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.snapshot.frozen",
                    subject_id=snap.snapshot_id,
                    correlation_id=request.state.correlation_id,
                    data={
                        "snapshot_id": snap.snapshot_id,
                        "case_id": case_id,
                        "counterparty_id": locked_case.counterparty_id,
                        "payload_sha256": payload_sha,
                        "prev_snapshot_sha256": prev_snap_sha,
                    },
                    tx=tx,
                )
                return snap, [ev]

            snap, outbox_batch = container.analyst.run_in_uow(tenant.tenant_id, _uow_freeze)
            _dispatch_outbox_after_commit(container, tenant, outbox_batch)

            out = _to_snapshot_dto(snap)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=201,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.get(
        "/fdi-core/v1/counterparties/{counterparty_id}/snapshots",
        response_model=SnapshotListResponse,
        tags=["Snapshots"],
        openapi_extra={"x-fdi-permission": "snapshot:read"},
    )
    def list_counterparty_snapshots(
        counterparty_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> SnapshotListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        cp = container.cases.get_counterparty(tenant.tenant_id, counterparty_id)
        if cp is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Counterparty not found.")
        _authorize(
            container,
            plane="tenant",
            action="snapshot:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=cp.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        snaps = container.analyst.list_snapshots(tenant.tenant_id, counterparty_id=counterparty_id)
        dtos = [_to_snapshot_dto(s) for s in snaps]
        page, next_cur = paginate_items(dtos, limit=limit, cursor=cursor)
        return SnapshotListResponse(snapshots=page, next_cursor=next_cur)

    @app.get(
        "/fdi-core/v1/snapshots",
        response_model=SnapshotListResponse,
        tags=["Snapshots"],
        openapi_extra={"x-fdi-permission": "snapshot:read"},
    )
    def list_snapshots(
        request: Request,
        counterparty_id: str | None = Query(default=None),
        case_id: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> SnapshotListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="snapshot:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        snaps = container.analyst.list_snapshots(tenant.tenant_id, counterparty_id=counterparty_id, case_id=case_id)
        if "AUDITOR" not in actor.roles:
            snaps = [s for s in snaps if s.portfolio_id in actor.allowed_portfolios]
        dtos = [_to_snapshot_dto(s) for s in snaps]
        page, next_cur = paginate_items(dtos, limit=limit, cursor=cursor)
        return SnapshotListResponse(snapshots=page, next_cursor=next_cur)

    @app.get(
        "/fdi-core/v1/snapshots/{snapshot_id}",
        response_model=SnapshotResponse,
        tags=["Snapshots"],
        openapi_extra={"x-fdi-permission": "snapshot:read"},
    )
    def get_snapshot_detail(snapshot_id: str, request: Request) -> SnapshotResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        snap = container.analyst.get_snapshot(tenant.tenant_id, snapshot_id)
        if snap is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Snapshot not found.")
        _authorize(
            container,
            plane="tenant",
            action="snapshot:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=snap.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        return _to_snapshot_dto(snap)

    @app.get(
        "/fdi-core/v1/snapshots/{snapshot_id}/export",
        response_model=SnapshotExportResponse,
        tags=["Snapshots"],
        openapi_extra={"x-fdi-permission": "snapshot:read"},
    )
    def export_snapshot(
        snapshot_id: str,
        request: Request,
        export_format: Literal["JSON", "XLSX"] = Query(default="JSON", alias="format"),
    ) -> SnapshotExportResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        snap = container.analyst.get_snapshot(tenant.tenant_id, snapshot_id)
        if snap is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Verified Snapshot not found.")
        _authorize(
            container,
            plane="tenant",
            action="snapshot:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=snap.portfolio_id,
            correlation_id=request.state.correlation_id,
        )

        if export_format == "XLSX":
            data_bytes = render_snapshot_xlsx(snap.payload)
            content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ext = "xlsx"
        else:
            data_bytes = json.dumps(snap.payload, indent=2, sort_keys=True).encode("utf-8")
            content_type = "application/json"
            ext = "json"
        sha = hashlib.sha256(data_bytes).hexdigest()
        filename = f"snapshot_{snap.snapshot_id[:8]}_v{snap.snapshot_version}.{ext}"
        cfg = container.tenants.get_storage_config(tenant.tenant_id)
        bucket = str(cfg.get("repository_name")) if cfg and cfg.get("repository_name") else container.default_bucket
        obj_key = f"{tenant.tenant_slug}/exports/{snap.snapshot_id}/{filename}"
        container.presigned_storage.put_export_object(bucket=bucket, object_key=obj_key, payload_bytes=data_bytes, content_type=content_type)
        url = container.presigned_storage.create_presigned_download_url(bucket=bucket, object_key=obj_key, filename=filename, expires_in_s=300)

        who_role = _actor_role_for(actor, ("FINANCIAL_SPECIALIST", "INTEGRATION_CLIENT", "AUDITOR"))
        container.analyst.append_audit_entry(
            tenant.tenant_id,
            case_id=snap.case_id,
            entity_type="SNAPSHOT_EXPORTED",
            entity_id=snap.snapshot_id,
            who_actor_id=actor.sub,
            who_role=who_role,
            old_value=None,
            new_value=sha,
            why_rationale=f"Exported Verified Snapshot in {export_format} format.",
            where_provenance={"format": export_format, "filename": filename},
        )
        return SnapshotExportResponse(
            snapshot_id=snap.snapshot_id,
            export_format=export_format,
            download_url=url,
            expires_in_s=300,
            sha256=sha,
            size_bytes=len(data_bytes),
        )

    # =========================================================================
    # GROUP 1B: SSRF-SAFE IP-PINNED STANDARD WEBHOOKS, TEMPORAL RELAY & DLQ
    # =========================================================================

    @app.get(
        "/fdi-core/v1/admin/webhooks",
        response_model=WebhookListResponse,
        tags=["Webhooks"],
        openapi_extra={"x-fdi-permission": "webhook:read"},
    )
    def list_webhooks(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> WebhookListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="webhook:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        items = [_to_webhook_dto(w) for w in container.analyst.list_webhooks(tenant.tenant_id)]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return WebhookListResponse(subscriptions=page, next_cursor=next_cur)

    @app.post(
        "/fdi-core/v1/admin/webhooks",
        response_model=WebhookResponse,
        status_code=201,
        tags=["Webhooks"],
        openapi_extra={"x-fdi-permission": "webhook:manage"},
    )
    def create_webhook(
        payload: WebhookCreateRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> WebhookResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _authorize(
            container,
            plane="tenant",
            action="webhook:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/webhooks"
        req_hash = _canonical_hash({"target_url": payload.target_url, "event_types": payload.event_types})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return WebhookResponse(**cached_body)

        try:
            container.events.validate_target_url(payload.target_url)
            # M4: Key secret path strictly by subscription_id UUID (zero URL-hash collisions)
            sub_id = str(uuid.uuid4())
            secret_ref = container.secrets.put_secret(
                derive_secret_path(tenant.tenant_id, "webhooks", f"sub_{sub_id}_v1"),
                payload.signing_secret,
            )

            # G-14: Post-go-live ACTIVE tenants with SoD enforced route webhook creation through CRO 4-eyes CONFIG_CHANGE
            if tenant.status == "ACTIVE" and tenant.sod_enforced:
                def _uow_wh_stage(tx: Any) -> tuple[ApprovalRequestRecord, list[OutboxEventRecord]]:
                    appr = container.analyst.create_approval_request(
                        tenant.tenant_id,
                        case_id=None,
                        portfolio_id=None,
                        request_type="CONFIG_CHANGE",
                        required_checker_role="CREDIT_RISK_OFFICER",
                        target_entity_type="WEBHOOK_SUBSCRIPTION",
                        target_entity_id=sub_id,
                        diff_summary={
                            "target_entity_type": "WEBHOOK_SUBSCRIPTION",
                            "action": "CREATE",
                            "target_id": sub_id,
                            "payload": {
                                "subscription_id": sub_id,
                                "target_url": payload.target_url,
                                "event_types": payload.event_types,
                                "active_secret_ref": secret_ref,
                            },
                        },
                        maker_actor_id=actor.sub,
                        maker_role="ADMIN",
                        tx=tx,
                    )
                    ev = _queue_outbox_event_in_tx(
                        container,
                        tenant,
                        event_type="fdi.approval.requested",
                        subject_id=sub_id,
                        correlation_id=request.state.correlation_id,
                        data={"approval_id": appr.approval_id, "request_type": "CONFIG_CHANGE", "target_entity_type": "WEBHOOK_SUBSCRIPTION"},
                        tx=tx,
                    )
                    return appr, [ev]

                appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_wh_stage)
                _dispatch_outbox_after_commit(container, tenant, events)
                pending_body = {
                    "status": "PENDING_APPROVAL",
                    "approval_id": appr.approval_id,
                    "request_type": "CONFIG_CHANGE",
                    "required_checker_role": "CREDIT_RISK_OFFICER",
                    "target_entity_type": "WEBHOOK_SUBSCRIPTION",
                    "subscription_id": sub_id,
                    "detail": "Post-go-live webhook subscription creation staged for Credit Risk Officer 4-eyes approval.",
                }
                container.idempotency.complete(
                    tenant_id=tenant.tenant_id,
                    principal=actor.sub,
                    endpoint=endpoint,
                    key=idem,
                    status_code=202,
                    body=pending_body,
                )
                return JSONResponse(status_code=202, content=pending_body)  # type: ignore[return-value]

            def _uow_wh_create(tx: Any) -> WebhookSubscriptionRecord:
                sub = container.analyst.create_webhook(
                    tenant.tenant_id,
                    target_url=payload.target_url,
                    event_types=payload.event_types,
                    active_secret_ref=secret_ref,
                    subscription_id=sub_id,
                    tx=tx,
                )
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=None,
                    entity_type="WEBHOOK_CREATED",
                    entity_id=sub.subscription_id,
                    who_actor_id=actor.sub,
                    who_role="ADMIN",
                    old_value=None,
                    new_value=payload.target_url,
                    why_rationale="Created SSRF-validated outbound webhook subscription.",
                    where_provenance={"event_types": payload.event_types},
                    tx=tx,
                )
                return sub

            sub = container.analyst.run_in_uow(tenant.tenant_id, _uow_wh_create)
            out = _to_webhook_dto(sub)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=201,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.delete(
        "/fdi-core/v1/admin/webhooks/{subscription_id}",
        response_model=WebhookDeleteResponse,
        tags=["Webhooks"],
        openapi_extra={"x-fdi-permission": "webhook:manage"},
    )
    def delete_webhook(
        subscription_id: str,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> WebhookDeleteResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _authorize(
            container,
            plane="tenant",
            action="webhook:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"DELETE:/fdi-core/v1/admin/webhooks/{subscription_id}"
        req_hash = _canonical_hash({"subscription_id": subscription_id, "action": "delete"})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return WebhookDeleteResponse(**cached_body)

        try:
            def _uow_wh_del(tx: Any) -> tuple[WebhookSubscriptionRecord, AuditLogRecord]:
                sub = container.analyst.deactivate_webhook(tenant.tenant_id, subscription_id, tx=tx)
                audit = container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=None,
                    entity_type="WEBHOOK_DEACTIVATED",
                    entity_id=sub.subscription_id,
                    who_actor_id=actor.sub,
                    who_role="ADMIN",
                    old_value="ACTIVE",
                    new_value="INACTIVE",
                    why_rationale="Deactivated outbound webhook subscription.",
                    where_provenance={"target_url": sub.target_url},
                    tx=tx,
                )
                return sub, audit

            sub, audit = container.analyst.run_in_uow(tenant.tenant_id, _uow_wh_del)
            out = WebhookDeleteResponse(subscription_id=sub.subscription_id, is_active=False, audit_chain_seq=audit.chain_seq)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/webhooks/{subscription_id}/rotate-secret",
        response_model=WebhookResponse,
        tags=["Webhooks"],
        openapi_extra={"x-fdi-permission": "webhook:manage"},
    )
    def rotate_webhook_secret(
        subscription_id: str,
        payload: WebhookRotateSecretRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> WebhookResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _authorize(
            container,
            plane="tenant",
            action="webhook:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/webhooks/{subscription_id}/rotate-secret"
        req_hash = _canonical_hash({"subscription_id": subscription_id, "secret_sha": hashlib.sha256(payload.new_signing_secret.encode()).hexdigest()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return WebhookResponse(**cached_body)

        try:
            nonce = uuid.uuid4().hex[:8]
            new_ref = container.secrets.put_secret(
                derive_secret_path(tenant.tenant_id, "webhooks", f"sub_{subscription_id}_rot_{nonce}"),
                payload.new_signing_secret,
            )

            # G-14: Post-go-live ACTIVE tenants with SoD enforced route webhook secret rotation through CRO 4-eyes
            if tenant.status == "ACTIVE" and tenant.sod_enforced:
                def _uow_wh_rot_stage(tx: Any) -> tuple[ApprovalRequestRecord, list[OutboxEventRecord]]:
                    appr = container.analyst.create_approval_request(
                        tenant.tenant_id,
                        case_id=None,
                        portfolio_id=None,
                        request_type="CONFIG_CHANGE",
                        required_checker_role="CREDIT_RISK_OFFICER",
                        target_entity_type="WEBHOOK_SUBSCRIPTION",
                        target_entity_id=subscription_id,
                        diff_summary={
                            "target_entity_type": "WEBHOOK_SUBSCRIPTION",
                            "action": "ROTATE_SECRET",
                            "target_id": subscription_id,
                            "payload": {"new_secret_ref": new_ref},
                        },
                        maker_actor_id=actor.sub,
                        maker_role="ADMIN",
                        tx=tx,
                    )
                    ev = _queue_outbox_event_in_tx(
                        container,
                        tenant,
                        event_type="fdi.approval.requested",
                        subject_id=subscription_id,
                        correlation_id=request.state.correlation_id,
                        data={"approval_id": appr.approval_id, "request_type": "CONFIG_CHANGE", "target_entity_type": "WEBHOOK_SUBSCRIPTION"},
                        tx=tx,
                    )
                    return appr, [ev]

                appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_wh_rot_stage)
                _dispatch_outbox_after_commit(container, tenant, events)
                pending_body = {
                    "status": "PENDING_APPROVAL",
                    "approval_id": appr.approval_id,
                    "request_type": "CONFIG_CHANGE",
                    "required_checker_role": "CREDIT_RISK_OFFICER",
                    "target_entity_type": "WEBHOOK_SUBSCRIPTION",
                    "subscription_id": subscription_id,
                    "detail": "Post-go-live webhook secret rotation staged for Credit Risk Officer 4-eyes approval.",
                }
                container.idempotency.complete(
                    tenant_id=tenant.tenant_id,
                    principal=actor.sub,
                    endpoint=endpoint,
                    key=idem,
                    status_code=202,
                    body=pending_body,
                )
                return JSONResponse(status_code=202, content=pending_body)  # type: ignore[return-value]

            def _uow_wh_rot(tx: Any) -> WebhookSubscriptionRecord:
                sub = container.analyst.rotate_webhook_secret(tenant.tenant_id, subscription_id, new_secret_ref=new_ref, tx=tx)
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=None,
                    entity_type="WEBHOOK_SECRET_ROTATED",
                    entity_id=sub.subscription_id,
                    who_actor_id=actor.sub,
                    who_role="ADMIN",
                    old_value=sub.previous_secret_ref,
                    new_value=sub.active_secret_ref,
                    why_rationale="Rotated webhook HMAC signing secret with 24h dual-secret grace window.",
                    where_provenance={"grace_hours": settings.webhook_secret_grace_hours},
                    tx=tx,
                )
                return sub

            sub = container.analyst.run_in_uow(tenant.tenant_id, _uow_wh_rot)
            # R3/M4: Schedule 24h durable Temporal timer to clear previous_secret_ref (zero DDL)
            if sub.previous_secret_ref:
                container.webhook_workflow.schedule_secret_expiry(
                    tenant_id=tenant.tenant_id,
                    temporal_namespace=tenant.temporal_namespace,
                    subscription_id=sub.subscription_id,
                    previous_secret_ref=sub.previous_secret_ref,
                    grace_hours=settings.webhook_secret_grace_hours,
                )
            out = _to_webhook_dto(sub)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/webhooks/{subscription_id}/test-ping",
        response_model=WebhookTestPingResponse,
        tags=["Webhooks"],
        openapi_extra={"x-fdi-permission": "webhook:manage"},
    )
    def test_ping_webhook(subscription_id: str, request: Request) -> WebhookTestPingResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _authorize(
            container,
            plane="tenant",
            action="webhook:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        sub = container.analyst.get_webhook(tenant.tenant_id, subscription_id)
        if sub is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
        ce = container.events.build_cloudevent(
            tenant_slug=tenant.tenant_slug,
            event_type="fdi.webhook.ping",
            subject=sub.subscription_id,
            correlation_id=request.state.correlation_id,
            data={"subscription_id": sub.subscription_id, "ping": True},
        )
        secrets = [
            s
            for s in (
                container.secrets.get_secret(sub.active_secret_ref),
                container.secrets.get_secret(sub.previous_secret_ref) if sub.previous_secret_ref else None,
            )
            if s
        ]
        ok, code, err = container.events.deliver(
            target_url=sub.target_url,
            webhook_id=str(ce["id"]),
            cloudevent=ce,
            secrets=secrets,
        )
        return WebhookTestPingResponse(subscription_id=sub.subscription_id, delivered=ok, http_status=code, error=err)

    @app.get(
        "/fdi-core/v1/admin/webhooks/{subscription_id}/deliveries",
        response_model=OutboxListResponse,
        tags=["Webhooks"],
        openapi_extra={"x-fdi-permission": "webhook:read"},
    )
    def list_webhook_deliveries(
        subscription_id: str,
        request: Request,
        status: Literal["PENDING", "DELIVERED", "DEAD_LETTER"] | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> OutboxListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="webhook:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        sub = container.analyst.get_webhook(tenant.tenant_id, subscription_id)
        if sub is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Webhook subscription not found.")
        all_ev = container.analyst.list_outbox_events(tenant.tenant_id, status=status)
        matched = [_to_outbox_dto(e) for e in all_ev if e.event_type in sub.event_types or "*" in sub.event_types]
        page, next_cur = paginate_items(matched, limit=limit, cursor=cursor)
        return OutboxListResponse(events=page, next_cursor=next_cur)

    @app.get(
        "/fdi-core/v1/admin/outbox",
        response_model=OutboxListResponse,
        tags=["Webhooks"],
        openapi_extra={"x-fdi-permission": "webhook:read"},
    )
    def list_outbox_events(
        request: Request,
        status: Literal["PENDING", "DELIVERED", "DEAD_LETTER"] | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> OutboxListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="webhook:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        items = [_to_outbox_dto(e) for e in container.analyst.list_outbox_events(tenant.tenant_id, status=status)]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return OutboxListResponse(events=page, next_cursor=next_cur)

    @app.post(
        "/fdi-core/v1/admin/webhooks/dlq/{event_id}/redeliver",
        response_model=OutboxRedeliverResponse,
        tags=["Webhooks"],
        openapi_extra={"x-fdi-permission": "webhook:manage"},
    )
    def redeliver_outbox_event(
        event_id: str,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> OutboxRedeliverResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _authorize(
            container,
            plane="tenant",
            action="webhook:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/webhooks/dlq/{event_id}/redeliver"
        req_hash = _canonical_hash({"event_id": event_id, "action": "redeliver"})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return OutboxRedeliverResponse(**cached_body)

        try:
            ev = container.analyst.get_outbox_event(tenant.tenant_id, event_id)
            if ev is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Outbox event not found.")
            subs = [
                s
                for s in container.analyst.list_webhooks(tenant.tenant_id)
                if s.is_active and (ev.event_type in s.event_types or "*" in s.event_types)
            ]
            if not subs:
                raise FdiProblemError(status=409, error_code="NO_ACTIVE_WEBHOOK", title="Conflict", detail="No active webhook subscription matches this event type.")

            updated = container.analyst.update_outbox_delivery(
                tenant.tenant_id,
                ev.event_id,
                delivery_status="PENDING",
                attempts=ev.attempts,
                last_error=None,
            )
            _dispatch_outbox_after_commit(container, tenant, [updated])

            out = OutboxRedeliverResponse(
                event_id=updated.event_id,
                delivery_status=updated.delivery_status,  # type: ignore[arg-type]
                attempts=updated.attempts,
                http_status=None,
                last_error=updated.last_error,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    # =========================================================================
    # P1-3: INTEGRATION_CLIENT BANK SYSTEMS — PER-TENANT KEYCLOAK (PEM-ONLY MVP)
    # =========================================================================

    @app.get(
        "/fdi-core/v1/admin/machine-clients",
        response_model=MachineClientListResponse,
        tags=["Machine Auth"],
        openapi_extra={"x-fdi-permission": "machine_client:read"},
    )
    def list_machine_clients(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> MachineClientListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="machine_client:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        raw = container.idp.list_integration_clients(tenant.keycloak_realm)
        items = [
            MachineClientListItem(
                client_id=c.client_id,
                enabled=c.enabled,
                signing_alg=c.signing_alg,
                allowed_portfolios=list(c.allowed_portfolios),
                scopes=list(c.scopes),
            )
            for c in raw
        ]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return MachineClientListResponse(realm=tenant.keycloak_realm, clients=page, next_cursor=next_cur)

    @app.post(
        "/fdi-core/v1/admin/machine-clients",
        response_model=MachineClientResponse,
        status_code=201,
        tags=["Machine Auth"],
        openapi_extra={"x-fdi-permission": "machine_client:manage"},
    )
    def register_machine_client(
        payload: MachineClientCreateRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> MachineClientResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _authorize(
            container,
            plane="tenant",
            action="machine_client:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/machine-clients"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return MachineClientResponse(**cached_body)

        try:
            spki_b64: str | None = None
            resolved_jwks_url: str | None = None
            key_res_mode: Literal["INLINE_SPKI_PEM", "REMOTE_JWKS_URL"]
            if payload.jwks_url:
                from src.fdi_core.security.validators import validate_egress_url

                validate_egress_url(payload.jwks_url, allow_private_vpc=False)
                # Q4/R5a: DNS-resolved SSRF check blocks private/loopback/IMDS/NAT64 targets before configuring Keycloak
                container.events.validate_target_url(payload.jwks_url)
                resolved_jwks_url = payload.jwks_url
                key_res_mode = "REMOTE_JWKS_URL"
                key_fp = hashlib.sha256(resolved_jwks_url.encode("utf-8")).hexdigest()
            else:
                assert payload.public_key_pem is not None
                spki_b64 = _validate_bank_public_key(payload.public_key_pem, payload.signing_alg)
                key_res_mode = "INLINE_SPKI_PEM"
                key_fp = hashlib.sha256(spki_b64.encode("utf-8")).hexdigest()

            spec = IntegrationClientSpec(
                realm=tenant.keycloak_realm,
                tenant_slug=tenant.tenant_slug,
                client_id=payload.client_id,
                signing_alg=payload.signing_alg,
                allowed_portfolios=tuple(sorted(set(payload.allowed_portfolios))),
                scopes=tuple(payload.scopes),
                public_key_spki_b64=spki_b64,
                jwks_url=resolved_jwks_url,
            )

            # G-14: Post-go-live ACTIVE tenants with SoD enforced route machine-client registration/key rotation through CRO 4-eyes
            if tenant.status == "ACTIVE" and tenant.sod_enforced:
                mc_target_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"mc:{tenant.tenant_id}:{payload.client_id}"))

                def _uow_mc_stage(tx: Any) -> tuple[ApprovalRequestRecord, list[OutboxEventRecord]]:
                    appr = container.analyst.create_approval_request(
                        tenant.tenant_id,
                        case_id=None,
                        portfolio_id=None,
                        request_type="CONFIG_CHANGE",
                        required_checker_role="CREDIT_RISK_OFFICER",
                        target_entity_type="MACHINE_CLIENT",
                        target_entity_id=mc_target_uuid,
                        diff_summary={
                            "target_entity_type": "MACHINE_CLIENT",
                            "action": "CREATE",
                            "target_id": payload.client_id,
                            "payload": {
                                "client_id": payload.client_id,
                                "signing_alg": payload.signing_alg,
                                "allowed_portfolios": list(spec.allowed_portfolios),
                                "scopes": list(spec.scopes),
                                "public_key_spki_b64": spki_b64,
                                "jwks_url": resolved_jwks_url,
                                "replace_existing_key": payload.replace_existing_key,
                            },
                        },
                        maker_actor_id=actor.sub,
                        maker_role="ADMIN",
                        tx=tx,
                    )
                    ev = _queue_outbox_event_in_tx(
                        container,
                        tenant,
                        event_type="fdi.approval.requested",
                        subject_id=mc_target_uuid,
                        correlation_id=request.state.correlation_id,
                        data={"approval_id": appr.approval_id, "request_type": "CONFIG_CHANGE", "target_entity_type": "MACHINE_CLIENT"},
                        tx=tx,
                    )
                    return appr, [ev]

                appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_mc_stage)
                _dispatch_outbox_after_commit(container, tenant, events)
                pending_body = {
                    "status": "PENDING_APPROVAL",
                    "approval_id": appr.approval_id,
                    "request_type": "CONFIG_CHANGE",
                    "required_checker_role": "CREDIT_RISK_OFFICER",
                    "target_entity_type": "MACHINE_CLIENT",
                    "client_id": payload.client_id,
                    "detail": "Post-go-live bank-system machine client change staged for Credit Risk Officer 4-eyes approval.",
                }
                container.idempotency.complete(
                    tenant_id=tenant.tenant_id,
                    principal=actor.sub,
                    endpoint=endpoint,
                    key=idem,
                    status_code=202,
                    body=pending_body,
                )
                return JSONResponse(status_code=202, content=pending_body)  # type: ignore[return-value]
            result = container.idp.upsert_integration_client(spec, replace_existing=payload.replace_existing_key)
            audit = container.analyst.append_audit_entry(
                tenant.tenant_id,
                case_id=None,
                entity_type="MACHINE_CLIENT_REGISTERED" if result.created else "MACHINE_CLIENT_KEY_ROTATED",
                entity_id=payload.client_id,
                who_actor_id=actor.sub,
                who_role="ADMIN",
                old_value=None,
                new_value=json.dumps({
                    "client_id": payload.client_id,
                    "signing_alg": payload.signing_alg,
                    "key_source": "PUBLIC_KEY",
                    "key_resolution_mode": key_res_mode,
                    "jwks_url": resolved_jwks_url,
                    "key_sha256": key_fp,
                    "allowed_portfolios": list(spec.allowed_portfolios),
                    "scopes": list(spec.scopes),
                }),
                why_rationale="Registered bank-system INTEGRATION_CLIENT in tenant Keycloak realm (private_key_jwt)."
                if result.created
                else "Rotated bank-system INTEGRATION_CLIENT signing key & claim mappers in tenant Keycloak realm.",
                where_provenance={"realm": result.realm, "client_id": payload.client_id},
            )
            out = MachineClientResponse(
                client_id=result.client_id,
                tenant_slug=tenant.tenant_slug,
                realm=result.realm,
                signing_alg=payload.signing_alg,
                key_source="PUBLIC_KEY",
                key_resolution_mode=key_res_mode,
                jwks_url=resolved_jwks_url,
                allowed_portfolios=list(spec.allowed_portfolios),
                scopes=list(spec.scopes),
                token_endpoint=result.token_endpoint,
                access_token_lifespan_s=spec.access_token_lifespan_s,
                created=result.created,
                audit_chain_seq=audit.chain_seq,
            )
            http_code = 201 if result.created else 200
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=http_code,
                body=out.model_dump(),
            )
            response.status_code = http_code
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/machine-clients/{client_id}/disable",
        response_model=MachineClientDisableResponse,
        tags=["Machine Auth"],
        openapi_extra={"x-fdi-permission": "machine_client:manage"},
    )
    def disable_machine_client(
        client_id: str,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> MachineClientDisableResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _authorize(
            container,
            plane="tenant",
            action="machine_client:manage",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/machine-clients/{client_id}/disable"
        req_hash = _canonical_hash({"client_id": client_id, "action": "disable"})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=endpoint,
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return MachineClientDisableResponse(**cached_body)

        try:
            container.idp.disable_integration_client(tenant.keycloak_realm, client_id)
            audit = container.analyst.append_audit_entry(
                tenant.tenant_id,
                case_id=None,
                entity_type="MACHINE_CLIENT_DISABLED",
                entity_id=client_id,
                who_actor_id=actor.sub,
                who_role="ADMIN",
                old_value="ENABLED",
                new_value="DISABLED",
                why_rationale="Disabled bank-system INTEGRATION_CLIENT in tenant Keycloak realm (DORA revocation).",
                where_provenance={"realm": tenant.keycloak_realm, "client_id": client_id},
            )
            out = MachineClientDisableResponse(
                client_id=client_id,
                realm=tenant.keycloak_realm,
                enabled=False,
                audit_chain_seq=audit.chain_seq,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=endpoint,
                key=idem,
            )
            raise


def _validate_bank_public_key(public_key_pem: str, signing_alg: str) -> str:
    """Parse SPKI PEM, enforce RS256 => RSA >= 2048 / ES256 => EC P-256, return base64 DER SPKI for Keycloak."""
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa

    try:
        key = serialization.load_pem_public_key(public_key_pem.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError) as exc:
        raise FdiProblemError(status=422, error_code="INVALID_PUBLIC_KEY", title="Validation Error", detail="public_key_pem is not a valid SPKI PEM public key.") from exc
    if signing_alg == "RS256":
        if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
            raise FdiProblemError(status=422, error_code="INVALID_PUBLIC_KEY", title="Validation Error", detail="RS256 requires an RSA public key of at least 2048 bits.")
    elif not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise FdiProblemError(status=422, error_code="INVALID_PUBLIC_KEY", title="Validation Error", detail="ES256 requires an EC P-256 public key.")
    der = key.public_bytes(encoding=serialization.Encoding.DER, format=serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode("ascii")
