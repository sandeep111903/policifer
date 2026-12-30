"""Idempotent, Durable, Non-Blocking Temporal Activities for Financial Document Ingestion.

Sprint 3.5 Hardening guarantees:
  - P0-2: ZERO in-process worker memory state (`self._parsed_ast` / `self._mapped_periods` removed).
    All intermediate AST tables, rows, pending chunks, and extracted periods persist durably via
    `CaseRuntimeRepositoryPort` (`pages`, `fin_tables`, `fin_table_rows`, `mapping_runs`,
    `case_chunks`, `financial_periods`, `financial_states`) so worker restarts never break runs.
  - P0-3: All activities are synchronous `def` executed by Temporal's `ThreadPoolExecutor`
    activity executor, ensuring sync `httpx`/`psycopg` I/O never blocks the asyncio event loop.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
from collections.abc import Callable
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from temporalio import activity

from src.fdi_core.adapters.ai_http_adapters import validate_narrative_non_advisory
from src.fdi_core.adapters.cold_start import ColdStartCoordinator
from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    DocumentParserPort,
    EmbeddingProviderPort,
    EndpointRole,
    LLMProviderPort,
    VLMProviderPort,
)
from src.fdi_core.ports.analyst_ports import AnalystTrustRepositoryPort
from src.fdi_core.ports.case_ports import (
    CaseChunkRecord,
    CaseRuntimeRepositoryPort,
    FieldProvenanceMeta,
    JobStepRecord,
    PeriodFinancialState,
    PresignedStoragePort,
)
from src.fdi_core.ports.dmn_port import DecisionAndFormulaPort
from src.fdi_core.validation.checks import LockedAccountingValidator
from src.fdi_core.workflows.ingestion_workflow import (
    EmbedResult,
    IngestionWorkflowInput,
    MappingResult,
    ParseResult,
    PreflightResult,
    ValidateCalcResult,
)

ROW_MAPPING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["mappings"],
    "properties": {
        "mappings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["row_ref", "field_id", "confidence"],
                "properties": {
                    "row_ref": {"type": "string"},
                    "field_id": {"type": "string"},
                    "confidence": {"type": "number"},
                },
            },
        }
    },
}

NARRATIVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["brief"],
    "properties": {
        "brief": {"type": "string"},
    },
}


def _safe_heartbeat(payload: dict[str, Any]) -> None:
    with contextlib.suppress(RuntimeError):
        if activity.in_activity():
            activity.heartbeat(payload)


class IngestionActivities:
    """100% stateless, crash-recoverable activity bundle wired strictly via Hexagonal Ports."""

    def __init__(
        self,
        *,
        case_repo: CaseRuntimeRepositoryPort,
        storage: PresignedStoragePort,
        parser: DocumentParserPort,
        llm: LLMProviderPort,
        vlm: VLMProviderPort,
        embedder: EmbeddingProviderPort,
        dmn_engine: DecisionAndFormulaPort,
        cold_start: ColdStartCoordinator,
        endpoint_resolver: Callable[[str, EndpointRole], AiEndpointConfig],
        bucket_resolver: Callable[[str], str],
        analyst_repo: AnalystTrustRepositoryPort | None = None,
    ) -> None:
        self.case_repo = case_repo
        self.storage = storage
        self.parser = parser
        self.llm = llm
        self.vlm = vlm
        self.embedder = embedder
        self.dmn_engine = dmn_engine
        self.cold_start = cold_start
        self.endpoint_resolver = endpoint_resolver
        self.bucket_resolver = bucket_resolver
        self.analyst_repo = analyst_repo
        self._validator = LockedAccountingValidator()

    def _probe_for_role(self, role: EndpointRole) -> Callable[[AiEndpointConfig], float]:
        if role == "PARSER":
            return lambda cfg: self.parser.probe_health(cfg)
        if role == "LLM":
            return lambda cfg: self.llm.probe_health(cfg)
        if role == "VLM":
            return lambda cfg: self.vlm.probe_health(cfg)
        return lambda cfg: self.embedder.probe_health(cfg)

    @activity.defn(name="preflight_warmup_activity")
    def preflight_warmup_activity(self, inp: IngestionWorkflowInput) -> PreflightResult:
        required_roles: tuple[EndpointRole, ...] = ("PARSER", "LLM", "EMBEDDING")
        warming: list[str] = []
        for role in required_roles:
            cfg = self.endpoint_resolver(inp.tenant_id, role)
            self.cold_start.register_endpoint(cfg)
            st = self.cold_start.get_status(inp.tenant_id, role)
            if st is None or st.readiness != "READY":
                fut = self.cold_start.warmup_single_flight(cfg, self._probe_for_role(role))
                try:
                    st = fut.result(timeout=5.0)
                except (FuturesTimeoutError, RuntimeError):
                    st = self.cold_start.get_status(inp.tenant_id, role)
                if st is None or st.readiness != "READY":
                    warming.append(role)

        if warming:
            self.case_repo.update_job(
                inp.tenant_id,
                inp.job_id,
                status="WARMING_UP",
                current_step=f"warming_up:{','.join(warming)}",
                progress_pct=5,
                heartbeat_at=datetime.now(UTC).isoformat(),
            )
            return PreflightResult(ready=False, warming_roles=warming)

        return PreflightResult(ready=True, warming_roles=[])

    @activity.defn(name="mark_job_failed_activity")
    def mark_job_failed_activity(
        self, inp: IngestionWorkflowInput, error_code: str, error_summary: str
    ) -> None:
        self.case_repo.update_job(
            inp.tenant_id,
            inp.job_id,
            status="FAILED",
            current_step="failed",
            progress_pct=100,
            error_code=error_code,
            error_summary=error_summary,
            append_step=JobStepRecord(step_seq=99, step_name="failed", status="FAILED", metadata={"error_code": error_code}),
        )
        self.case_repo.update_document_status(inp.tenant_id, inp.document_id, upload_status="FAILED")

    @activity.defn(name="parse_document_activity")
    def parse_document_activity(self, inp: IngestionWorkflowInput) -> ParseResult:
        t0 = time.perf_counter()
        self.case_repo.update_job(inp.tenant_id, inp.job_id, status="PARSING", current_step="parsing_pdf", progress_pct=20)
        doc = self.case_repo.get_document(inp.tenant_id, inp.case_id, inp.document_id)
        if doc is None:
            raise ValueError(f"Document {inp.document_id} not found for case {inp.case_id}")

        bucket = self.bucket_resolver(inp.tenant_id)
        raw_bytes = self.storage.get_object_bytes(bucket=bucket, object_key=doc.storage_object_key)
        cfg = self.endpoint_resolver(inp.tenant_id, "PARSER")
        _safe_heartbeat({"stage": "PARSING", "document_id": inp.document_id})

        ast = self.parser.parse_document(
            cfg,
            document_bytes=raw_bytes,
            mime_type=doc.mime_type,
            filename=doc.original_file_name,
            page_chunk_size=25,
            correlation_id=inp.correlation_id,
        )
        # Durable persistence into pages, fin_tables, fin_table_rows, and PENDING case_chunks (zero RAM handoff!)
        self.case_repo.save_parsed_ast(inp.tenant_id, inp.case_id, inp.document_id, ast)
        self.case_repo.update_document_status(
            inp.tenant_id,
            inp.document_id,
            upload_status="VERIFIED",
            page_count=ast.page_count,
            integrity_status=ast.integrity_status,
        )
        row_cnt = sum(len(t.rows) for t in ast.tables)
        dur = int((time.perf_counter() - t0) * 1000)
        self.case_repo.update_job(
            inp.tenant_id,
            inp.job_id,
            status="PARSING",
            current_step="parsed",
            progress_pct=35,
            append_step=JobStepRecord(
                step_seq=1,
                step_name="parse_document",
                status="COMPLETED",
                duration_ms=dur,
                metadata={"pages": ast.page_count, "tables": len(ast.tables), "rows": row_cnt, "integrity": ast.integrity_status},
            ),
        )
        return ParseResult(
            page_count=ast.page_count,
            chunks_processed=ast.chunks_processed,
            integrity_status=ast.integrity_status,
            table_count=len(ast.tables),
            row_count=row_cnt,
        )

    @activity.defn(name="map_and_extract_activity")
    def map_and_extract_activity(self, inp: IngestionWorkflowInput) -> MappingResult:
        t0 = time.perf_counter()
        self.case_repo.update_job(inp.tenant_id, inp.job_id, status="MAPPING", current_step="mapping_canonical_fields", progress_pct=50)
        tables = self.case_repo.get_parsed_tables(inp.tenant_id, inp.document_id)
        if not tables:
            raise ValueError("Durable parsed tables missing; parse_document_activity must precede mapping.")
        doc = self.case_repo.get_document(inp.tenant_id, inp.case_id, inp.document_id)
        scenario = (doc.scenario if doc and doc.scenario else "ACTUAL")

        # Prepare row descriptors (IDs + labels only — LLM maps row_ref -> field_id, NEVER generates numbers!)
        row_index: dict[str, tuple[Any, Any]] = {}
        prompt_rows: list[dict[str, str]] = []
        for tbl in tables:
            for row in tbl.rows:
                row_index[row.row_ref] = (tbl, row)
                prompt_rows.append({"row_ref": row.row_ref, "label": row.label_orig, "statement": tbl.statement_type})

        cfg = self.endpoint_resolver(inp.tenant_id, "LLM")
        _safe_heartbeat({"stage": "MAPPING", "rows": len(prompt_rows)})
        input_hash = hashlib.sha256(json.dumps(prompt_rows, sort_keys=True).encode("utf-8")).hexdigest()
        llm_res = self.llm.invoke_structured(
            cfg,
            task="canonical_row_mapping",
            system_prompt="Map each financial table row_ref to its canonical IFRS field_id. Output row_ref and field_id only; never output numbers.",
            user_payload={"rows": prompt_rows},
            json_schema=ROW_MAPPING_SCHEMA,
            correlation_id=inp.correlation_id,
        )
        self.case_repo.record_mapping_run(
            inp.tenant_id,
            inp.document_id,
            prompt_sha256=llm_res.prompt_sha256,
            model_id=llm_res.model_id,
            input_hash=input_hash,
            validated_output=llm_res.parsed_json,
        )

        # Load existing case financials to honor B4 override locks and detect A4 cross-document conflicts
        existing_fin = {
            p.period_label: p for p in self.case_repo.get_case_financials(inp.tenant_id, inp.case_id)
        }
        skipped_locked_fields: list[str] = []
        pending_conflicts: list[dict[str, Any]] = []

        # Assemble exact numeric values STRICTLY from parsed table cells (never from LLM!)
        periods_map: dict[str, dict[str, Any]] = {}
        mapped_count = 0
        for item in llm_res.parsed_json.get("mappings", []):
            ref = str(item["row_ref"])
            fid = str(item["field_id"])
            if ref not in row_index:
                continue
            tbl, row = row_index[ref]
            mapped_count += 1
            for period_label, raw_val in row.period_values.items():
                p_entry = periods_map.setdefault(
                    period_label,
                    {
                        "scenario": scenario,
                        "currency": tbl.currency,
                        "scale": tbl.scale,
                        "extracted_fields": {},
                        "field_bboxes": {},
                    },
                )
                prev_p = existing_fin.get(period_label)
                prev_val = prev_p.extracted_fields.get(fid) if prev_p is not None else None
                prev_prov = prev_p.field_provenance.get(fid) if prev_p is not None else None

                # B4: Never overwrite specialist/peer override-locked cells on re-extraction
                if prev_prov is not None and prev_prov.is_override_locked:
                    if prev_val is not None:
                        p_entry["extracted_fields"][fid] = prev_val
                    skipped_locked_fields.append(f"{period_label}:{fid}")
                    continue

                # A4: Detect cross-document numerical disagreement beyond tolerance -> open Conflict Card
                new_val_s = str(raw_val)
                if (
                    prev_val is not None
                    and prev_prov is not None
                    and prev_prov.source_document_id
                    and prev_prov.source_document_id != inp.document_id
                ):
                    try:
                        old_d = Decimal(str(prev_val))
                        new_d = Decimal(new_val_s)
                        tol = max(Decimal("1.0"), Decimal("0.005") * abs(old_d))
                        if abs(new_d - old_d) > tol:
                            p_entry["extracted_fields"][fid] = prev_val
                            pending_conflicts.append({
                                "period_label": period_label,
                                "field_id": fid,
                                "old_value": prev_val,
                                "old_doc_id": prev_prov.source_document_id,
                                "new_value": new_val_s,
                                "new_doc_id": inp.document_id,
                                "new_label": doc.original_file_name if doc is not None else f"Document {inp.document_id[:8]}",
                                "page_no": row.bbox.page_no if row.bbox is not None else None,
                            })
                            continue
                    except InvalidOperation:
                        pass

                p_entry["extracted_fields"][fid] = new_val_s
                if row.bbox is not None:
                    p_entry["field_bboxes"][fid] = {
                        "page_no": row.bbox.page_no,
                        "x0": row.bbox.x0,
                        "y0": row.bbox.y0,
                        "x1": row.bbox.x1,
                        "y1": row.bbox.y1,
                    }

        # Durable handoff into financial_periods + financial_states (EXTRACTED, skipping override-locked cells)
        self.case_repo.save_extracted_periods(
            inp.tenant_id, inp.case_id, inp.document_id, periods_map, scenario=scenario
        )

        # Persist auto-detected Conflict Cards & mark financial_states.conflict_state='OPEN' (A4)
        conflicts_opened = 0
        if pending_conflicts and self.analyst_repo is not None:
            for conf in pending_conflicts:
                self.analyst_repo.create_conflict_card(
                    inp.tenant_id,
                    case_id=inp.case_id,
                    period_label=str(conf["period_label"]),
                    field_id=str(conf["field_id"]),
                    candidates=[
                        {
                            "source_document_id": conf["old_doc_id"],
                            "source_label": f"Document {str(conf['old_doc_id'])[:8]}",
                            "value": str(conf["old_value"]),
                            "trust_tier": 2,
                        },
                        {
                            "source_document_id": conf["new_doc_id"],
                            "source_label": str(conf["new_label"]),
                            "value": str(conf["new_value"]),
                            "trust_tier": 3,
                            "page_no": conf["page_no"],
                        },
                    ],
                    recommended_candidate_idx=0,
                )
                self.case_repo.set_field_conflict_state(
                    inp.tenant_id,
                    inp.case_id,
                    str(conf["period_label"]),
                    str(conf["field_id"]),
                    conflict_state="OPEN",
                    status="CONFLICT",
                )
                conflicts_opened += 1

        sorted_periods = sorted(periods_map.keys())
        dur = int((time.perf_counter() - t0) * 1000)
        self.case_repo.update_job(
            inp.tenant_id,
            inp.job_id,
            status="MAPPING",
            current_step="mapped",
            progress_pct=65,
            append_step=JobStepRecord(
                step_seq=2,
                step_name="map_and_extract",
                status="COMPLETED",
                duration_ms=dur,
                metadata={
                    "periods": sorted_periods,
                    "mapped_fields": mapped_count,
                    "prompt_sha256": llm_res.prompt_sha256,
                    "skipped_override_locked": skipped_locked_fields,
                    "conflicts_opened": conflicts_opened,
                },
            ),
        )
        return MappingResult(
            periods_detected=sorted_periods,
            mapped_fields_count=mapped_count,
            prompt_sha256=llm_res.prompt_sha256,
        )

    @activity.defn(name="embed_case_chunks_activity")
    def embed_case_chunks_activity(self, inp: IngestionWorkflowInput) -> EmbedResult:
        t0 = time.perf_counter()
        pending_chunks = self.case_repo.get_pending_case_chunks(inp.tenant_id, inp.document_id)
        if not pending_chunks:
            return EmbedResult(chunks_embedded=0, dimensions=1024)

        texts = [ch.body for ch in pending_chunks]
        cfg = self.endpoint_resolver(inp.tenant_id, "EMBEDDING")
        _safe_heartbeat({"stage": "EMBEDDING", "chunks": len(texts)})
        emb = self.embedder.embed_texts(cfg, texts=texts, correlation_id=inp.correlation_id)

        records: list[CaseChunkRecord] = []
        for ch, vec in zip(pending_chunks, emb.vectors, strict=False):
            records.append(
                CaseChunkRecord(
                    chunk_id=ch.chunk_id,
                    tenant_id=inp.tenant_id,
                    case_id=inp.case_id,
                    document_id=inp.document_id,
                    page_no=ch.page_no,
                    chunk_index=ch.chunk_index,
                    body=ch.body,
                    embedding=vec,
                )
            )
        self.case_repo.save_case_chunks(inp.tenant_id, inp.case_id, records)
        dur = int((time.perf_counter() - t0) * 1000)
        self.case_repo.update_job(
            inp.tenant_id,
            inp.job_id,
            status="MAPPING",
            current_step="embedded_case_chunks",
            progress_pct=75,
            append_step=JobStepRecord(
                step_seq=3,
                step_name="embed_case_chunks",
                status="COMPLETED",
                duration_ms=dur,
                metadata={"chunks": len(records), "model": emb.model_id, "dim": emb.dimensions},
            ),
        )
        return EmbedResult(chunks_embedded=len(records), dimensions=emb.dimensions)

    @activity.defn(name="validate_and_calculate_activity")
    def validate_and_calculate_activity(
        self, inp: IngestionWorkflowInput, sorted_periods: list[str]
    ) -> ValidateCalcResult:
        t0 = time.perf_counter()
        self.case_repo.update_job(inp.tenant_id, inp.job_id, status="VALIDATING", current_step="dmn_and_checks", progress_pct=85)
        periods_map = self.case_repo.get_extracted_periods(inp.tenant_id, inp.case_id)
        existing_fin = {
            p.period_label: p for p in self.case_repo.get_case_financials(inp.tenant_id, inp.case_id)
        }

        states: list[PeriodFinancialState] = []
        all_tier1: list[str] = []
        last_sha = ""

        for idx, period_label in enumerate(sorted_periods):
            p_data = periods_map[period_label]
            extracted = dict(p_data["extracted_fields"])
            prev_p = existing_fin.get(period_label)
            prov_map: dict[str, FieldProvenanceMeta] = {}
            for fid in extracted:
                existing_meta = prev_p.field_provenance.get(fid) if prev_p is not None else None
                if existing_meta is not None and (
                    existing_meta.is_override_locked
                    or existing_meta.conflict_state == "OPEN"
                    or existing_meta.provenance_type == "CARRIED_SNAPSHOT"
                ):
                    prov_map[fid] = existing_meta
                    if existing_meta.is_override_locked and prev_p is not None and fid in prev_p.extracted_fields:
                        extracted[fid] = prev_p.extracted_fields[fid]
                else:
                    src_doc = (
                        (p_data.get("field_source_docs") or {}).get(fid)
                        or (existing_meta.source_document_id if existing_meta is not None else None)
                        or inp.document_id
                    )
                    prov_map[fid] = FieldProvenanceMeta(
                        financial_state_id=existing_meta.financial_state_id if existing_meta else None,
                        status="POPULATED",
                        field_type="EXTRACTED",
                        provenance_type="DOCUMENT",
                        source_document_id=str(src_doc),
                    )
            prior_extracted: dict[str, Any] | None = (
                dict(periods_map[sorted_periods[idx - 1]]["extracted_fields"]) if idx > 0 else None
            )

            # Build DMN input dict (current + prior_ prefixed inputs + default periodDays=365)
            dmn_inputs: dict[str, Any] = {**extracted, "periodDays": extracted.get("periodDays", "365")}
            if prior_extracted:
                dmn_inputs["prior_periodDays"] = prior_extracted.get("periodDays", "365")
                for pk in ("revenue", "ebitda", "equity", "inventory", "tradeReceivables", "tradePayables"):
                    if pk in prior_extracted:
                        dmn_inputs[f"prior_{pk}"] = prior_extracted[pk]

            dmn_res = self.dmn_engine.evaluate_dmn(
                model_key="neutral-health-ifrs",
                inputs=dmn_inputs,
                correlation_id=inp.correlation_id,
            )
            last_sha = dmn_res.xml_sha256

            chk_report = self._validator.run_all_checks(
                extracted,
                prior_values=prior_extracted,
                derived_values=dmn_res.derived,
            )
            for b in chk_report.tier1_blockers:
                tag = f"{period_label}:{b}"
                if tag not in all_tier1:
                    all_tier1.append(tag)

            states.append(
                PeriodFinancialState(
                    period_label=period_label,
                    scenario=str(p_data.get("scenario") or "ACTUAL"),
                    currency=str(p_data.get("currency") or "EUR"),
                    scale=str(p_data.get("scale") or "1"),
                    extracted_fields=extracted,
                    field_bboxes=dict(p_data.get("field_bboxes") or {}),
                    derived_fields=dmn_res.derived,
                    ratios=dmn_res.ratios,
                    validation_report=chk_report.to_dict(),
                    dmn_model_name=dmn_res.model_name,
                    dmn_xml_sha256=dmn_res.xml_sha256,
                    field_provenance=prov_map,
                )
            )

        self.case_repo.save_period_financials(inp.tenant_id, inp.case_id, states)
        dur = int((time.perf_counter() - t0) * 1000)
        self.case_repo.update_job(
            inp.tenant_id,
            inp.job_id,
            status="VALIDATING",
            current_step="validated_and_calculated",
            progress_pct=92,
            append_step=JobStepRecord(
                step_seq=4,
                step_name="validate_and_calculate",
                status="COMPLETED",
                duration_ms=dur,
                metadata={"periods": len(states), "tier1_blockers": all_tier1, "dmn_xml_sha256": last_sha},
            ),
        )
        return ValidateCalcResult(
            periods_calculated=len(states),
            tier1_blockers=all_tier1,
            dmn_xml_sha256=last_sha,
        )

    @activity.defn(name="generate_narrative_activity")
    def generate_narrative_activity(
        self,
        inp: IngestionWorkflowInput,
        integrity_status: str,
        tier1_blockers: list[str],
    ) -> str:
        t0 = time.perf_counter()
        self.case_repo.update_job(inp.tenant_id, inp.job_id, status="NARRATIVE", current_step="generating_brief", progress_pct=96)
        states = self.case_repo.get_case_financials(inp.tenant_id, inp.case_id)
        cfg = self.endpoint_resolver(inp.tenant_id, "LLM")

        updated_states: list[PeriodFinancialState] = []
        for st in states:
            llm_res = self.llm.invoke_structured(
                cfg,
                task="factual_financial_brief",
                system_prompt="Write a factual, non-advisory financial summary under 100 words citing only provided figures. Never issue credit scores or approve/decline recommendations.",
                user_payload={"period": st.period_label, "ratios": st.ratios, "derived": st.derived_fields},
                json_schema=NARRATIVE_SCHEMA,
                correlation_id=inp.correlation_id,
            )
            brief = str(llm_res.parsed_json.get("brief", "")).strip()
            ok, _hits = validate_narrative_non_advisory(brief)
            if not ok:
                brief = f"[AI-drafted summary withheld by EU AI Act guardrail for {st.period_label}]"
            updated_states.append(PeriodFinancialState(**{**st.__dict__, "narrative_brief": brief}))

        if updated_states:
            self.case_repo.save_period_financials(inp.tenant_id, inp.case_id, updated_states)

        final_status = "NEEDS_REVIEW" if (tier1_blockers or integrity_status != "CLEAN") else "COMPLETED"
        dur = int((time.perf_counter() - t0) * 1000)
        self.case_repo.update_job(
            inp.tenant_id,
            inp.job_id,
            status=final_status,  # type: ignore[arg-type]
            current_step="done" if final_status == "COMPLETED" else "needs_review",
            progress_pct=100,
            append_step=JobStepRecord(
                step_seq=5,
                step_name="generate_narrative",
                status="COMPLETED",
                duration_ms=dur,
                metadata={"final_status": final_status},
            ),
        )
        return final_status


class InMemoryIngestionWorkflowAdapter:
    """In-memory workflow launcher implementing IngestionWorkflowPort for FastAPI unit tests."""

    def __init__(self) -> None:
        self.started: list[dict[str, str]] = []
        self.cancelled: list[str] = []

    def start_document_ingestion(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        case_id: str,
        document_id: str,
        job_id: str,
        correlation_id: str,
    ) -> str:
        wf_id = f"fdi-ingest-{case_id[:8]}-{document_id[:8]}-{job_id[:8]}"
        self.started.append({
            "workflow_id": wf_id,
            "tenant_id": tenant_id,
            "temporal_namespace": temporal_namespace,
            "case_id": case_id,
            "document_id": document_id,
            "job_id": job_id,
            "correlation_id": correlation_id,
        })
        return wf_id

    def cancel_workflow(self, *, temporal_namespace: str, workflow_id: str) -> bool:
        self.cancelled.append(workflow_id)
        return True
