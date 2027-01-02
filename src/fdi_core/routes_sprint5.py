"""Sprint 5 Governance FastAPI Routes:
- Jurisdiction Baseline Packs (NL -> UK -> DE) + Upgrade Diff & CRO 4-Eyes (S5-2)
- Configurable Benchmark Test Cases & Champion-vs-Challenger (S5-3 / §9D)
- Multilingual Policy RAG <= 250 MiB Presigned Upload & Search (S5-4 / P1-8)
- Async Policy Overlay Toggle & Recalc (`PATCH /cases/{id}/overlay` -> 202 Accepted) (S5-5)
- Immutable DB Prompt Registry & Eval/Red-Team Gate (S5-6)
- Post-Go-Live `CONFIG_CHANGE` 4-Eyes Staging (Item 5)
- Security/SBOM Monitor, KPIs, Audited Export & DORA Exit Export (S5-8)
- Platform Lifecycle Suspend / Offboard (Retention Gate) / Break-Glass (P1-5)
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src.fdi_core.adapters.kie_dmn_adapter import validate_dmn_xml_safe
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.schemas.governance import (
    AuditExportResponse,
    BaselinePackCloneRequest,
    BaselinePackDetailResponse,
    BaselinePackListResponse,
    BaselinePackSummary,
    BaselinePackUpgradeRequest,
    BaselinePackUpgradeResponse,
    BenchmarkPinSnapshotRequest,
    BenchmarkProfileCreateRequest,
    BenchmarkSuiteConfigRequest,
    BenchmarkSuiteResponse,
    BenchmarkSynthesizeRequest,
    BenchmarkSynthesizeResponse,
    BenchmarkTestCaseItem,
    BreakGlassRequest,
    BreakGlassResponse,
    CaseOverlayAcceptedResponse,
    CaseOverlayPatchRequest,
    ConfigChangePendingResponse,
    DmnModelSubmitRequest,
    DmnModelSubmitResponse,
    ExitExportRequest,
    ExitExportResponse,
    KpiMetricsResponse,
    KpiMetricSummary,
    PolicyPackConfirmRequest,
    PolicyPackConfirmResponse,
    PolicyPackListResponse,
    PolicyPackSubmitRequest,
    PolicyPackSubmitResponse,
    PolicyPackSummary,
    PolicyPackUploadIntentRequest,
    PolicyPackUploadIntentResponse,
    PolicyRagSearchHit,
    PolicyRagSearchRequest,
    PolicyRagSearchResponse,
    PromptDraftCreateRequest,
    PromptEvaluateResponse,
    PromptGovernanceSubmissionResponse,
    PromptListResponse,
    PromptRecordResponse,
    PromptRollbackRequest,
    PromptSubmitRequest,
    SecuritySbomResponse,
    SecurityVulnerabilitiesResponse,
    TenantActiveBaselineResponse,
    TenantLifecycleActionRequest,
    TenantLifecycleActionResponse,
    VulnerabilityItem,
)
from src.fdi_core.security.auth import require_step_up_mfa, resolve_host_tenant
from src.fdi_core.security.http_guards import paginate_items, require_if_match_version
from src.fdi_core.validation.baseline_packs import (
    BASELINE_PACK_SPECS,
    BASELINE_PACKS_BY_KEY,
    diff_dmn_xml,
    merge_dmn_xml_preserving_tenant_edits,
)
from src.fdi_core.validation.benchmark_and_prompts import (
    auto_assign_golden_vectors,
    evaluate_prompt_candidate,
    synthesize_benchmark_candidates,
    validate_and_score_benchmark_profile,
)

if TYPE_CHECKING:
    from src.fdi_core.main import AppContainer


class ConfigChangeSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    target_entity_type: Literal["STORAGE_CONFIG", "AI_ENDPOINT", "WEBHOOK_SUBSCRIPTION", "MACHINE_CLIENT"]
    action: Literal["UPSERT", "DELETE", "ROTATE_SECRET", "DISABLE"]
    target_id: str | None = Field(default=None, max_length=120)
    role: Literal["PARSER", "LLM", "VLM", "EMBEDDING"] | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    rationale: str = Field(..., min_length=5, max_length=1000)


def register_sprint5_routes(app: FastAPI, container: AppContainer) -> None:
    """Mount all Sprint 5 Governance, Baseline Pack, Policy RAG, Prompt, SBOM/KPI & Platform routes."""
    from src.fdi_core.main import _hash_payload as _canonical_hash
    from src.fdi_core.main import _validate_uuid as _require_idempotency_key
    from src.fdi_core.routes_sprint4 import (
        _actor_role_for,
        _authorize,
        _dispatch_outbox_after_commit,
        _queue_outbox_event_in_tx,
        _require_active_user,
    )

    def _resolve_actor(request: Request) -> Any:
        return container.actor_resolver(request)

    def _tenant_bucket(tenant_id: str) -> str:
        cfg = container.tenants.get_storage_config(tenant_id)
        if cfg and cfg.get("repository_name"):
            return str(cfg["repository_name"])
        return container.default_bucket

    # =========================================================================
    # S5-2: JURISDICTION BASELINE PACKS (NL -> UK -> DE) & DMN CRO SUBMISSION
    # =========================================================================

    @app.get(
        "/fdi-core/v1/admin/baseline-packs",
        response_model=BaselinePackListResponse,
        tags=["Governance Baseline Packs"],
        openapi_extra={"x-fdi-permission": "dmn:read"},
    )
    def list_baseline_packs(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> BaselinePackListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        templates = container.governance.list_platform_templates()
        items: list[BaselinePackSummary] = []
        for t in templates:
            spec = BASELINE_PACKS_BY_KEY.get(t.template_key)
            items.append(
                BaselinePackSummary(
                    template_key=t.template_key,
                    version=t.version,
                    release_tag=t.release_tag,
                    country_code=t.country_code,
                    primary_gaap=t.primary_gaap,
                    effective_from=t.effective_from,
                    effective_to=t.effective_to,
                    display_name=spec.display_name if spec else t.template_key,
                    xml_sha256=t.xml_sha256,
                    source_references=list(t.source_references),
                    synonym_count=sum(len(v) for v in t.synonym_pack.values()),
                    regulatory_notes=spec.regulatory_notes if spec else "",
                )
            )
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return BaselinePackListResponse(packs=page, next_cursor=next_cur)

    @app.get(
        "/fdi-core/v1/admin/baseline-packs/active/current",
        response_model=TenantActiveBaselineResponse,
        tags=["Governance Baseline Packs"],
        openapi_extra={"x-fdi-permission": "dmn:read"},
    )
    def get_active_baseline_pack(request: Request) -> TenantActiveBaselineResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        active = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
        tpl_key = active.platform_template_key or active.model_key
        latest = container.governance.get_platform_template(tpl_key)
        cur_tpl_ver = active.platform_template_version or 1
        cur_rel_tag = active.platform_release_tag or "v1.0.0"

        upgrade_available = False
        diff_preview: dict[str, Any] | None = None
        latest_ver = cur_tpl_ver
        latest_tag = cur_rel_tag
        if latest is not None:
            latest_ver = latest.version
            latest_tag = latest.release_tag
            if latest.version > cur_tpl_ver or latest.xml_sha256 != active.xml_sha256:
                upgrade_available = latest.version > cur_tpl_ver
                if upgrade_available:
                    orig = container.governance.get_platform_template(tpl_key, version=cur_tpl_ver)
                    diff_preview = diff_dmn_xml(
                        active.dmn_xml,
                        latest.dmn_xml,
                        original_base_xml=orig.dmn_xml if orig else None,
                    )

        return TenantActiveBaselineResponse(
            model_id=active.model_id,
            model_key=active.model_key,
            version=active.version,
            xml_sha256=active.xml_sha256,
            status=active.status,
            platform_template_key=tpl_key,
            platform_template_version=cur_tpl_ver,
            platform_release_tag=cur_rel_tag,
            latest_platform_version=latest_ver,
            latest_platform_release_tag=latest_tag,
            upgrade_available=upgrade_available,
            diff_preview=diff_preview,
        )

    @app.get(
        "/fdi-core/v1/admin/baseline-packs/{template_key}",
        response_model=BaselinePackDetailResponse,
        tags=["Governance Baseline Packs"],
        openapi_extra={"x-fdi-permission": "dmn:read"},
    )
    def get_baseline_pack_detail(
        template_key: str,
        request: Request,
        version: int | None = Query(default=None, ge=1),
    ) -> BaselinePackDetailResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        tpl = container.governance.get_platform_template(template_key, version=version)
        if tpl is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Baseline pack not found.")
        spec = BASELINE_PACKS_BY_KEY.get(tpl.template_key)
        return BaselinePackDetailResponse(
            template_key=tpl.template_key,
            version=tpl.version,
            release_tag=tpl.release_tag,
            country_code=tpl.country_code,
            primary_gaap=tpl.primary_gaap,
            effective_from=tpl.effective_from,
            effective_to=tpl.effective_to,
            display_name=spec.display_name if spec else tpl.template_key,
            xml_sha256=tpl.xml_sha256,
            source_references=list(tpl.source_references),
            synonym_count=sum(len(v) for v in tpl.synonym_pack.values()),
            regulatory_notes=spec.regulatory_notes if spec else "",
            dmn_xml=tpl.dmn_xml,
            synonym_pack={k: list(v) for k, v in tpl.synonym_pack.items()},
        )

    @app.post(
        "/fdi-core/v1/admin/baseline-packs/{template_key}/clone",
        status_code=201,
        tags=["Governance Baseline Packs"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def clone_baseline_pack_to_draft(
        template_key: str,
        payload: BaselinePackCloneRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> dict[str, Any]:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:draft",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/baseline-packs/{template_key}/clone"
        req_hash = _canonical_hash({"template_key": template_key, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return cached_body

        try:
            tpl = container.governance.get_platform_template(template_key)
            if tpl is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Baseline pack not found.")
            rec = container.governance.create_dmn_draft_with_lineage(
                tenant.tenant_id,
                model_key=payload.model_key or tpl.template_key,
                layer="NEUTRAL_HEALTH",
                dmn_xml=tpl.dmn_xml,
                xml_sha256=tpl.xml_sha256,
                created_by_actor_id=actor.sub,
                platform_template_key=tpl.template_key,
                platform_template_version=tpl.version,
                platform_release_tag=tpl.release_tag,
            )
            out = {
                "model_id": rec.model_id,
                "model_key": rec.model_key,
                "version": rec.version,
                "status": rec.status,
                "xml_sha256": rec.xml_sha256,
                "platform_template_key": tpl.template_key,
                "platform_template_version": tpl.version,
                "platform_release_tag": tpl.release_tag,
            }
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=201, body=out
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/baseline-packs/upgrade",
        response_model=BaselinePackUpgradeResponse,
        status_code=202,
        tags=["Governance Baseline Packs"],
        openapi_extra={"x-fdi-permission": "dmn:submit"},
    )
    def upgrade_baseline_pack(
        payload: BaselinePackUpgradeRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> BaselinePackUpgradeResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:submit",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/baseline-packs/upgrade"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return BaselinePackUpgradeResponse(**cached_body)

        try:
            active = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
            target_key = payload.target_template_key or active.platform_template_key or active.model_key
            target = container.governance.get_platform_template(target_key, version=payload.target_version)
            if target is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Target platform baseline pack not found.")
            orig_tpl = container.governance.get_platform_template(
                active.platform_template_key or active.model_key,
                version=active.platform_template_version or 1,
            )
            diff_summary = diff_dmn_xml(
                active.dmn_xml,
                target.dmn_xml,
                original_base_xml=orig_tpl.dmn_xml if orig_tpl else None,
            )
            # G-19: Preserve non-conflicting tenant decision edits on top of the upgraded platform XML
            merged_xml, preserved_decisions = merge_dmn_xml_preserving_tenant_edits(
                active.dmn_xml,
                target.dmn_xml,
                original_base_xml=orig_tpl.dmn_xml if orig_tpl else None,
            )
            merged_sha = hashlib.sha256(merged_xml.encode("utf-8")).hexdigest()
            val_res = container.dmn_engine.validate_dmn(merged_xml, correlation_id=request.state.correlation_id)
            if not val_res.valid:
                raise FdiProblemError(
                    status=422,
                    error_code="UPGRADE_DMN_VALIDATION_FAILED",
                    title="Invalid Merged Upgrade DMN",
                    detail="Merged baseline upgrade DMN failed FEEL/XML validation.",
                )

            # G-19: Run mandatory Golden-Vector dry-run before submitting to CRO
            from src.fdi_core.adapters.kie_dmn_adapter import run_golden_dry_run

            dry_run_report = run_golden_dry_run(
                engine=container.dmn_engine,
                candidate_xml=merged_xml,
                baseline_xml=active.dmn_xml,
                correlation_id=request.state.correlation_id,
            )
            dry_run_passed = bool(
                dry_run_report.get("passed", dry_run_report.get("golden_summary", {}).get("failed_vectors", 0) == 0)
            )
            if not dry_run_passed:
                raise FdiProblemError(
                    status=422,
                    error_code="UPGRADE_DRY_RUN_FAILED",
                    title="Baseline Upgrade Dry-Run Failed",
                    detail="Upgraded baseline DMN failed Golden Test-Vector verification.",
                )

            has_conflicts = bool(diff_summary["has_conflicts"])

            def _uow_upgrade(tx: Any) -> tuple[Any, Any | None, list[Any]]:
                draft = container.governance.create_dmn_draft_with_lineage(
                    tenant.tenant_id,
                    model_key=target.template_key,
                    layer="NEUTRAL_HEALTH",
                    dmn_xml=merged_xml,
                    xml_sha256=merged_sha,
                    created_by_actor_id=actor.sub,
                    platform_template_key=target.template_key,
                    platform_template_version=target.version,
                    platform_release_tag=target.release_tag,
                    tx=tx,
                )
                container.dmn_models.save_dry_run_report(tenant.tenant_id, draft.model_id, dry_run_report)
                if has_conflicts:
                    # Keep in DRAFT so Admin resolves conflicting decisions before submitting to CRO
                    return draft, None, []
                container.governance.set_dmn_model_status(
                    tenant.tenant_id, draft.model_id, status="PENDING_APPROVAL", tx=tx
                )
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=None,
                    portfolio_id=None,
                    request_type="DMN_NEUTRAL_EDIT",
                    required_checker_role="CREDIT_RISK_OFFICER",
                    target_entity_type="DMN_MODEL",
                    target_entity_id=draft.model_id,
                    diff_summary={
                        "action": "BASELINE_PACK_UPGRADE",
                        "model_id": draft.model_id,
                        "target_template_key": target.template_key,
                        "target_version": target.version,
                        "target_release_tag": target.release_tag,
                        "preserved_tenant_decisions": preserved_decisions,
                        "dry_run_passed": dry_run_passed,
                        "rationale": payload.rationale,
                        **diff_summary,
                    },
                    maker_actor_id=actor.sub,
                    maker_role=_actor_role_for(actor, ("ADMIN",)),
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.approval.requested",
                    subject_id=draft.model_id,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": appr.approval_id, "request_type": "DMN_NEUTRAL_EDIT", "target_release_tag": target.release_tag},
                    tx=tx,
                )
                return draft, appr, [ev]

            draft, appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_upgrade)
            if events:
                _dispatch_outbox_after_commit(container, tenant, events)

            out = BaselinePackUpgradeResponse(
                draft_model_id=draft.model_id,
                approval_id=appr.approval_id if appr is not None else None,
                status="DRAFT" if has_conflicts else "PENDING_APPROVAL",
                target_template_key=target.template_key,
                target_version=target.version,
                target_release_tag=target.release_tag,
                diff_summary=diff_summary,
                has_conflicts=has_conflicts,
                preserved_tenant_decisions=preserved_decisions,
                dry_run_passed=dry_run_passed,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/dmn-models/{model_id}/submit",
        response_model=DmnModelSubmitResponse,
        status_code=202,
        tags=["FDI Control Center DMN Studio"],
        openapi_extra={"x-fdi-permission": "dmn:submit"},
    )
    def submit_dmn_model_for_cro_approval(
        model_id: str,
        payload: DmnModelSubmitRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> DmnModelSubmitResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:submit",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/dmn-models/{model_id}/submit"
        req_hash = _canonical_hash({"model_id": model_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return DmnModelSubmitResponse(**cached_body)

        try:
            rec = container.dmn_models.get_model(tenant.tenant_id, model_id)
            if rec is None or rec.is_platform_baseline:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Tenant DMN draft not found.")
            if rec.status != "DRAFT":
                raise FdiProblemError(status=409, error_code="DMN_NOT_DRAFT", title="Conflict", detail=f"DMN model is {rec.status}, expected DRAFT.")
            if rec.layer == "NEUTRAL_HEALTH" and not rec.golden_vector_report:
                raise FdiProblemError(
                    status=422,
                    error_code="DRY_RUN_REQUIRED",
                    title="Dry-Run Required",
                    detail="Run POST /admin/dmn-models/{id}/dry-run before submitting to Credit Risk Officer.",
                )
            req_type: Literal["DMN_NEUTRAL_EDIT", "POLICY_PACK_PROMOTE"] = (
                "DMN_NEUTRAL_EDIT" if rec.layer == "NEUTRAL_HEALTH" else "POLICY_PACK_PROMOTE"
            )

            def _uow_submit(tx: Any) -> tuple[Any, list[Any]]:
                container.governance.set_dmn_model_status(
                    tenant.tenant_id, rec.model_id, status="PENDING_APPROVAL", tx=tx
                )
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=None,
                    portfolio_id=None,
                    request_type=req_type,
                    required_checker_role="CREDIT_RISK_OFFICER",
                    target_entity_type="DMN_MODEL",
                    target_entity_id=rec.model_id,
                    diff_summary={
                        "model_id": rec.model_id,
                        "model_key": rec.model_key,
                        "layer": rec.layer,
                        "version": rec.version,
                        "xml_sha256": rec.xml_sha256,
                        "rationale": payload.rationale,
                        "has_dry_run_report": rec.golden_vector_report is not None,
                    },
                    maker_actor_id=actor.sub,
                    maker_role=_actor_role_for(actor, ("ADMIN",)),
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.approval.requested",
                    subject_id=rec.model_id,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": appr.approval_id, "request_type": req_type, "model_id": rec.model_id},
                    tx=tx,
                )
                return appr, [ev]

            appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_submit)
            _dispatch_outbox_after_commit(container, tenant, events)

            out = DmnModelSubmitResponse(
                model_id=rec.model_id,
                approval_id=appr.approval_id,
                request_type=req_type,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    # =========================================================================
    # S5-3 / §9D: CONFIGURABLE BENCHMARK TEST CASES & CHAMPION-VS-CHALLENGER
    # =========================================================================

    @app.get(
        "/fdi-core/v1/admin/benchmark-suite",
        response_model=BenchmarkSuiteResponse,
        tags=["Benchmark Suite"],
        openapi_extra={"x-fdi-permission": "dmn:read"},
    )
    def get_benchmark_suite(request: Request) -> BenchmarkSuiteResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        suite = container.governance.get_benchmark_suite(tenant.tenant_id)
        assigned = auto_assign_golden_vectors(list(suite["target_segments"]))
        return BenchmarkSuiteResponse(
            target_segments=list(suite["target_segments"]),
            dry_run_tolerance_pct=str(suite["dry_run_tolerance_pct"]),
            auto_assigned_golden_count=len(assigned),
            profiles=[BenchmarkTestCaseItem(**p) for p in suite["profiles"]],
        )

    @app.put(
        "/fdi-core/v1/admin/benchmark-suite/config",
        response_model=BenchmarkSuiteResponse,
        tags=["Benchmark Suite"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def update_benchmark_suite_config(
        payload: BenchmarkSuiteConfigRequest,
        request: Request,
    ) -> BenchmarkSuiteResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:draft",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        suite = container.governance.get_benchmark_suite(tenant.tenant_id)
        suite["target_segments"] = list(payload.target_segments)
        suite["dry_run_tolerance_pct"] = payload.dry_run_tolerance_pct
        saved = container.governance.save_benchmark_suite(tenant.tenant_id, suite)
        assigned = auto_assign_golden_vectors(list(saved["target_segments"]))
        return BenchmarkSuiteResponse(
            target_segments=list(saved["target_segments"]),
            dry_run_tolerance_pct=str(saved["dry_run_tolerance_pct"]),
            auto_assigned_golden_count=len(assigned),
            profiles=[BenchmarkTestCaseItem(**p) for p in saved["profiles"]],
        )

    @app.post(
        "/fdi-core/v1/admin/benchmark-suite/profiles",
        response_model=BenchmarkTestCaseItem,
        status_code=201,
        tags=["Benchmark Suite"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def add_custom_benchmark_profile(
        payload: BenchmarkProfileCreateRequest,
        request: Request,
    ) -> BenchmarkTestCaseItem:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:draft",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        active = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
        prof, _ = validate_and_score_benchmark_profile(
            profile_id=str(uuid.uuid4()),
            source="CUSTOM",
            name=payload.name,
            segment=payload.segment,
            country_code=payload.country_code or tenant.country_code,
            raw_inputs=payload.inputs,
            dmn_engine=container.dmn_engine,
            model_key=active.model_key,
            auto_repair=False,
        )
        if not prof["checks_passed"]:
            raise FdiProblemError(
                status=422,
                error_code="BENCHMARK_PROFILE_UNBALANCED",
                title="Accounting Reconciliation Failed",
                detail=f"Custom benchmark profile failed locked Tier-1 checks: {', '.join(prof['failed_check_ids'])}.",
            )
        suite = container.governance.get_benchmark_suite(tenant.tenant_id)
        suite["profiles"] = [*suite["profiles"], prof]
        container.governance.save_benchmark_suite(tenant.tenant_id, suite)
        return BenchmarkTestCaseItem(**prof)

    @app.post(
        "/fdi-core/v1/admin/benchmark-suite/synthesize",
        response_model=BenchmarkSynthesizeResponse,
        tags=["Benchmark Suite"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def synthesize_benchmark_profiles(
        payload: BenchmarkSynthesizeRequest,
        request: Request,
    ) -> BenchmarkSynthesizeResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:draft",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        active = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
        candidates, rejected, repaired = synthesize_benchmark_candidates(
            segment=payload.segment,
            country_code=payload.country_code or tenant.country_code,
            scenario_hint=payload.scenario_hint,
            count=payload.count,
            dmn_engine=container.dmn_engine,
            model_key=active.model_key,
        )
        if payload.auto_pin and candidates:
            suite = container.governance.get_benchmark_suite(tenant.tenant_id)
            suite["profiles"] = [*suite["profiles"], *candidates]
            container.governance.save_benchmark_suite(tenant.tenant_id, suite)
        return BenchmarkSynthesizeResponse(
            candidates=[BenchmarkTestCaseItem(**c) for c in candidates],
            rejected_count=rejected,
            auto_repaired_count=repaired,
        )

    @app.post(
        "/fdi-core/v1/admin/benchmark-suite/pin-snapshot",
        response_model=BenchmarkTestCaseItem,
        status_code=201,
        tags=["Benchmark Suite"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def pin_verified_snapshot_to_benchmark_suite(
        payload: BenchmarkPinSnapshotRequest,
        request: Request,
    ) -> BenchmarkTestCaseItem:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:draft",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        snap = container.analyst.get_snapshot(tenant.tenant_id, payload.snapshot_id)
        if snap is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Verified snapshot not found.")
        snap_payload = snap.payload if isinstance(snap.payload, dict) else {}
        periods = snap_payload.get("periods") or []
        latest_inputs: dict[str, Any] = {}
        if periods and isinstance(periods[-1], dict):
            latest_inputs = dict(periods[-1].get("extracted_fields") or {})
        active = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
        prof, _ = validate_and_score_benchmark_profile(
            profile_id=str(uuid.uuid4()),
            source="PINNED_SNAPSHOT",
            name=payload.label or f"Snapshot v{snap.snapshot_version} ({snap.case_id[:8]})",
            segment="CUSTOM",
            country_code=tenant.country_code,
            raw_inputs=latest_inputs,
            dmn_engine=container.dmn_engine,
            model_key=active.model_key,
            snapshot_id=snap.snapshot_id,
            auto_repair=False,
        )
        suite = container.governance.get_benchmark_suite(tenant.tenant_id)
        suite["profiles"] = [*suite["profiles"], prof]
        container.governance.save_benchmark_suite(tenant.tenant_id, suite)
        return BenchmarkTestCaseItem(**prof)

    @app.delete(
        "/fdi-core/v1/admin/benchmark-suite/profiles/{profile_id}",
        tags=["Benchmark Suite"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def delete_benchmark_profile(profile_id: str, request: Request) -> dict[str, Any]:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="dmn:draft",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        suite = container.governance.get_benchmark_suite(tenant.tenant_id)
        before = len(suite["profiles"])
        suite["profiles"] = [p for p in suite["profiles"] if p.get("profile_id") != profile_id]
        if len(suite["profiles"]) == before:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Benchmark profile not found.")
        container.governance.save_benchmark_suite(tenant.tenant_id, suite)
        return {"deleted": True, "profile_id": profile_id}

    # =========================================================================
    # S5-4 / P1-8: POLICY PACKS (<= 250 MiB PRESIGNED UPLOAD) & POLICY RAG SEARCH
    # =========================================================================

    @app.get(
        "/fdi-core/v1/admin/policy-packs",
        response_model=PolicyPackListResponse,
        tags=["Policy Packs & RAG"],
        openapi_extra={"x-fdi-permission": "policy_pack:read"},
    )
    def list_policy_packs(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> PolicyPackListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="policy_pack:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        packs = container.governance.list_policy_packs(tenant.tenant_id)
        items = [
            PolicyPackSummary(
                policy_pack_id=p.policy_pack_id,
                pack_code=p.pack_code,
                version=p.version,
                document_language=p.document_language,
                effective_from=p.effective_from,
                dmn_model_id=p.dmn_model_id,
                source_document_uris=p.source_document_uris,
                chunk_count=p.chunk_count,
                status=p.status,  # type: ignore[arg-type]
                row_version=p.row_version,
                created_by_actor_id=p.created_by_actor_id,
                approved_by_actor_id=p.approved_by_actor_id,
            )
            for p in packs
        ]
        page, next_cur = paginate_items(items, limit=limit, cursor=cursor)
        return PolicyPackListResponse(policy_packs=page, next_cursor=next_cur)

    @app.post(
        "/fdi-core/v1/admin/policy-packs/upload-intent",
        response_model=PolicyPackUploadIntentResponse,
        status_code=201,
        tags=["Policy Packs & RAG"],
        openapi_extra={"x-fdi-permission": "policy_pack:upload"},
    )
    def create_policy_pack_upload_intent(
        payload: PolicyPackUploadIntentRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> PolicyPackUploadIntentResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="policy_pack:upload",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/policy-packs/upload-intent"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return PolicyPackUploadIntentResponse(**cached_body)

        try:
            dmn_model_id: str | None = None
            if payload.dmn_xml:
                xml_sha, _, _, _, _ = validate_dmn_xml_safe(payload.dmn_xml)
                val = container.dmn_engine.validate_dmn(payload.dmn_xml, correlation_id=request.state.correlation_id)
                if not val.valid:
                    raise FdiProblemError(status=422, error_code="DMN_VALIDATION_FAILED", title="Invalid Policy Overlay DMN", detail="Policy overlay DMN failed validation.")
                dmn_rec = container.governance.create_dmn_draft_with_lineage(
                    tenant.tenant_id,
                    model_key=f"overlay-{payload.pack_code.lower()}",
                    layer="POLICY_OVERLAY",
                    dmn_xml=payload.dmn_xml,
                    xml_sha256=xml_sha,
                    created_by_actor_id=actor.sub,
                )
                dmn_model_id = dmn_rec.model_id

            safe_name = payload.file_name.replace("/", "_").replace("\\", "_")
            obj_key = f"{tenant.tenant_slug}/policy-packs/{payload.pack_code}/{uuid.uuid4()}-{safe_name}"
            bucket = _tenant_bucket(tenant.tenant_id)
            post_policy = container.presigned_storage.create_presigned_post(
                bucket=bucket,
                object_key=obj_key,
                content_type=payload.mime_type,
                max_bytes=262_144_000,  # <= 250 MiB (P1-8)
                sha256_hex=payload.sha256,
                expires_in_s=600,
            )
            pack = container.governance.create_policy_pack(
                tenant.tenant_id,
                pack_code=payload.pack_code,
                document_language=payload.document_language,
                effective_from=payload.effective_from,
                dmn_model_id=dmn_model_id,
                source_document_uris=[
                    {
                        "file_name": payload.file_name,
                        "storage_object_key": obj_key,
                        "sha256": payload.sha256,
                        "size_bytes": payload.size_bytes,
                        "language": payload.document_language,
                    }
                ],
                created_by_actor_id=actor.sub,
            )
            out = PolicyPackUploadIntentResponse(
                policy_pack_id=pack.policy_pack_id,
                pack_code=pack.pack_code,
                version=pack.version,
                storage_object_key=obj_key,
                presigned_post={"url": post_policy.url, "fields": dict(post_policy.fields)},
                max_size_bytes=262_144_000,
                expires_in_seconds=600,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=201, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/policy-packs/{policy_pack_id}/confirm",
        response_model=PolicyPackConfirmResponse,
        status_code=202,
        tags=["Policy Packs & RAG"],
        openapi_extra={"x-fdi-permission": "policy_pack:upload"},
    )
    def confirm_policy_pack_upload(
        policy_pack_id: str,
        payload: PolicyPackConfirmRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> PolicyPackConfirmResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="policy_pack:upload",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/policy-packs/{policy_pack_id}/confirm"
        req_hash = _canonical_hash({"policy_pack_id": policy_pack_id, "storage_object_key": payload.storage_object_key, "sha256": payload.sha256})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return PolicyPackConfirmResponse(**cached_body)

        try:
            pack = container.governance.get_policy_pack(tenant.tenant_id, policy_pack_id)
            if pack is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Policy pack not found.")
            # G-07: Immutable Policy Packs — only DRAFT packs can be confirmed or have DMN/source docs attached
            if pack.status != "DRAFT":
                raise FdiProblemError(
                    status=409,
                    error_code="POLICY_PACK_IMMUTABLE",
                    title="Policy Pack Immutable",
                    detail=f"Policy pack '{pack.pack_code}' v{pack.version} is {pack.status}; create a new DRAFT version instead of modifying an approved or pending pack.",
                )

            # G-15: Verify uploaded S3 object & SHA-256 when confirming a stored policy PDF
            if not payload.inline_text_pages:
                bucket = _tenant_bucket(tenant.tenant_id)
                try:
                    raw_obj = container.presigned_storage.get_object_bytes(
                        bucket=bucket, object_key=payload.storage_object_key
                    )
                except Exception as exc:
                    raise FdiProblemError(
                        status=404,
                        error_code="POLICY_OBJECT_NOT_FOUND",
                        title="Uploaded Policy Object Missing",
                        detail="Confirmed storage_object_key was not found in tenant object storage.",
                    ) from exc
                if not raw_obj:
                    raise FdiProblemError(
                        status=422,
                        error_code="POLICY_OBJECT_EMPTY",
                        title="Empty Policy Document",
                        detail="Uploaded policy document is empty.",
                    )
                actual_sha = hashlib.sha256(raw_obj).hexdigest().lower()
                if actual_sha != payload.sha256.lower():
                    raise FdiProblemError(
                        status=422,
                        error_code="POLICY_OBJECT_SHA_MISMATCH",
                        title="Checksum Mismatch",
                        detail="Uploaded S3 object SHA-256 does not match confirmed sha256.",
                    )

            dmn_model_id = pack.dmn_model_id
            if payload.dmn_xml:
                xml_sha, _, _, _, _ = validate_dmn_xml_safe(payload.dmn_xml)
                val = container.dmn_engine.validate_dmn(payload.dmn_xml, correlation_id=request.state.correlation_id)
                if not val.valid:
                    raise FdiProblemError(status=422, error_code="DMN_VALIDATION_FAILED", title="Invalid Policy Overlay DMN", detail="Policy overlay DMN failed validation.")
                dmn_rec = container.governance.create_dmn_draft_with_lineage(
                    tenant.tenant_id,
                    model_key=f"overlay-{pack.pack_code.lower()}",
                    layer="POLICY_OVERLAY",
                    dmn_xml=payload.dmn_xml,
                    xml_sha256=xml_sha,
                    created_by_actor_id=actor.sub,
                )
                dmn_model_id = dmn_rec.model_id
                container.governance.update_policy_pack_dmn_and_uris(
                    tenant.tenant_id, pack.policy_pack_id, dmn_model_id=dmn_model_id
                )

            job = container.cases.create_job(
                tenant.tenant_id,
                job_type="POLICY_RAG",
                case_id=None,
                document_id=None,
                temporal_workflow_id="pending",
                correlation_id=request.state.correlation_id,
                created_by=actor.sub,
            )
            wf_id = container.governance_workflow.start_policy_rag_workflow(
                tenant_id=tenant.tenant_id,
                tenant_slug=tenant.tenant_slug,
                policy_pack_id=pack.policy_pack_id,
                job_id=job.job_id,
                storage_object_key=payload.storage_object_key,
                file_name=payload.file_name,
                document_language=pack.document_language,
                correlation_id=request.state.correlation_id,
                inline_text_pages=payload.inline_text_pages,
            )
            updated_pack = container.governance.get_policy_pack(tenant.tenant_id, pack.policy_pack_id)
            updated_job = container.cases.get_job(tenant.tenant_id, job.job_id)

            out = PolicyPackConfirmResponse(
                policy_pack_id=pack.policy_pack_id,
                job_id=job.job_id,
                temporal_workflow_id=wf_id,
                status=updated_job.status if updated_job else "QUEUED",
                chunk_count=updated_pack.chunk_count if updated_pack else 0,
                dmn_model_id=dmn_model_id,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/policy-packs/{policy_pack_id}/submit",
        response_model=PolicyPackSubmitResponse,
        status_code=202,
        tags=["Policy Packs & RAG"],
        openapi_extra={"x-fdi-permission": "policy_pack:upload"},
    )
    def submit_policy_pack_for_cro_approval(
        policy_pack_id: str,
        payload: PolicyPackSubmitRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> PolicyPackSubmitResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="policy_pack:upload",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/policy-packs/{policy_pack_id}/submit"
        req_hash = _canonical_hash({"policy_pack_id": policy_pack_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return PolicyPackSubmitResponse(**cached_body)

        try:
            pack = container.governance.get_policy_pack(tenant.tenant_id, policy_pack_id)
            if pack is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Policy pack not found.")
            if pack.status != "DRAFT":
                raise FdiProblemError(status=409, error_code="POLICY_PACK_NOT_DRAFT", title="Conflict", detail=f"Policy pack is {pack.status}, expected DRAFT.")

            def _uow_submit(tx: Any) -> tuple[Any, list[Any]]:
                container.governance.update_policy_pack_dmn_and_uris(
                    tenant.tenant_id, pack.policy_pack_id, status="PENDING_APPROVAL", tx=tx
                )
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=None,
                    portfolio_id=None,
                    request_type="POLICY_PACK_PROMOTE",
                    required_checker_role="CREDIT_RISK_OFFICER",
                    target_entity_type="POLICY_PACK",
                    target_entity_id=pack.policy_pack_id,
                    diff_summary={
                        "policy_pack_id": pack.policy_pack_id,
                        "pack_code": pack.pack_code,
                        "version": pack.version,
                        "document_language": pack.document_language,
                        "dmn_model_id": pack.dmn_model_id,
                        "chunk_count": pack.chunk_count,
                        "rationale": payload.rationale,
                    },
                    maker_actor_id=actor.sub,
                    maker_role=_actor_role_for(actor, ("ADMIN",)),
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.approval.requested",
                    subject_id=pack.policy_pack_id,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": appr.approval_id, "request_type": "POLICY_PACK_PROMOTE", "pack_code": pack.pack_code},
                    tx=tx,
                )
                return appr, [ev]

            appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_submit)
            _dispatch_outbox_after_commit(container, tenant, events)

            out = PolicyPackSubmitResponse(policy_pack_id=pack.policy_pack_id, approval_id=appr.approval_id)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    @app.post(
        "/fdi-core/v1/policy-packs/search",
        response_model=PolicyRagSearchResponse,
        tags=["Policy Packs & RAG"],
        openapi_extra={"x-fdi-permission": "policy_rag:search"},
    )
    def search_policy_rag(
        payload: PolicyRagSearchRequest,
        request: Request,
    ) -> PolicyRagSearchResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="policy_rag:search",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        raw_hits = container.governance.search_policy_rag_chunks(
            tenant.tenant_id,
            query=payload.query,
            policy_pack_id=payload.policy_pack_id,
            document_language=payload.document_language,
            top_k=payload.top_k,
        )
        hits = [
            PolicyRagSearchHit(
                chunk_id=h.chunk_id,
                policy_pack_id=h.policy_pack_id,
                source_file_name=h.source_file_name,
                document_language=h.document_language,
                section_path=h.section_path,
                page_no=h.page_no,
                chunk_index=h.chunk_index,
                score=h.score,
                vector_score=h.vector_score,
                fts_score=h.fts_score,
                snippet=h.snippet,
                citation_label=f"{h.source_file_name}"
                + (f" — {h.section_path}" if h.section_path else "")
                + (f" (p. {h.page_no})" if h.page_no else ""),
            )
            for h in raw_hits
        ]
        if payload.include_regulatory_reference:
            ql = payload.query.lower()
            for spec in BASELINE_PACK_SPECS:
                if any(w in spec.regulatory_notes.lower() or w in spec.display_name.lower() for w in ql.split() if len(w) >= 3):
                    hits.append(
                        PolicyRagSearchHit(
                            chunk_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"regref:{spec.template_key}")),
                            policy_pack_id=f"platform:{spec.template_key}",
                            source_file_name=spec.resource_filename,
                            document_language="en",
                            section_path=spec.display_name,
                            page_no=1,
                            chunk_index=0,
                            score=0.45,
                            vector_score=0.45,
                            fts_score=0.45,
                            snippet=spec.regulatory_notes,
                            citation_label=f"Platform Reference: {spec.display_name} ({spec.release_tag})",
                        )
                    )
            hits = hits[: payload.top_k]
        return PolicyRagSearchResponse(query=payload.query, hits=hits, total_hits=len(hits))

    # =========================================================================
    # S5-5: ASYNC POLICY OVERLAY TOGGLE & RECALCULATION (`PATCH /cases/{id}/overlay`)
    # =========================================================================

    @app.patch(
        "/fdi-core/v1/cases/{case_id}/overlay",
        response_model=CaseOverlayAcceptedResponse,
        status_code=202,
        tags=["Policy Overlay"],
        openapi_extra={"x-fdi-permission": "overlay:toggle"},
    )
    def patch_case_overlay(
        case_id: str,
        payload: CaseOverlayPatchRequest,
        request: Request,
        response: Response,
        if_match: str | None = Header(default=None, alias="If-Match"),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> CaseOverlayAcceptedResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        case = container.cases.get_case(tenant.tenant_id, case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
        _authorize(
            container,
            plane="tenant",
            action="overlay:toggle",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            portfolio_id=case.portfolio_id,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"PATCH:/fdi-core/v1/cases/{case_id}/overlay"
        req_hash = _canonical_hash({"case_id": case_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return CaseOverlayAcceptedResponse(**cached_body)

        try:
            if case.status == "FROZEN":
                raise FdiProblemError(status=409, error_code="CASE_ALREADY_FROZEN", title="Conflict", detail="Frozen cases cannot toggle policy overlay.")
            require_if_match_version(if_match, case.row_version)

            # G-07 + G-13: Enforce ACTIVE-only policy pack & forbid Specialist policy shopping
            pinned_on_case = getattr(case, "pinned_policy_pack_id", None)
            resolved_pack_id: str | None = pinned_on_case
            if payload.policy_pack_id is not None:
                req_pack = container.governance.get_policy_pack(tenant.tenant_id, payload.policy_pack_id)
                if req_pack is None:
                    raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Policy pack not found.")
                if req_pack.status != "ACTIVE":
                    raise FdiProblemError(
                        status=409,
                        error_code="POLICY_PACK_NOT_ACTIVE",
                        title="Policy Pack Not Active",
                        detail=f"Cannot run overlay with policy pack in status '{req_pack.status}'; only CRO-approved ACTIVE packs are permitted.",
                    )
                if pinned_on_case and payload.policy_pack_id != pinned_on_case:
                    raise FdiProblemError(
                        status=403,
                        error_code="POLICY_PACK_SHOPPING_FORBIDDEN",
                        title="Policy Pack Pinned",
                        detail="Specialists cannot switch away from the case's pinned active Policy Pack; only toggling Neutral vs. pinned active Policy Overlay is allowed.",
                    )
                resolved_pack_id = req_pack.policy_pack_id
            elif payload.overlay_enabled:
                if pinned_on_case:
                    pinned_rec = container.governance.get_policy_pack(tenant.tenant_id, pinned_on_case)
                    if pinned_rec is not None and pinned_rec.status != "ACTIVE":
                        raise FdiProblemError(
                            status=409,
                            error_code="POLICY_PACK_NOT_ACTIVE",
                            title="Pinned Policy Pack Not Active",
                            detail=f"Case pinned policy pack is '{pinned_rec.status}', not ACTIVE.",
                        )
                else:
                    active_pp = container.governance.get_active_policy_pack(tenant.tenant_id)
                    if active_pp is not None:
                        resolved_pack_id = active_pp.policy_pack_id

            prev_overlay = bool(case.overlay_enabled)
            prev_inputs = dict(getattr(case, "case_inputs", {}) or {})

            def _uow_overlay(tx: Any) -> dict[str, Any]:
                upd = container.governance.update_case_overlay_state(
                    tenant.tenant_id,
                    case_id,
                    overlay_enabled=payload.overlay_enabled,
                    pinned_policy_pack_id=resolved_pack_id,
                    case_inputs=payload.case_inputs,
                    expected_row_version=case.row_version,
                    tx=tx,
                )
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=case_id,
                    entity_type="CASE_OVERLAY_TOGGLED",
                    entity_id=case_id,
                    who_actor_id=actor.sub,
                    who_role=_actor_role_for(actor, ("FINANCIAL_SPECIALIST",)),
                    old_value=json.dumps({"overlay_enabled": prev_overlay, "case_inputs_keys": sorted(prev_inputs.keys())}),
                    new_value=json.dumps({
                        "overlay_enabled": payload.overlay_enabled,
                        "pinned_policy_pack_id": resolved_pack_id,
                        "case_inputs_updated": sorted((payload.case_inputs or {}).keys()),
                    }),
                    why_rationale=f"Specialist toggled Policy Overlay {'ON' if payload.overlay_enabled else 'OFF'}.",
                    where_provenance={"pinned_policy_pack_id": resolved_pack_id},
                    tx=tx,
                )
                return upd

            updated = container.analyst.run_in_uow(tenant.tenant_id, _uow_overlay)
            new_row_ver = updated.row_version if hasattr(updated, "row_version") else int(updated["row_version"])
            job = container.cases.create_job(
                tenant.tenant_id,
                job_type="OVERLAY_RECALC",
                case_id=case_id,
                document_id=None,
                temporal_workflow_id="pending",
                correlation_id=request.state.correlation_id,
                created_by=actor.sub,
            )
            wf_id = container.governance_workflow.start_overlay_recalc_workflow(
                tenant_id=tenant.tenant_id,
                tenant_slug=tenant.tenant_slug,
                case_id=case_id,
                job_id=job.job_id,
                overlay_enabled=payload.overlay_enabled,
                policy_pack_id=resolved_pack_id,
                correlation_id=request.state.correlation_id,
            )
            out = CaseOverlayAcceptedResponse(
                case_id=case_id,
                case_row_version=new_row_ver,
                overlay_enabled=payload.overlay_enabled,
                policy_pack_id=resolved_pack_id if payload.overlay_enabled else None,
                job_id=job.job_id,
                temporal_workflow_id=wf_id,
            )
            response.headers["ETag"] = f'"{new_row_ver}"'
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    # =========================================================================
    # S5-6: IMMUTABLE DB PROMPT REGISTRY & EVAL / RED-TEAM GATE
    # =========================================================================

    @app.get(
        "/fdi-core/v1/admin/prompts",
        response_model=PromptListResponse,
        tags=["Prompt Registry"],
        openapi_extra={"x-fdi-permission": "prompt:read"},
    )
    def list_prompts(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
    ) -> PromptListResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="prompt:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        locked = [
            PromptRecordResponse(
                prompt_id=p.prompt_id,
                prompt_key=p.prompt_key,
                tier=p.tier,
                version=p.version,
                template_text=p.template_text,
                sha256=p.sha256,
                status=p.status,
                is_platform_locked=True,
                row_version=p.row_version,
            )
            for p in container.governance.list_locked_prompts()
        ]
        tenant_items = [
            PromptRecordResponse(
                prompt_id=p.prompt_id,
                prompt_key=p.prompt_key,
                tier=p.tier,
                version=p.version,
                template_text=p.template_text,
                sha256=p.sha256,
                status=p.status,
                is_platform_locked=False,
                row_version=p.row_version,
                latest_eval=p.latest_eval,
            )
            for p in container.governance.list_tenant_prompts(tenant.tenant_id)
        ]
        page, next_cur = paginate_items(tenant_items, limit=limit, cursor=cursor)
        return PromptListResponse(locked_prompts=locked, tenant_prompts=page, next_cursor=next_cur)

    @app.post(
        "/fdi-core/v1/admin/prompts/draft",
        response_model=PromptRecordResponse,
        status_code=201,
        tags=["Prompt Registry"],
        openapi_extra={"x-fdi-permission": "prompt:draft"},
    )
    def create_prompt_draft(
        payload: PromptDraftCreateRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> PromptRecordResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="prompt:draft",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/prompts/draft"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return PromptRecordResponse(**cached_body)

        try:
            sha = hashlib.sha256(payload.template_text.encode("utf-8")).hexdigest()
            rec = container.governance.create_prompt_draft(
                tenant.tenant_id,
                prompt_key=payload.prompt_key,
                tier=payload.tier,
                template_text=payload.template_text,
                sha256=sha,
                created_by_actor_id=actor.sub,
            )
            out = PromptRecordResponse(
                prompt_id=rec.prompt_id,
                prompt_key=rec.prompt_key,
                tier=rec.tier,
                version=rec.version,
                template_text=rec.template_text,
                sha256=rec.sha256,
                status=rec.status,
                is_platform_locked=False,
                row_version=rec.row_version,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=201, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/prompts/{prompt_id}/evaluate",
        response_model=PromptEvaluateResponse,
        tags=["Prompt Registry"],
        openapi_extra={"x-fdi-permission": "prompt:eval"},
    )
    def evaluate_prompt_draft_route(prompt_id: str, request: Request) -> PromptEvaluateResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="prompt:eval",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        rec = container.governance.get_prompt(tenant.tenant_id, prompt_id)
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Prompt draft not found.")
        res = evaluate_prompt_candidate(
            prompt_key=rec.prompt_key,
            tier=rec.tier,
            template_text=rec.template_text,
        )
        ev = container.governance.save_prompt_eval(
            tenant.tenant_id,
            prompt_id=rec.prompt_id,
            golden_precision=res["golden_precision"],
            golden_recall=res["golden_recall"],
            redteam_passed=res["redteam_passed"],
            report={
                **res["report"],
                "linter_passed": res["linter_passed"],
                "eligible_for_submission": res["eligible_for_submission"],
            },
        )
        return PromptEvaluateResponse(
            eval_id=ev.eval_id,
            prompt_id=rec.prompt_id,
            linter_passed=res["linter_passed"],
            linter_errors=res["linter_errors"],
            golden_precision=res["golden_precision"],
            golden_recall=res["golden_recall"],
            redteam_passed=res["redteam_passed"],
            redteam_findings=res["redteam_findings"],
            eligible_for_submission=res["eligible_for_submission"],
            report=res["report"],
        )

    @app.post(
        "/fdi-core/v1/admin/prompts/{prompt_id}/submit",
        response_model=PromptGovernanceSubmissionResponse,
        status_code=202,
        tags=["Prompt Registry"],
        openapi_extra={"x-fdi-permission": "prompt:submit"},
    )
    def submit_prompt_for_cro_approval(
        prompt_id: str,
        payload: PromptSubmitRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> PromptGovernanceSubmissionResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="prompt:submit",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/prompts/{prompt_id}/submit"
        req_hash = _canonical_hash({"prompt_id": prompt_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return PromptGovernanceSubmissionResponse(**cached_body)

        try:
            rec = container.governance.get_prompt(tenant.tenant_id, prompt_id)
            if rec is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Prompt not found.")
            if rec.status != "DRAFT":
                raise FdiProblemError(status=409, error_code="PROMPT_NOT_DRAFT", title="Conflict", detail=f"Prompt is {rec.status}, expected DRAFT.")
            ev = rec.latest_eval
            if ev is None or not ev.get("redteam_passed") or not (ev.get("report") or {}).get("eligible_for_submission", False):
                raise FdiProblemError(
                    status=422,
                    error_code="PROMPT_EVAL_GATE_FAILED",
                    title="Prompt Evaluation Required",
                    detail="Prompt draft must pass linter, Golden regression, and red-team evaluation before CRO submission.",
                )

            def _uow_submit(tx: Any) -> tuple[Any, list[Any]]:
                container.governance.set_prompt_status(tenant.tenant_id, rec.prompt_id, status="PENDING_APPROVAL", tx=tx)
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=None,
                    portfolio_id=None,
                    request_type="PROMPT_PROMOTE",
                    required_checker_role="CREDIT_RISK_OFFICER",
                    target_entity_type="PROMPT_REGISTRY",
                    target_entity_id=rec.prompt_id,
                    diff_summary={
                        "prompt_id": rec.prompt_id,
                        "prompt_key": rec.prompt_key,
                        "version": rec.version,
                        "sha256": rec.sha256,
                        "rationale": payload.rationale,
                        "latest_eval": ev,
                    },
                    maker_actor_id=actor.sub,
                    maker_role=_actor_role_for(actor, ("ADMIN",)),
                    tx=tx,
                )
                out_ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.approval.requested",
                    subject_id=rec.prompt_id,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": appr.approval_id, "request_type": "PROMPT_PROMOTE", "prompt_key": rec.prompt_key},
                    tx=tx,
                )
                return appr, [out_ev]

            appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_submit)
            _dispatch_outbox_after_commit(container, tenant, events)

            out = PromptGovernanceSubmissionResponse(prompt_id=rec.prompt_id, approval_id=appr.approval_id)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    @app.post(
        "/fdi-core/v1/admin/prompts/{prompt_id}/rollback",
        response_model=PromptGovernanceSubmissionResponse,
        status_code=202,
        tags=["Prompt Registry"],
        openapi_extra={"x-fdi-permission": "prompt:submit"},
    )
    def rollback_prompt_version(
        prompt_id: str,
        payload: PromptRollbackRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> PromptGovernanceSubmissionResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="prompt:submit",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/prompts/{prompt_id}/rollback"
        req_hash = _canonical_hash({"prompt_id": prompt_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return PromptGovernanceSubmissionResponse(**cached_body)

        try:
            cur = container.governance.get_prompt(tenant.tenant_id, prompt_id)
            if cur is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Prompt not found.")
            all_vers = [
                p for p in container.governance.list_tenant_prompts(tenant.tenant_id)
                if p.prompt_key == cur.prompt_key and p.version == payload.target_version
            ]
            if not all_vers:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Target rollback prompt version not found.")
            target = all_vers[0]

            def _uow_rb(tx: Any) -> tuple[Any, Any, list[Any]]:
                draft = container.governance.create_prompt_draft(
                    tenant.tenant_id,
                    prompt_key=target.prompt_key,
                    tier=target.tier,
                    template_text=target.template_text,
                    sha256=target.sha256,
                    created_by_actor_id=actor.sub,
                    tx=tx,
                )
                container.governance.set_prompt_status(tenant.tenant_id, draft.prompt_id, status="PENDING_APPROVAL", tx=tx)
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=None,
                    portfolio_id=None,
                    request_type="PROMPT_PROMOTE",
                    required_checker_role="CREDIT_RISK_OFFICER",
                    target_entity_type="PROMPT_REGISTRY",
                    target_entity_id=draft.prompt_id,
                    diff_summary={
                        "action": "ROLLBACK",
                        "prompt_id": draft.prompt_id,
                        "prompt_key": draft.prompt_key,
                        "rollback_to_version": target.version,
                        "new_version": draft.version,
                        "rationale": payload.rationale,
                    },
                    maker_actor_id=actor.sub,
                    maker_role=_actor_role_for(actor, ("ADMIN",)),
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.approval.requested",
                    subject_id=draft.prompt_id,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": appr.approval_id, "request_type": "PROMPT_PROMOTE", "rollback_to_version": target.version},
                    tx=tx,
                )
                return draft, appr, [ev]

            draft, appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_rb)
            _dispatch_outbox_after_commit(container, tenant, events)

            out = PromptGovernanceSubmissionResponse(prompt_id=draft.prompt_id, approval_id=appr.approval_id)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    # =========================================================================
    # ITEM 5: GOVERNED POST-GO-LIVE CONFIG_CHANGE 4-EYES STAGING
    # =========================================================================

    @app.post(
        "/fdi-core/v1/admin/config-changes",
        response_model=ConfigChangePendingResponse,
        status_code=202,
        tags=["Governance Config Changes"],
        openapi_extra={"x-fdi-permission": "config_change:submit"},
    )
    def submit_governed_config_change(
        payload: ConfigChangeSubmitRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> ConfigChangePendingResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _authorize(
            container,
            plane="tenant",
            action="config_change:submit",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/config-changes"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return ConfigChangePendingResponse(**cached_body)

        try:
            # G-14: Enforce SSRF / egress validation & required AI_ENDPOINT role on generic CONFIG_CHANGE payloads
            from src.fdi_core.security.validators import (
                validate_ai_endpoint_policy,
                validate_egress_url,
            )

            ai_role = payload.role or (str(payload.payload.get("role")) if payload.payload.get("role") else None)
            if payload.target_entity_type == "AI_ENDPOINT":
                if not ai_role or ai_role not in {"PARSER", "LLM", "VLM", "EMBEDDING"}:
                    raise FdiProblemError(
                        status=422,
                        error_code="AI_ENDPOINT_ROLE_REQUIRED",
                        title="Validation Error",
                        detail="AI_ENDPOINT config changes must specify a valid role (PARSER, LLM, VLM, EMBEDDING).",
                    )
                if payload.payload.get("endpoint_url") and payload.payload.get("model_id"):
                    validate_ai_endpoint_policy(
                        role=ai_role,
                        model_id=str(payload.payload["model_id"]),
                        endpoint_url=str(payload.payload["endpoint_url"]),
                        provider_type=str(payload.payload.get("provider_type") or "MODAL_HTTPS"),
                        data_residency_mode=tenant.data_residency_mode,
                    )
                elif payload.payload.get("endpoint_url"):
                    validate_egress_url(str(payload.payload["endpoint_url"]), allow_private_vpc=False)
            elif payload.target_entity_type == "WEBHOOK_SUBSCRIPTION" and payload.payload.get("target_url"):
                container.events.validate_target_url(str(payload.payload["target_url"]))
            elif payload.target_entity_type == "MACHINE_CLIENT" and payload.payload.get("jwks_url"):
                validate_egress_url(str(payload.payload["jwks_url"]), allow_private_vpc=False)
                container.events.validate_target_url(str(payload.payload["jwks_url"]))

            target_uuid = str(uuid.uuid4())
            if payload.target_id:
                try:
                    target_uuid = str(uuid.UUID(payload.target_id))
                except ValueError:
                    target_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"cfg:{tenant.tenant_id}:{payload.target_id}"))

            def _uow_stage(tx: Any) -> tuple[Any, list[Any]]:
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=None,
                    portfolio_id=None,
                    request_type="CONFIG_CHANGE",
                    required_checker_role="CREDIT_RISK_OFFICER",
                    target_entity_type=payload.target_entity_type,
                    target_entity_id=target_uuid,
                    diff_summary={
                        "target_entity_type": payload.target_entity_type,
                        "action": payload.action,
                        "target_id": payload.target_id,
                        "role": ai_role,
                        "payload": payload.payload,
                        "rationale": payload.rationale,
                    },
                    maker_actor_id=actor.sub,
                    maker_role=_actor_role_for(actor, ("ADMIN",)),
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.approval.requested",
                    subject_id=target_uuid,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": appr.approval_id, "request_type": "CONFIG_CHANGE", "target_entity_type": payload.target_entity_type},
                    tx=tx,
                )
                return appr, [ev]

            appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_stage)
            _dispatch_outbox_after_commit(container, tenant, events)

            out = ConfigChangePendingResponse(
                approval_id=appr.approval_id,
                target_entity_type=payload.target_entity_type,
                detail=f"Post-go-live {payload.target_entity_type} {payload.action} staged for Credit Risk Officer 4-eyes approval.",
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    # =========================================================================
    # S5-8: SECURITY/SBOM MONITOR, KPIS, AUDITED EXPORT & DORA EXIT EXPORT
    # =========================================================================

    @app.get(
        "/fdi-core/v1/admin/security/vulnerabilities",
        response_model=SecurityVulnerabilitiesResponse,
        tags=["Security & Compliance"],
        openapi_extra={"x-fdi-permission": "security:read"},
    )
    def get_security_vulnerabilities(request: Request) -> SecurityVulnerabilitiesResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="security:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        items: list[VulnerabilityItem] = []
        return SecurityVulnerabilitiesResponse(
            generated_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            sla_policy={"CRITICAL": 7, "HIGH": 30, "MEDIUM": 90, "LOW": 180},
            summary={"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0, "SLA_BREACHED": 0},
            items=items,
            source_mode="STATIC_BASELINE",
            scanner_connected=False,
        )

    @app.get(
        "/fdi-core/v1/admin/security/sbom",
        response_model=SecuritySbomResponse,
        tags=["Security & Compliance"],
        openapi_extra={"x-fdi-permission": "security:read"},
    )
    def get_security_sbom(request: Request) -> SecuritySbomResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="security:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        ai_endpoints = container.tenants.list_ai_endpoints(tenant.tenant_id)
        ai_bom = [
            {
                "endpoint_role": e.get("endpoint_role"),
                "model_id": e.get("model_id"),
                "provider_type": e.get("provider_type"),
                "license": "Apache-2.0 / MIT",
            }
            for e in ai_endpoints
        ]
        components = [
            {"name": "fastapi", "type": "library", "license": "MIT"},
            {"name": "apache-kie-dmn-1.5", "version": "10.0.0", "type": "application", "license": "Apache-2.0"},
            {"name": "postgresql", "version": "16", "type": "platform", "license": "PostgreSQL"},
            {"name": "pgvector", "type": "extension", "license": "PostgreSQL"},
            {"name": "keycloak", "version": "26", "type": "platform", "license": "Apache-2.0"},
            {"name": "open-policy-agent", "type": "platform", "license": "Apache-2.0"},
            {"name": "temporal", "type": "platform", "license": "MIT"},
        ]
        return SecuritySbomResponse(
            generated_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            components=components,
            ai_bom=ai_bom,
            source_mode="STATIC_BASELINE",
        )

    @app.get(
        "/fdi-core/v1/admin/metrics/kpis",
        response_model=KpiMetricsResponse,
        tags=["Security & Compliance"],
        openapi_extra={"x-fdi-permission": "kpi:read"},
    )
    def get_kpi_metrics(
        request: Request,
        window_days: int = Query(default=30, ge=1, le=365),
    ) -> KpiMetricsResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="kpi:read",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        events = container.governance.list_kpi_events(tenant.tenant_id, window_days=window_days)
        grouped: dict[str, list[Any]] = {}
        for ev in events:
            grouped.setdefault(ev.metric_name, []).append(ev)

        summaries: list[KpiMetricSummary] = []
        for mname, rows in sorted(grouped.items()):
            vals = [Decimal(str(r.metric_value)) for r in rows]
            avg = sum(vals) / Decimal(len(vals))
            summaries.append(
                KpiMetricSummary(
                    metric_name=mname,
                    count=len(rows),
                    avg_value=f"{avg:.4f}",
                    min_value=f"{min(vals):.4f}",
                    max_value=f"{max(vals):.4f}",
                    latest_value=f"{vals[-1]:.4f}",
                    latest_recorded_at=rows[-1].recorded_at,
                )
            )
        return KpiMetricsResponse(
            tenant_id=tenant.tenant_id,
            window_days=window_days,
            metrics=summaries,
            recent_events=[
                {
                    "event_id": e.event_id,
                    "metric_name": e.metric_name,
                    "metric_value": e.metric_value,
                    "case_id": e.case_id,
                    "dimensions": e.dimensions,
                    "recorded_at": e.recorded_at,
                }
                for e in events[:50]
            ],
        )

    @app.get(
        "/fdi-core/v1/audit/export",
        response_model=AuditExportResponse,
        tags=["Audit & Compliance"],
        openapi_extra={"x-fdi-permission": "audit:export"},
    )
    def export_worm_audit_chain(
        request: Request,
        from_utc: str | None = Query(default=None),
        to_utc: str | None = Query(default=None),
    ) -> AuditExportResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(
            container,
            plane="tenant",
            action="audit:export",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        chain_valid, _chain_cnt, head_hash = container.analyst.verify_audit_chain(tenant.tenant_id)
        all_entries = container.analyst.list_audit_entries(tenant.tenant_id)

        filtered: list[dict[str, Any]] = []
        for e in all_entries:
            if from_utc and e.when_utc < from_utc:
                continue
            if to_utc and e.when_utc > to_utc:
                continue
            filtered.append(
                {
                    "audit_id": e.audit_id,
                    "chain_seq": e.chain_seq,
                    "case_id": e.case_id,
                    "entity_type": e.entity_type,
                    "entity_id": e.entity_id,
                    "who_actor_id": e.who_actor_id,
                    "who_role": e.who_role,
                    "why_rationale": e.why_rationale,
                    "materiality_flag": e.materiality_flag,
                    "dual_control_approver_actor_id": e.dual_control_approver_actor_id,
                    "prev_hash": e.prev_hash,
                    "entry_hash": e.entry_hash,
                    "when_utc": e.when_utc,
                }
            )
        export_sha = hashlib.sha256(
            json.dumps(filtered, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        # Audited export: record every download onto the WORM audit log itself
        container.analyst.append_audit_entry(
            tenant.tenant_id,
            case_id=None,
            entity_type="AUDIT_EXPORT_DOWNLOADED",
            entity_id=None,
            who_actor_id=actor.sub,
            who_role=_actor_role_for(actor, ("AUDITOR",)),
            old_value=None,
            new_value=export_sha,
            why_rationale="Auditor downloaded verified WORM hash-chain audit export.",
            where_provenance={"from_utc": from_utc, "to_utc": to_utc, "entry_count": len(filtered)},
        )
        return AuditExportResponse(
            tenant_id=tenant.tenant_id,
            exported_by=actor.sub,
            from_utc=from_utc,
            to_utc=to_utc,
            entry_count=len(filtered),
            chain_verified=chain_valid,
            chain_head_hash=head_hash,
            export_sha256=export_sha,
            entries=filtered,
        )

    @app.post(
        "/fdi-core/v1/admin/exit-export",
        response_model=ExitExportResponse,
        status_code=202,
        tags=["Security & Compliance"],
        openapi_extra={"x-fdi-permission": "exit_export:request"},
    )
    def request_dora_exit_export(
        payload: ExitExportRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> ExitExportResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        _require_active_user(container, tenant, actor)
        _authorize(
            container,
            plane="tenant",
            action="exit_export:request",
            actor=actor,
            tenant_slug=tenant.tenant_slug,
            correlation_id=request.state.correlation_id,
        )
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/exit-export"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return ExitExportResponse(**cached_body)

        try:
            export_req_id = str(uuid.uuid4())

            def _uow_exit(tx: Any) -> tuple[Any, list[Any]]:
                appr = container.analyst.create_approval_request(
                    tenant.tenant_id,
                    case_id=None,
                    portfolio_id=None,
                    request_type="EXIT_EXPORT",
                    required_checker_role="CREDIT_RISK_OFFICER",
                    target_entity_type="DORA_EXIT_EXPORT",
                    target_entity_id=export_req_id,
                    diff_summary={
                        "include_documents": payload.include_documents,
                        "include_audit_chain": payload.include_audit_chain,
                        "rationale": payload.rationale,
                    },
                    maker_actor_id=actor.sub,
                    maker_role=_actor_role_for(actor, ("ADMIN",)),
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.approval.requested",
                    subject_id=export_req_id,
                    correlation_id=request.state.correlation_id,
                    data={"approval_id": appr.approval_id, "request_type": "EXIT_EXPORT"},
                    tx=tx,
                )
                return appr, [ev]

            appr, events = container.analyst.run_in_uow(tenant.tenant_id, _uow_exit)
            _dispatch_outbox_after_commit(container, tenant, events)

            out = ExitExportResponse(approval_id=appr.approval_id)
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=202, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    # =========================================================================
    # P1-5: PLATFORM CONTROL PLANE — OFFBOARD (RETENTION GATE) & BREAK-GLASS
    # (Suspend lives on /fdi-platform/v1/tenants/{tenant_id}/suspend in main.py)
    # =========================================================================

    @app.post(
        "/fdi-platform/v1/tenants/{tenant_id}/offboard",
        response_model=TenantLifecycleActionResponse,
        tags=["Platform Control Plane"],
        openapi_extra={"x-fdi-permission": "platform:tenant:offboard"},
    )
    def offboard_tenant(
        tenant_id: str,
        payload: TenantLifecycleActionRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> TenantLifecycleActionResponse:
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        if not container.policy_authorizer(
            plane="platform",
            action="tenant:offboard",
            actor=actor,
            correlation_id=request.state.correlation_id,
        ):
            raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Platform Operator role with step-up MFA required.")
        if payload.second_operator_actor_id == actor.sub:
            raise FdiProblemError(status=403, error_code="FOUR_EYES_SOD_VIOLATION", title="Separation of Duties Violation", detail="second_operator_actor_id must differ from executing operator.")

        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-platform/v1/tenants/{tenant_id}/offboard"
        req_hash = _canonical_hash({"tenant_id": tenant_id, **payload.model_dump()})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return TenantLifecycleActionResponse(**cached_body)

        try:
            cur = container.tenants.get_by_id(tenant_id)
            if cur is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Tenant not found.")
            active_ret = container.governance.count_active_retention_snapshots(cur.tenant_id)
            if active_ret > 0:
                raise FdiProblemError(
                    status=409,
                    error_code="RETENTION_HOLD_ACTIVE",
                    title="Retention Hold Active",
                    detail=f"Cannot offboard tenant while {active_ret} verified snapshot(s) remain under statutory WORM retention.",
                )
            prev_status = cur.status
            kc_disabled = container.idp.disable_realm(cur.keycloak_realm)
            updated = container.tenants.update_tenant_status(cur.tenant_id, "OFFBOARDED")
            audit = container.analyst.append_audit_entry(
                cur.tenant_id,
                case_id=None,
                entity_type="TENANT_OFFBOARDED",
                entity_id=cur.tenant_id,
                who_actor_id=actor.sub,
                who_role="PLATFORM_OPERATOR",
                old_value=prev_status,
                new_value="OFFBOARDED",
                why_rationale=payload.rationale,
                where_provenance={
                    "second_operator_actor_id": payload.second_operator_actor_id,
                    "dek_crypto_shredded": False,
                    "crypto_shred_status": "PENDING_SPRINT7_TENANT_DEK",
                },
                materiality_flag=True,
                dual_control_approver_actor_id=payload.second_operator_actor_id,
            )
            out = TenantLifecycleActionResponse(
                tenant_id=updated.tenant_id,
                tenant_slug=updated.tenant_slug,
                status="OFFBOARDED",
                previous_status=prev_status,
                keycloak_disabled=kc_disabled,
                dek_crypto_shredded=False,
                crypto_shred_status="PENDING_SPRINT7_TENANT_DEK",
                audit_ref=audit.audit_id,
            )
            container.idempotency.complete(
                tenant_id=tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=200, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise

    @app.post(
        "/fdi-platform/v1/break-glass",
        response_model=BreakGlassResponse,
        status_code=201,
        tags=["Platform Control Plane"],
        openapi_extra={"x-fdi-permission": "platform:break_glass"},
    )
    def start_break_glass_session(
        payload: BreakGlassRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> BreakGlassResponse:
        actor = _resolve_actor(request)
        require_step_up_mfa(actor)
        if not container.policy_authorizer(
            plane="platform",
            action="break_glass:start",
            actor=actor,
            correlation_id=request.state.correlation_id,
        ):
            raise FdiProblemError(status=403, error_code="FORBIDDEN", title="Forbidden", detail="Platform Operator role with step-up MFA required.")
        if payload.co_authorizer_actor_id == actor.sub:
            raise FdiProblemError(status=403, error_code="FOUR_EYES_SOD_VIOLATION", title="Separation of Duties Violation", detail="co_authorizer_actor_id must differ from requesting operator.")

        tenant = container.tenants.resolve_by_slug(payload.tenant_slug)
        if tenant is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Target tenant not found.")

        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-platform/v1/break-glass"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return BreakGlassResponse(**cached_body)

        try:
            session_id = str(uuid.uuid4())
            expires_at = (datetime.now(UTC) + timedelta(minutes=payload.duration_minutes)).isoformat().replace("+00:00", "Z")

            def _uow_bg(tx: Any) -> list[Any]:
                container.analyst.append_audit_entry(
                    tenant.tenant_id,
                    case_id=None,
                    entity_type="PLATFORM_BREAK_GLASS_STARTED",
                    entity_id=session_id,
                    who_actor_id=actor.sub,
                    who_role="PLATFORM_OPERATOR",
                    old_value=None,
                    new_value=f"READ_ONLY:{expires_at}",
                    why_rationale=payload.rationale,
                    where_provenance={"co_authorizer_actor_id": payload.co_authorizer_actor_id, "duration_minutes": payload.duration_minutes},
                    materiality_flag=True,
                    dual_control_approver_actor_id=payload.co_authorizer_actor_id,
                    tx=tx,
                )
                ev = _queue_outbox_event_in_tx(
                    container,
                    tenant,
                    event_type="fdi.tenant.lifecycle_changed",
                    subject_id=session_id,
                    correlation_id=request.state.correlation_id,
                    data={
                        "alert": "BREAK_GLASS_SESSION_STARTED",
                        "tenant_slug": tenant.tenant_slug,
                        "operator_actor_id": actor.sub,
                        "co_authorizer_actor_id": payload.co_authorizer_actor_id,
                        "access_mode": payload.access_mode,
                        "expires_at": expires_at,
                    },
                    tx=tx,
                )
                return [ev]

            events = container.analyst.run_in_uow(tenant.tenant_id, _uow_bg)
            _dispatch_outbox_after_commit(container, tenant, events)

            out = BreakGlassResponse(
                session_id=session_id,
                tenant_slug=tenant.tenant_slug,
                operator_actor_id=actor.sub,
                co_authorizer_actor_id=payload.co_authorizer_actor_id,
                access_mode="READ_ONLY",
                expires_at=expires_at,
                auditor_notified=True,
            )
            container.idempotency.complete(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, status_code=201, body=out.model_dump()
            )
            return out
        except Exception:
            container.idempotency.release_on_server_error(
                tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem
            )
            raise
