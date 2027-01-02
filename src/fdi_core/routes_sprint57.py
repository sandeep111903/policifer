"""Sprint 5.7 FastAPI Routes: Formula Studio (G-10) & Declarative Policy Rule Compiler / Diff (G-11, G-12)."""

from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Header, Request, Response

from src.fdi_core.adapters.kie_dmn_adapter import (
    run_golden_dry_run,
    validate_dmn_xml_safe,
)
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.schemas.governance import (
    DeclarativeRulesCompileRequest,
    DeclarativeRulesCompileResponse,
    FormulaCatalogItem,
    FormulaCatalogResponse,
    FormulaDraftRequest,
    FormulaDraftResponse,
    FormulaValidateRequest,
    FormulaValidateResponse,
    PolicyPackDiffResponse,
)
from src.fdi_core.security.auth import ActorPrincipal, resolve_host_tenant
from src.fdi_core.validation.declarative_rules import (
    DeclarativeRuleSpec,
    analyze_policy_pack_lifecycle,
    compile_declarative_rules_to_dmn,
    diff_policy_pack_dmn_xml,
)
from src.fdi_core.validation.formula_studio import (
    build_formula_studio_catalog,
    compile_custom_formula_into_dmn_xml,
    revert_decision_to_ifrs_default,
    validate_formula_spec,
)

if TYPE_CHECKING:
    from src.fdi_core.main import AppContainer


def _resolve_actor(request: Request) -> ActorPrincipal:
    container: AppContainer = request.app.state.container
    return container.actor_resolver(request)


def _authorize(
    container: AppContainer,
    *,
    action: str,
    actor: ActorPrincipal,
    tenant_slug: str,
    correlation_id: str,
) -> None:
    from src.fdi_core.routes_sprint4 import _authorize as _s4_authorize

    _s4_authorize(
        container,
        plane="tenant",
        action=action,
        actor=actor,
        tenant_slug=tenant_slug,
        correlation_id=correlation_id,
    )


def _require_idempotency_key(value: str | None) -> str:
    if not value:
        raise FdiProblemError(
            status=400,
            error_code="IDEMPOTENCY_KEY_REQUIRED",
            title="Idempotency-Key Required",
            detail="A valid UUIDv4 Idempotency-Key header is required on this endpoint.",
        )
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise FdiProblemError(
            status=400,
            error_code="INVALID_IDEMPOTENCY_KEY",
            title="Invalid Idempotency-Key",
            detail="Idempotency-Key header must be a valid UUID.",
        ) from exc


