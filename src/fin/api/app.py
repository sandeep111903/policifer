"""
app.py

FastAPI Service for Financial Document Ingestion & Case Analytics.
Deployed on Modal as 'fin-api'.
"""

import json
import logging
import os
from pathlib import Path as FilePath
from typing import Any, Optional

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass
import modal
import psycopg
from psycopg.rows import dict_row
import yaml
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from src.fin.extraction.scale_period import normalize_period
from src.fin.preprocess.detect import (
    build_case_documents_and_job_summaries,
    classify_document_category,
)
from src.fin.narrative import (
    generate_field_narrative,
    generate_ratio_narrative,
    generate_report_narrative,
)
from src.fin.ratios.case_aggregator import CaseAggregator
from src.fin.ratios.ratios import RatioCalculator
from src.fin.mapping.registry import (
    CanonicalFieldRegistry,
    generate_bilingual_synonyms,
    normalize_document_category,
)
from src.fin.api.schemas import (
    JobSubmitRequest,
    JobResponse,
    CaseFinancialsResponse,
    FieldItemDTO,
    CaseRatiosResponse,
    RatioItemDTO,
    CaseInputsUpdateRequest,
    CaseSearchRequest,
    SearchResultItemDTO,
    CanonicalFieldSchemaDTO,
    CanonicalFieldCreateRequest,
    CanonicalFieldUpdateRequest,
    CanonicalFieldBulkSyncRequest,
    CanonicalSchemaResponse,
    GenerateSynonymsRequest,
    GenerateSynonymsResponse,
    ValidateFormulaRequest,
    ValidateFormulaResponse,
    FieldOverrideItem,
    CaseFieldOverrideRequest,
)

logger = logging.getLogger(__name__)

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "psycopg[binary]>=3.1.0",
        "boto3>=1.34.0",
        "pydantic>=2.0.0",
        "fastapi[standard]>=0.110.0",
        "pyyaml>=6.0.0",
        "openai>=1.20.0",
        "jsonschema>=4.20.0",
        "python-dotenv>=1.0.0",
        "httpx>=0.27.0",
    )
    .add_local_python_source("src")
    .add_local_dir("config", remote_path="/root/config")
    .add_local_dir("prompts", remote_path="/root/prompts")
)

app = modal.App("fin-api", image=image)

web_app = FastAPI(
    title="Policifer Financial Document Ingestion & HyperCred Ratio Engine API",
    version="2.0.0",
    description=(
        "REST API for multi-document financial ingestion, 42 canonical extracted + 11 derived fields, "
        "C-01..C-14 consistency checks, configurable versioned 26-ratio engine, and narrative retrieval."
    ),
)

web_app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_db():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL environment variable is not set")
    return psycopg.connect(db_url, row_factory=dict_row)


def _load_canonical_fields_cfg(tenant_id: str = "default") -> dict[str, Any]:
    return CanonicalFieldRegistry().get_canonical_fields_cfg(tenant_id=tenant_id)


# ------------------------------------------------------------------------------
# Health Check
# ------------------------------------------------------------------------------
@web_app.get("/health")
def health():
    return {"status": "ok", "service": "fin-api", "version": "2.0.0"}


