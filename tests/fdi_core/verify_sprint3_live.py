"""Sprint 3 Major Gate Live AWS Verification (runs on i-0d9e40c8b116334aa over fdi_internal).

Proves end-to-end against LIVE AWS services:
  1. Real AWS S3 Presigned POST (fdi-mvp1-documents-933516006454) + SHA-256 verification + presigned GET viewer URL
  2. Real AWS Temporal (temporal:7233) executing DocumentIngestionWorkflow on HC-TD-0008 (De Groot Kaashandel B.V.)
     with real WARMING_UP durable timer -> PARSING -> MAPPING -> EMBEDDING -> LIVE AWS Apache KIE DMN 1.5
     (http://dmn-service:8090) + Locked C-01..C-14 -> NARRATIVE -> COMPLETED
  3. Real Temporal Replayer determinism verification on the actual recorded AWS Temporal WorkflowHistory
     (also writes frozen history JSON so local/CI pytest replays the real AWS history in <0.2s!)
  4. Real Temporal bounded cold-start timeout -> clean FAILED / AI_ENDPOINT_UNAVAILABLE
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import boto3
import httpx
from temporalio.client import Client
from temporalio.worker import Replayer, Worker

sys.path.insert(0, "/work")

from src.fdi_core.adapters.ai_http_adapters import deterministic_hash_embedding
from src.fdi_core.adapters.cold_start import ColdStartCoordinator
from src.fdi_core.adapters.kie_dmn_adapter import ApacheKieDmnAdapter
from src.fdi_core.adapters.memory_case_repo import InMemoryCaseRuntimeRepository
from src.fdi_core.adapters.presigned_storage import AwsS3PresignedStorageAdapter
from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    CellBBox,
    ColdStartError,
    EmbeddingResult,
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
)

TEMPORAL_ADDR = sys.argv[1] if len(sys.argv) > 1 else "temporal:7233"
DMN_URL = sys.argv[2] if len(sys.argv) > 2 else "http://dmn-service:8090"
S3_BUCKET = sys.argv[3] if len(sys.argv) > 3 else "fdi-mvp1-documents-933516006454"
HISTORY_OUT = Path(sys.argv[4] if len(sys.argv) > 4 else "/work/temporal_ingestion_history.json")
GOLDEN_PATH = Path("/work/tests/fdi_core/golden_vectors/neutral_health_vectors.json")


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


class LiveSimParser:
    def __init__(self, fail_first: int = 1) -> None:
        self.probes = 0
        self.fail_first = fail_first

    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        self.probes += 1
        if self.probes <= self.fail_first:
            raise ColdStartError("PARSER", "Docling container cold-starting")
        return 11.2

    def parse_document(self, config: AiEndpointConfig, *, document_bytes: bytes, **kwargs: Any) -> ParsedDocumentAST:
        assert document_bytes.startswith(b"%PDF-1.7"), "Expected real S3-fetched PDF bytes"
        return _build_degroot_ast()


class LiveSimLlm:
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return 9.4

    def invoke_structured(self, config: AiEndpointConfig, *, task: str, user_payload: dict[str, Any], **kwargs: Any) -> LLMInvocationResult:
        if task == "canonical_row_mapping":
            mappings = [{"row_ref": r["row_ref"], "field_id": r["label"], "confidence": 0.99} for r in user_payload["rows"]]
            return LLMInvocationResult(task=task, model_id=config.model_id, prompt_version=1, prompt_sha256="a" * 64, parsed_json={"mappings": mappings})
        return LLMInvocationResult(
            task=task,
            model_id=config.model_id,
            prompt_version=1,
            prompt_sha256="b" * 64,
            parsed_json={"brief": f"Factual summary for {user_payload.get('period')}: verified via Apache KIE DMN 1.5."},
        )


class LiveSimVlm:
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return 10.0

    def extract_scanned_page(self, config: AiEndpointConfig, **kwargs: Any) -> LLMInvocationResult:
        return LLMInvocationResult(task="vlm", model_id=config.model_id, prompt_version=1, prompt_sha256="c" * 64, parsed_json={"rows": []})


class LiveSimEmbedder:
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return 7.5

    def embed_texts(self, config: AiEndpointConfig, *, texts: list[str], **kwargs: Any) -> EmbeddingResult:
        return EmbeddingResult(
            model_id=config.model_id,
            dimensions=1024,
            vectors=tuple(deterministic_hash_embedding(t, dim=1024) for t in texts),
            elapsed_ms=4.0,
        )


async def run_live() -> int:
    s3_client = boto3.client("s3", region_name="eu-central-1")
    s3_adapter = AwsS3PresignedStorageAdapter(region_name="eu-central-1", s3_client=s3_client)
    dmn_adapter = ApacheKieDmnAdapter(base_url=DMN_URL, timeout_s=15.0)

    repo = InMemoryCaseRuntimeRepository()
    tenant_id = f"tenant-s3-{uuid.uuid4().hex[:6]}"
    cp = repo.create_counterparty(tenant_id, {"legal_name": "De Groot Kaashandel B.V.", "country_code": "NL", "portfolio_id": "sme"})
    case = repo.create_case(tenant_id, {"counterparty_id": cp.counterparty_id, "requested_periods": ["2024", "2025"]}, created_by="fs-live")

    pdf_bytes = b"%PDF-1.7 HC-TD-0008 De Groot Kaashandel B.V. Sprint 3 Live Presigned POST Test"
    sha_hex = hashlib.sha256(pdf_bytes).hexdigest()
    doc, _ = repo.create_or_reuse_document_intent(
        tenant_id,
        tenant_slug="sprint3-verify",
        case=case,
        original_file_name="HC-TD-0008_AnnualAccountsFinal_2025.pdf",
        size_bytes=len(pdf_bytes),
        sha256=sha_hex,
        mime_type="application/pdf",
        doc_category="CAT1_STATUTORY_ACCOUNTS",
        scenario="ACTUAL",
    )

    # 1. LIVE AWS S3 Presigned POST upload + SHA-256 verification + Presigned GET viewer URL
    try:
        policy = s3_adapter.create_presigned_post(
            bucket=S3_BUCKET,
            object_key=doc.storage_object_key,
            content_type="application/pdf",
            max_bytes=100 * 1024 * 1024,
            sha256_hex=sha_hex,
            expires_in_s=300,
        )
        with httpx.Client(timeout=30.0) as hc:
            up_resp = hc.post(policy.url, data=policy.fields, files={"file": ("HC-TD-0008.pdf", pdf_bytes, "application/pdf")})
            assert up_resp.status_code in (200, 204), f"S3 Presigned POST failed: {up_resp.status_code} {up_resp.text}"

        meta = s3_adapter.inspect_uploaded_object(bucket=S3_BUCKET, object_key=doc.storage_object_key)
        assert meta.exists and meta.size_bytes == len(pdf_bytes) and meta.sha256_hex == sha_hex, f"S3 head verify failed: {meta}"

        viewer_url = s3_adapter.create_presigned_viewer_url(bucket=S3_BUCKET, object_key=doc.storage_object_key, expires_in_s=300)
        with httpx.Client(timeout=30.0) as hc:
            get_resp = hc.get(viewer_url)
            assert get_resp.status_code == 200 and get_resp.content == pdf_bytes
        print(f"[PASS 1/4] LIVE AWS S3 Presigned POST + SHA-256 verify + Presigned GET viewer URL ({len(pdf_bytes)} bytes in {S3_BUCKET})")

        # 2. LIVE AWS Temporal + LIVE AWS Apache KIE DMN 1.5 E2E Ingestion
        client = await Client.connect(TEMPORAL_ADDR, namespace="default")
        job1 = repo.create_job(
            tenant_id,
            job_type="CASE_DOCUMENT",
            case_id=case.case_id,
            document_id=doc.document_id,
            temporal_workflow_id=f"wf-s3-live-{uuid.uuid4().hex[:8]}",
            correlation_id="corr-s3-live-1",
            created_by="fs-live",
        )
        cold_start1 = ColdStartCoordinator()
        acts1 = IngestionActivities(
            case_repo=repo,
            storage=s3_adapter,
            parser=LiveSimParser(fail_first=1),
            llm=LiveSimLlm(),
            vlm=LiveSimVlm(),
            embedder=LiveSimEmbedder(),
            dmn_engine=dmn_adapter,
            cold_start=cold_start1,
            endpoint_resolver=lambda tid, role: AiEndpointConfig(tid, role, "MODAL_HTTPS", f"https://fdi.modal.run/{role.lower()}", "test-model", "k"),
            bucket_resolver=lambda _tid: S3_BUCKET,
        )
        tq1 = f"fdi-s3-live-{uuid.uuid4().hex[:8]}"
        async with Worker(
            client,
            task_queue=tq1,
            workflows=[DocumentIngestionWorkflow],
            activities=[
                acts1.preflight_warmup_activity,
                acts1.mark_job_failed_activity,
                acts1.parse_document_activity,
                acts1.map_and_extract_activity,
                acts1.embed_case_chunks_activity,
                acts1.validate_and_calculate_activity,
                acts1.generate_narrative_activity,
            ],
            activity_executor=ThreadPoolExecutor(max_workers=8),
        ):
            handle = await client.start_workflow(
                DocumentIngestionWorkflow.run,
                IngestionWorkflowInput(
                    tenant_id=tenant_id,
                    case_id=case.case_id,
                    document_id=doc.document_id,
                    job_id=job1.job_id,
                    correlation_id="corr-s3-live-1",
                    max_cold_start_wait_s=15,
                    cold_start_poll_s=2,
                ),
                id=job1.temporal_workflow_id,
                task_queue=tq1,
            )
            out1 = await handle.result()
            assert out1.final_status == "COMPLETED", f"Expected COMPLETED, got {out1}"
            assert out1.periods_calculated == 2
            assert out1.tier1_blockers == []

            periods = repo.get_case_financials(tenant_id, case.case_id)
            fy25 = next(p for p in periods if p.period_label == "2025")
            assert fy25.ratios["DSCR"]["value"] == "3.0321", f"DSCR mismatch: {fy25.ratios['DSCR']}"
            assert fy25.ratios["EQUITY_RATIO"]["value"] == "0.4330", f"EQUITY_RATIO mismatch: {fy25.ratios['EQUITY_RATIO']}"
            assert fy25.ratios["REVENUE_GROWTH"]["value"] == "0.0803", f"REV_GROWTH mismatch: {fy25.ratios['REVENUE_GROWTH']}"
            print(
                f"[PASS 2/4] LIVE AWS Temporal + LIVE Apache KIE DMN 1.5 E2E: status={out1.final_status} "
                f"periods={out1.periods_calculated} DSCR={fy25.ratios['DSCR']['value']} "
                f"EQUITY_RATIO={fy25.ratios['EQUITY_RATIO']['value']} dmn_sha256={out1.dmn_xml_sha256[:16]}..."
            )

            # 3. LIVE Temporal Replayer Determinism Verification on actual recorded AWS history!
            history = await handle.fetch_history()
            replayer = Replayer(workflows=[DocumentIngestionWorkflow])
            await replayer.replay_workflow(history)
            HISTORY_OUT.write_text(history.to_json(), encoding="utf-8")
            print(f"[PASS 3/4] LIVE Temporal Replayer PASS on recorded AWS history ({len(history.events)} events, saved to {HISTORY_OUT})")

        # 4. LIVE Temporal Bounded Cold-Start Timeout Test
        job2 = repo.create_job(
            tenant_id,
            job_type="CASE_DOCUMENT",
            case_id=case.case_id,
            document_id=doc.document_id,
            temporal_workflow_id=f"wf-s3-to-{uuid.uuid4().hex[:8]}",
            correlation_id="corr-s3-timeout",
            created_by="fs-live",
        )
        acts2 = IngestionActivities(
            case_repo=repo,
            storage=s3_adapter,
            parser=LiveSimParser(fail_first=99),
            llm=LiveSimLlm(),
            vlm=LiveSimVlm(),
            embedder=LiveSimEmbedder(),
            dmn_engine=dmn_adapter,
            cold_start=ColdStartCoordinator(),
            endpoint_resolver=lambda tid, role: AiEndpointConfig(tid, role, "MODAL_HTTPS", f"https://fdi.modal.run/{role.lower()}", "test-model", "k"),
            bucket_resolver=lambda _tid: S3_BUCKET,
        )
        tq2 = f"fdi-s3-to-{uuid.uuid4().hex[:8]}"
        async with Worker(
            client,
            task_queue=tq2,
            workflows=[DocumentIngestionWorkflow],
            activities=[
                acts2.preflight_warmup_activity,
                acts2.mark_job_failed_activity,
                acts2.parse_document_activity,
                acts2.map_and_extract_activity,
                acts2.embed_case_chunks_activity,
                acts2.validate_and_calculate_activity,
                acts2.generate_narrative_activity,
            ],
            activity_executor=ThreadPoolExecutor(max_workers=8),
        ):
            out2 = await client.execute_workflow(
                DocumentIngestionWorkflow.run,
                IngestionWorkflowInput(
                    tenant_id=tenant_id,
                    case_id=case.case_id,
                    document_id=doc.document_id,
                    job_id=job2.job_id,
                    correlation_id="corr-s3-timeout",
                    max_cold_start_wait_s=2,
                    cold_start_poll_s=1,
                ),
                id=job2.temporal_workflow_id,
                task_queue=tq2,
            )
            assert out2.final_status == "FAILED" and out2.error_code == "AI_ENDPOINT_UNAVAILABLE", f"Unexpected timeout out: {out2}"
            print(f"[PASS 4/4] LIVE Temporal Bounded Cold-Start Timeout: status={out2.final_status} error_code={out2.error_code}")

        print("ALL_4_LIVE_SPRINT3_MAJOR_GATE_PROBES_PASSED=TRUE")
        return 0
    finally:
        # Clean up temporary S3 verification object cleanly
        with contextlib.suppress(Exception):
            s3_client.delete_object(Bucket=S3_BUCKET, Key=doc.storage_object_key)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_live()))
