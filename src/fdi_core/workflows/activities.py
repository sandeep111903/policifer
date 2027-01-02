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
from src.fdi_core.extraction.doc_metadata import (
    classify_confidence_band,
    decide_source_precedence,
    tier_for_assurance,
)
from src.fdi_core.extraction.scale_period import (
    apply_scale,
    detect_period_days,
    parse_numeric_cell,
    sort_periods_chronologically,
)
from src.fdi_core.extraction.synonym_matcher import CanonicalSynonymMatcher
from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    CellBBox,
    DocumentParserPort,
    EmbeddingProviderPort,
    EndpointRole,
    LLMProviderPort,
    ParsedDocumentAST,
    ParsedTable,
    ParsedTableRow,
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

        # G-01: Scanned-PDF VLM fallback for pages without an embedded text layer
        scanned_pages = [p for p in ast.pages if not p.has_text_layer]
        if scanned_pages:
            import base64

            vlm_tables: list[ParsedTable] = list(ast.tables)
            vlm_schema: dict[str, Any] = {
                "type": "object",
                "additionalProperties": False,
                "required": ["statement_type", "currency", "scale", "periods", "rows"],
                "properties": {
                    "statement_type": {"type": "string"},
                    "currency": {"type": "string"},
                    "scale": {"type": "string"},
                    "periods": {"type": "array", "items": {"type": "string"}},
                    "rows": {"type": "array", "items": {"type": "object"}},
                },
            }
            try:
                vlm_cfg = self.endpoint_resolver(inp.tenant_id, "VLM")
            except (KeyError, LookupError, ValueError, RuntimeError):
                vlm_cfg = None
            if vlm_cfg is not None:
                img_b64 = base64.b64encode(raw_bytes[:65536]).decode("ascii")
                for sp in scanned_pages:
                    vlm_res = self.vlm.extract_scanned_page(
                        vlm_cfg,
                        page_no=sp.page_no,
                        image_b64=img_b64,
                        json_schema=vlm_schema,
                        correlation_id=inp.correlation_id,
                    )
                    v_json = vlm_res.parsed_json
                    v_rows: list[ParsedTableRow] = []
                    for r_idx, r_obj in enumerate(v_json.get("rows") or [], start=1):
                        if not isinstance(r_obj, dict) or not r_obj.get("label_orig"):
                            continue
                        bb = r_obj.get("bbox")
                        bbox_obj = (
                            CellBBox(
                                page_no=int(bb.get("page_no", sp.page_no)),
                                x0=float(bb.get("x0", 0.0)),
                                y0=float(bb.get("y0", 0.0)),
                                x1=float(bb.get("x1", 0.0)),
                                y1=float(bb.get("y1", 0.0)),
                            )
                            if isinstance(bb, dict)
                            else None
                        )
                        v_rows.append(
                            ParsedTableRow(
                                row_ref=str(r_obj.get("row_ref") or f"vlm_p{sp.page_no}_r{r_idx}"),
                                label_orig=str(r_obj["label_orig"]),
                                period_values={str(k): str(v) for k, v in (r_obj.get("period_values") or {}).items()},
                                bbox=bbox_obj,
                            )
                        )
                    if v_rows:
                        vlm_tables.append(
                            ParsedTable(
                                table_ref=f"vlm_tbl_p{sp.page_no}",
                                statement_type=str(v_json.get("statement_type") or "OTHER"),  # type: ignore[arg-type]
                                pages=(sp.page_no,),
                                currency=str(v_json.get("currency") or "EUR"),
                                scale=str(v_json.get("scale") or "1"),
                                periods=tuple(str(x) for x in (v_json.get("periods") or [])),
                                rows=tuple(v_rows),
                            )
                        )
                ast = ParsedDocumentAST(
                    page_count=ast.page_count,
                    language=ast.language,
                    integrity_status=ast.integrity_status,
                    pages=ast.pages,
                    tables=tuple(vlm_tables),
                    chunks_processed=ast.chunks_processed,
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

        # G-03: Deterministic multilingual synonym pre-match FIRST; send ONLY unmatched rows to LLM!
        row_index: dict[str, tuple[Any, Any]] = {}
        all_rows: list[dict[str, str]] = []
        for tbl in tables:
            for row in tbl.rows:
                row_index[row.row_ref] = (tbl, row)
                all_rows.append({"row_ref": row.row_ref, "label": row.label_orig, "statement": tbl.statement_type})

        matcher = CanonicalSynonymMatcher()
        syn_matches, unmatched_rows = matcher.pre_match_rows(all_rows)

        resolved_mappings: list[dict[str, Any]] = [
            {
                "row_ref": m.row_ref,
                "field_id": m.field_id,
                "confidence": m.confidence,
                "method": "SYNONYM",
            }
            for m in syn_matches
            if matcher.is_valid_canonical_field(m.field_id)
        ]

        prompt_sha = hashlib.sha256(b"synonym-prematch-only").hexdigest()
        rejected_non_canonical: list[str] = []
        if unmatched_rows:
            cfg = self.endpoint_resolver(inp.tenant_id, "LLM")
            _safe_heartbeat({"stage": "MAPPING", "rows": len(unmatched_rows)})
            input_hash = hashlib.sha256(json.dumps(unmatched_rows, sort_keys=True).encode("utf-8")).hexdigest()
            llm_res = self.llm.invoke_structured(
                cfg,
                task="canonical_row_mapping",
                system_prompt="Map each financial table row_ref to its canonical IFRS field_id. Output row_ref, field_id, and confidence only; never output numbers.",
                user_payload={"rows": unmatched_rows},
                json_schema=ROW_MAPPING_SCHEMA,
                correlation_id=inp.correlation_id,
            )
            prompt_sha = llm_res.prompt_sha256
            self.case_repo.record_mapping_run(
                inp.tenant_id,
                inp.document_id,
                prompt_sha256=llm_res.prompt_sha256,
                model_id=llm_res.model_id,
                input_hash=input_hash,
                validated_output=llm_res.parsed_json,
            )
            for item in llm_res.parsed_json.get("mappings", []):
                fid = str(item.get("field_id") or "").strip()
                if not matcher.is_valid_canonical_field(fid):
                    rejected_non_canonical.append(fid)
                    continue
                conf_raw = item.get("confidence", 0.85)
                conf_val = float(conf_raw) if isinstance(conf_raw, (int, float)) else 0.85
                resolved_mappings.append({
                    "row_ref": str(item["row_ref"]),
                    "field_id": fid,
                    "confidence": max(0.0, min(1.0, conf_val)),
                    "method": "LLM",
                })
        else:
            input_hash = hashlib.sha256(json.dumps(all_rows, sort_keys=True).encode("utf-8")).hexdigest()
            self.case_repo.record_mapping_run(
                inp.tenant_id,
                inp.document_id,
                prompt_sha256=prompt_sha,
                model_id="deterministic-synonym-pack",
                input_hash=input_hash,
                validated_output={"mappings": resolved_mappings},
            )

        # Load existing case financials + doc assurance tiers for B4 override locks & G-09 5-tier precedence
        existing_fin = {
            p.period_label: p for p in self.case_repo.get_case_financials(inp.tenant_id, inp.case_id)
        }
        doc_by_id = {d.document_id: d for d in self.case_repo.list_documents(inp.tenant_id, inp.case_id)}
        incoming_tier = tier_for_assurance(doc.assurance_type if doc else None)
        skipped_locked_fields: list[str] = []
        clean_upgrades: list[str] = []
        pending_conflicts: list[dict[str, Any]] = []

        # Track mapped row_refs so we can compute per-statement unmapped residual lines (G-17)
        mapped_row_refs: set[str] = set()

        # Assemble exact numeric values STRICTLY from parsed table cells with scale & NL/EN normalization (G-02)
        periods_map: dict[str, dict[str, Any]] = {}
        mapped_count = 0
        for item in resolved_mappings:
            ref = str(item["row_ref"])
            fid = str(item["field_id"])
            conf_score = float(item.get("confidence", 0.90))
            map_method = str(item.get("method") or "LLM")
            conf_band, _ = classify_confidence_band(conf_score)
            if ref not in row_index:
                continue
            tbl, row = row_index[ref]
            mapped_row_refs.add(ref)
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
                        "field_confidence": {},
                        "field_confidence_band": {},
                        "field_mapping_method": {},
                        "unmapped_residuals": {},
                    },
                )
                prev_p = existing_fin.get(period_label)
                prev_val = prev_p.extracted_fields.get(fid) if prev_p is not None else None
                prev_prov = prev_p.field_provenance.get(fid) if prev_p is not None else None

                # G-02: Parse NL/EN/DE numeric cell & apply statement scale multiplier (0x scale drift!)
                parsed_num = parse_numeric_cell(raw_val, language="nl" if tbl.currency == "EUR" else "en")
                if parsed_num is not None:
                    scaled_num = apply_scale(parsed_num, tbl.scale)
                    new_val_s = format(scaled_num, "f")
                else:
                    new_val_s = str(raw_val)

                # G-09 & B4: 5-tier assurance precedence & conditional override-lock protection
                if (
                    prev_val is not None
                    and prev_prov is not None
                    and prev_prov.source_document_id
                    and prev_prov.source_document_id != inp.document_id
                ):
                    old_doc = doc_by_id.get(prev_prov.source_document_id)
                    existing_tier = tier_for_assurance(old_doc.assurance_type if old_doc else None)
                    precedence = decide_source_precedence(
                        existing_tier=existing_tier,
                        incoming_tier=incoming_tier,
                        is_override_locked=prev_prov.is_override_locked,
                    )
                    if precedence == "HOLD_EXISTING":
                        p_entry["extracted_fields"][fid] = prev_val
                        skipped_locked_fields.append(f"{period_label}:{fid}")
                        continue
                    try:
                        old_d = Decimal(str(prev_val))
                        new_d = Decimal(new_val_s)
                        tol = max(Decimal("1.0"), Decimal("0.005") * abs(old_d))
                        differs = abs(new_d - old_d) > tol
                    except InvalidOperation:
                        differs = str(prev_val) != new_val_s

                    if differs and precedence == "CLEAN_UPGRADE":
                        clean_upgrades.append(f"{period_label}:{fid}:T{existing_tier}->T{incoming_tier}")
                    elif differs and precedence in {"CONFLICT_CARD", "HIGHER_TRUST_PROMPT"}:
                        p_entry["extracted_fields"][fid] = prev_val
                        rec_idx = 1 if (precedence == "HIGHER_TRUST_PROMPT" or incoming_tier < existing_tier) else 0
                        pending_conflicts.append({
                            "period_label": period_label,
                            "field_id": fid,
                            "old_value": prev_val,
                            "old_doc_id": prev_prov.source_document_id,
                            "old_tier": existing_tier,
                            "new_value": new_val_s,
                            "new_doc_id": inp.document_id,
                            "new_tier": incoming_tier,
                            "new_label": doc.original_file_name if doc is not None else f"Document {inp.document_id[:8]}",
                            "page_no": row.bbox.page_no if row.bbox is not None else None,
                            "recommended_idx": rec_idx,
                            "conflict_kind": precedence,
                        })
                        continue
                elif prev_prov is not None and prev_prov.is_override_locked:
                    if prev_val is not None:
                        p_entry["extracted_fields"][fid] = prev_val
                    skipped_locked_fields.append(f"{period_label}:{fid}")
                    continue

                p_entry["extracted_fields"][fid] = new_val_s
                p_entry["field_confidence"][fid] = conf_score
                p_entry["field_confidence_band"][fid] = conf_band
                p_entry["field_mapping_method"][fid] = map_method
                if row.bbox is not None:
                    p_entry["field_bboxes"][fid] = {
                        "page_no": row.bbox.page_no,
                        "x0": row.bbox.x0,
                        "y0": row.bbox.y0,
                        "x1": row.bbox.x1,
                        "y1": row.bbox.y1,
                    }

        # G-17: Compute explicit UNMAPPED_RESIDUAL totals per statement & period
        for tbl in tables:
            for row in tbl.rows:
                if row.row_ref in mapped_row_refs:
                    continue
                for period_label, raw_val in row.period_values.items():
                    if period_label not in periods_map:
                        continue
                    p_num = parse_numeric_cell(raw_val, language="nl" if tbl.currency == "EUR" else "en")
                    if p_num is not None and p_num != 0:
                        scaled_u = apply_scale(p_num, tbl.scale)
                        res_map = periods_map[period_label]["unmapped_residuals"]
                        prev_res = Decimal(str(res_map.get(tbl.statement_type, "0")))
                        res_map[tbl.statement_type] = format(prev_res + scaled_u, "f")

        # Durable handoff into financial_periods + financial_states (EXTRACTED, skipping override-locked cells)
        self.case_repo.save_extracted_periods(
            inp.tenant_id, inp.case_id, inp.document_id, periods_map, scenario=scenario
        )

        # Persist auto-detected Conflict Cards & mark financial_states.conflict_state='OPEN' (A4 / G-09)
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
                            "trust_tier": int(conf.get("old_tier", 4)),
                        },
                        {
                            "source_document_id": conf["new_doc_id"],
                            "source_label": str(conf["new_label"]),
                            "value": str(conf["new_value"]),
                            "trust_tier": int(conf.get("new_tier", 4)),
                            "page_no": conf["page_no"],
                            "conflict_kind": conf.get("conflict_kind", "CONFLICT_CARD"),
                        },
                    ],
                    recommended_candidate_idx=int(conf.get("recommended_idx", 0)),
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

        sorted_periods = sort_periods_chronologically(list(periods_map.keys()))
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
                    "synonym_prematched": len(syn_matches),
                    "llm_mapped": max(0, mapped_count - len(syn_matches)),
                    "rejected_non_canonical": rejected_non_canonical,
                    "clean_upgrades": clean_upgrades,
                    "prompt_sha256": prompt_sha,
                    "skipped_override_locked": skipped_locked_fields,
                    "conflicts_opened": conflicts_opened,
                },
            ),
        )
        return MappingResult(
            periods_detected=sorted_periods,
            mapped_fields_count=mapped_count,
            prompt_sha256=prompt_sha,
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

        ordered_periods = sort_periods_chronologically(sorted_periods)
        for idx, period_label in enumerate(ordered_periods):
            p_data = periods_map[period_label]
            extracted = dict(p_data["extracted_fields"])
            prev_p = existing_fin.get(period_label)
            conf_map = dict(p_data.get("field_confidence") or {})
            band_map = dict(p_data.get("field_confidence_band") or {})
            method_map = dict(p_data.get("field_mapping_method") or {})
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
                    c_val = conf_map.get(fid)
                    c_band = band_map.get(fid) or (classify_confidence_band(c_val)[0] if c_val is not None else "TIER3_HIGH")
                    prov_map[fid] = FieldProvenanceMeta(
                        financial_state_id=existing_meta.financial_state_id if existing_meta else None,
                        status="POPULATED",
                        field_type="EXTRACTED",
                        provenance_type="DOCUMENT",
                        source_document_id=str(src_doc),
                        confidence=float(c_val) if c_val is not None else None,
                        confidence_band=str(c_band),
                        mapping_method=method_map.get(fid),
                    )
            prior_extracted: dict[str, Any] | None = (
                dict(periods_map[ordered_periods[idx - 1]]["extracted_fields"]) if idx > 0 else None
            )

            # G-02: Build DMN input dict with real periodDays detection & chronological prior period
            detected_days = str(detect_period_days("", period_label))
            dmn_inputs: dict[str, Any] = {**extracted, "periodDays": extracted.get("periodDays", detected_days)}
            if prior_extracted:
                prior_days = str(detect_period_days("", ordered_periods[idx - 1]))
                dmn_inputs["prior_periodDays"] = prior_extracted.get("periodDays", prior_days)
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

            val_dict = chk_report.to_dict()
            unmapped_res = dict(p_data.get("unmapped_residuals") or {})
            if unmapped_res:
                val_dict["unmapped_residuals"] = unmapped_res
            low_conf_list = [f for f, m in prov_map.items() if m.confidence is not None and m.confidence < 0.70]
            if low_conf_list:
                val_dict["low_confidence_blockers"] = sorted(low_conf_list)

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
                    validation_report=val_dict,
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