# ------------------------------------------------------------------------------
# 1. Job Submission & Status
# ------------------------------------------------------------------------------
@web_app.post("/v1/jobs", response_model=JobResponse, status_code=202)
def submit_job(req: JobSubmitRequest):
    """
    Submits a document for financial ingestion under a specific Case ID.
    Triggers asynchronous processing and returns a tracking Job ID.
    """
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO fin.jobs (tenant_id, case_id, status, current_step, progress_pct, webhook_url, webhook_secret)
                VALUES (%s, %s, 'QUEUED', 'queued', 0, %s, %s)
                RETURNING id, tenant_id, case_id, status, current_step, progress_pct, step_log, error, result, created_at, updated_at
                """,
                (req.tenant_id, req.case_id, req.webhook_url, req.webhook_secret),
            )
            row = cur.fetchone()
            conn.commit()

    job_id = str(row["id"])

    # Spawn async job runner if deployed
    try:
        OrchestratorCls = modal.Cls.from_name("fin-orchestrator", "JobRunnerService")
        orchestrator = OrchestratorCls()
        orchestrator.run_job.spawn(job_id, req.model_dump())
    except Exception as e:
        logger.warning(
            f"Could not spawn fin-orchestrator directly (will be picked up if worker running): {e}"
        )

    _, doc_cat, doc_cat_desc = classify_document_category(req.file_name)

    return JobResponse(
        job_id=job_id,
        tenant_id=row["tenant_id"],
        case_id=row["case_id"],
        file_name=req.file_name,
        status=row["status"],
        current_step=row["current_step"],
        progress_pct=row["progress_pct"],
        document_category=doc_cat,
        document_category_description=doc_cat_desc,
        step_log=row["step_log"] or [],
        error=row["error"],
        result=row["result"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@web_app.get("/v1/jobs/{job_id}", response_model=JobResponse)
def get_job(job_id: str):
    """
    Fetches the current execution status, step log, and extracted document summary
    (identified periods, document category, total pages, fields found, average confidence,
    and cross-document conflicts) of an ingestion job.
    """
    doc_summary: dict[str, Any] = {}
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, tenant_id, case_id, document_id, status, current_step, progress_pct,
                       step_log, error, result, created_at, updated_at
                FROM fin.jobs
                WHERE id = %s
                """,
                (job_id,),
            )
            row = cur.fetchone()

        if not row:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

        doc_id_str = str(row["document_id"]) if row["document_id"] else None
        if doc_id_str:
            summaries = build_case_documents_and_job_summaries(
                conn,
                row["tenant_id"],
                row["case_id"],
                target_document_id=doc_id_str,
            )
            doc_summary = summaries.get(doc_id_str) or {}

    merged_result = dict(row["result"] or {})
    if doc_summary:
        merged_result.update(doc_summary)

    return JobResponse(
        job_id=str(row["id"]),
        tenant_id=row["tenant_id"],
        case_id=row["case_id"],
        document_id=doc_id_str,
        file_name=merged_result.get("file_name"),
        status=row["status"],
        current_step=row["current_step"],
        progress_pct=row["progress_pct"],
        periods=merged_result.get("periods") or [],
        document_category=merged_result.get("document_category"),
        document_category_description=merged_result.get("document_category_description"),
        total_pages=merged_result.get("total_pages"),
        fields_found_count=int(merged_result.get("fields_found_count") or 0),
        fields_found=merged_result.get("fields_found") or [],
        fields_by_period=merged_result.get("fields_by_period") or {},
        average_confidence=merged_result.get("average_confidence"),
        has_cross_document_conflict=bool(merged_result.get("has_cross_document_conflict", False)),
        cross_document_conflicts=merged_result.get("cross_document_conflicts") or [],
        step_log=row["step_log"] or [],
        error=row["error"],
        result=merged_result if merged_result else row["result"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


# ------------------------------------------------------------------------------
# 2. Case Financials (42 Canonical Extracted + 11 Derived Fields + Checks + Narratives)
# ------------------------------------------------------------------------------
@web_app.get("/v1/cases/{case_id}/financials", response_model=CaseFinancialsResponse)
def get_case_financials(
    case_id: str,
    tenant_id: str = Query("default"),
    period: str = Query("2025", description="Fiscal year, e.g. '2025' or '2024'"),
):
    """
    Returns the current state of all 42 canonical extracted and 11 derived financial fields
    for a case, along with C-01..C-14 consistency check statuses, specialist inputs, and
    concise (<100 words) per-field and overall report narratives.
    """
    period = normalize_period(period or "2025")
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT field_id, period, value, unit, scale, currency, status,
                       field_type, attributes, provenance, failed_checks, narrative,
                       source_document_id::text, source_document_name, source_page,
                       bbox, confidence, method
                FROM fin.case_financial_state
                WHERE tenant_id = %s AND case_id = %s AND period = %s
                """,
                (tenant_id, case_id, period),
            )
            rows = {r["field_id"]: r for r in cur.fetchall()}

            cur.execute(
                """
                SELECT check_id, status, expected, actual, residual, tolerance, affected_fields, details
                FROM fin.validation_results
                WHERE tenant_id = %s AND case_id = %s AND period = %s
                ORDER BY check_id ASC
                """,
                (tenant_id, case_id, period),
            )
            check_rows = cur.fetchall()

            cur.execute(
                """
                SELECT ratio_id, value, status
                FROM fin.case_ratios
                WHERE tenant_id = %s AND case_id = %s AND period = %s
                """,
                (tenant_id, case_id, period),
            )
            ratio_rows = cur.fetchall()

            cur.execute(
                """
                SELECT period, inputs, context_overrides
                FROM fin.case_inputs
                WHERE tenant_id = %s AND case_id = %s AND period IN ('CASE', %s)
                """,
                (tenant_id, case_id, period),
            )
            input_rows = cur.fetchall()

            cur.execute(
                """
                SELECT id::text, file_name, doc_class, language, page_count
                FROM fin.documents
                WHERE tenant_id = %s AND case_id = %s
                ORDER BY created_at ASC
                """,
                (tenant_id, case_id),
            )
            doc_rows = cur.fetchall()

            cur.execute(
                """
                SELECT field_id, period, value
                FROM fin.case_financial_state
                WHERE tenant_id = %s AND case_id = %s
                """,
                (tenant_id, case_id),
            )
            all_period_rows = cur.fetchall()

            cur.execute(
                """
                SELECT fv.field_id, fv.source_label
                FROM fin.field_values fv
                JOIN fin.documents d ON fv.document_id = d.id
                WHERE d.tenant_id = %s AND d.case_id = %s AND fv.period = %s
                """,
                (tenant_id, case_id, period),
            )
            source_labels = {
                r["field_id"]: r["source_label"]
                for r in cur.fetchall()
                if r.get("source_label")
            }

            cur.execute(
                """
                SELECT sb.section_type, sb.summary
                FROM fin.section_briefs sb
                JOIN fin.documents d ON sb.document_id = d.id
                WHERE d.tenant_id = %s AND d.case_id = %s
                ORDER BY sb.created_at ASC
                """,
                (tenant_id, case_id),
            )
            brief_rows = cur.fetchall()

    cfg = _load_canonical_fields_cfg(tenant_id=tenant_id)
    primary_doc_name = doc_rows[0]["file_name"] if doc_rows else None

    field_list: list[FieldItemDTO] = []
    derived_list: list[FieldItemDTO] = []
    populated = 0
    missing = 0
    period_numeric_map: dict[str, Optional[float]] = {}
    field_sources_map: dict[str, dict[str, Any]] = {}

    # 1. Extracted canonical fields (baseline + any custom Pega fields)
    for f in cfg.get("fields", []):
        fid = f["id"]
        f_def = f.get("definition")
        if fid in rows:
            r = rows[fid]
            val_f = float(r["value"]) if r["value"] is not None else None
            period_numeric_map[fid] = val_f
            is_pop = r["status"] == "POPULATED" and val_f is not None
            if is_pop:
                populated += 1
            else:
                missing += 1

            raw_attrs = dict(r.get("attributes") or {})
            raw_lbl = raw_attrs.get("source_label") or source_labels.get(fid)
            doc_name = r.get("source_document_name") or primary_doc_name
            field_sources_map[fid] = {
                "source_document_name": doc_name,
                "source_page": r.get("source_page"),
                "raw_label": raw_lbl,
            }

            f_narr = generate_field_narrative(
                fid,
                val_f,
                period,
                field_type=r.get("field_type") or "EXTRACTED",
                unit=r.get("unit") or f.get("unit") or "EUR",
                scale=str(r.get("scale") or 1.0),
                source_document_name=doc_name,
                source_page=r.get("source_page"),
                raw_label=raw_lbl,
                confidence=float(r["confidence"]) if r.get("confidence") is not None else None,
                failed_checks=r.get("failed_checks") or [],
                attributes=raw_attrs,
                custom_definition=f_def,
            )
            field_list.append(
                FieldItemDTO(
                    field_id=fid,
                    period=period,
                    value=val_f,
                    unit=r["unit"] or f.get("unit") or "EUR",
                    scale=float(r["scale"] or 1.0),
                    currency=r["currency"] or "EUR",
                    status=r["status"],
                    field_type=r.get("field_type") or "EXTRACTED",
                    attributes=raw_attrs,
                    provenance=r.get("provenance") or "EXTRACTED",
                    failed_checks=r.get("failed_checks") or [],
                    narrative=f_narr,
                    source_document_id=r["source_document_id"],
                    source_document_name=r["source_document_name"],
                    source_page=r["source_page"],
                    bbox=r["bbox"],
                    confidence=float(r["confidence"]) if r["confidence"] is not None else None,
                    method=r["method"],
                )
            )
        else:
            missing += 1
            f_narr = generate_field_narrative(
                fid, None, period, field_type="EXTRACTED", custom_definition=f_def
            )
            field_list.append(
                FieldItemDTO(
                    field_id=fid,
                    period=period,
                    value=None,
                    unit=f.get("unit") or "EUR",
                    status="MISSING",
                    field_type="EXTRACTED",
                    narrative=f_narr,
                )
            )

    # 2. Derived fields (11 fields)
    for df in cfg.get("derived_fields", []):
        dfid = df["id"]
        df_def = df.get("definition")
        if dfid in rows:
            r = rows[dfid]
            val_d = float(r["value"]) if r["value"] is not None else None
            period_numeric_map[dfid] = val_d
            doc_name = r.get("source_document_name") or primary_doc_name
            d_narr = generate_field_narrative(
                dfid,
                val_d,
                period,
                field_type="DERIVED",
                source_document_name=doc_name,
                failed_checks=r.get("failed_checks") or [],
                custom_definition=df_def,
            )
            dto = FieldItemDTO(
                field_id=dfid,
                period=period,
                value=val_d,
                unit=r.get("unit") or "EUR",
                scale=float(r.get("scale") or 1.0),
                currency=r.get("currency") or "EUR",
                status=r["status"],
                field_type="DERIVED",
                attributes=r.get("attributes") or {},
                provenance="DERIVED",
                failed_checks=r.get("failed_checks") or [],
                narrative=d_narr,
                source_document_id=r.get("source_document_id"),
                source_document_name=doc_name,
                method="COMPUTED",
            )
        else:
            d_narr = generate_field_narrative(
                dfid,
                None,
                period,
                field_type="DERIVED",
                source_document_name=primary_doc_name,
                custom_definition=df_def,
            )
            dto = FieldItemDTO(
                field_id=dfid,
                period=period,
                value=None,
                status="MISSING",
                field_type="DERIVED",
                provenance="DERIVED",
                narrative=d_narr,
                source_document_name=primary_doc_name,
                method="COMPUTED",
            )
        derived_list.append(dto)
        field_list.append(dto)

    merged_inputs: dict[str, Any] = {}
    merged_ctx: dict[str, Any] = {}
    for ir in input_rows:
        merged_inputs.update(ir.get("inputs") or {})
        merged_ctx.update(ir.get("context_overrides") or {})

    checks_out = [
        {
            "check_id": c["check_id"],
            "status": c["status"],
            "expected": float(c["expected"]) if c["expected"] is not None else None,
            "actual": float(c["actual"]) if c["actual"] is not None else None,
            "residual": float(c["residual"]) if c["residual"] is not None else None,
            "tolerance": float(c["tolerance"]) if c["tolerance"] is not None else None,
            "affected_fields": c["affected_fields"] or [],
            "details": c["details"] or {},
        }
        for c in check_rows
    ]

    all_periods_data: dict[str, dict[str, Optional[float]]] = {}
    for apr in all_period_rows:
        p_k = apr["period"]
        all_periods_data.setdefault(p_k, {})
        all_periods_data[p_k][apr["field_id"]] = (
            float(apr["value"]) if apr["value"] is not None else None
        )
    if period_numeric_map:
        all_periods_data[period] = period_numeric_map

    ratios_summary = [
        {
            "ratio_id": rr["ratio_id"],
            "value": float(rr["value"]) if rr["value"] is not None else None,
            "status": rr["status"],
        }
        for rr in ratio_rows
    ]
    report_narrative = generate_report_narrative(
        case_id,
        all_periods_data,
        {period: ratios_summary},
        {period: checks_out},
        documents=doc_rows,
        field_sources=field_sources_map,
        section_briefs=brief_rows,
    )

    return CaseFinancialsResponse(
        tenant_id=tenant_id,
        case_id=case_id,
        period=period,
        populated_count=populated,
        missing_count=missing,
        report_narrative=report_narrative,
        fields=field_list,
        derived_fields=derived_list,
        consistency_checks=checks_out,
        context=merged_ctx,
        case_inputs=merged_inputs,
    )


# ------------------------------------------------------------------------------
# 3. Dynamic Ratios (26 Versioned Ratios + Deprecated Aliases + Narratives)
# ------------------------------------------------------------------------------
@web_app.get("/v1/cases/{case_id}/ratios", response_model=CaseRatiosResponse)
def get_case_ratios(
    case_id: str,
    tenant_id: str = Query("default"),
    period: str = Query("2025", description="Fiscal year, e.g. '2025' or '2024'"),
    ratio_id: Optional[str] = Query(
        None,
        description="Optional filter for a specific ratio ID (supports deprecated aliases LEVERAGE and SOLVENCY)",
    ),
    registry_version: Optional[str] = Query(
        None,
        description="Optional registry version override (e.g. '2026-10-01.0' to reproduce legacy v1 formulas)",
    ),
):
    """
    Returns all 26 financial ratios in the HyperCred v2 Section 7 contract format,
    each with a concise (<100 words) contextual narrative plus an overall report narrative.
    """
    period = normalize_period(period or "2025")
    calc = RatioCalculator(registry_version=registry_version)

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT field_id, value
                FROM fin.case_financial_state
                WHERE tenant_id = %s AND case_id = %s AND period = %s
                """,
                (tenant_id, case_id, period),
            )
            state_rows = cur.fetchall()
            period_numeric_map = {
                r["field_id"]: (float(r["value"]) if r["value"] is not None else None)
                for r in state_rows
            }

            cur.execute(
                """
                SELECT check_id, status
                FROM fin.validation_results
                WHERE tenant_id = %s AND case_id = %s AND period = %s
                """,
                (tenant_id, case_id, period),
            )
            check_rows = cur.fetchall()

            # If a custom registry_version was requested, compute dynamically from stored inputs
            if registry_version is not None:
                dyn_ratios = calc.compute_all_ratios(period_numeric_map, period_id=period)
                rows = [
                    {
                        **dr,
                        "narrative": generate_ratio_narrative(dr),
                    }
                    for dr in dyn_ratios
                ]
            else:
                cur.execute(
                    """
                    SELECT ratio_id, formula_id, registry_version, period_type,
                           value, unit, status, secondary_flags, missing_inputs,
                           computed_inputs, input_provenance, failed_checks,
                           policy_threshold, policy_gap, period_basis, sub_metrics, narrative
                    FROM fin.case_ratios
                    WHERE tenant_id = %s AND case_id = %s AND period = %s
                    ORDER BY ratio_id ASC
                    """,
                    (tenant_id, case_id, period),
                )
                rows = [dict(r) for r in cur.fetchall()]

    # Handle optional ratio_id filter (including deprecated aliases LEVERAGE and SOLVENCY)
    if ratio_id:
        canonical_id, is_alias = calc.resolve_ratio_id(ratio_id)
        filtered = []
        for r in rows:
            if r["ratio_id"] == canonical_id:
                r_copy = dict(r)
                if is_alias:
                    flags = list(r_copy.get("secondary_flags") or [])
                    if "DEPRECATED_ALIAS" not in flags:
                        flags.append("DEPRECATED_ALIAS")
                    r_copy["secondary_flags"] = flags
                filtered.append(r_copy)
        rows = filtered

    items: list[RatioItemDTO] = []
    for r in rows:
        val_r = float(r["value"]) if r.get("value") is not None else None
        r_dict_for_narr = {
            "ratio_id": r["ratio_id"],
            "formula_id": r.get("formula_id") or calc._build_formula_id(r["ratio_id"]),
            "period_id": period,
            "value": val_r,
            "unit": r.get("unit") or "x",
            "status": r["status"],
            "missing_inputs": r.get("missing_inputs") or [],
            "failed_checks": r.get("failed_checks") or [],
            "computed_inputs": r.get("computed_inputs") or {},
            "policy_threshold": r.get("policy_threshold"),
        }
        r_narr = r.get("narrative") or generate_ratio_narrative(r_dict_for_narr)
        items.append(
            RatioItemDTO(
                ratio_id=r["ratio_id"],
                formula_id=r_dict_for_narr["formula_id"],
                registry_version=r.get("registry_version") or calc.registry_version,
                period_id=period,
                period_type=r.get("period_type") or "FINAL",
                value=val_r,
                unit=r.get("unit") or "x",
                status=r["status"],
                secondary_flags=r.get("secondary_flags") or [],
                missing_inputs=r.get("missing_inputs") or [],
                computed_inputs=r.get("computed_inputs") or {},
                input_provenance=r.get("input_provenance") or {},
                failed_checks=r.get("failed_checks") or [],
                policy_threshold=r.get("policy_threshold"),
                policy_gap=r.get("policy_gap") or [],
                period_basis=r.get("period_basis"),
                sub_metrics=r.get("sub_metrics"),
                narrative=r_narr,
            )
        )

    report_narrative = generate_report_narrative(
        case_id,
        {period: period_numeric_map} if period_numeric_map else {},
        {period: [{"ratio_id": i.ratio_id, "value": i.value, "status": i.status} for i in items]},
        {period: [{"check_id": c["check_id"], "status": c["status"]} for c in check_rows]},
    )

    return CaseRatiosResponse(
        tenant_id=tenant_id,
        case_id=case_id,
        period=period,
        registry_version=calc.registry_version,
        report_narrative=report_narrative,
        ratios=items,
    )


# ------------------------------------------------------------------------------
# 3b. Specialist Case Inputs & Context Overrides (Section 2.4 & 2.6)
# ------------------------------------------------------------------------------
@web_app.put("/v1/cases/{case_id}/inputs")
def upsert_case_inputs(case_id: str, req: CaseInputsUpdateRequest):
    """
    Stores or updates specialist CASE_INPUT values (facilities, BCR inputs, debtor concentration,
    non-recurring adjustments, assessmentDate) and CONTEXT overrides (isCyclicalSector,
    kvkRegistrationDate, etc.) and immediately re-aggregates the case state and ratios.
    """
    p_key = req.period if req.period == "CASE" else normalize_period(req.period)
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO fin.case_inputs (tenant_id, case_id, period, inputs, context_overrides, updated_at)
                VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, NOW())
                ON CONFLICT (tenant_id, case_id, period)
                DO UPDATE SET
                    inputs = fin.case_inputs.inputs || EXCLUDED.inputs,
                    context_overrides = fin.case_inputs.context_overrides || EXCLUDED.context_overrides,
                    updated_at = NOW()
                RETURNING period, inputs, context_overrides, updated_at
                """,
                (
                    req.tenant_id,
                    case_id,
                    p_key,
                    json.dumps(req.inputs),
                    json.dumps(req.context_overrides),
                ),
            )
            saved = cur.fetchone()
            conn.commit()

    aggregator = CaseAggregator()
    aggregator.aggregate_case(req.tenant_id, case_id)
    return {
        "status": "UPDATED",
        "tenant_id": req.tenant_id,
        "case_id": case_id,
        "period": saved["period"],
        "inputs": saved["inputs"],
        "context_overrides": saved["context_overrides"],
    }


@web_app.get("/v1/cases/{case_id}/inputs")
def get_case_inputs(case_id: str, tenant_id: str = Query("default")):
    """Returns all stored CASE_INPUT and CONTEXT overrides for a case."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT period, inputs, context_overrides, updated_at
                FROM fin.case_inputs
                WHERE tenant_id = %s AND case_id = %s
                ORDER BY period ASC
                """,
                (tenant_id, case_id),
            )
            return cur.fetchall()


@web_app.put("/v1/cases/{case_id}/fields/override")
def override_case_fields(case_id: str, req: CaseFieldOverrideRequest):
    """
    Persists Specialist inline cell overrides with mandatory reason codes (`method = 'MANUAL'`,
    `confidence = 1.0`, preserving `original_ai_value` in attributes for audit review) and
    immediately triggers `CaseAggregator.aggregate_case()` to recalculate all derived fields,
    consistency checks, and 26 ratios.
    """
    applied = []
    with get_db() as conn:
        with conn.cursor() as cur:
            # Find or create a manual-override document anchor for this case
            cur.execute(
                """
                SELECT id::text AS id FROM fin.documents
                WHERE tenant_id = %s AND case_id = %s
                ORDER BY CASE WHEN doc_class = 'ANNUAL_REPORT' THEN 0 ELSE 1 END, created_at ASC
                LIMIT 1
                """,
                (req.tenant_id, case_id),
            )
            doc_row = cur.fetchone()
            if doc_row:
                doc_id = doc_row["id"]
            else:
                cur.execute(
                    """
                    INSERT INTO fin.documents (
                        tenant_id, case_id, file_name, sha256, page_count, has_text_layer, language, doc_class
                    )
                    VALUES (%s, %s, 'specialist_manual_overrides.pdf', %s, 1, TRUE, 'en', 'ANNUAL_REPORT')
                    ON CONFLICT (tenant_id, case_id, sha256)
                    DO UPDATE SET updated_at = NOW()
                    RETURNING id::text AS id
                    """,
                    (req.tenant_id, case_id, f"manual_{req.tenant_id}_{case_id}"),
                )
                doc_id = cur.fetchone()["id"]

            for item in req.overrides:
                p_norm = normalize_period(item.period)
                cur.execute(
                    """
                    SELECT value, confidence, method FROM fin.case_financial_state
                    WHERE tenant_id = %s AND case_id = %s AND period = %s AND field_id = %s
                    """,
                    (req.tenant_id, case_id, p_norm, item.field_id),
                )
                prev = cur.fetchone()
                orig_val = float(prev["value"]) if (prev and prev["value"] is not None) else None

                attrs = {
                    "override_reason_code": item.override_reason_code,
                    "comment": item.comment,
                    "updated_by": req.updated_by,
                    "approval_status": req.approval_status,
                    "original_ai_value": orig_val,
                }
                cur.execute(
                    """
                    INSERT INTO fin.field_values (
                        document_id, field_id, period, value, unit, scale,
                        currency, source_page, source_table_ref, source_rows,
                        source_label, confidence, method, attributes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, 'EUR', 1, 'MANUAL', ARRAY['OVERRIDE'], 'Specialist Override', 1.0, 'MANUAL', %s::jsonb)
                    ON CONFLICT (document_id, field_id, period)
                    DO UPDATE SET
                        value = EXCLUDED.value,
                        unit = EXCLUDED.unit,
                        scale = EXCLUDED.scale,
                        confidence = 1.0,
                        method = 'MANUAL',
                        attributes = COALESCE(fin.field_values.attributes, '{}'::jsonb) || EXCLUDED.attributes
                    """,
                    (
                        doc_id,
                        item.field_id,
                        p_norm,
                        item.value,
                        item.unit,
                        item.scale,
                        json.dumps(attrs),
                    ),
                )
                applied.append(
                    {
                        "period": p_norm,
                        "field_id": item.field_id,
                        "new_value": item.value,
                        "original_ai_value": orig_val,
                        "override_reason_code": item.override_reason_code,
                    }
                )
            conn.commit()

    aggregator = CaseAggregator()
    aggregator.aggregate_case(req.tenant_id, case_id)
    return {
        "status": "OVERRIDDEN",
        "tenant_id": req.tenant_id,
        "case_id": case_id,
        "applied_count": len(applied),
        "overrides": applied,
    }


@web_app.get("/v1/cases/{case_id}/spread")
def get_case_multi_period_spread(
    case_id: str,
    tenant_id: str = Query("default"),
    periods: str = Query("2024,2025,2026", description="Comma-separated fiscal periods"),
):
    """
    Returns multi-period canonical fields, consistency checks, and calculated ratios
    in a single payload for Pega's `D_FinDocExtraction` / `Pega_Extensions_FinancialSpreadGrid`.
    """
    period_list = [normalize_period(p.strip()) for p in periods.split(",") if p.strip()]
    spread_by_period: dict[str, Any] = {}
    for p in period_list:
        fin_resp = get_case_financials(case_id=case_id, tenant_id=tenant_id, period=p)
        rat_resp = get_case_ratios(case_id=case_id, tenant_id=tenant_id, period=p)
        spread_by_period[p] = {
            "financials": fin_resp.model_dump(),
            "ratios": rat_resp.model_dump(),
        }
    return {
        "tenant_id": tenant_id,
        "case_id": case_id,
        "periods": period_list,
        "spread": spread_by_period,
    }


# ------------------------------------------------------------------------------
# 4. Narrative Retrieval (Case-Scoped & Multi-Case Search)
# ------------------------------------------------------------------------------
def _do_narrative_search(
    tenant_id: str,
    case_id: Optional[str],
    query_text: str,
    limit: int = 10,
    document_id: Optional[str] = None,
    fiscal_year: Optional[str] = None,
    section_type: Optional[str] = None,
    linked_field: Optional[str] = None,
) -> list[SearchResultItemDTO]:
    from src.fin.embedding.gateway import EmbeddingGateway

    if fiscal_year:
        fiscal_year = normalize_period(fiscal_year)

    qvec = None
    try:
        embedder = EmbeddingGateway()
        vecs = embedder.embed([query_text], task="embed_query")
        if vecs:
            qvec = vecs[0]
    except Exception as ee:
        logger.warning(f"Vector embedding for query failed ({ee}), falling back to text search.")

    with get_db() as conn:
        with conn.cursor() as cur:
            rows = []
            if qvec:
                cur.execute("SET hnsw.ef_search = 100")
                query_sql = """
                    SELECT
                        id::text AS chunk_id,
                        document_id::text AS document_id,
                        section_type,
                        page_start,
                        page_end,
                        body,
                        linked_fields,
                        1 - (embedding <=> %s::vector) AS similarity
                    FROM fin.case_chunks
                    WHERE tenant_id = %s AND embedding_status = 'READY'
                """
                params: list[Any] = [json.dumps(qvec), tenant_id]

                if case_id:
                    query_sql += " AND case_id = %s"
                    params.append(case_id)
                if document_id:
                    query_sql += " AND document_id = %s"
                    params.append(document_id)
                if section_type:
                    query_sql += " AND section_type = %s"
                    params.append(section_type)
                if linked_field:
                    query_sql += " AND %s = ANY(linked_fields)"
                    params.append(linked_field)

                query_sql += " ORDER BY embedding <=> %s::vector LIMIT %s"
                params.extend([json.dumps(qvec), limit])

                cur.execute(query_sql, params)
                rows = cur.fetchall()

            # Fallback to text search if vector search returned 0 results or vector was unavailable
            if not rows:
                fallback_sql = """
                    SELECT
                        id::text AS chunk_id,
                        document_id::text AS document_id,
                        section_type,
                        page_start,
                        page_end,
                        body,
                        linked_fields,
                        0.88 AS similarity
                    FROM fin.case_chunks
                    WHERE tenant_id = %s
                      AND (body ILIKE %s OR content_tsv @@ plainto_tsquery('dutch', %s))
                """
                fallback_params: list[Any] = [tenant_id, f"%{query_text}%", query_text]

                if case_id:
                    fallback_sql += " AND case_id = %s"
                    fallback_params.append(case_id)
                if document_id:
                    fallback_sql += " AND document_id = %s"
                    fallback_params.append(document_id)

                fallback_sql += " LIMIT %s"
                fallback_params.append(limit)

                cur.execute(fallback_sql, fallback_params)
                rows = cur.fetchall()

    return [
        SearchResultItemDTO(
            rank=i + 1,
            chunk_id=r["chunk_id"],
            document_id=r["document_id"],
            section_type=r["section_type"],
            page_start=r["page_start"],
            page_end=r["page_end"],
            body=r["body"],
            linked_fields=r["linked_fields"] or [],
            similarity=float(r["similarity"]),
        )
        for i, r in enumerate(rows)
    ]


@web_app.api_route(
    "/v1/cases/{case_id}/search", methods=["GET", "POST"], response_model=list[SearchResultItemDTO]
)
def search_case_narrative(
    case_id: str,
    req: Optional[CaseSearchRequest] = None,
    q: Optional[str] = Query(None, description="Search query string"),
    query: Optional[str] = Query(None, description="Search query alias"),
    searchTerm: Optional[str] = Query(None, description="Search term alias"),
    tenant_id: str = Query("default"),
    limit: int = Query(10, ge=1, le=50),
    document_id: Optional[str] = Query(None),
    fiscal_year: Optional[str] = Query(None),
    section_type: Optional[str] = Query(None),
    linked_field: Optional[str] = Query(None),
):
    search_text = (req.resolved_query if req else None) or q or query or searchTerm
    if not search_text:
        raise HTTPException(
            status_code=422,
            detail="Missing required search query. Provide query in body {'query': '...'} or URL param ?query=... / ?q=...",
        )

    t_id = (req.tenant_id if req and req.tenant_id != "default" else None) or tenant_id
    lim = (req.limit if req and req.limit != 10 else None) or limit
    doc_id = (req.document_id if req else None) or document_id
    fy = (req.fiscal_year if req else None) or fiscal_year
    sec_type = (req.section_type if req else None) or section_type
    l_field = (req.linked_field if req else None) or linked_field

    return _do_narrative_search(
        tenant_id=t_id,
        case_id=case_id,
        query_text=search_text,
        limit=lim,
        document_id=doc_id,
        fiscal_year=fy,
        section_type=sec_type,
        linked_field=l_field,
    )


@web_app.api_route("/v1/search", methods=["GET", "POST"], response_model=list[SearchResultItemDTO])
@web_app.api_route("/search", methods=["GET", "POST"], response_model=list[SearchResultItemDTO])
def search_general(
    req: Optional[CaseSearchRequest] = None,
    case_id: Optional[str] = Query(None, description="Optional Case ID filter"),
    q: Optional[str] = Query(None, description="Search query string"),
    query: Optional[str] = Query(None, description="Search query alias"),
    searchTerm: Optional[str] = Query(None, description="Search term alias"),
    tenant_id: str = Query("default"),
    limit: int = Query(10, ge=1, le=50),
    document_id: Optional[str] = Query(None),
    fiscal_year: Optional[str] = Query(None),
    section_type: Optional[str] = Query(None),
    linked_field: Optional[str] = Query(None),
):
    search_text = (req.resolved_query if req else None) or q or query or searchTerm
    if not search_text:
        raise HTTPException(
            status_code=422,
            detail="Missing required search query. Provide query in body {'query': '...'} or URL param ?query=... / ?q=...",
        )

    resolved_case_id = (req.case_id if req and req.case_id else None) or case_id
    t_id = (req.tenant_id if req and req.tenant_id != "default" else None) or tenant_id
    lim = (req.limit if req and req.limit != 10 else None) or limit
    doc_id = (req.document_id if req else None) or document_id
    fy = (req.fiscal_year if req else None) or fiscal_year
    sec_type = (req.section_type if req else None) or section_type
    l_field = (req.linked_field if req else None) or linked_field

    return _do_narrative_search(
        tenant_id=t_id,
        case_id=resolved_case_id,
        query_text=search_text,
        limit=lim,
        document_id=doc_id,
        fiscal_year=fy,
        section_type=sec_type,
        linked_field=l_field,
    )


# ------------------------------------------------------------------------------
# 5. List Case Documents
# ------------------------------------------------------------------------------
@web_app.get("/v1/cases/{case_id}/documents")
def list_case_documents(case_id: str, tenant_id: str = Query("default")):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text, file_name, doc_class, language, page_count, s3_uris, created_at
                FROM fin.documents
                WHERE tenant_id = %s AND case_id = %s
                ORDER BY created_at ASC
                """,
                (tenant_id, case_id),
            )
            docs = [dict(r) for r in cur.fetchall()]

        summaries = build_case_documents_and_job_summaries(conn, tenant_id, case_id)

    for d in docs:
        did = str(d["id"])
        s = summaries.get(did) or {}
        d["doc_class"] = s.get("doc_class") or d.get("doc_class")
        d["document_category"] = s.get("document_category")
        d["document_category_description"] = s.get("document_category_description")
        d["total_pages"] = d.get("page_count")
        d["periods"] = s.get("periods") or []
        d["fields_found_count"] = int(s.get("fields_found_count") or 0)
        d["fields_found"] = s.get("fields_found") or []
        d["fields_by_period"] = s.get("fields_by_period") or {}
        d["average_confidence"] = s.get("average_confidence")
        d["has_cross_document_conflict"] = bool(s.get("has_cross_document_conflict", False))
        d["cross_document_conflicts"] = s.get("cross_document_conflicts") or []

    return docs


