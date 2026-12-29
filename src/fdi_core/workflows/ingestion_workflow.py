"""Durable, Replay-Safe Temporal Workflow for Financial Document Ingestion.

Strict Temporal determinism rules:
  - ID-only workflow inputs (zero raw PDF bytes or PII in Temporal event history)
  - Zero wall-clock/sleep/random/network/DB calls inside workflow code
  - Non-blocking `workflow.sleep` timers for WARMING_UP cold-start pauses (Control #1 & #6 & #7)
  - Separate retry policy for transport/cold-start resilience on every AI/parser activity
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy


@dataclass
class IngestionWorkflowInput:
    tenant_id: str
    case_id: str
    document_id: str
    job_id: str
    correlation_id: str
    max_cold_start_wait_s: int = 180
    cold_start_poll_s: int = 10


@dataclass
class PreflightResult:
    ready: bool
    warming_roles: list[str] = field(default_factory=list)


@dataclass
class ParseResult:
    page_count: int
    chunks_processed: int
    integrity_status: str
    table_count: int
    row_count: int


@dataclass
class MappingResult:
    periods_detected: list[str]
    mapped_fields_count: int
    prompt_sha256: str


@dataclass
class EmbedResult:
    chunks_embedded: int
    dimensions: int


@dataclass
class ValidateCalcResult:
    periods_calculated: int
    tier1_blockers: list[str]
    dmn_xml_sha256: str


@dataclass
class IngestionWorkflowOutput:
    job_id: str
    final_status: str
    periods_calculated: int = 0
    tier1_blockers: list[str] = field(default_factory=list)
    dmn_xml_sha256: str = ""
    error_code: str | None = None


COLD_START_ACTIVITY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=5,
    non_retryable_error_types=["ValueError", "FdiProblemError", "SchemaRepairExhaustedError"],
)


@workflow.defn(name="DocumentIngestionWorkflow")
class DocumentIngestionWorkflow:
    """Durable 6-stage ingestion pipeline: WARMING_UP -> PARSING -> EXTRACTING/MAPPING -> EMBEDDING -> VALIDATING -> NARRATIVE."""

    @workflow.run
    async def run(self, inp: IngestionWorkflowInput) -> IngestionWorkflowOutput:
        # Stage 1: Cold-start pre-flight gate with durable non-blocking workflow.sleep timers
        waited_s = 0
        while True:
            pre = await workflow.execute_activity(
                "preflight_warmup_activity",
                inp,
                result_type=PreflightResult,
                start_to_close_timeout=timedelta(seconds=45),
                retry_policy=COLD_START_ACTIVITY_RETRY,
            )
            if pre.ready:
                break
            if waited_s >= inp.max_cold_start_wait_s:
                await workflow.execute_activity(
                    "mark_job_failed_activity",
                    args=[
                        inp,
                        "AI_ENDPOINT_UNAVAILABLE",
                        f"Endpoints remained cold past {inp.max_cold_start_wait_s}s: {', '.join(pre.warming_roles)}",
                    ],
                    start_to_close_timeout=timedelta(seconds=30),
                )
                return IngestionWorkflowOutput(
                    job_id=inp.job_id,
                    final_status="FAILED",
                    error_code="AI_ENDPOINT_UNAVAILABLE",
                )
            sleep_step = min(inp.cold_start_poll_s, inp.max_cold_start_wait_s - waited_s)
            await workflow.sleep(timedelta(seconds=max(1, sleep_step)))
            waited_s += max(1, sleep_step)

        # Stage 2: Chunked HTTPS Docling parsing (with activity heartbeats)
        parsed = await workflow.execute_activity(
            "parse_document_activity",
            inp,
            result_type=ParseResult,
            start_to_close_timeout=timedelta(minutes=5),
            heartbeat_timeout=timedelta(seconds=60),
            retry_policy=COLD_START_ACTIVITY_RETRY,
        )

        # Stage 3: Structured row-ID-to-canonical mapping (LLM/VLM never invents numbers)
        mapped = await workflow.execute_activity(
            "map_and_extract_activity",
            inp,
            result_type=MappingResult,
            start_to_close_timeout=timedelta(minutes=3),
            heartbeat_timeout=timedelta(seconds=60),
            retry_policy=COLD_START_ACTIVITY_RETRY,
        )

        # Stage 4: BAAI/bge-m3 1024-d chunk embedding for exact-KNN case search
        _emb = await workflow.execute_activity(
            "embed_case_chunks_activity",
            inp,
            result_type=EmbedResult,
            start_to_close_timeout=timedelta(minutes=3),
            heartbeat_timeout=timedelta(seconds=60),
            retry_policy=COLD_START_ACTIVITY_RETRY,
        )

        # Stage 5: Locked C-01..C-14 + Apache KIE DMN 1.5 Neutral Health calculation
        calc = await workflow.execute_activity(
            "validate_and_calculate_activity",
            args=[inp, mapped.periods_detected],
            result_type=ValidateCalcResult,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=COLD_START_ACTIVITY_RETRY,
        )

        # Stage 6: Non-advisory factual brief (<100 words, EU AI Act guardrail) + final status
        final_status = await workflow.execute_activity(
            "generate_narrative_activity",
            args=[inp, parsed.integrity_status, calc.tier1_blockers],
            result_type=str,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=COLD_START_ACTIVITY_RETRY,
        )

        return IngestionWorkflowOutput(
            job_id=inp.job_id,
            final_status=final_status,
            periods_calculated=calc.periods_calculated,
            tier1_blockers=calc.tier1_blockers,
            dmn_xml_sha256=calc.dmn_xml_sha256,
        )


def build_workflow_replay_manifest() -> dict[str, Any]:
    """Metadata describing the deterministic workflow version for replay CI verification."""
    return {
        "workflow_name": "DocumentIngestionWorkflow",
        "version": "1.0.0",
        "stages": [
            "WARMING_UP",
            "PARSING",
            "EXTRACTING",
            "MAPPING",
            "VALIDATING",
            "NARRATIVE",
        ],
    }
