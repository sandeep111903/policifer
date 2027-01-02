"""Deterministic Temporal Workflows & Sync Activities for Sprint 5 Governance:
- PolicyRagIngestionWorkflow (S5-4 / P1-8: <= 250 MiB multilingual PDF -> BAAI/bge-m3 1024-d -> policy_rag_chunks)
- OverlayRecalcWorkflow (S5-5: Async PATCH /cases/{id}/overlay -> Apache KIE DMN Policy Overlay -> case_ratios)
- OnboardingGoLiveWorkflow (P1-6: Async Tab 6 Go-Live 4-Probe Gate -> ONBOARDING -> ACTIVE)
- ExitExportWorkflow (S5-8: CRO-approved DORA Tenant Portability Bundle)
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

from src.fdi_core.ports.analyst_ports import AnalystTrustRepositoryPort
from src.fdi_core.ports.case_ports import CaseRuntimeRepositoryPort
from src.fdi_core.ports.dmn_port import DecisionAndFormulaPort
from src.fdi_core.ports.governance_ports import GovernanceRepositoryPort
from src.fdi_core.ports.interfaces import TenantRepositoryPort

# =============================================================================
# Workflow I/O Dataclasses
# =============================================================================


@dataclass
class PolicyRagIngestionInput:
    tenant_id: str
    policy_pack_id: str
    job_id: str
    storage_object_key: str
    file_name: str
    document_language: str
    correlation_id: str
    inline_text_pages: list[str] = field(default_factory=list)


@dataclass
class PolicyRagIngestionResult:
    policy_pack_id: str
    job_id: str
    chunk_count: int
    status: str = "COMPLETED"
    error: str | None = None


@dataclass
class OverlayRecalcInput:
    tenant_id: str
    case_id: str
    job_id: str
    overlay_enabled: bool
    policy_pack_id: str | None
    correlation_id: str


@dataclass
class OverlayRecalcResult:
    case_id: str
    job_id: str
    overlay_enabled: bool
    ratios_saved: int
    status: str = "COMPLETED"
    error: str | None = None


@dataclass
class GoLiveWorkflowInput:
    tenant_id: str
    tenant_slug: str
    correlation_id: str


@dataclass
class GoLiveWorkflowResult:
    tenant_id: str
    status: str
    checks: dict[str, str]


@dataclass
class ExitExportInput:
    tenant_id: str
    tenant_slug: str
    approval_id: str
    job_id: str
    include_documents: bool
    include_audit_chain: bool
    correlation_id: str


@dataclass
class ExitExportResult:
    job_id: str
    bundle_sha256: str
    bundle_object_key: str
    record_counts: dict[str, int]
    status: str = "COMPLETED"
    error: str | None = None


# =============================================================================
# Sync Activities (Executed on Dedicated ThreadPoolExecutor — P0-3)
# =============================================================================


class GovernanceActivities:
    """Stateless synchronous Temporal activities for Sprint 5 governance pipelines."""

    def __init__(
        self,
        *,
        tenants: TenantRepositoryPort,
        cases: CaseRuntimeRepositoryPort,
        analyst: AnalystTrustRepositoryPort,
        governance: GovernanceRepositoryPort,
        dmn_engine: DecisionAndFormulaPort,
        presigned_storage: Any = None,
        bucket_resolver: Any = None,
    ) -> None:
        self.tenants = tenants
        self.cases = cases
        self.analyst = analyst
        self.governance = governance
        self.dmn_engine = dmn_engine
        self.presigned_storage = presigned_storage
        self.bucket_resolver = bucket_resolver

    @activity.defn(name="parse_and_index_policy_rag_activity")
    def parse_and_index_policy_rag_activity(self, inp: PolicyRagIngestionInput) -> PolicyRagIngestionResult:
        self.cases.update_job(
            inp.tenant_id,
            inp.job_id,
            status="PARSING",
            current_step="policy_rag_parse",
            progress_pct=25,
        )
        pages = list(inp.inline_text_pages)
        if not pages and self.presigned_storage is not None and self.bucket_resolver is not None:
            bucket = self.bucket_resolver(inp.tenant_id)
            try:
                raw = self.presigned_storage.get_object_bytes(bucket=bucket, object_key=inp.storage_object_key)
                if raw:
                    pages = _extract_pages_from_bytes(raw)
            except Exception:  # noqa: BLE001
                pages = []
        if not pages:
            err_msg = f"Policy PDF '{inp.file_name}' produced zero readable text pages; refusing placeholder indexing (G-15)."
            self.cases.update_job(
                inp.tenant_id,
                inp.job_id,
                status="FAILED",
                current_step="policy_rag_parse_failed",
                progress_pct=100,
                error_code="POLICY_PARSE_EMPTY",
                error_summary=err_msg,
            )
            return PolicyRagIngestionResult(
                policy_pack_id=inp.policy_pack_id,
                job_id=inp.job_id,
                chunk_count=0,
                status="FAILED",
                error=err_msg,
            )

        self.cases.update_job(
            inp.tenant_id,
            inp.job_id,
            status="EXTRACTING",
            current_step="policy_rag_chunk_embed",
            progress_pct=65,
        )
        from src.fdi_core.validation.benchmark_and_prompts import chunk_policy_pages

        chunks = chunk_policy_pages(
            tenant_id=inp.tenant_id,
            policy_pack_id=inp.policy_pack_id,
            source_file_name=inp.file_name,
            document_language=inp.document_language,
            pages=pages,
        )
        stored = self.governance.replace_policy_rag_chunks(inp.tenant_id, inp.policy_pack_id, chunks)
        self.governance.record_kpi_event(
            inp.tenant_id,
            metric_name="policy_rag_chunks_indexed",
            metric_value=str(stored),
            dimensions={"policy_pack_id": inp.policy_pack_id, "language": inp.document_language},
        )
        self.cases.update_job(
            inp.tenant_id,
            inp.job_id,
            status="COMPLETED",
            current_step="completed",
            progress_pct=100,
        )
        return PolicyRagIngestionResult(
            policy_pack_id=inp.policy_pack_id,
            job_id=inp.job_id,
            chunk_count=stored,
            status="COMPLETED",
        )

    @activity.defn(name="recalculate_policy_overlay_activity")
    def recalculate_policy_overlay_activity(self, inp: OverlayRecalcInput) -> OverlayRecalcResult:
        self.cases.update_job(
            inp.tenant_id,
            inp.job_id,
            status="VALIDATING",
            current_step="overlay_dmn_eval",
            progress_pct=50,
        )
        periods = self.cases.get_case_financials(inp.tenant_id, inp.case_id)
        if not inp.overlay_enabled:
            # Clear overlay ratios cleanly
            cleared = [type(p)(**{**p.__dict__, "policy_overlay_ratios": {}}) for p in periods]
            if cleared:
                self.cases.save_period_financials(inp.tenant_id, inp.case_id, cleared)
            self.cases.update_job(
                inp.tenant_id,
                inp.job_id,
                status="COMPLETED",
                current_step="completed",
                progress_pct=100,
            )
            return OverlayRecalcResult(
                case_id=inp.case_id,
                job_id=inp.job_id,
                overlay_enabled=False,
                ratios_saved=0,
                status="COMPLETED",
            )

        overlay_dmn = self.governance.get_active_policy_overlay_dmn(
            inp.tenant_id, policy_pack_id=inp.policy_pack_id
        )
        if overlay_dmn is not None:
            dmn_xml = overlay_dmn.dmn_xml
            dmn_model_id = overlay_dmn.model_id
            dmn_sha = overlay_dmn.xml_sha256
        else:
            from src.fdi_core.validation.baseline_packs import (
                POLICY_OVERLAY_TEMPLATE_PATH,
            )

            dmn_xml = POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8")
            dmn_model_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "platform:policy-overlay-template"))
            dmn_sha = hashlib.sha256(dmn_xml.encode("utf-8")).hexdigest()

        case = self.cases.get_case(inp.tenant_id, inp.case_id)
        case_inputs = dict(getattr(case, "case_inputs", {}) or {}) if case is not None else {}

        period_ratios: dict[str, dict[str, Any]] = {}
        for p in periods:
            merged_inp: dict[str, Any] = {
                **dict(p.extracted_fields),
                **dict(p.derived_fields),
                **case_inputs,
            }
            ev = self.dmn_engine.evaluate_policy_overlay(
                inputs=merged_inp,
                dmn_xml=dmn_xml,
                correlation_id=inp.correlation_id,
            )
            period_ratios[p.period_label] = dict(ev.ratios)

        ratios_saved = self.governance.save_policy_overlay_ratios(
            inp.tenant_id,
            inp.case_id,
            period_ratios=period_ratios,
            dmn_model_id=dmn_model_id,
            dmn_xml_sha256=dmn_sha,
        )
        self.governance.record_kpi_event(
            inp.tenant_id,
            case_id=inp.case_id,
            metric_name="overlay_ratios_evaluated",
            metric_value=str(ratios_saved),
            dimensions={"policy_pack_id": inp.policy_pack_id or "active_default"},
        )
        self.cases.update_job(
            inp.tenant_id,
            inp.job_id,
            status="COMPLETED",
            current_step="completed",
            progress_pct=100,
        )
        return OverlayRecalcResult(
            case_id=inp.case_id,
            job_id=inp.job_id,
            overlay_enabled=True,
            ratios_saved=ratios_saved,
            status="COMPLETED",
        )

    @activity.defn(name="execute_go_live_probes_activity")
    def execute_go_live_probes_activity(self, inp: GoLiveWorkflowInput) -> GoLiveWorkflowResult:
        res = self.tenants.activate_tenant(inp.tenant_id)
        return GoLiveWorkflowResult(
            tenant_id=str(res["tenant_id"]),
            status=str(res["status"]),
            checks={str(k): str(v) for k, v in dict(res.get("checks") or {}).items()},
        )

    @activity.defn(name="generate_exit_export_bundle_activity")
    def generate_exit_export_bundle_activity(self, inp: ExitExportInput) -> ExitExportResult:
        self.cases.update_job(
            inp.tenant_id,
            inp.job_id,
            status="EXTRACTING",
            current_step="building_dora_bundle",
            progress_pct=50,
        )
        cases = self.cases.list_cases(inp.tenant_id, allowed_portfolios=None)
        packs = self.governance.list_policy_packs(inp.tenant_id)
        prompts = self.governance.list_tenant_prompts(inp.tenant_id)
        audit_entries = self.analyst.list_audit_entries(inp.tenant_id) if inp.include_audit_chain else []
        bundle = {
            "schema": "fdi.dora.exit_export.v1",
            "tenant_id": inp.tenant_id,
            "tenant_slug": inp.tenant_slug,
            "approval_id": inp.approval_id,
            "generated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "include_documents": inp.include_documents,
            "include_audit_chain": inp.include_audit_chain,
            "cases": [
                {"case_id": c.case_id, "counterparty_id": c.counterparty_id, "status": c.status, "portfolio_id": c.portfolio_id}
                for c in cases
            ],
            "policy_packs": [
                {"policy_pack_id": p.policy_pack_id, "pack_code": p.pack_code, "version": p.version, "status": p.status}
                for p in packs
            ],
            "prompts": [
                {"prompt_id": pr.prompt_id, "prompt_key": pr.prompt_key, "version": pr.version, "status": pr.status}
                for pr in prompts
            ],
            "audit_chain_count": len(audit_entries),
        }
        raw_bytes = json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sha = hashlib.sha256(raw_bytes).hexdigest()
        obj_key = f"{inp.tenant_slug}/exit-exports/{inp.approval_id}/dora-bundle.json"

        if self.presigned_storage is not None and self.bucket_resolver is not None:
            bucket = self.bucket_resolver(inp.tenant_id)
            self.presigned_storage.put_object_lock_anchor(
                bucket=bucket,
                object_key=obj_key,
                payload_bytes=raw_bytes,
                mode="GOVERNANCE",
                retain_days=365,
            )

        self.analyst.append_audit_entry(
            inp.tenant_id,
            case_id=None,
            entity_type="DORA_EXIT_EXPORT_COMPLETED",
            entity_id=inp.approval_id,
            who_actor_id="system:temporal",
            who_role="SYSTEM",
            old_value=None,
            new_value=sha,
            why_rationale="DORA tenant portability bundle generated after CRO 4-eyes approval.",
            where_provenance={"object_key": obj_key, "job_id": inp.job_id},
            materiality_flag=True,
        )
        self.cases.update_job(
            inp.tenant_id,
            inp.job_id,
            status="COMPLETED",
            current_step="completed",
            progress_pct=100,
        )
        return ExitExportResult(
            job_id=inp.job_id,
            bundle_sha256=sha,
            bundle_object_key=obj_key,
            record_counts={
                "cases": len(cases),
                "policy_packs": len(packs),
                "prompts": len(prompts),
                "audit_entries": len(audit_entries),
            },
            status="COMPLETED",
        )

    @activity.defn(name="mark_governance_job_failed_activity")
    def mark_governance_job_failed_activity(
        self, tenant_id: str, job_id: str, error_code: str, error_summary: str
    ) -> None:
        self.cases.update_job(
            tenant_id,
            job_id,
            status="FAILED",
            current_step="failed",
            progress_pct=100,
            error_code=error_code,
            error_summary=error_summary[:500],
        )


def _extract_pages_from_bytes(raw: bytes) -> list[str]:
    """Extract UTF-8 or PDF text pages safely using pypdf if installed, else clean UTF-8 decode."""
    if raw[:4] == b"%PDF":
        try:
            import io

            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(raw))
            extracted = [(pg.extract_text() or "").strip() for pg in reader.pages]
            if any(extracted):
                return extracted
        except Exception as exc:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).debug("pypdf text extraction fallback: %s", exc)
    text = raw.decode("utf-8", errors="ignore").strip()
    return [text] if text else []


# =============================================================================
# 4 Deterministic Temporal Workflows (Zero Non-Deterministic I/O)
# =============================================================================


@workflow.defn(name="PolicyRagIngestionWorkflow")
class PolicyRagIngestionWorkflow:
    """Durable workflow ingesting <= 250 MiB Policy PDFs into `fdi_core.policy_rag_chunks`."""

    @workflow.run
    async def run(self, inp: PolicyRagIngestionInput) -> PolicyRagIngestionResult:
        try:
            return await workflow.execute_activity(
                "parse_and_index_policy_rag_activity",
                inp,
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=2),
                    backoff_coefficient=2.0,
                    maximum_attempts=3,
                ),
            )
        except ActivityError as exc:
            err = str(exc.cause or exc)
            await workflow.execute_activity(
                "mark_governance_job_failed_activity",
                args=[inp.tenant_id, inp.job_id, "POLICY_RAG_FAILED", err],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            return PolicyRagIngestionResult(
                policy_pack_id=inp.policy_pack_id,
                job_id=inp.job_id,
                chunk_count=0,
                status="FAILED",
                error=err,
            )


@workflow.defn(name="OverlayRecalcWorkflow")
class OverlayRecalcWorkflow:
    """Durable workflow asynchronously evaluating Layer 2 Policy Overlay DMN on case periods."""

    @workflow.run
    async def run(self, inp: OverlayRecalcInput) -> OverlayRecalcResult:
        try:
            return await workflow.execute_activity(
                "recalculate_policy_overlay_activity",
                inp,
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=1),
                    backoff_coefficient=2.0,
                    maximum_attempts=3,
                ),
            )
        except ActivityError as exc:
            err = str(exc.cause or exc)
            await workflow.execute_activity(
                "mark_governance_job_failed_activity",
                args=[inp.tenant_id, inp.job_id, "OVERLAY_RECALC_FAILED", err],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            return OverlayRecalcResult(
                case_id=inp.case_id,
                job_id=inp.job_id,
                overlay_enabled=inp.overlay_enabled,
                ratios_saved=0,
                status="FAILED",
                error=err,
            )


@workflow.defn(name="OnboardingGoLiveWorkflow")
class OnboardingGoLiveWorkflow:
    """Durable Tab 6 Go-Live verification gate executing the 4 isolation/storage/DMN/WORM probes (P1-6)."""

    @workflow.run
    async def run(self, inp: GoLiveWorkflowInput) -> GoLiveWorkflowResult:
        return await workflow.execute_activity(
            "execute_go_live_probes_activity",
            inp,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=RetryPolicy(maximum_attempts=2),
        )


@workflow.defn(name="ExitExportWorkflow")
class ExitExportWorkflow:
    """Durable DORA exit portability bundle workflow launched after CRO 4-eyes approval."""

    @workflow.run
    async def run(self, inp: ExitExportInput) -> ExitExportResult:
        try:
            return await workflow.execute_activity(
                "generate_exit_export_bundle_activity",
                inp,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        except ActivityError as exc:
            err = str(exc.cause or exc)
            await workflow.execute_activity(
                "mark_governance_job_failed_activity",
                args=[inp.tenant_id, inp.job_id, "EXIT_EXPORT_FAILED", err],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            return ExitExportResult(
                job_id=inp.job_id,
                bundle_sha256="",
                bundle_object_key="",
                record_counts={},
                status="FAILED",
                error=err,
            )


# =============================================================================
# Offline Deterministic In-Memory Adapter (Zero Network for Unit Tests)
# =============================================================================


class InMemoryGovernanceWorkflowAdapter:
    """Executes Sprint 5 governance activities synchronously and records workflow IDs for tests."""

    def __init__(self, activities: GovernanceActivities | None = None) -> None:
        self._activities = activities
        self.started_workflows: list[dict[str, Any]] = []

    def bind_activities(self, activities: GovernanceActivities) -> None:
        self._activities = activities

    def start_policy_rag_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        policy_pack_id: str,
        job_id: str,
        storage_object_key: str,
        file_name: str,
        document_language: str,
        correlation_id: str,
        inline_text_pages: list[str] | None = None,
    ) -> str:
        wf_id = f"fdi-policy-rag-{policy_pack_id[:8]}-{job_id[:8]}"
        self.started_workflows.append({"type": "PolicyRagIngestionWorkflow", "workflow_id": wf_id, "job_id": job_id})
        if self._activities is not None:
            self._activities.parse_and_index_policy_rag_activity(
                PolicyRagIngestionInput(
                    tenant_id=tenant_id,
                    policy_pack_id=policy_pack_id,
                    job_id=job_id,
                    storage_object_key=storage_object_key,
                    file_name=file_name,
                    document_language=document_language,
                    correlation_id=correlation_id,
                    inline_text_pages=list(inline_text_pages or []),
                )
            )
        return wf_id

    def start_overlay_recalc_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        case_id: str,
        job_id: str,
        overlay_enabled: bool,
        policy_pack_id: str | None,
        correlation_id: str,
    ) -> str:
        wf_id = f"fdi-overlay-{case_id[:8]}-{job_id[:8]}"
        self.started_workflows.append({"type": "OverlayRecalcWorkflow", "workflow_id": wf_id, "job_id": job_id})
        if self._activities is not None:
            self._activities.recalculate_policy_overlay_activity(
                OverlayRecalcInput(
                    tenant_id=tenant_id,
                    case_id=case_id,
                    job_id=job_id,
                    overlay_enabled=overlay_enabled,
                    policy_pack_id=policy_pack_id,
                    correlation_id=correlation_id,
                )
            )
        return wf_id

    def start_go_live_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        correlation_id: str,
    ) -> tuple[str, dict[str, Any]]:
        wf_id = f"fdi-golive-{tenant_slug}-{correlation_id[:8]}"
        self.started_workflows.append({"type": "OnboardingGoLiveWorkflow", "workflow_id": wf_id})
        assert self._activities is not None
        res = self._activities.execute_go_live_probes_activity(
            GoLiveWorkflowInput(tenant_id=tenant_id, tenant_slug=tenant_slug, correlation_id=correlation_id)
        )
        return wf_id, {"tenant_id": res.tenant_id, "status": res.status, "checks": res.checks, "temporal_workflow_id": wf_id}

    def start_exit_export_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        approval_id: str,
        job_id: str,
        include_documents: bool,
        include_audit_chain: bool,
        correlation_id: str,
    ) -> str:
        wf_id = f"fdi-exit-export-{approval_id[:8]}-{job_id[:8]}"
        self.started_workflows.append({"type": "ExitExportWorkflow", "workflow_id": wf_id, "job_id": job_id})
        if self._activities is not None:
            self._activities.generate_exit_export_bundle_activity(
                ExitExportInput(
                    tenant_id=tenant_id,
                    tenant_slug=tenant_slug,
                    approval_id=approval_id,
                    job_id=job_id,
                    include_documents=include_documents,
                    include_audit_chain=include_audit_chain,
                    correlation_id=correlation_id,
                )
            )
        return wf_id


__all__ = [
    "ExitExportInput",
    "ExitExportResult",
    "ExitExportWorkflow",
    "GoLiveWorkflowInput",
    "GoLiveWorkflowResult",
    "GovernanceActivities",
    "InMemoryGovernanceWorkflowAdapter",
    "OnboardingGoLiveWorkflow",
    "OverlayRecalcInput",
    "OverlayRecalcResult",
    "OverlayRecalcWorkflow",
    "PolicyRagIngestionInput",
    "PolicyRagIngestionResult",
    "PolicyRagIngestionWorkflow",
]