# ------------------------------------------------------------------------------
# 6. Canonical Fields Schema CRUD & Sync API (Pega UI Integration)
# ------------------------------------------------------------------------------
def _build_canonical_schema_response(
    rows: list[dict[str, Any]], tenant_id: str = "default"
) -> CanonicalSchemaResponse:
    dtos = [CanonicalFieldSchemaDTO(**r) for r in rows]
    extracted_cnt = sum(1 for d in dtos if d.field_type == "EXTRACTED")
    derived_cnt = sum(1 for d in dtos if d.field_type == "DERIVED")
    custom_cnt = sum(1 for d in dtos if not d.is_system)
    return CanonicalSchemaResponse(
        tenant_id=tenant_id,
        version="2.0",
        total_count=len(dtos),
        extracted_count=extracted_cnt,
        derived_count=derived_cnt,
        custom_count=custom_cnt,
        fields=dtos,
    )


@web_app.get("/v1/schema/canonical-fields", response_model=CanonicalSchemaResponse)
def list_canonical_fields(
    tenant_id: str = Query("default", description="Tenant identifier"),
    include_inactive: bool = Query(False, description="Include soft-disabled fields"),
    field_type: Optional[str] = Query(
        None, description="Optional filter: 'EXTRACTED' or 'DERIVED'"
    ),
    document_category: Optional[str] = Query(
        None,
        description=(
            "Optional filter by document category: 'Annual accounts', 'Interim figures', "
            "'Latest estimate', 'Business plan', 'Transaction data', 'FinancialForecast'"
        ),
    ),
):
    """
    Returns the canonical financial field schema (seeded from canonical_fields.yaml
    plus any custom or modified fields managed via Pega UI).
    """
    reg = CanonicalFieldRegistry()
    rows = reg.list_fields(
        tenant_id=tenant_id,
        include_inactive=include_inactive,
        field_type=field_type,
        document_category=document_category,
    )
    return _build_canonical_schema_response(rows, tenant_id=tenant_id)


