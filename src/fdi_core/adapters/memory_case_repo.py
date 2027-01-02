"""In-memory Case, Counterparty, Document, Job, Financials & Hybrid Search Repository (Sprint 4.5 parity)."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from src.fdi_core.adapters.ai_http_adapters import cosine_similarity
from src.fdi_core.adapters.presigned_storage import build_quarantine_object_key
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.ai_ports import ParsedDocumentAST, ParsedTable, ParsedTableRow
from src.fdi_core.ports.case_ports import (
    CaseChunkRecord,
    CaseRecord,
    CounterpartyRecord,
    DocumentRecord,
    FieldProvenanceMeta,
    JobRecord,
    JobStatus,
    JobStepRecord,
    PeriodFinancialState,
    UploadStatus,
)


class InMemoryCaseRuntimeRepository:
    def __init__(self) -> None:
        self._counterparties: dict[tuple[str, str], CounterpartyRecord] = {}
        self._cases: dict[tuple[str, str], CaseRecord] = {}
        self._docs: dict[tuple[str, str], DocumentRecord] = {}
        self._jobs: dict[tuple[str, str], JobRecord] = {}
        self._parsed_tables: dict[tuple[str, str], list[ParsedTable]] = {}
        self._pending_chunks: dict[tuple[str, str], list[CaseChunkRecord]] = {}
        self._mapping_runs: list[dict[str, Any]] = []
        self._extracted_periods: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
        self._financials: dict[tuple[str, str], list[PeriodFinancialState]] = {}
        self._chunks: dict[tuple[str, str], list[CaseChunkRecord]] = {}
        self._canonical_field_drafts: dict[tuple[str, str], dict[str, Any]] = {}

    def create_counterparty(self, tenant_id: str, data: dict[str, Any]) -> CounterpartyRecord:
        if data.get("entity_type", "CORPORATE") != "CORPORATE":
            raise FdiProblemError(
                status=422,
                error_code="NATURAL_PERSON_PROHIBITED",
                title="Corporate Entities Only",
                detail="Natural-person counterparties are prohibited under the MVP-1 EU AI Act guardrail.",
            )
        rec = CounterpartyRecord(
            counterparty_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            legal_name=data["legal_name"],
            entity_type="CORPORATE",
            country_code=data["country_code"],
            portfolio_id=data["portfolio_id"],
            external_ref=data.get("external_ref"),
            registration_number=data.get("registration_number"),
            company_registration_date=data.get("company_registration_date"),
            nace_code=data.get("nace_code"),
        )
        self._counterparties[(tenant_id, rec.counterparty_id)] = rec
        return rec

    def list_counterparties(
        self, tenant_id: str, allowed_portfolios: frozenset[str] | None
    ) -> list[CounterpartyRecord]:
        return [
            cp
            for (tid, _), cp in self._counterparties.items()
            if tid == tenant_id and (allowed_portfolios is None or cp.portfolio_id in allowed_portfolios)
        ]

    def get_counterparty(self, tenant_id: str, counterparty_id: str) -> CounterpartyRecord | None:
        return self._counterparties.get((tenant_id, counterparty_id))

    def create_case(self, tenant_id: str, data: dict[str, Any], created_by: str) -> CaseRecord:
        cp = self.get_counterparty(tenant_id, data["counterparty_id"])
        if cp is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        rec = CaseRecord(
            case_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            counterparty_id=cp.counterparty_id,
            portfolio_id=cp.portfolio_id,
            status="OPEN",
            requested_periods=tuple(data.get("requested_periods") or ()),
            external_case_ref=data.get("external_case_ref"),
            overlay_enabled=False,
            pinned_policy_pack_id=data.get("pinned_policy_pack_id"),
            row_version=1,
            created_by_actor_id=created_by,
        )
        self._cases[(tenant_id, rec.case_id)] = rec
        return rec

    def list_cases(
        self,
        tenant_id: str,
        allowed_portfolios: frozenset[str] | None,
        external_case_ref: str | None = None,
    ) -> list[CaseRecord]:
        out: list[CaseRecord] = []
        for (tid, _), c in self._cases.items():
            if tid != tenant_id:
                continue
            if allowed_portfolios is not None and c.portfolio_id not in allowed_portfolios:
                continue
            if external_case_ref is not None and c.external_case_ref != external_case_ref:
                continue
            out.append(c)
        return out

    def get_case(self, tenant_id: str, case_id: str, *, tx: Any = None) -> CaseRecord | None:
        return self._cases.get((tenant_id, case_id))

    def lock_case_for_update(self, tenant_id: str, case_id: str, *, tx: Any = None) -> CaseRecord | None:
        return self._cases.get((tenant_id, case_id))

    def set_case_status(self, tenant_id: str, case_id: str, status: str, *, tx: Any = None) -> CaseRecord:
        rec = self._cases.get((tenant_id, case_id))
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
        updated = CaseRecord(**{**rec.__dict__, "status": status, "row_version": rec.row_version + 1})
        self._cases[(tenant_id, case_id)] = updated
        return updated

    def bump_case_row_version(self, tenant_id: str, case_id: str, *, tx: Any = None) -> int:
        rec = self._cases.get((tenant_id, case_id))
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
        updated = CaseRecord(**{**rec.__dict__, "row_version": rec.row_version + 1})
        self._cases[(tenant_id, case_id)] = updated
        return updated.row_version

    def create_or_reuse_document_intent(
        self,
        tenant_id: str,
        *,
        tenant_slug: str,
        case: CaseRecord,
        original_file_name: str,
        size_bytes: int,
        sha256: str,
        mime_type: str,
        doc_category: str | None,
        scenario: str | None,
        doc_class: str | None = None,
        assurance_type: str | None = None,
    ) -> tuple[DocumentRecord, bool]:
        for (tid, _), existing in self._docs.items():
            if tid == tenant_id and existing.case_id == case.case_id and existing.sha256 == sha256:
                if existing.upload_status != "FAILED":
                    raise FdiProblemError(
                        status=409,
                        error_code="DOCUMENT_DUPLICATE_SHA",
                        title="Duplicate Document",
                        detail="A document with this SHA-256 hash already exists in the case.",
                    )
                reused = DocumentRecord(
                    **{
                        **existing.__dict__,
                        "original_file_name": original_file_name,
                        "size_bytes": size_bytes,
                        "mime_type": mime_type,
                        "upload_status": "PENDING_UPLOAD",
                        "storage_object_key": build_quarantine_object_key(
                            tenant_slug=tenant_slug,
                            case_id=case.case_id,
                            document_id=existing.document_id,
                            filename=original_file_name,
                        ),
                    }
                )
                self._docs[(tenant_id, reused.document_id)] = reused
                return reused, True

        doc_id = str(uuid.uuid4())
        key = build_quarantine_object_key(
            tenant_slug=tenant_slug,
            case_id=case.case_id,
            document_id=doc_id,
            filename=original_file_name,
        )
        rec = DocumentRecord(
            document_id=doc_id,
            tenant_id=tenant_id,
            case_id=case.case_id,
            counterparty_id=case.counterparty_id,
            portfolio_id=case.portfolio_id,
            original_file_name=original_file_name,
            storage_object_key=key,
            size_bytes=size_bytes,
            sha256=sha256,
            mime_type=mime_type,
            upload_status="PENDING_UPLOAD",
            doc_category=doc_category,
            doc_class=doc_class,
            scenario=scenario,
            assurance_type=assurance_type,
        )
        self._docs[(tenant_id, doc_id)] = rec
        return rec, False

    def get_document(self, tenant_id: str, case_id: str, document_id: str) -> DocumentRecord | None:
        doc = self._docs.get((tenant_id, document_id))
        if doc is None or doc.case_id != case_id:
            return None
        return doc

    def list_documents(self, tenant_id: str, case_id: str) -> list[DocumentRecord]:
        return [d for (tid, _), d in self._docs.items() if tid == tenant_id and d.case_id == case_id]

    def update_document_status(
        self,
        tenant_id: str,
        document_id: str,
        *,
        upload_status: UploadStatus,
        size_bytes: int | None = None,
        page_count: int | None = None,
        integrity_status: str | None = None,
    ) -> DocumentRecord:
        cur = self._docs.get((tenant_id, document_id))
        if cur is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        updated = DocumentRecord(
            **{
                **cur.__dict__,
                "upload_status": upload_status,
                "size_bytes": size_bytes if size_bytes is not None else cur.size_bytes,
                "page_count": page_count if page_count is not None else cur.page_count,
                "integrity_status": integrity_status if integrity_status is not None else cur.integrity_status,
            }
        )
        self._docs[(tenant_id, document_id)] = updated
        return updated

    def create_job(
        self,
        tenant_id: str,
        *,
        job_type: str,
        case_id: str | None,
        document_id: str | None,
        temporal_workflow_id: str,
        correlation_id: str,
        created_by: str | None,
    ) -> JobRecord:
        rec = JobRecord(
            job_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            job_type=job_type,
            case_id=case_id,
            document_id=document_id,
            temporal_workflow_id=temporal_workflow_id,
            correlation_id=correlation_id,
            status="QUEUED",
            current_step="queued",
            progress_pct=0,
            heartbeat_at=datetime.now(UTC).isoformat(),
            created_by_actor_id=created_by,
        )
        self._jobs[(tenant_id, rec.job_id)] = rec
        return rec

    def get_job(self, tenant_id: str, job_id: str) -> JobRecord | None:
        return self._jobs.get((tenant_id, job_id))

    def list_jobs(self, tenant_id: str, case_id: str | None = None) -> list[JobRecord]:
        return [
            j
            for (tid, _), j in self._jobs.items()
            if tid == tenant_id and (case_id is None or j.case_id == case_id)
        ]

    def update_job(
        self,
        tenant_id: str,
        job_id: str,
        *,
        status: JobStatus,
        current_step: str,
        progress_pct: int,
        heartbeat_at: str | None = None,
        error_code: str | None = None,
        error_summary: str | None = None,
        append_step: JobStepRecord | None = None,
        temporal_workflow_id: str | None = None,
    ) -> JobRecord:
        cur = self._jobs.get((tenant_id, job_id))
        if cur is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Requested resource was not found.")
        steps = (*cur.steps, append_step) if append_step is not None else cur.steps
        updated = JobRecord(
            **{
                **cur.__dict__,
                "status": status,
                "current_step": current_step,
                "progress_pct": progress_pct,
                "heartbeat_at": heartbeat_at or datetime.now(UTC).isoformat(),
                "error_code": error_code if error_code is not None else cur.error_code,
                "error_summary": error_summary if error_summary is not None else cur.error_summary,
                "steps": steps,
                "temporal_workflow_id": temporal_workflow_id if temporal_workflow_id is not None else cur.temporal_workflow_id,
            }
        )
        self._jobs[(tenant_id, job_id)] = updated
        return updated

    def save_parsed_ast(
        self,
        tenant_id: str,
        case_id: str,
        document_id: str,
        ast: ParsedDocumentAST,
    ) -> None:
        # Assign real UUID table_row_id to every parsed table row (R6 parity with fin_table_rows.id)
        hydrated_tables: list[ParsedTable] = []
        for tbl in ast.tables:
            hydrated_rows = tuple(
                ParsedTableRow(
                    row_ref=r.row_ref,
                    label_orig=r.label_orig,
                    period_values=dict(r.period_values),
                    bbox=r.bbox,
                    table_row_id=r.table_row_id
                    or str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}:{document_id}:{tbl.table_ref}:{r.row_ref}")),
                )
                for r in tbl.rows
            )
            hydrated_tables.append(
                ParsedTable(
                    table_ref=tbl.table_ref,
                    statement_type=tbl.statement_type,
                    pages=tbl.pages,
                    currency=tbl.currency,
                    scale=tbl.scale,
                    periods=tbl.periods,
                    rows=hydrated_rows,
                )
            )
        self._parsed_tables[(tenant_id, document_id)] = hydrated_tables
        pending: list[CaseChunkRecord] = []
        for idx, page in enumerate(p for p in ast.pages if p.text.strip()):
            pending.append(
                CaseChunkRecord(
                    chunk_id=str(uuid.uuid4()),
                    tenant_id=tenant_id,
                    case_id=case_id,
                    document_id=document_id,
                    page_no=page.page_no,
                    chunk_index=idx,
                    body=page.text,
                    embedding=(),
                )
            )
        self._pending_chunks[(tenant_id, document_id)] = pending

    def get_parsed_tables(self, tenant_id: str, document_id: str) -> list[ParsedTable]:
        return list(self._parsed_tables.get((tenant_id, document_id), []))

    def get_pending_case_chunks(self, tenant_id: str, document_id: str) -> list[CaseChunkRecord]:
        return list(self._pending_chunks.get((tenant_id, document_id), []))

    def record_mapping_run(
        self,
        tenant_id: str,
        document_id: str,
        *,
        prompt_sha256: str,
        model_id: str,
        input_hash: str,
        validated_output: dict[str, Any],
    ) -> None:
        self._mapping_runs.append({
            "tenant_id": tenant_id,
            "document_id": document_id,
            "prompt_sha256": prompt_sha256,
            "model_id": model_id,
            "input_hash": input_hash,
            "validated_output": validated_output,
        })

    def save_extracted_periods(
        self,
        tenant_id: str,
        case_id: str,
        document_id: str,
        periods_map: dict[str, dict[str, Any]],
        *,
        scenario: str = "ACTUAL",
    ) -> None:
        # Respect B4 override locks: never overwrite any cell with is_override_locked=True!
        existing_fin = {p.period_label: p for p in self._financials.get((tenant_id, case_id), [])}
        stored = dict(self._extracted_periods.get((tenant_id, case_id), {}))
        for plabel, pdata in periods_map.items():
            prev_entry = stored.get(plabel) or {}
            merged_fields = dict(prev_entry.get("extracted_fields") or {})
            merged_bboxes = dict(prev_entry.get("field_bboxes") or {})
            merged_docs = dict(prev_entry.get("field_source_docs") or {})
            fin_p = existing_fin.get(plabel)
            for fid, val in (pdata.get("extracted_fields") or {}).items():
                if fin_p is not None:
                    prov = fin_p.field_provenance.get(fid)
                    if prov is not None and prov.is_override_locked:
                        merged_fields[fid] = fin_p.extracted_fields.get(fid, val)
                        continue
                merged_fields[fid] = val
                merged_docs[fid] = document_id
            for fid, bb in (pdata.get("field_bboxes") or {}).items():
                if fin_p is not None and fin_p.field_provenance.get(fid) and fin_p.field_provenance[fid].is_override_locked:
                    continue
                merged_bboxes[fid] = bb
            merged_conf = dict(prev_entry.get("field_confidence") or {})
            merged_band = dict(prev_entry.get("field_confidence_band") or {})
            merged_method = dict(prev_entry.get("field_mapping_method") or {})
            for fid, cval in (pdata.get("field_confidence") or {}).items():
                merged_conf[fid] = cval
            for fid, bval in (pdata.get("field_confidence_band") or {}).items():
                merged_band[fid] = bval
            for fid, mval in (pdata.get("field_mapping_method") or {}).items():
                merged_method[fid] = mval
            stored[plabel] = {
                "scenario": scenario,
                "currency": pdata.get("currency", "EUR"),
                "scale": pdata.get("scale", "1"),
                "extracted_fields": merged_fields,
                "field_bboxes": merged_bboxes,
                "field_source_docs": merged_docs,
                "field_confidence": merged_conf,
                "field_confidence_band": merged_band,
                "field_mapping_method": merged_method,
                "unmapped_residuals": dict(pdata.get("unmapped_residuals") or {}),
            }
        self._extracted_periods[(tenant_id, case_id)] = stored

    def get_extracted_periods(self, tenant_id: str, case_id: str) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in self._extracted_periods.get((tenant_id, case_id), {}).items()}

    def save_period_financials(
        self,
        tenant_id: str,
        case_id: str,
        periods: list[PeriodFinancialState],
        *,
        tx: Any = None,
    ) -> None:
        hydrated: list[PeriodFinancialState] = []
        existing_by_label = {p.period_label: p for p in self._financials.get((tenant_id, case_id), [])}
        for p in periods:
            prev_p = existing_by_label.get(p.period_label)
            prov_map: dict[str, FieldProvenanceMeta] = dict(p.field_provenance)
            for fid in p.extracted_fields:
                cur_m = prov_map.get(fid)
                if cur_m is None:
                    prev_m = prev_p.field_provenance.get(fid) if prev_p is not None else None
                    cur_m = prev_m or FieldProvenanceMeta()
                if cur_m.financial_state_id is None:
                    fs_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}:{case_id}:{p.period_label}:{fid}"))
                    cur_m = FieldProvenanceMeta(**{**cur_m.__dict__, "financial_state_id": fs_uuid})
                prov_map[fid] = cur_m
            # Assign deterministic validation_result_id on checks if missing
            val_rep = dict(p.validation_report)
            if isinstance(val_rep.get("checks"), list):
                new_checks: list[dict[str, Any]] = []
                for chk in val_rep["checks"]:
                    cd = dict(chk)
                    if not cd.get("validation_result_id"):
                        cd["validation_result_id"] = str(
                            uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}:{case_id}:{p.period_label}:{cd.get('check_id')}")
                        )
                    new_checks.append(cd)
                val_rep["checks"] = new_checks
            hydrated.append(
                PeriodFinancialState(
                    period_label=p.period_label,
                    scenario=p.scenario,
                    currency=p.currency,
                    scale=p.scale,
                    extracted_fields=dict(p.extracted_fields),
                    field_bboxes=dict(p.field_bboxes),
                    derived_fields=dict(p.derived_fields),
                    ratios=dict(p.ratios),
                    validation_report=val_rep,
                    dmn_model_name=p.dmn_model_name,
                    dmn_xml_sha256=p.dmn_xml_sha256,
                    narrative_brief=p.narrative_brief,
                    field_provenance=prov_map,
                    policy_overlay_ratios=dict(p.policy_overlay_ratios),
                )
            )
        self._financials[(tenant_id, case_id)] = hydrated
        c = self._cases.get((tenant_id, case_id))
        if c is not None:
            new_status = "IN_REVIEW" if c.status == "OPEN" else c.status
            self._cases[(tenant_id, case_id)] = CaseRecord(
                **{**c.__dict__, "row_version": c.row_version + 1, "status": new_status}
            )

    def get_case_financials(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[PeriodFinancialState]:
        return list(self._financials.get((tenant_id, case_id), []))

    def set_field_pending_approval(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        field_id: str,
        approval_id: str | None,
        *,
        tx: Any = None,
    ) -> str | None:
        periods = self._financials.get((tenant_id, case_id), [])
        for p in periods:
            if p.period_label == period_label:
                cur_m = p.field_provenance.get(field_id) or FieldProvenanceMeta(
                    financial_state_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}:{case_id}:{period_label}:{field_id}"))
                )
                updated = FieldProvenanceMeta(**{**cur_m.__dict__, "pending_approval_id": approval_id})
                p.field_provenance[field_id] = updated
                return updated.financial_state_id
        return None

    def set_field_conflict_state(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        field_id: str,
        *,
        conflict_state: str,
        status: str | None = None,
        tx: Any = None,
    ) -> str | None:
        periods = self._financials.get((tenant_id, case_id), [])
        for p in periods:
            if p.period_label == period_label:
                cur_m = p.field_provenance.get(field_id) or FieldProvenanceMeta(
                    financial_state_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}:{case_id}:{period_label}:{field_id}"))
                )
                updated = FieldProvenanceMeta(
                    **{
                        **cur_m.__dict__,
                        "conflict_state": conflict_state,
                        "status": status or cur_m.status,
                    }
                )
                p.field_provenance[field_id] = updated
                return updated.financial_state_id
        return None

    def find_validation_result_id(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        check_id: str,
        *,
        tx: Any = None,
    ) -> str | None:
        for p in self._financials.get((tenant_id, case_id), []):
            if p.period_label == period_label:
                for chk in (p.validation_report.get("checks") or []):
                    if chk.get("check_id") == check_id:
                        return str(
                            chk.get("validation_result_id")
                            or uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}:{case_id}:{period_label}:{check_id}")
                        )
        return None

    def insert_canonical_field_draft(
        self,
        tenant_id: str,
        *,
        base_field_id: str,
        proposed_synonym: str,
        rationale: str,
        actor_id: str,
        tx: Any = None,
    ) -> str:
        draft_id = str(uuid.uuid4())
        existing_vers = [
            int(v["version"])
            for (tid, _), v in self._canonical_field_drafts.items()
            if tid == tenant_id and v["field_id"] == base_field_id
        ]
        self._canonical_field_drafts[(tenant_id, draft_id)] = {
            "id": draft_id,
            "tenant_id": tenant_id,
            "field_id": base_field_id,
            "version": max(existing_vers, default=1) + 1,
            "status": "DRAFT",
            "synonyms": {"proposed": [proposed_synonym], "rationale": rationale},
            "created_by_actor_id": actor_id,
        }
        return draft_id

    def save_case_chunks(self, tenant_id: str, case_id: str, chunks: list[CaseChunkRecord]) -> None:
        existing = self._chunks.setdefault((tenant_id, case_id), [])
        existing.extend(chunks)

    def search_case_chunks(
        self,
        tenant_id: str,
        case_id: str,
        *,
        query_text: str,
        query_embedding: tuple[float, ...],
        top_k: int,
    ) -> list[dict[str, Any]]:
        chunks = self._chunks.get((tenant_id, case_id), [])
        q_tokens = set(re.findall(r"[a-z0-9]+", query_text.lower()))
        scored: list[tuple[float, dict[str, Any]]] = []
        for ch in chunks:
            vec_score = max(0.0, cosine_similarity(query_embedding, ch.embedding))
            c_tokens = set(re.findall(r"[a-z0-9]+", ch.body.lower()))
            fts_score = (len(q_tokens & c_tokens) / len(q_tokens)) if q_tokens else 0.0
            hybrid = round(0.7 * vec_score + 0.3 * fts_score, 4)
            scored.append((
                hybrid,
                {
                    "chunk_id": ch.chunk_id,
                    "document_id": ch.document_id,
                    "page_no": ch.page_no,
                    "chunk_index": ch.chunk_index,
                    "score": hybrid,
                    "vector_score": round(vec_score, 4),
                    "fts_score": round(fts_score, 4),
                    "snippet": ch.body[:400],
                },
            ))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:top_k]]