def _canonical_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def register_sprint57_routes(app: FastAPI, container: AppContainer) -> None:
    """Register Sprint 5.7 Formula Studio & Declarative Policy Rule endpoints."""

    @app.get(
        "/fdi-core/v1/admin/formula-studio/catalog",
        response_model=FormulaCatalogResponse,
        tags=["Formula Studio"],
        openapi_extra={"x-fdi-permission": "dmn:read"},
    )
    def get_formula_studio_catalog(request: Request) -> FormulaCatalogResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, action="dmn:read", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        active = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
        items = build_formula_studio_catalog(active.dmn_xml)
        return FormulaCatalogResponse(
            model_id=active.model_id,
            model_key=active.model_key,
            items=[FormulaCatalogItem(**it) for it in items],
        )

    @app.post(
        "/fdi-core/v1/admin/formula-studio/validate",
        response_model=FormulaValidateResponse,
        tags=["Formula Studio"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def validate_formula_studio_expression(
        payload: FormulaValidateRequest,
        request: Request,
    ) -> FormulaValidateResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, action="dmn:draft", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        res = validate_formula_spec(
            formula_id=payload.formula_id,
            expression=payload.expression,
            existing_custom_formulas=payload.existing_custom_formulas,
            custom_units=payload.custom_units,
        )
        return FormulaValidateResponse(
            valid=res.valid,
            formula_id=res.formula_id,
            referenced_identifiers=list(res.referenced_identifiers),
            inferred_unit=res.inferred_unit,
            feel_expression=res.feel_expression,
        )

    @app.post(
        "/fdi-core/v1/admin/formula-studio/drafts",
        response_model=FormulaDraftResponse,
        status_code=201,
        tags=["Formula Studio"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def create_formula_studio_draft(
        payload: FormulaDraftRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> FormulaDraftResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, action="dmn:draft", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/formula-studio/drafts"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return FormulaDraftResponse(**cached_body)

        try:
            validated = validate_formula_spec(
                formula_id=payload.formula_id,
                expression=payload.expression,
                existing_custom_formulas=payload.existing_custom_formulas,
                custom_units=payload.custom_units,
            )
            active = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
            compiled_xml = compile_custom_formula_into_dmn_xml(active.dmn_xml, validated)
            xml_sha, _, _, _, _ = validate_dmn_xml_safe(compiled_xml)
            draft = container.dmn_models.create_draft(
                tenant.tenant_id,
                model_key=active.model_key,
                layer="NEUTRAL_HEALTH",
                dmn_xml=compiled_xml,
                xml_sha256=xml_sha,
                created_by_actor_id=actor.sub,
            )
            dry_report = run_golden_dry_run(
                engine=container.dmn_engine,
                candidate_xml=compiled_xml,
                baseline_xml=active.dmn_xml,
                correlation_id=request.state.correlation_id,
            )
            container.dmn_models.save_dry_run_report(tenant.tenant_id, draft.model_id, dry_report)
            dry_passed = bool(dry_report.get("validation", {}).get("valid", False))

            out = FormulaDraftResponse(
                model_id=draft.model_id,
                model_key=draft.model_key,
                version=draft.version,
                status=draft.status,
                xml_sha256=draft.xml_sha256,
                formula_id=validated.formula_id,
                inferred_unit=validated.inferred_unit,
                feel_expression=validated.feel_expression,
                dry_run_passed=dry_passed,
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
        "/fdi-core/v1/admin/formula-studio/revert/{decision_name}",
        response_model=FormulaDraftResponse,
        status_code=201,
        tags=["Formula Studio"],
        openapi_extra={"x-fdi-permission": "dmn:draft"},
    )
    def revert_formula_to_ifrs_default(
        decision_name: str,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> FormulaDraftResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, action="dmn:draft", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        idem = _require_idempotency_key(idempotency_key)
        endpoint = f"POST:/fdi-core/v1/admin/formula-studio/revert/{decision_name}"
        req_hash = _canonical_hash({"decision_name": decision_name})
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return FormulaDraftResponse(**cached_body)

        try:
            active = container.dmn_models.get_active_neutral_baseline(tenant.tenant_id)
            reverted_xml = revert_decision_to_ifrs_default(active.dmn_xml, decision_name)
            xml_sha, _, _, _, _ = validate_dmn_xml_safe(reverted_xml)
            draft = container.dmn_models.create_draft(
                tenant.tenant_id,
                model_key=active.model_key,
                layer="NEUTRAL_HEALTH",
                dmn_xml=reverted_xml,
                xml_sha256=xml_sha,
                created_by_actor_id=actor.sub,
            )
            dry_report = run_golden_dry_run(
                engine=container.dmn_engine,
                candidate_xml=reverted_xml,
                baseline_xml=active.dmn_xml,
                correlation_id=request.state.correlation_id,
            )
            container.dmn_models.save_dry_run_report(tenant.tenant_id, draft.model_id, dry_report)
            out = FormulaDraftResponse(
                model_id=draft.model_id,
                model_key=draft.model_key,
                version=draft.version,
                status=draft.status,
                xml_sha256=draft.xml_sha256,
                formula_id=decision_name,
                inferred_unit="IFRS_DEFAULT",
                feel_expression="REVERTED_TO_IMMUTABLE_IFRS_BASELINE",
                dry_run_passed=bool(dry_report.get("validation", {}).get("valid", False)),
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
        "/fdi-core/v1/admin/policy-packs/compile-rules",
        response_model=DeclarativeRulesCompileResponse,
        status_code=201,
        tags=["Policy Packs"],
        openapi_extra={"x-fdi-permission": "policy_pack:upload"},
    )
    def compile_policy_pack_declarative_rules(
        payload: DeclarativeRulesCompileRequest,
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> DeclarativeRulesCompileResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, action="policy_pack:upload", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)
        idem = _require_idempotency_key(idempotency_key)
        endpoint = "POST:/fdi-core/v1/admin/policy-packs/compile-rules"
        req_hash = _canonical_hash(payload.model_dump())
        state, cached_status, cached_body = container.idempotency.acquire(
            tenant_id=tenant.tenant_id, principal=actor.sub, endpoint=endpoint, key=idem, request_hash=req_hash
        )
        if state == "REPLAY" and cached_body is not None and cached_status is not None:
            response.status_code = cached_status
            return DeclarativeRulesCompileResponse(**cached_body)

        try:
            specs = [
                DeclarativeRuleSpec(
                    ratio_id=r.ratio_id,
                    formula=r.formula,
                    direction=r.direction,
                    within_reference_threshold=Decimal(r.within_reference_threshold) if r.within_reference_threshold is not None else None,
                    advisory_reference_threshold=Decimal(r.advisory_reference_threshold) if r.advisory_reference_threshold is not None else None,
                    exempt_if_field=r.exempt_if_field,
                    exempt_clause=r.exempt_clause,
                    uwc_clause=r.uwc_clause,
                    staleness_months=r.staleness_months,
                    input_floors={k: Decimal(v) for k, v in r.input_floors.items()} if r.input_floors else None,
                )
                for r in payload.rules
            ]
            dmn_xml, xml_sha = compile_declarative_rules_to_dmn(
                model_name=payload.model_name,
                rules=specs,
                materiality_threshold_pct=Decimal(payload.materiality_threshold_pct),
                bcr_sensitive_fields=tuple(payload.bcr_sensitive_fields),
            )
            _, _, _, dec_count, _ = validate_dmn_xml_safe(dmn_xml)
            draft_id: str | None = None
            if payload.create_draft_model:
                draft = container.dmn_models.create_draft(
                    tenant.tenant_id,
                    model_key=payload.model_name,
                    layer="POLICY_OVERLAY",
                    dmn_xml=dmn_xml,
                    xml_sha256=xml_sha,
                    created_by_actor_id=actor.sub,
                )
                draft_id = draft.model_id

            out = DeclarativeRulesCompileResponse(
                model_name=payload.model_name,
                xml_sha256=xml_sha,
                decision_count=dec_count,
                dmn_xml=dmn_xml,
                draft_model_id=draft_id,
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

    @app.get(
        "/fdi-core/v1/admin/policy-packs/{pack_id}/diff/{other_pack_id}",
        response_model=PolicyPackDiffResponse,
        tags=["Policy Packs"],
        openapi_extra={"x-fdi-permission": "policy_pack:read"},
    )
    def diff_policy_packs(
        pack_id: str,
        other_pack_id: str,
        request: Request,
    ) -> PolicyPackDiffResponse:
        tenant = resolve_host_tenant(request, container.tenants)
        actor = _resolve_actor(request)
        _authorize(container, action="policy_pack:read", actor=actor, tenant_slug=tenant.tenant_slug, correlation_id=request.state.correlation_id)

        pack_a = container.governance.get_policy_pack(tenant.tenant_id, pack_id)
        pack_b = container.governance.get_policy_pack(tenant.tenant_id, other_pack_id)
        if pack_a is None or pack_b is None:
            raise FdiProblemError(
                status=404,
                error_code="RESOURCE_NOT_FOUND",
                title="Policy Pack Not Found",
                detail="One or both requested policy packs were not found.",
            )

        xml_a = None
        if pack_a.dmn_model_id:
            ma = container.dmn_models.get_model(tenant.tenant_id, pack_a.dmn_model_id)
            xml_a = ma.dmn_xml if ma else None
        xml_b = None
        if pack_b.dmn_model_id:
            mb = container.dmn_models.get_model(tenant.tenant_id, pack_b.dmn_model_id)
            xml_b = mb.dmn_xml if mb else None

        diff = diff_policy_pack_dmn_xml(xml_a, xml_b)
        docs_a = [str(d.get("file_name") or d.get("uri") or "") for d in pack_a.source_document_uris]
        docs_b = [str(d.get("file_name") or d.get("uri") or "") for d in pack_b.source_document_uris]
        life_a = analyze_policy_pack_lifecycle(
            name=pack_a.pack_code,
            status=pack_a.status,
            effective_from=pack_a.effective_from,
            attached_companion_docs=docs_a,
        )
        life_b = analyze_policy_pack_lifecycle(
            name=pack_b.pack_code,
            status=pack_b.status,
            effective_from=pack_b.effective_from,
            attached_companion_docs=docs_b,
        )
        return PolicyPackDiffResponse(
            pack_a_id=pack_a.policy_pack_id,
            pack_b_id=pack_b.policy_pack_id,
            pack_a_lifecycle=life_a,
            pack_b_lifecycle=life_b,
            added_decisions=diff["added_decisions"],
            removed_decisions=diff["removed_decisions"],
            changed_decisions=diff["changed_decisions"],
            unchanged_decisions=diff["unchanged_decisions"],
            has_changes=diff["has_changes"],
        )