@web_app.post(
    "/v1/schema/canonical-fields/generate-synonyms",
    response_model=GenerateSynonymsResponse,
)
def generate_synonyms_endpoint(req: GenerateSynonymsRequest):
    """
    Uses Lite LLM to generate only a list of Dutch (synonyms_nl) and English (synonyms_en)
    financial statement line-item synonyms from field_id, mandatory definition/description,
    and document_category.
    """
    defn = (req.definition or req.description or "").strip()
    if not defn:
        raise HTTPException(
            status_code=422,
            detail="definition (or description) is mandatory to generate synonyms.",
        )
    doc_cat = normalize_document_category(req.document_category)
    res = generate_bilingual_synonyms(
        field_id=req.field_id,
        definition=defn,
        document_category=doc_cat,
        label=req.label,
    )
    return GenerateSynonymsResponse(**res)


@web_app.post(
    "/v1/schema/canonical-fields/validate-formula",
    response_model=ValidateFormulaResponse,
)
def validate_formula_endpoint(req: ValidateFormulaRequest):
    """
    Validates a user-provided formula for a DERIVED canonical field:
    1. Normalizes natural-language operators/labels (e.g. 'minus', '-', 'EBITDA') via Lite LLM.
    2. Verifies mathematical syntax and parentheses balance via Python AST parser.
    3. Confirms all referenced field_ids exist in the tenant's active canonical schema.
    4. Returns detailed error information and field suggestions if invalid.
    """
    reg = CanonicalFieldRegistry()
    res = reg.validate_formula_for_tenant(
        formula=req.formula,
        tenant_id=req.tenant_id,
        field_id=req.field_id,
        use_llm=True,
    )
    return ValidateFormulaResponse(**res)


