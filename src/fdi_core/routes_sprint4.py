"""Sprint 4 FastAPI Route Registration: Analyst Trust, Overrides, Carry-Over, Snapshots, Webhooks & Machine Auth."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, Header, Query, Request, Response

from src.fdi_core.adapters.webhooks import render_snapshot_xlsx
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.analyst_ports import (
    BCR_SENSITIVE_FIELD_IDS,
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
from src.fdi_core.ports.case_ports import PeriodFinancialState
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
    WebhookListResponse,
    WebhookResponse,
    WebhookRotateSecretRequest,
)
from src.fdi_core.security.auth import require_step_up_mfa, resolve_host_tenant
from src.fdi_core.security.http_guards import paginate_items, require_if_match_version
from src.fdi_core.security.validators import derive_secret_path, validate_egress_url
from src.fdi_core.validation.checks import LockedAccountingValidator

if TYPE_CHECKING:
    from src.fdi_core.main import AppContainer

SNAPSHOT_OBJECT_LOCK_MODE: Literal["GOVERNANCE"] = "GOVERNANCE"
SNAPSHOT_RETENTION_DAYS = 365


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


def evaluate_override_materiality(
    *,
    field_id: str,
    old_value: str | None,
    new_value: str,
    failed_tier1_affected_fields: set[str],
    threshold_pct: float,
) -> tuple[bool, list[str]]:
    """Determine if a manual figure override requires peer Financial Specialist 4-eyes approval."""
    reasons: list[str] = []
    if field_id in failed_tier1_affected_fields:
        reasons.append("FIELD_FEEDS_FAILED_TIER1_CHECK")
    if field_id in BCR_SENSITIVE_FIELD_IDS:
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


def _failed_tier1_fields(period: PeriodFinancialState) -> set[str]:
    affected: set[str] = set()
    for chk in _period_checks(period):
        if chk.get("check_id") in TIER1_BLOCKER_CHECK_IDS and chk.get("status") in {"FAILED", "PENDING_WAIVER"}:
            affected.update(str(f) for f in (chk.get("affected_fields") or []))
    return affected


def _recalculate_case_periods(
    container: AppContainer,
    tenant_id: str,
    case_id: str,
    periods: list[PeriodFinancialState] | None = None,
) -> tuple[list[PeriodFinancialState], int]:
    """Deterministically re-run locked C-01..C-14 checks + Apache KIE DMN 1.5 across all case periods."""
    source_periods = list(periods) if periods is not None else container.cases.get_case_financials(tenant_id, case_id)
    if not source_periods:
        c = container.cases.get_case(tenant_id, case_id)
        return [], (c.row_version if c is not None else 1)
    validator = LockedAccountingValidator()
    prior_map: dict[str, str] | None = None
    updated_periods: list[PeriodFinancialState] = []

    for period in sorted(source_periods, key=lambda p: p.period_label):
        # Preserve any already WAIVED / PENDING_WAIVER statuses on Tier-1 checks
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
                cd["status"] = prev_waivers[cid]["status"]
                cd["waiver_rationale"] = prev_waivers[cid].get("waiver_rationale")
                cd["waived_by_actor_id"] = prev_waivers[cid].get("waived_by_actor_id")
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
        )
        updated_periods.append(new_state)
        prior_map = dict(period.extracted_fields)

    container.cases.save_period_financials(tenant_id, case_id, updated_periods)
    case_after = container.cases.get_case(tenant_id, case_id)
    return updated_periods, (case_after.row_version if case_after is not None else 1)


def _emit_outbox_and_deliver(
    container: AppContainer,
    tenant: TenantContext,
    *,
    event_type: str,
    subject_id: str,
    correlation_id: str,
    data: dict[str, Any],
) -> OutboxEventRecord:
    """Append CloudEvent v1.0 to outbox and attempt immediate SSRF-safe delivery to matching subscriptions."""
    ce = container.events.build_cloudevent(
        tenant_slug=tenant.tenant_slug,
        event_type=event_type,
        subject=subject_id,
        correlation_id=correlation_id,
        data=data,
    )
    outbox = container.analyst.append_outbox_event(
        tenant.tenant_id,
        subject_id=subject_id,
        event_type=event_type,
        correlation_id=correlation_id,
        cloudevent=ce,
    )
    subs = [
        s
        for s in container.analyst.list_webhooks(tenant.tenant_id)
        if s.is_active and (event_type in s.event_types or "*" in s.event_types)
    ]
    if not subs:
        return outbox
    all_ok = True
    last_err: str | None = None
    for sub in subs:
        secrets: list[str] = []
        active_sec = container.secrets.get_secret(sub.active_secret_ref)
        if active_sec:
            secrets.append(active_sec)
        if sub.previous_secret_ref:
            prev_sec = container.secrets.get_secret(sub.previous_secret_ref)
            if prev_sec:
                secrets.append(prev_sec)
        ok, _status, err = container.events.deliver(
            target_url=sub.target_url,
            webhook_id=outbox.event_id,
            cloudevent=ce,
            secrets=secrets,
        )
        if not ok:
            all_ok = False
            last_err = err
    return container.analyst.update_outbox_delivery(
        tenant.tenant_id,
        outbox.event_id,
        delivery_status="DELIVERED" if all_ok else "DEAD_LETTER",
        attempts=outbox.attempts + 1,
        last_error=last_err,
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
    correlation_id: str | None = None,
) -> None:
    allowed = container.policy_authorizer(
        plane=plane,
        action=action,
        actor=actor,
        resource_tenant_slug=tenant_slug,
        resource_portfolio_id=portfolio_id,
        request_type=request_type,
        maker_actor_id=maker_actor_id,
        correlation_id=correlation_id,
    )
    if not allowed:
        raise FdiProblemError(
            status=403,
            error_code="FORBIDDEN",
            title="Forbidden",
            detail="You are not authorized to perform this action.",
        )


def register_sprint4_routes(app: FastAPI, container: AppContainer) -> None:
    """Mount all Sprint 4 Analyst Trust, Carry-Over, Snapshot, Machine Auth & Webhook routes."""
    from src.fdi_core.main import _hash_payload as _canonical_hash
    from src.fdi_core.main import _validate_uuid as _require_idempotency_key

    def _resolve_actor(request: Request) -> ActorPrincipal:
        # Humans and bank systems both present Keycloak-issued JWTs verified by the same resolver.
        return container.actor_resolver(request)

    def _load_case_or_404(tenant_id: str, case_id: str) -> Any:
        rec = container.cases.get_case(tenant_id, case_id)
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
        return rec

    # =========================================================================
    # GROUP 5A: ROW VIEWER & ROW REMAP / SPLIT / COMBINE / EXCLUDE
    # =========================================================================

    @app.get("/fdi-core/v1/cases/{case_id}/rows", response_model=ExtractedRowListResponse, tags=["Analyst Trust"])
    def list_case_rows(
        case_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> ExtractedRowListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(container, plane="tenant", action="spread:read", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)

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
        for doc in container.cases.list_documents(tenant.tenant_id, case_id):
            for tbl in container.cases.get_parsed_tables(tenant.tenant_id, doc.document_id):
                for row in tbl.rows:
                    row_key = f"{doc.document_id}:{tbl.table_ref}:{row.row_ref}"
                    bbox_dict = None
                    if row.bbox is not None:
                        bbox_dict = {"page_no": row.bbox.page_no, "x0": row.bbox.x0, "y0": row.bbox.y0, "x1": row.bbox.x1, "y1": row.bbox.y1}
                    items.append(
                        ExtractedRowItem(
                            table_row_id=row_key,
                            table_ref=tbl.table_ref,
                            row_ref=row.row_ref,
                            label_orig=row.label_orig,
                            period_values=dict(row.period_values),
                            bbox=bbox_dict,
                            mapped_fields=by_row.get(row_key, by_row.get(row.row_ref, [])),
                        )
                    )
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return ExtractedRowListResponse(case_id=case_id, rows=page, next_cursor=next_cur)

    @app.post("/fdi-core/v1/cases/{case_id}/rows/remap", response_model=RowRemapResponse, tags=["Analyst Trust"])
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
        _authorize(container, plane="tenant", action="row:remap", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        require_if_match_version(if_match, case.row_version)
        idem = _require_idempotency_key(idempotency_key)
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=f"POST:/fdi-core/v1/cases/{case_id}/rows/remap",
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return RowRemapResponse(**cached_body)

        try:
            # Strict SPLIT sum == 100% validation
            if payload.action == "SPLIT":
                if len(payload.allocations) < 2:
                    raise FdiProblemError(status=422, error_code="INVALID_SPLIT_ALLOCATION", title="Validation Error", detail="SPLIT action requires at least 2 target allocations.")
                total_pct = sum(Decimal(str(a.weight_pct)) for a in payload.allocations)
                if abs(total_pct - Decimal(100)) > Decimal("0.001"):
                    raise FdiProblemError(status=422, error_code="SPLIT_WEIGHTS_MUST_SUM_100", title="Validation Error", detail=f"SPLIT allocation weights must sum to 100%, got {total_pct}%.")
            elif payload.action in {"MAP", "COMBINE"} and len(payload.allocations) != 1:
                raise FdiProblemError(status=422, error_code="INVALID_REMAP_ALLOCATION", title="Validation Error", detail=f"{payload.action} action requires exactly 1 target field allocation.")

            # Resolve row values for the target period from parsed tables
            row_values: dict[str, Decimal] = {}
            row_labels: dict[str, str] = {}
            for doc in container.cases.list_documents(tenant.tenant_id, case_id):
                for tbl in container.cases.get_parsed_tables(tenant.tenant_id, doc.document_id):
                    for r in tbl.rows:
                        rk = f"{doc.document_id}:{tbl.table_ref}:{r.row_ref}"
                        raw_v = r.period_values.get(payload.period_label)
                        if raw_v is not None:
                            dec_v = _parse_decimal(raw_v, field_label=r.row_ref)
                            row_values[rk] = dec_v
                            row_values[r.row_ref] = dec_v
                        row_labels[rk] = r.label_orig
                        row_labels[r.row_ref] = r.label_orig

            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            target_period = next((p for p in periods if p.period_label == payload.period_label), None)
            if target_period is None:
                raise FdiProblemError(status=404, error_code="PERIOD_NOT_FOUND", title="Not Found", detail=f"Period '{payload.period_label}' not found in case.")

            combined_source = sum((row_values.get(rid, Decimal(0)) for rid in payload.table_row_ids), Decimal(0))
            affected_fields: list[str] = []
            mapping_recs: list[RowMappingRecord] = []
            proposed_changes: list[dict[str, Any]] = []

            if payload.action == "EXCLUDE":
                for rid in payload.table_row_ids:
                    mapping_recs.append(
                        RowMappingRecord(
                            mapping_id="",
                            tenant_id=tenant.tenant_id,
                            case_id=case_id,
                            period_label=payload.period_label,
                            table_row_id=rid,
                            field_id="__EXCLUDED__",
                            action="EXCLUDE",
                            weight_pct=100.0,
                            contributed_value="0",
                            mapped_by_actor_id=actor.sub,
                        )
                    )
            else:
                for alloc in payload.allocations:
                    contrib = (combined_source * Decimal(str(alloc.weight_pct)) / Decimal(100)).quantize(Decimal("0.01"))
                    new_val_str = _fmt_dec(contrib)
                    old_val_str = target_period.extracted_fields.get(alloc.field_id)
                    proposed_changes.append(
                        {"field_id": alloc.field_id, "old_value": old_val_str, "new_value": new_val_str}
                    )
                    affected_fields.append(alloc.field_id)
                    for rid in payload.table_row_ids:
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

            # Enforce locked peer-FS 4-eyes materiality / BCR / Tier-1 approval rule on remap mutations (B3)
            failed_t1_fields = _failed_tier1_fields(target_period)
            threshold_pct = container.analyst.get_materiality_threshold_pct(tenant.tenant_id)
            all_reasons: list[str] = []
            for chg in proposed_changes:
                is_mat, f_reasons = evaluate_override_materiality(
                    field_id=str(chg["field_id"]),
                    old_value=chg["old_value"],
                    new_value=str(chg["new_value"]),
                    failed_tier1_affected_fields=failed_t1_fields,
                    threshold_pct=threshold_pct,
                )
                if is_mat:
                    for rsn in f_reasons:
                        if rsn not in all_reasons:
                            all_reasons.append(rsn)

            syn_lbl = payload.synonym_label or (
                row_labels.get(payload.table_row_ids[0], payload.table_row_ids[0]) if payload.table_row_ids else None
            )

            if all_reasons:
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=case_id,
                    portfolio_id=case.portfolio_id,
                    request_type="MATERIAL_OVERRIDE",
                    required_checker_role="FINANCIAL_SPECIALIST",
                    target_entity_type="ROW_REMAP",
                    target_entity_id=f"{case_id}:{payload.period_label}:{','.join(affected_fields)}",
                    diff_summary={
                        "source_action": "ROW_REMAP",
                        "period_label": payload.period_label,
                        "remap_action": payload.action,
                        "table_row_ids": list(payload.table_row_ids),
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
                    maker_role="FINANCIAL_SPECIALIST",
                    bundle_override_actors=(actor.sub,),
                )
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="ROW_REMAP",
                    entity_id=appr.approval_id,
                    who_actor_id=actor.sub,
                    who_role="FINANCIAL_SPECIALIST",
                    old_value=json.dumps({c["field_id"]: c["old_value"] for c in proposed_changes}),
                    new_value=json.dumps({c["field_id"]: c["new_value"] for c in proposed_changes}),
                    why_rationale=payload.rationale,
                    where_provenance={
                        "period_label": payload.period_label,
                        "table_row_ids": payload.table_row_ids,
                        "status": "PENDING_PEER_APPROVAL",
                        "reasons": all_reasons,
                    },
                    materiality_flag=True,
                )
                out = RowRemapResponse(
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
                http_code = 202
                new_ver = case.row_version
            else:
                for chg in proposed_changes:
                    target_period.extracted_fields[str(chg["field_id"])] = str(chg["new_value"])
                _, new_ver = _recalculate_case_periods(container, tenant.tenant_id, case_id, periods=periods)
                container.analyst.save_row_mappings(tenant.tenant_id, mapping_recs)

                syn_approval_id: str | None = None
                if payload.propose_synonym and affected_fields:
                    syn_req = container.analyst.create_approval_request(
                        tenant.tenant_id,
                        case_id=case_id,
                        portfolio_id=case.portfolio_id,
                        request_type="SYNONYM_PROMOTE",
                        required_checker_role="CREDIT_RISK_OFFICER",
                        target_entity_type="CANONICAL_SYNONYM",
                        target_entity_id=affected_fields[0],
                        diff_summary={"field_id": affected_fields[0], "proposed_synonym": syn_lbl, "rationale": payload.rationale},
                        maker_actor_id=actor.sub,
                        maker_role="FINANCIAL_SPECIALIST",
                    )
                    syn_approval_id = syn_req.approval_id

                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="ROW_REMAP",
                    entity_id=case_id,
                    who_actor_id=actor.sub,
                    who_role="FINANCIAL_SPECIALIST",
                    old_value=None,
                    new_value=json.dumps({"action": payload.action, "fields": affected_fields}),
                    why_rationale=payload.rationale,
                    where_provenance={"period_label": payload.period_label, "table_row_ids": payload.table_row_ids},
                )

                out = RowRemapResponse(
                    case_id=case_id,
                    period_label=payload.period_label,
                    action=payload.action,
                    affected_fields=affected_fields,
                    case_row_version=new_ver,
                    synonym_approval_id=syn_approval_id,
                    recalculated=True,
                    status="APPLIED",
                    materiality_flag=False,
                )
                http_code = 200

            body = out.model_dump()
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/rows/remap",
                key=idem,
                status_code=http_code,
                body=body,
            )
            response.status_code = http_code
            response.headers["ETag"] = f'"{new_ver}"'
            return out
        except Exception:
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/rows/remap",
                key=idem,
                status_code=500,
                body={},
            )
            raise

    # =========================================================================
    # GROUP 5B: CONFLICT CARDS
    # =========================================================================

    @app.get("/fdi-core/v1/cases/{case_id}/conflicts", response_model=ConflictCardListResponse, tags=["Analyst Trust"])
    def list_case_conflicts(
        case_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> ConflictCardListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(container, plane="tenant", action="spread:read", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        cards = [_to_conflict_dto(c) for c in container.analyst.list_conflict_cards(tenant.tenant_id, case_id)]
        page, next_cur = paginate_items(cards, limit=limit, cursor=cursor)
        return ConflictCardListResponse(case_id=case_id, conflicts=page, next_cursor=next_cur)

    @app.post("/fdi-core/v1/cases/{case_id}/conflicts/{conflict_id}/resolve", response_model=ConflictCardResponse, tags=["Analyst Trust"])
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
        _authorize(container, plane="tenant", action="conflict:resolve", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        card = container.analyst.get_conflict_card(tenant.tenant_id, conflict_id)
        if card is None or card.case_id != case_id:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Conflict card not found.")
        require_if_match_version(if_match, card.row_version)
        idem = _require_idempotency_key(idempotency_key)
        req_hash = _canonical_hash({"conflict_id": conflict_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=f"POST:/fdi-core/v1/cases/{case_id}/conflicts/{conflict_id}/resolve",
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return ConflictCardResponse(**cached_body)

        try:
            if card.status != "OPEN":
                raise FdiProblemError(status=409, error_code="CONFLICT_ALREADY_RESOLVED", title="Conflict", detail="Conflict card has already been resolved.")
            if payload.chosen_candidate_idx >= len(card.candidates):
                raise FdiProblemError(status=422, error_code="INVALID_CANDIDATE_INDEX", title="Validation Error", detail="chosen_candidate_idx is out of range.")

            chosen = card.candidates[payload.chosen_candidate_idx]
            new_val = str(chosen["value"])
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            target_p = next((p for p in periods if p.period_label == card.period_label), None)
            old_val = target_p.extracted_fields.get(card.field_id) if target_p is not None else None
            failed_t1_fields = _failed_tier1_fields(target_p) if target_p is not None else set()
            threshold_pct = container.analyst.get_materiality_threshold_pct(tenant.tenant_id)
            is_material, reasons = evaluate_override_materiality(
                field_id=card.field_id,
                old_value=old_val,
                new_value=new_val,
                failed_tier1_affected_fields=failed_t1_fields,
                threshold_pct=threshold_pct,
            )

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
                    maker_role="FINANCIAL_SPECIALIST",
                    bundle_override_actors=(actor.sub,),
                )
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="CONFLICT_RESOLUTION",
                    entity_id=conflict_id,
                    who_actor_id=actor.sub,
                    who_role="FINANCIAL_SPECIALIST",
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
                )
                dto = _to_conflict_dto(card)
                out = dto.model_copy(
                    update={
                        "materiality_flag": True,
                        "materiality_reasons": reasons,
                        "approval_id": appr.approval_id,
                    }
                )
                http_code = 202
                new_case_ver = case.row_version
            else:
                resolved = container.analyst.resolve_conflict_card(
                    tenant.tenant_id,
                    conflict_id,
                    chosen_candidate_idx=payload.chosen_candidate_idx,
                    rationale=payload.rationale,
                    actor_id=actor.sub,
                )
                if target_p is not None:
                    target_p.extracted_fields[resolved.field_id] = new_val
                    _, new_case_ver = _recalculate_case_periods(container, tenant.tenant_id, case_id, periods=periods)
                else:
                    new_case_ver = container.cases.bump_case_row_version(tenant.tenant_id, case_id)
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="CONFLICT_RESOLUTION",
                    entity_id=conflict_id,
                    who_actor_id=actor.sub,
                    who_role="FINANCIAL_SPECIALIST",
                    old_value=old_val,
                    new_value=new_val,
                    why_rationale=payload.rationale,
                    where_provenance={"period_label": resolved.period_label, "field_id": resolved.field_id, "chosen_candidate_idx": payload.chosen_candidate_idx},
                )
                out = _to_conflict_dto(resolved)
                http_code = 200

            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/conflicts/{conflict_id}/resolve",
                key=idem,
                status_code=http_code,
                body=out.model_dump(),
            )
            response.status_code = http_code
            response.headers["ETag"] = f'"{new_case_ver}"'
            return out
        except Exception:
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/conflicts/{conflict_id}/resolve",
                key=idem,
                status_code=500,
                body={},
            )
            raise

    # =========================================================================
    # GROUP 5C: CONFIGURABLE MATERIALITY, 5-W OVERRIDES, TIER-1 WAIVERS & AUDIT
    # =========================================================================

    @app.get("/fdi-core/v1/admin/materiality-policy", response_model=MaterialityPolicyConfig, tags=["Governance"])
    def get_materiality_policy(request: Request) -> MaterialityPolicyConfig:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="materiality:configure", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        return MaterialityPolicyConfig(materiality_threshold_pct=container.analyst.get_materiality_threshold_pct(tenant.tenant_id))

    @app.put("/fdi-core/v1/admin/materiality-policy", response_model=MaterialityPolicyConfig, tags=["Governance"])
    def update_materiality_policy(payload: MaterialityPolicyConfig, request: Request) -> MaterialityPolicyConfig:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="materiality:configure", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        pct = container.analyst.set_materiality_threshold_pct(tenant.tenant_id, payload.materiality_threshold_pct)
        container.analyst.append_audit_entry(
            tenant.tenant_id,
            case_id=None,
            entity_type="MATERIALITY_POLICY",
            entity_id=tenant.tenant_id,
            who_actor_id=actor.sub,
            who_role=min(actor.roles) if actor.roles else "ADMIN",
            old_value=None,
            new_value=str(pct),
            why_rationale="Updated configurable peer-FS override materiality threshold.",
            where_provenance={"materiality_threshold_pct": pct},
        )
        return MaterialityPolicyConfig(
            materiality_threshold_pct=pct,
            require_peer_for_tier1_fields=payload.require_peer_for_tier1_fields,
            require_peer_for_bcr_inputs=payload.require_peer_for_bcr_inputs,
        )

    @app.post("/fdi-core/v1/cases/{case_id}/overrides", response_model=OverrideResponse, tags=["Analyst Trust"])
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
        _authorize(container, plane="tenant", action="override:submit", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        require_if_match_version(if_match, case.row_version)
        idem = _require_idempotency_key(idempotency_key)
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=f"POST:/fdi-core/v1/cases/{case_id}/overrides",
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return OverrideResponse(**cached_body)

        try:
            _parse_decimal(payload.new_value, field_label="new_value")
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            target_p = next((p for p in periods if p.period_label == payload.period_label), None)
            if target_p is None:
                raise FdiProblemError(status=404, error_code="PERIOD_NOT_FOUND", title="Not Found", detail=f"Period '{payload.period_label}' not found.")

            old_val = target_p.extracted_fields.get(payload.field_id)
            failed_t1_fields = _failed_tier1_fields(target_p)

            threshold_pct = container.analyst.get_materiality_threshold_pct(tenant.tenant_id)
            is_material, reasons = evaluate_override_materiality(
                field_id=payload.field_id,
                old_value=old_val,
                new_value=payload.new_value,
                failed_tier1_affected_fields=failed_t1_fields,
                threshold_pct=threshold_pct,
            )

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
                    target_entity_id=f"{case_id}:{payload.period_label}:{payload.field_id}",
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
                    maker_role="FINANCIAL_SPECIALIST",
                    bundle_override_actors=(actor.sub,),
                )
                approval_id = appr.approval_id
                status_out = "PENDING_PEER_APPROVAL"
                lock_tier = "PEER_DUAL_CONTROL"
                new_case_ver = case.row_version
                http_code = 202
            else:
                target_p.extracted_fields[payload.field_id] = payload.new_value
                _, new_case_ver = _recalculate_case_periods(container, tenant.tenant_id, case_id, periods=periods)
                status_out = "APPLIED"
                lock_tier = "SPECIALIST"
                http_code = 200

            audit = container.analyst.append_audit_entry(
                tenant.tenant_id,
                case_id=case_id,
                entity_type="FIELD_OVERRIDE",
                entity_id=approval_id or case_id,
                who_actor_id=actor.sub,
                who_role="FINANCIAL_SPECIALIST",
                old_value=old_val,
                new_value=payload.new_value,
                why_rationale=payload.why_rationale,
                where_provenance={"period_label": payload.period_label, "field_id": payload.field_id, "reasons": reasons, **payload.where_provenance},
                materiality_flag=is_material,
            )

            out = OverrideResponse(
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
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/overrides",
                key=idem,
                status_code=http_code,
                body=out.model_dump(),
            )
            response.status_code = http_code
            response.headers["ETag"] = f'"{new_case_ver}"'
            return out
        except Exception:
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/overrides",
                key=idem,
                status_code=500,
                body={},
            )
            raise

    @app.post("/fdi-core/v1/cases/{case_id}/waivers", response_model=Tier1WaiverResponse, status_code=202, tags=["Analyst Trust"])
    def submit_tier1_waiver(
        case_id: str,
        payload: Tier1WaiverRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        if_match: str | None = Header(default=None, alias="If-Match"),
    ) -> Tier1WaiverResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(container, plane="tenant", action="override:submit", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        require_if_match_version(if_match, case.row_version)
        idem = _require_idempotency_key(idempotency_key)
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=f"POST:/fdi-core/v1/cases/{case_id}/waivers",
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return Tier1WaiverResponse(**cached_body)

        try:
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            target_p = next((p for p in periods if p.period_label == payload.period_label), None)
            if target_p is None:
                raise FdiProblemError(status=404, error_code="PERIOD_NOT_FOUND", title="Not Found", detail=f"Period '{payload.period_label}' not found.")
            checks_list = _period_checks(target_p)
            target_chk = next((c for c in checks_list if c.get("check_id") == payload.check_id), None)
            if target_chk is None or target_chk.get("status") != "FAILED":
                raise FdiProblemError(status=409, error_code="CHECK_NOT_FAILED", title="Conflict", detail=f"Tier-1 check {payload.check_id} is not currently FAILED.")

            target_chk["status"] = "PENDING_WAIVER"
            target_p.validation_report["checks"] = checks_list
            container.cases.save_period_financials(tenant.tenant_id, case_id, periods)

            appr = container.analyst.create_approval_request(
                tenant.tenant_id,
                case_id=case_id,
                portfolio_id=case.portfolio_id,
                request_type="TIER1_WAIVER",
                required_checker_role="FINANCIAL_SPECIALIST",
                target_entity_type="VALIDATION_CHECK",
                target_entity_id=f"{case_id}:{payload.period_label}:{payload.check_id}",
                diff_summary={
                    "period_label": payload.period_label,
                    "check_id": payload.check_id,
                    "why_rationale": payload.why_rationale,
                    "waiver_document_id": payload.waiver_document_id,
                    "where_provenance": payload.where_provenance,
                },
                maker_actor_id=actor.sub,
                maker_role="FINANCIAL_SPECIALIST",
                bundle_override_actors=(actor.sub,),
            )
            audit = container.analyst.append_audit_entry(
                tenant.tenant_id,
                case_id=case_id,
                entity_type="TIER1_WAIVER_REQUEST",
                entity_id=appr.approval_id,
                who_actor_id=actor.sub,
                who_role="FINANCIAL_SPECIALIST",
                old_value="FAILED",
                new_value="PENDING_WAIVER",
                why_rationale=payload.why_rationale,
                where_provenance={"period_label": payload.period_label, "check_id": payload.check_id, **payload.where_provenance},
                materiality_flag=True,
            )
            out = Tier1WaiverResponse(
                case_id=case_id,
                period_label=payload.period_label,
                check_id=payload.check_id,
                status="PENDING_WAIVER",
                approval_id=appr.approval_id,
                audit_chain_seq=audit.chain_seq,
                audit_entry_hash=audit.entry_hash,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/waivers",
                key=idem,
                status_code=202,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/waivers",
                key=idem,
                status_code=500,
                body={},
            )
            raise

    @app.get("/fdi-core/v1/cases/{case_id}/audit-log", response_model=AuditLogListResponse, tags=["Analyst Trust"])
    def list_case_audit_log(
        case_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> AuditLogListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(container, plane="tenant", action="audit:read", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        entries = [_to_audit_dto(e) for e in container.analyst.list_audit_entries(tenant.tenant_id, case_id=case_id)]
        valid, _cnt = container.analyst.verify_audit_chain(tenant.tenant_id)
        page, next_cur = paginate_items(entries, limit=limit, cursor=cursor)
        return AuditLogListResponse(entries=page, chain_valid=valid, next_cursor=next_cur)

    # =========================================================================
    # GROUP 8: UNIFIED 4-EYES APPROVAL INBOX (PEER-FS & CRO)
    # =========================================================================

    @app.get("/fdi-core/v1/approvals/pending", response_model=ApprovalListResponse, tags=["Approvals"])
    def list_pending_approvals(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> ApprovalListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="approval:read", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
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

    @app.post("/fdi-core/v1/approvals/{approval_id}/decide", response_model=ApprovalRequestResponse, tags=["Approvals"])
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
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        req_hash = _canonical_hash({"approval_id": approval_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=f"POST:/fdi-core/v1/approvals/{approval_id}/decide",
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return ApprovalRequestResponse(**cached_body)

        try:
            checker_role = appr.required_checker_role
            decided = container.analyst.decide_approval(
                tenant.tenant_id,
                approval_id,
                decision=payload.decision,
                checker_actor_id=actor.sub,
                checker_role=checker_role,
                rationale=payload.rationale,
            )

            # Apply approved mutation atomically & emit CloudEvent
            if decided.status == "APPROVED" and decided.case_id is not None:
                diff = decided.diff_summary
                periods = container.cases.get_case_financials(tenant.tenant_id, decided.case_id)
                target_p = next((p for p in periods if p.period_label == diff.get("period_label")), None)
                if decided.request_type == "MATERIAL_OVERRIDE" and target_p is not None:
                    src_act = diff.get("source_action")
                    if src_act == "ROW_REMAP":
                        for chg in diff.get("field_changes") or []:
                            target_p.extracted_fields[str(chg["field_id"])] = str(chg["new_value"])
                        _recalculate_case_periods(container, tenant.tenant_id, decided.case_id, periods=periods)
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
                            container.analyst.save_row_mappings(tenant.tenant_id, recs)
                        if diff.get("propose_synonym") and (diff.get("field_changes") or []):
                            first_fid = str(diff["field_changes"][0]["field_id"])
                            container.analyst.create_approval_request(
                                tenant.tenant_id,
                                case_id=decided.case_id,
                                portfolio_id=decided.portfolio_id,
                                request_type="SYNONYM_PROMOTE",
                                required_checker_role="CREDIT_RISK_OFFICER",
                                target_entity_type="CANONICAL_SYNONYM",
                                target_entity_id=first_fid,
                                diff_summary={
                                    "field_id": first_fid,
                                    "proposed_synonym": diff.get("synonym_label"),
                                    "rationale": diff.get("why_rationale"),
                                },
                                maker_actor_id=decided.maker_actor_id,
                                maker_role=decided.maker_role,
                            )
                    elif src_act == "CONFLICT_RESOLUTION":
                        container.analyst.resolve_conflict_card(
                            tenant.tenant_id,
                            str(diff["conflict_id"]),
                            chosen_candidate_idx=int(diff["chosen_candidate_idx"]),
                            rationale=str(diff.get("why_rationale") or payload.rationale),
                            actor_id=decided.maker_actor_id,
                        )
                        fid = str(diff["field_id"])
                        target_p.extracted_fields[fid] = str(diff["new_value"])
                        _recalculate_case_periods(container, tenant.tenant_id, decided.case_id, periods=periods)
                    else:
                        fid = str(diff["field_id"])
                        target_p.extracted_fields[fid] = str(diff["new_value"])
                        _recalculate_case_periods(container, tenant.tenant_id, decided.case_id, periods=periods)
                elif decided.request_type == "TIER1_WAIVER" and target_p is not None:
                    checks_list = _period_checks(target_p)
                    for chk in checks_list:
                        if chk.get("check_id") == diff.get("check_id"):
                            chk["status"] = "WAIVED"
                            chk["waived_by_actor_id"] = actor.sub
                            chk["waiver_rationale"] = payload.rationale
                    target_p.validation_report["checks"] = checks_list
                    container.cases.save_period_financials(tenant.tenant_id, decided.case_id, periods)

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
                )
                _emit_outbox_and_deliver(
                    container,
                    tenant,
                    event_type="fdi.override.approved" if decided.request_type == "MATERIAL_OVERRIDE" else "fdi.waiver.approved",
                    subject_id=decided.case_id,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": decided.approval_id, "request_type": decided.request_type, "checker": actor.sub},
                )
            elif decided.status == "REJECTED" and decided.case_id is not None and decided.request_type == "TIER1_WAIVER":
                diff = decided.diff_summary
                periods = container.cases.get_case_financials(tenant.tenant_id, decided.case_id)
                target_p = next((p for p in periods if p.period_label == diff.get("period_label")), None)
                if target_p is not None:
                    checks_list = _period_checks(target_p)
                    for chk in checks_list:
                        if chk.get("check_id") == diff.get("check_id") and chk.get("status") == "PENDING_WAIVER":
                            chk["status"] = "FAILED"
                    target_p.validation_report["checks"] = checks_list
                    container.cases.save_period_financials(tenant.tenant_id, decided.case_id, periods)

            out = _to_approval_dto(decided)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/approvals/{approval_id}/decide",
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/approvals/{approval_id}/decide",
                key=idem,
                status_code=500,
                body={},
            )
            raise

    @app.post("/fdi-core/v1/approvals/{approval_id}/cancel", response_model=ApprovalRequestResponse, tags=["Approvals"])
    def cancel_approval_request(approval_id: str, request: Request) -> ApprovalRequestResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        appr = container.analyst.get_approval(tenant.tenant_id, approval_id)
        if appr is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Approval request not found.")
        _authorize(container, plane="tenant", action="approval:read", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=appr.portfolio_id, correlation_id=request.state.correlation_id)
        cancelled = container.analyst.cancel_approval(tenant.tenant_id, approval_id, maker_actor_id=actor.sub)
        return _to_approval_dto(cancelled)

    # =========================================================================
    # GROUP 2B & 3B: COUNTERPARTY CARRY-OVER, MISSING DOCS & PDF VIEWER URL
    # =========================================================================

    @app.get("/fdi-core/v1/cases/{case_id}/carry-over/preview", response_model=CarryOverPreviewResponse, tags=["Carry-Over"])
    def preview_carry_over(case_id: str, request: Request) -> CarryOverPreviewResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(container, plane="tenant", action="case:read", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        latest = container.analyst.get_latest_counterparty_snapshot(tenant.tenant_id, case.counterparty_id)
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

    @app.post("/fdi-core/v1/cases/{case_id}/carry-over/apply", response_model=CarryOverApplyResponse, tags=["Carry-Over"])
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
        _authorize(container, plane="tenant", action="carry_over:apply", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        require_if_match_version(if_match, case.row_version)
        idem = _require_idempotency_key(idempotency_key)
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=f"POST:/fdi-core/v1/cases/{case_id}/carry-over/apply",
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return CarryOverApplyResponse(**cached_body)

        try:
            latest = container.analyst.get_latest_counterparty_snapshot(tenant.tenant_id, case.counterparty_id)
            if latest is None:
                raise FdiProblemError(status=404, error_code="NO_VERIFIED_SNAPSHOT", title="Not Found", detail="No prior Verified Snapshot exists for this counterparty.")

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
                )
                carried.append(plabel)

            if carried:
                _, new_ver = _recalculate_case_periods(container, tenant.tenant_id, case_id, periods=list(existing_periods.values()))
            else:
                new_ver = container.cases.bump_case_row_version(tenant.tenant_id, case_id)
            container.analyst.append_audit_entry(
                tenant.tenant_id,
                case_id=case_id,
                entity_type="CARRY_OVER",
                entity_id=latest.snapshot_id,
                who_actor_id=actor.sub,
                who_role="FINANCIAL_SPECIALIST",
                old_value=None,
                new_value=json.dumps({"periods": carried, "fields_copied": fields_copied}),
                why_rationale=f"Carried over verified historical periods {carried} from snapshot v{latest.snapshot_version}.",
                where_provenance={"source_snapshot_id": latest.snapshot_id, "periods": carried},
            )
            _emit_outbox_and_deliver(
                container,
                tenant,
                event_type="fdi.case.carry_over_applied",
                subject_id=case_id,
                correlation_id=request.state.correlation_id,
                data={"case_id": case_id, "source_snapshot_id": latest.snapshot_id, "periods": carried},
            )
            out = CarryOverApplyResponse(
                case_id=case_id,
                source_snapshot_id=latest.snapshot_id,
                carried_periods=carried,
                fields_copied=fields_copied,
                case_row_version=new_ver,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/carry-over/apply",
                key=idem,
                status_code=200,
                body=out.model_dump(),
            )
            response.headers["ETag"] = f'"{new_ver}"'
            return out
        except Exception:
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/carry-over/apply",
                key=idem,
                status_code=500,
                body={},
            )
            raise

    @app.get("/fdi-core/v1/cases/{case_id}/missing-documents", response_model=MissingDocListResponse, tags=["Documents"])
    def list_missing_documents(
        case_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> MissingDocListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(container, plane="tenant", action="case:read", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        items = [_to_missing_dto(m) for m in container.analyst.list_missing_docs(tenant.tenant_id, case_id)]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return MissingDocListResponse(case_id=case_id, missing_documents=page, next_cursor=next_cur)

    @app.post("/fdi-core/v1/cases/{case_id}/missing-documents", response_model=MissingDocResponse, status_code=201, tags=["Documents"])
    def create_missing_document(case_id: str, payload: MissingDocCreateRequest, request: Request) -> MissingDocResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(container, plane="tenant", action="missing_doc:manage", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        rec = container.analyst.create_missing_doc(
            tenant.tenant_id,
            case_id=case_id,
            period_label=payload.period_label,
            required_doc_category=payload.required_doc_category,
            reason=payload.reason,
        )
        return _to_missing_dto(rec)

    @app.patch("/fdi-core/v1/cases/{case_id}/missing-documents/{missing_doc_id}", response_model=MissingDocResponse, tags=["Documents"])
    def patch_missing_document(
        case_id: str,
        missing_doc_id: str,
        payload: MissingDocPatchRequest,
        request: Request,
    ) -> MissingDocResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = _load_case_or_404(tenant.tenant_id, case_id)
        _authorize(container, plane="tenant", action="missing_doc:manage", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        rec = container.analyst.patch_missing_doc(
            tenant.tenant_id,
            missing_doc_id,
            status=payload.status,
            resolved_document_id=payload.resolved_document_id,
            reason=payload.reason,
        )
        return _to_missing_dto(rec)

    # =========================================================================
    # GROUP 6: VERIFIED SNAPSHOT FREEZE (S3 OBJECT LOCK GOVERNANCE 1Y) & EXPORT
    # =========================================================================

    @app.post("/fdi-core/v1/cases/{case_id}/snapshots/freeze", response_model=SnapshotResponse, status_code=201, tags=["Snapshots"])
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
        _authorize(container, plane="tenant", action="snapshot:freeze", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=case.portfolio_id, correlation_id=request.state.correlation_id)
        require_step_up_mfa(actor)
        require_if_match_version(if_match, case.row_version)
        idem = _require_idempotency_key(idempotency_key)
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id,
            principal=actor.sub,
            endpoint=f"POST:/fdi-core/v1/cases/{case_id}/snapshots/freeze",
            key=idem,
            request_hash=req_hash,
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return SnapshotResponse(**cached_body)

        try:
            periods = container.cases.get_case_financials(tenant.tenant_id, case_id)
            if not periods:
                raise FdiProblemError(status=409, error_code="NO_FINANCIAL_PERIODS", title="Conflict", detail="Cannot freeze a Verified Snapshot without calculated financial periods.")

            # Enforce Verified Snapshot Exit Rule: 0 unwaived Tier-1 blockers, 0 OPEN conflicts, 0 PENDING approvals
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

            dmn_sha = str(periods[-1].dmn_xml_sha256 or container.dmn_models.get_active_neutral_baseline(tenant.tenant_id).xml_sha256)
            snap_payload: dict[str, Any] = {
                "case_id": case_id,
                "counterparty_id": case.counterparty_id,
                "portfolio_id": case.portfolio_id,
                "pinned_case_row_version": case.row_version,
                "neutral_dmn_sha256": dmn_sha,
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
                        "field_bboxes": p.field_bboxes,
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

            # Write S3 Object Lock anchor FIRST (GOVERNANCE mode, 1-year retention for MVP)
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

            snap = container.analyst.save_verified_snapshot(
                tenant.tenant_id,
                counterparty_id=case.counterparty_id,
                case_id=case_id,
                portfolio_id=case.portfolio_id,
                pinned_case_row_version=case.row_version,
                periods_covered=[p.period_label for p in periods],
                neutral_dmn_sha256=dmn_sha,
                payload=snap_payload,
                payload_sha256=payload_sha,
                s3_anchor_uri=anchor_uri,
                retention_until=retention_until,
                sealed_by_actor_id=actor.sub,
                signoff_note=payload.signoff_note,
            )
            container.cases.bump_case_row_version(tenant.tenant_id, case_id)
            container.analyst.append_audit_entry(
                tenant.tenant_id,
                case_id=case_id,
                entity_type="VERIFIED_SNAPSHOT_FROZEN",
                entity_id=snap.snapshot_id,
                who_actor_id=actor.sub,
                who_role="FINANCIAL_SPECIALIST",
                old_value=None,
                new_value=payload_sha,
                why_rationale=payload.signoff_note,
                where_provenance={"s3_anchor_uri": anchor_uri, "object_lock_mode": SNAPSHOT_OBJECT_LOCK_MODE, "retention_until": retention_until},
            )
            _emit_outbox_and_deliver(
                container,
                tenant,
                event_type="fdi.snapshot.frozen",
                subject_id=snap.snapshot_id,
                correlation_id=request.state.correlation_id,
                data={"snapshot_id": snap.snapshot_id, "case_id": case_id, "counterparty_id": case.counterparty_id, "payload_sha256": payload_sha},
            )
            out = _to_snapshot_dto(snap)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/snapshots/freeze",
                key=idem,
                status_code=201,
                body=out.model_dump(),
            )
            return out
        except Exception:
            container.idempotency.complete(
                tenant_id=tenant.tenant_id,
                principal=actor.sub,
                endpoint=f"POST:/fdi-core/v1/cases/{case_id}/snapshots/freeze",
                key=idem,
                status_code=500,
                body={},
            )
            raise

    @app.get("/fdi-core/v1/snapshots", response_model=SnapshotListResponse, tags=["Snapshots"])
    def list_snapshots(
        request: Request,
        counterparty_id: str | None = Query(default=None),
        case_id: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> SnapshotListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="snapshot:read", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        snaps = container.analyst.list_snapshots(tenant.tenant_id, counterparty_id=counterparty_id, case_id=case_id)
        if "AUDITOR" not in actor.roles:
            snaps = [s for s in snaps if s.portfolio_id in actor.allowed_portfolios]
        dtos = [_to_snapshot_dto(s) for s in snaps]
        page, next_cur = paginate_items(dtos, limit=limit, cursor=cursor)
        return SnapshotListResponse(snapshots=page, next_cursor=next_cur)

    @app.get("/fdi-core/v1/snapshots/{snapshot_id}/export", response_model=SnapshotExportResponse, tags=["Snapshots"])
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
        _authorize(container, plane="tenant", action="snapshot:read", actor=actor, tenant_slug=tenant.tenant_slug, portfolio_id=snap.portfolio_id, correlation_id=request.state.correlation_id)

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

        container.analyst.append_audit_entry(
            tenant.tenant_id,
            case_id=snap.case_id,
            entity_type="SNAPSHOT_EXPORTED",
            entity_id=snap.snapshot_id,
            who_actor_id=actor.sub,
            who_role=min(actor.roles) if actor.roles else "FINANCIAL_SPECIALIST",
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
    # GROUP 1B: SSRF-SAFE STANDARD WEBHOOKS & OUTBOX DLQ REDELIVER
    # =========================================================================

    @app.get("/fdi-core/v1/admin/webhooks", response_model=WebhookListResponse, tags=["Webhooks"])
    def list_webhooks(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> WebhookListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="webhook:manage", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        items = [_to_webhook_dto(w) for w in container.analyst.list_webhooks(tenant.tenant_id)]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return WebhookListResponse(subscriptions=page, next_cursor=next_cur)

    @app.post("/fdi-core/v1/admin/webhooks", response_model=WebhookResponse, status_code=201, tags=["Webhooks"])
    def create_webhook(payload: WebhookCreateRequest, request: Request) -> WebhookResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="webhook:manage", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        container.events.validate_target_url(payload.target_url)
        secret_ref = container.secrets.put_secret(
            derive_secret_path(tenant.tenant_id, "webhooks", f"sub_{hashlib.sha256(payload.target_url.encode()).hexdigest()[:12]}_v1"),
            payload.signing_secret,
        )
        sub = container.analyst.create_webhook(
            tenant.tenant_id,
            target_url=payload.target_url,
            event_types=payload.event_types,
            active_secret_ref=secret_ref,
        )
        return _to_webhook_dto(sub)

    @app.post("/fdi-core/v1/admin/webhooks/{subscription_id}/rotate-secret", response_model=WebhookResponse, tags=["Webhooks"])
    def rotate_webhook_secret(
        subscription_id: str,
        payload: WebhookRotateSecretRequest,
        request: Request,
    ) -> WebhookResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="webhook:manage", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        new_ref = container.secrets.put_secret(
            derive_secret_path(tenant.tenant_id, "webhooks", f"sub_{subscription_id[:12]}_rot_{int(datetime.now(UTC).timestamp())}"),
            payload.new_signing_secret,
        )
        sub = container.analyst.rotate_webhook_secret(tenant.tenant_id, subscription_id, new_secret_ref=new_ref)
        return _to_webhook_dto(sub)

    @app.get("/fdi-core/v1/admin/outbox", response_model=OutboxListResponse, tags=["Webhooks"])
    def list_outbox_events(
        request: Request,
        status: Literal["PENDING", "DELIVERED", "DEAD_LETTER"] | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> OutboxListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="webhook:manage", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        items = [_to_outbox_dto(e) for e in container.analyst.list_outbox_events(tenant.tenant_id, status=status)]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return OutboxListResponse(events=page, next_cursor=next_cur)

    @app.post("/fdi-core/v1/admin/outbox/{event_id}/redeliver", response_model=OutboxRedeliverResponse, tags=["Webhooks"])
    def redeliver_outbox_event(event_id: str, request: Request) -> OutboxRedeliverResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="webhook:manage", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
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
        ok_all = True
        last_code: int | None = None
        last_err: str | None = None
        for sub in subs:
            secrets = [s for s in (container.secrets.get_secret(sub.active_secret_ref), container.secrets.get_secret(sub.previous_secret_ref) if sub.previous_secret_ref else None) if s]
            ok, code, err = container.events.deliver(target_url=sub.target_url, webhook_id=ev.event_id, cloudevent=ev.cloudevent, secrets=secrets)
            last_code = code
            if not ok:
                ok_all = False
                last_err = err
        updated = container.analyst.update_outbox_delivery(
            tenant.tenant_id,
            ev.event_id,
            delivery_status="DELIVERED" if ok_all else "DEAD_LETTER",
            attempts=ev.attempts + 1,
            last_error=last_err,
        )
        return OutboxRedeliverResponse(
            event_id=updated.event_id,
            delivery_status=updated.delivery_status,  # type: ignore[arg-type]
            attempts=updated.attempts,
            http_status=last_code,
            last_error=updated.last_error,
        )

    # =========================================================================
    # P1-3: INTEGRATION_CLIENT BANK SYSTEMS — PER-TENANT KEYCLOAK (`private_key_jwt`)
    # Bank systems obtain short-lived tokens directly from the tenant Keycloak realm
    # (client_credentials + Signed JWT client authentication). Keycloak enforces
    # assertion `jti` single-use; this API only verifies the resulting access token.
    # =========================================================================

    @app.post("/fdi-core/v1/admin/machine-clients", response_model=MachineClientResponse, status_code=201, tags=["Machine Auth"])
    def register_machine_client(
        payload: MachineClientCreateRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> MachineClientResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, plane="tenant", action="machine_client:manage", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        require_step_up_mfa(actor)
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
            if payload.public_key_pem is not None:
                spki_b64 = _validate_bank_public_key(payload.public_key_pem, payload.signing_alg)
            jwks_url = validate_egress_url(payload.jwks_url) if payload.jwks_url is not None else None
            spec = IntegrationClientSpec(
                realm=tenant.keycloak_realm,
                tenant_slug=tenant.tenant_slug,
                client_id=payload.client_id,
                signing_alg=payload.signing_alg,
                allowed_portfolios=tuple(sorted(set(payload.allowed_portfolios))),
                scopes=tuple(payload.scopes),
                public_key_spki_b64=spki_b64,
                jwks_url=jwks_url,
            )
            result = container.idp.upsert_integration_client(spec, replace_existing=payload.replace_existing_key)
            key_fp = hashlib.sha256((spki_b64 or jwks_url or "").encode("utf-8")).hexdigest()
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
                    "key_source": "JWKS_URL" if jwks_url else "PUBLIC_KEY",
                    "key_sha256": key_fp,
                    "allowed_portfolios": list(spec.allowed_portfolios),
                }),
                why_rationale="Registered bank-system INTEGRATION_CLIENT in tenant Keycloak realm (private_key_jwt)."
                if result.created
                else "Rotated bank-system INTEGRATION_CLIENT signing key in tenant Keycloak realm.",
                where_provenance={"realm": result.realm, "client_id": payload.client_id},
            )
            out = MachineClientResponse(
                client_id=result.client_id,
                tenant_slug=tenant.tenant_slug,
                realm=result.realm,
                signing_alg=payload.signing_alg,
                key_source="JWKS_URL" if jwks_url else "PUBLIC_KEY",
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
