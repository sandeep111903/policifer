"""Sprint 3 Major Gate: Deterministic 6-Stage Ingestion Pipeline (HC-TD-0008 De Groot Kaashandel B.V.),
Cold-Start WARMING_UP Recovery, Bounded Timeout, and Temporal Replayer Determinism Check."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer

from src.fdi_core.adapters.ai_http_adapters import deterministic_hash_embedding
from src.fdi_core.adapters.cold_start import ColdStartCoordinator
from src.fdi_core.adapters.kie_dmn_adapter import LocalReferenceDmnAdapter
from src.fdi_core.adapters.memory_case_repo import InMemoryCaseRuntimeRepository
from src.fdi_core.adapters.presigned_storage import InMemoryPresignedStorageAdapter
from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    CellBBox,
    ColdStartError,
    EmbeddingResult,
    EndpointRole,
    LLMInvocationResult,
    ParsedDocumentAST,
    ParsedPage,
    ParsedTable,
    ParsedTableRow,
)
from src.fdi_core.workflows.activities import IngestionActivities
from src.fdi_core.workflows.ingestion_workflow import (
    DocumentIngestionWorkflow,
    IngestionWorkflowInput,
    build_workflow_replay_manifest,
)

GOLDEN_PATH = Path(__file__).resolve().parent / "golden_vectors" / "neutral_health_vectors.json"
FROZEN_HISTORY_PATH = Path(__file__).resolve().parent / "golden_vectors" / "temporal_ingestion_history.json"


def _build_degroot_ast() -> ParsedDocumentAST:
    data = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    gv1 = data["vectors"][0]["inputs"]

    rows: list[ParsedTableRow] = []
    idx = 0
    for k, v in gv1.items():
        if k.startswith("prior_") or k in ("periodDays", "subordinated_to_bank"):
            continue
        idx += 1
        period_vals = {"2025": str(v)}
        prior_k = f"prior_{k}"
        if prior_k in gv1:
            period_vals["2024"] = str(gv1[prior_k])
        rows.append(
            ParsedTableRow(
                row_ref=f"r_{idx:03d}",
                label_orig=k,
                period_values=period_vals,
                bbox=CellBBox(page_no=2 if idx <= 15 else 3, x0=40.0, y0=100.0 + idx * 12, x1=520.0, y1=110.0 + idx * 12),
            )
        )

    return ParsedDocumentAST(
        page_count=4,
        language="nl",
        integrity_status="CLEAN",
        pages=(
            ParsedPage(page_no=1, page_type="DIRECTORS_REPORT", text="De Groot Kaashandel B.V. Annual Report FY2025."),
            ParsedPage(page_no=2, page_type="INCOME_STATEMENT", text="Revenue EUR 545,000,000; EBITDA EUR 56,700,000."),
            ParsedPage(page_no=3, page_type="BALANCE_SHEET", text="Total Assets EUR 388,000,000; Equity EUR 168,000,000."),
            ParsedPage(page_no=4, page_type="CASH_FLOW", text="Net Operating Cash Flow EUR 46,200,000; Capex EUR 24,500,000."),
        ),
        tables=(
            ParsedTable(
                table_ref="t_financials",
                statement_type="INCOME_STATEMENT",
                pages=(2, 3, 4),
                currency="EUR",
                scale="1",
                periods=("2024", "2025"),
                rows=tuple(rows),
            ),
        ),
        chunks_processed=1,
    )


class StubParser:
    def __init__(self, fail_first_probes: int = 0) -> None:
        self.probes = 0
        self.fail_first_probes = fail_first_probes

    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        self.probes += 1
        if self.probes <= self.fail_first_probes:
            raise ColdStartError("PARSER", "Docling container cold-starting")
        return 14.0

    def parse_document(self, config: AiEndpointConfig, **kwargs: Any) -> ParsedDocumentAST:
        return _build_degroot_ast()


class StubLlm:
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return 10.0

    def invoke_structured(self, config: AiEndpointConfig, *, task: str, user_payload: dict[str, Any], **kwargs: Any) -> LLMInvocationResult:
        if task == "canonical_row_mapping":
            mappings = [
                {"row_ref": r["row_ref"], "field_id": r["label"], "confidence": 0.99}
                for r in user_payload["rows"]
            ]
            return LLMInvocationResult(
                task=task, model_id=config.model_id, prompt_version=1, prompt_sha256="a" * 64, parsed_json={"mappings": mappings}
            )
        period = user_payload.get("period", "FY")
        return LLMInvocationResult(
            task=task,
            model_id=config.model_id,
            prompt_version=1,
            prompt_sha256="b" * 64,
            parsed_json={"brief": f"Factual summary for {period}: financial figures reconciled cleanly against statutory statements."},
        )


class StubVlm:
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return 10.0

    def extract_scanned_page(self, config: AiEndpointConfig, **kwargs: Any) -> LLMInvocationResult:
        return LLMInvocationResult(task="vlm", model_id=config.model_id, prompt_version=1, prompt_sha256="c" * 64, parsed_json={"rows": []})


class StubEmbedder:
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return 8.0

    def embed_texts(self, config: AiEndpointConfig, *, texts: list[str], **kwargs: Any) -> EmbeddingResult:
        return EmbeddingResult(
            model_id=config.model_id,
            dimensions=1024,
            vectors=tuple(deterministic_hash_embedding(t, dim=1024) for t in texts),
            elapsed_ms=5.0,
        )


def _wire_harness(fail_first_probes: int = 0):
    repo = InMemoryCaseRuntimeRepository()
    storage = InMemoryPresignedStorageAdapter()
    cold_start = ColdStartCoordinator()
    tenant_id = "tenant-degroot"

    cp = repo.create_counterparty(tenant_id, {"legal_name": "De Groot Kaashandel B.V.", "country_code": "NL", "portfolio_id": "sme"})
    case = repo.create_case(tenant_id, {"counterparty_id": cp.counterparty_id, "requested_periods": ["2024", "2025"]}, created_by="fs-1")
    raw_pdf = b"%PDF-1.7 HC-TD-0008 De Groot Kaashandel B.V."
    doc, _ = repo.create_or_reuse_document_intent(
        tenant_id,
        tenant_slug="rab-nl",
        case=case,
        original_file_name="HC-TD-0008_AnnualAccountsFinal_2025.pdf",
        size_bytes=len(raw_pdf),
        sha256=hashlib.sha256(raw_pdf).hexdigest(),
        mime_type="application/pdf",
        doc_category="CAT1_STATUTORY_ACCOUNTS",
        scenario="ACTUAL",
    )
    storage.simulate_client_upload(bucket="fdi-mvp1-documents", object_key=doc.storage_object_key, data=raw_pdf)
    job = repo.create_job(
        tenant_id,
        job_type="CASE_DOCUMENT",
        case_id=case.case_id,
        document_id=doc.document_id,
        temporal_workflow_id="wf-degroot-1",
        correlation_id="corr-degroot-1",
        created_by="fs-1",
    )

    def ep_resolver(tid: str, role: EndpointRole) -> AiEndpointConfig:
        return AiEndpointConfig(tid, role, "MODAL_HTTPS", f"https://fdi.modal.run/{role.lower()}", "test-model", "key")

    activities = IngestionActivities(
        case_repo=repo,
        storage=storage,
        parser=StubParser(fail_first_probes=fail_first_probes),
        llm=StubLlm(),
        vlm=StubVlm(),
        embedder=StubEmbedder(),
        dmn_engine=LocalReferenceDmnAdapter(),
        cold_start=cold_start,
        endpoint_resolver=ep_resolver,
        bucket_resolver=lambda _tid: "fdi-mvp1-documents",
    )
    wf_input = IngestionWorkflowInput(
        tenant_id=tenant_id,
        case_id=case.case_id,
        document_id=doc.document_id,
        job_id=job.job_id,
        correlation_id="corr-degroot-1",
        max_cold_start_wait_s=30,
        cold_start_poll_s=10,
    )
    return repo, activities, wf_input


def test_6stage_ingestion_pipeline_with_cold_start_warming_recovery_on_degroot_hc_td_0008():
    repo, activities, wf_input = _wire_harness(fail_first_probes=1)

    # Probe 1: PARSER cold -> job enters WARMING_UP
    pre1 = activities.preflight_warmup_activity(wf_input)
    assert pre1.ready is False
    assert "PARSER" in pre1.warming_roles
    job = repo.get_job(wf_input.tenant_id, wf_input.job_id)
    assert job is not None and job.status == "WARMING_UP"

    # Probe 2: PARSER warm -> READY
    pre2 = activities.preflight_warmup_activity(wf_input)
    assert pre2.ready is True

    parsed = activities.parse_document_activity(wf_input)
    assert parsed.page_count == 4 and parsed.integrity_status == "CLEAN"

    # Simulate worker crash/restart between parse and map/embed/validate:
    # brand-new IngestionActivities instance with zero in-process state!
    restarted_activities = IngestionActivities(
        case_repo=repo,
        storage=activities.storage,
        parser=activities.parser,
        llm=activities.llm,
        vlm=activities.vlm,
        embedder=activities.embedder,
        dmn_engine=activities.dmn_engine,
        cold_start=activities.cold_start,
        endpoint_resolver=activities.endpoint_resolver,
        bucket_resolver=activities.bucket_resolver,
    )

    mapped = restarted_activities.map_and_extract_activity(wf_input)
    assert mapped.periods_detected == ["2024", "2025"]

    emb = restarted_activities.embed_case_chunks_activity(wf_input)
    assert emb.chunks_embedded == 4 and emb.dimensions == 1024

    calc = restarted_activities.validate_and_calculate_activity(wf_input, mapped.periods_detected)
    assert calc.periods_calculated == 2
    assert calc.tier1_blockers == []
    assert len(calc.dmn_xml_sha256) == 64

    final_status = restarted_activities.generate_narrative_activity(
        wf_input, parsed.integrity_status, calc.tier1_blockers
    )
    assert final_status == "COMPLETED"

    periods = repo.get_case_financials(wf_input.tenant_id, wf_input.case_id)
    fy25 = next(p for p in periods if p.period_label == "2025")
    assert fy25.ratios["DSCR"]["value"] == "3.0321"
    assert fy25.ratios["EQUITY_RATIO"]["value"] == "0.4330"
    assert fy25.ratios["REVENUE_GROWTH"]["value"] == "0.0803"
    assert fy25.narrative_brief is not None and len(fy25.narrative_brief.split()) < 100
    assert "revenue" in fy25.field_bboxes


def test_bounded_cold_start_failure_marks_job_and_document_failed_for_sha_reuse():
    repo, activities, wf_input = _wire_harness(fail_first_probes=99)
    pre = activities.preflight_warmup_activity(wf_input)
    assert pre.ready is False

    activities.mark_job_failed_activity(wf_input, "AI_ENDPOINT_UNAVAILABLE", "PARSER stayed cold")
    job = repo.get_job(wf_input.tenant_id, wf_input.job_id)
    doc = repo.get_document(wf_input.tenant_id, wf_input.case_id, wf_input.document_id)
    assert job is not None and job.status == "FAILED" and job.error_code == "AI_ENDPOINT_UNAVAILABLE"
    assert doc is not None and doc.upload_status == "FAILED"


@pytest.mark.asyncio
async def test_temporal_workflow_replay_determinism_on_frozen_aws_history():
    manifest = build_workflow_replay_manifest()
    assert manifest["workflow_name"] == "DocumentIngestionWorkflow"
    if not FROZEN_HISTORY_PATH.exists():
        pytest.skip("Frozen AWS Temporal history not yet captured; populated during live AWS Sprint 3 verification.")
    raw = FROZEN_HISTORY_PATH.read_text(encoding="utf-8")
    history = WorkflowHistory.from_json("wf-degroot-live", raw)
    replayer = Replayer(workflows=[DocumentIngestionWorkflow])
    await replayer.replay_workflow(history)