@web_app.get("/v1/schema/canonical-fields/{field_id}", response_model=CanonicalFieldSchemaDTO)
def get_canonical_field(
    field_id: str,
    tenant_id: str = Query("default", description="Tenant identifier"),
):
    """Fetches a single canonical field definition and its synonyms by field_id."""
    reg = CanonicalFieldRegistry()
    row = reg.get_field(field_id=field_id, tenant_id=tenant_id)
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"Canonical field '{field_id}' not found for tenant '{tenant_id}'.",
        )
    return CanonicalFieldSchemaDTO(**row)


@web_app.post(
    "/v1/schema/canonical-fields",
    response_model=CanonicalFieldSchemaDTO,
    status_code=201,
)
def create_canonical_field(req: CanonicalFieldCreateRequest):
    """
    Creates a new custom canonical field to extract from financial documents,
    or updates the existing field if it already exists (upsert behavior for Pega integration).
    """
    reg = CanonicalFieldRegistry()
    payload = req.model_dump()
    try:
        created = reg.create_field(payload, tenant_id=req.tenant_id)
        return CanonicalFieldSchemaDTO(**created)
    except FileExistsError:
        try:
            updated = reg.update_field(
                field_id=req.field_id,
                data={k: v for k, v in payload.items() if v is not None},
                tenant_id=req.tenant_id,
            )
            return CanonicalFieldSchemaDTO(**updated)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@web_app.put(
    "/v1/schema/canonical-fields/{field_id}",
    response_model=CanonicalFieldSchemaDTO,
)
def update_canonical_field(
    field_id: str,
    req: CanonicalFieldUpdateRequest,
    tenant_id: str = Query("default", description="Tenant identifier"),
):
    """
    Updates an existing canonical field's definition, synonyms, statement type,
    sign rule, or active status.
    """
    t_id = req.tenant_id if req.tenant_id != "default" else tenant_id
    reg = CanonicalFieldRegistry()
    try:
        updated = reg.update_field(
            field_id=field_id,
            data=req.model_dump(exclude_unset=True),
            tenant_id=t_id,
        )
        return CanonicalFieldSchemaDTO(**updated)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@web_app.delete("/v1/schema/canonical-fields/{field_id}")
def delete_canonical_field(
    field_id: str,
    tenant_id: str = Query("default", description="Tenant identifier"),
    force: bool = Query(
        False,
        description="If true, permanently deletes even baseline system fields; otherwise baseline fields are soft-disabled (is_active=false).",
    ),
):
    """
    Deletes a custom canonical field, or soft-disables a baseline system field
    so ratio and consistency check dependencies remain safe.
    """
    reg = CanonicalFieldRegistry()
    try:
        return reg.delete_field(field_id=field_id, tenant_id=tenant_id, force=force)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@web_app.put("/v1/schema/canonical-fields", response_model=CanonicalSchemaResponse)
def bulk_sync_canonical_fields(req: CanonicalFieldBulkSyncRequest):
    """
    Bulk-upserts a list of canonical field definitions from Pega UI in one transaction.
    """
    reg = CanonicalFieldRegistry()
    rows = reg.bulk_sync_fields(req.fields, tenant_id=req.tenant_id)
    return _build_canonical_schema_response(rows, tenant_id=req.tenant_id)


@web_app.post("/v1/schema/canonical-fields/reset", response_model=CanonicalSchemaResponse)
def reset_canonical_fields(tenant_id: str = Query("default", description="Tenant identifier")):
    """
    Resets the tenant's canonical field registry back to the YAML baseline
    (42 extracted + 11 derived fields).
    """
    reg = CanonicalFieldRegistry()
    rows = reg.reset_to_defaults(tenant_id=tenant_id)
    return _build_canonical_schema_response(rows, tenant_id=tenant_id)


# ------------------------------------------------------------------------------
# Modal Deployment Entrypoint
# ------------------------------------------------------------------------------
@app.function(
    secrets=[
        modal.Secret.from_name("postgres-secret"),
        modal.Secret.from_name("openai-secret"),
        modal.Secret.from_name("aws-s3-credentials"),
    ]
)
@modal.asgi_app()
def fastapi_app():
    return web_app
