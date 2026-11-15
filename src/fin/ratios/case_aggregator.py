import json
import logging
import os
from typing import Any, Optional
import psycopg
from psycopg.rows import dict_row

from src.fin.extraction.scale_period import normalize_period
from src.fin.mapping.assemble import resolve_field_alias
from src.fin.narrative import generate_field_narrative, generate_ratio_narrative
from src.fin.ratios.ratios import DERIVED_DEPENDENCIES, RatioCalculator
from src.fin.validation.checks import AccountingValidator, compute_derived_fields

logger = logging.getLogger(__name__)

DERIVED_FIELD_IDS = set(DERIVED_DEPENDENCIES.keys()) | {
    "changeInOperatingWorkingCapital",
    "normalisedEbitda",
    "check_pnl_residual",
    "check_balance_residual",
    "check_equity_rollforward_residual",
}


class CaseAggregator:
    def __init__(self, db_url: Optional[str] = None, registry_version: Optional[str] = None):
        self.db_url = db_url or os.environ.get("DATABASE_URL", "")
        self.ratio_calc = RatioCalculator(registry_version=registry_version)

    def aggregate_case(self, tenant_id: str, case_id: str) -> None:
        """
        Merges all extracted fields for (tenant_id, case_id), computes HyperCred v2
        derived fields, runs Section 3 consistency checks (C-01..C-14), generates
        concise (<100 words) field & ratio narratives, and persists state into
        fin.case_financial_state, fin.validation_results, and fin.case_ratios.
        """
        if not self.db_url:
            raise RuntimeError("DATABASE_URL environment variable is not set")
        logger.info("Aggregating case state for tenant='%s', case='%s'...", tenant_id, case_id)

        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                # 1. Fetch case-level specialist inputs & context overrides if present
                cur.execute(
                    """
                    SELECT period, inputs, context_overrides
                    FROM fin.case_inputs
                    WHERE tenant_id = %s AND case_id = %s
                    """,
                    (tenant_id, case_id),
                )
                case_input_rows = cur.fetchall()
                case_inputs_by_period: dict[str, dict[str, Any]] = {}
                context_by_period: dict[str, dict[str, Any]] = {}
                for cir in case_input_rows:
                    p_key = cir["period"] if cir["period"] == "CASE" else normalize_period(cir["period"])
                    case_inputs_by_period[p_key] = cir.get("inputs") or {}
                    context_by_period[p_key] = cir.get("context_overrides") or {}

                # 2. Fetch all field values extracted across all documents in this case
                cur.execute(
                    """
                    SELECT fv.field_id, fv.period, fv.value, fv.unit, fv.scale, fv.currency,
                           fv.source_page, fv.bboxes, fv.source_label, fv.confidence, fv.method,
                           fv.attributes,
                           d.id AS document_id, d.file_name, d.doc_class
                    FROM fin.field_values fv
                    JOIN fin.documents d ON fv.document_id = d.id
                    WHERE d.tenant_id = %s AND d.case_id = %s
                    ORDER BY 
                        CASE d.doc_class 
                            WHEN 'ANNUAL_REPORT' THEN 1 
                            WHEN 'LE' THEN 2 
                            WHEN 'MGMT_ACCOUNTS' THEN 3 
                            ELSE 4 
                        END ASC,
                        fv.created_at ASC
                    """,
                    (tenant_id, case_id),
                )
                raw_rows = cur.fetchall()

                # Group by period -> field_id (first one wins based on document class precedence)
                period_fields: dict[str, dict[str, dict[str, Any]]] = {}
                for r in raw_rows:
                    p = normalize_period(r["period"])
                    fid, _ = resolve_field_alias(r["field_id"])
                    if p not in period_fields:
                        period_fields[p] = {}
                    if fid not in period_fields[p]:
                        r_copy = dict(r)
                        r_copy["field_id"] = fid
                        period_fields[p][fid] = r_copy

                # Also include any period that has specialist case inputs even if no extracted rows
                for p_key in case_inputs_by_period:
                    if p_key != "CASE" and p_key not in period_fields:
                        period_fields[p_key] = {}

                sorted_periods = sorted(period_fields.keys())
                enriched_by_period: dict[str, dict[str, Optional[float]]] = {}

                # Load active DERIVED fields from the tenant's CanonicalFieldRegistry
                custom_derived_rows: list[dict[str, Any]] = []
                derived_units_by_id: dict[str, str] = {}
                derived_formulas_by_id: dict[str, str] = {}
                try:
                    from src.fin.mapping.registry import CanonicalFieldRegistry
                    reg = CanonicalFieldRegistry(db_url=self.db_url)
                    custom_derived_rows = reg.list_fields(
                        tenant_id=tenant_id, include_inactive=False, field_type="DERIVED"
                    )
                    for dr in custom_derived_rows:
                        derived_units_by_id[dr["field_id"]] = dr.get("unit") or "EUR"
                        if dr.get("formula"):
                            derived_formulas_by_id[dr["field_id"]] = dr["formula"]
                except Exception as exc:
                    logger.debug(f"Could not load custom derived fields for tenant '{tenant_id}': {exc}")

                # 3. Process periods in chronological order so prior_values (t-1) is available
                for idx, period in enumerate(sorted_periods):
                    fields = period_fields[period]
                    prior_period = sorted_periods[idx - 1] if idx > 0 else None
                    prior_vals = enriched_by_period.get(prior_period) if prior_period else None

                    # Merge CASE-level and period-level specialist inputs & context
                    c_inputs = dict(case_inputs_by_period.get("CASE") or {})
                    c_inputs.update(case_inputs_by_period.get(period) or {})

                    ctx = {
                        "currency": "EUR",
                        "reportingScale": "units",
                        "periodDays": 365 if not str(period).upper().startswith("H1") else 182,
                        "periodType": "INTERIM_H1" if str(period).upper().startswith("H1") else "FINAL",
                    }
                    ctx.update(context_by_period.get("CASE") or {})
                    ctx.update(context_by_period.get(period) or {})

                    numeric_dict: dict[str, Optional[float]] = {}
                    attrs_dict: dict[str, dict[str, Any]] = {}
                    prov_dict: dict[str, str] = {}

                    for fid, item in fields.items():
                        if item["value"] is not None:
                            numeric_dict[fid] = float(item["value"])
                            prov_dict[fid] = "MANUAL" if item.get("method") == "MANUAL" else "EXTRACTED"
                        if item.get("attributes"):
                            attrs_dict[fid] = dict(item["attributes"])

                    # Compute derived fields (11 baseline + any custom DERIVED fields from Pega)
                    enriched_vals, derived_prov, _ = compute_derived_fields(
                        numeric_dict,
                        prior_values=prior_vals,
                        context=ctx,
                        case_inputs=c_inputs,
                        parameters=self.ratio_calc.parameters,
                        attributes=attrs_dict,
                        custom_derived_fields=custom_derived_rows,
                    )
                    enriched_by_period[period] = enriched_vals
                    for k, v_p in derived_prov.items():
                        prov_dict.setdefault(k, v_p)

                    # Run Section 3 consistency checks (C-01..C-14)
                    validator = AccountingValidator(
                        tolerance_pct=float(
                            self.ratio_calc.parameters.get("check_tolerance_pct", 0.005)
                        )
                    )
                    chk_report = validator.run_all_checks(
                        enriched_vals,
                        prior_values=prior_vals,
                        case_inputs=c_inputs,
                        attributes=attrs_dict,
                        context=ctx,
                    )
                    field_to_failed_checks: dict[str, list[str]] = chk_report.get(
                        "field_to_failed_checks", {}
                    )

                    # Persist consistency checks to fin.validation_results
                    cur.execute(
                        "DELETE FROM fin.validation_results WHERE tenant_id = %s AND case_id = %s AND period = %s",
                        (tenant_id, case_id, period),
                    )
                    for chk in chk_report.get("checks", []):
                        cur.execute(
                            """
                            INSERT INTO fin.validation_results (
                                tenant_id, case_id, check_id, period, status,
                                expected, actual, residual, tolerance, affected_fields, details
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                            """,
                            (
                                tenant_id,
                                case_id,
                                chk["check_id"],
                                period,
                                chk["status"],
                                chk.get("expected"),
                                chk.get("actual"),
                                chk.get("residual"),
                                chk.get("tolerance"),
                                chk.get("affected_fields") or [],
                                json.dumps(
                                    {"check": chk.get("check"), "reason": chk.get("reason")}
                                ),
                            ),
                        )

                    # Upsert EXTRACTED fields into fin.case_financial_state
                    primary_doc_id = None
                    primary_doc_name = None
                    for fid, r in fields.items():
                        if primary_doc_name is None and r.get("file_name"):
                            primary_doc_id = r.get("document_id")
                            primary_doc_name = r.get("file_name")
                        val_f = float(r["value"]) if r["value"] is not None else None
                        f_checks = field_to_failed_checks.get(fid, [])
                        f_attrs = dict(r.get("attributes") or {})
                        if r.get("source_label") and "source_label" not in f_attrs:
                            f_attrs["source_label"] = r.get("source_label")
                        if fid == "ebitda" and "ebitda_source" not in f_attrs:
                            f_attrs["ebitda_source"] = str(
                                enriched_vals.get("ebitda_source", "REPORTED")
                            )
                        f_narrative = generate_field_narrative(
                            fid,
                            val_f,
                            period,
                            field_type="EXTRACTED",
                            unit=r.get("unit") or "EUR",
                            scale=str(r.get("scale") or 1),
                            source_document_name=r.get("file_name"),
                            source_page=r.get("source_page"),
                            raw_label=r.get("source_label"),
                            confidence=float(r["confidence"]) if r.get("confidence") is not None else None,
                            failed_checks=f_checks,
                            attributes=f_attrs,
                        )
                        cur.execute(
                            """
                            INSERT INTO fin.case_financial_state (
                                tenant_id, case_id, period, field_id, value, unit, scale, currency,
                                status, field_type, attributes, provenance, failed_checks, narrative,
                                source_document_id, source_document_name, source_page,
                                bbox, confidence, method, updated_at
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s, %s, %s,
                                'POPULATED', 'EXTRACTED', %s::jsonb, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s, NOW()
                            )
                            ON CONFLICT (tenant_id, case_id, period, field_id)
                            DO UPDATE SET
                                value = EXCLUDED.value,
                                status = 'POPULATED',
                                field_type = EXCLUDED.field_type,
                                attributes = EXCLUDED.attributes,
                                provenance = EXCLUDED.provenance,
                                failed_checks = EXCLUDED.failed_checks,
                                narrative = EXCLUDED.narrative,
                                source_document_id = EXCLUDED.source_document_id,
                                source_document_name = EXCLUDED.source_document_name,
                                source_page = EXCLUDED.source_page,
                                bbox = EXCLUDED.bbox,
                                confidence = EXCLUDED.confidence,
                                method = EXCLUDED.method,
                                updated_at = NOW();
                            """,
                            (
                                tenant_id,
                                case_id,
                                period,
                                fid,
                                val_f,
                                r.get("unit") or "EUR",
                                r.get("scale") or 1,
                                r.get("currency") or "EUR",
                                json.dumps(f_attrs),
                                prov_dict.get(fid, "EXTRACTED"),
                                f_checks,
                                f_narrative,
                                r.get("document_id"),
                                r.get("file_name"),
                                r.get("source_page"),
                                json.dumps(r["bboxes"]) if r.get("bboxes") else None,
                                r.get("confidence"),
                                r.get("method"),
                            ),
                        )

                    # Upsert DERIVED fields (baseline + custom Pega DERIVED fields + derived ebitda) into fin.case_financial_state
                    derived_to_store = list(DERIVED_FIELD_IDS)
                    for dr in custom_derived_rows:
                        if dr["field_id"] not in derived_to_store:
                            derived_to_store.append(dr["field_id"])
                    if "ebitda" not in fields and enriched_vals.get("ebitda") is not None:
                        derived_to_store.append("ebitda")

                    for dfid in derived_to_store:
                        d_val = enriched_vals.get(dfid)
                        if not isinstance(d_val, (int, float)):
                            d_val = None
                        d_status = "POPULATED" if d_val is not None else "MISSING"
                        d_checks = field_to_failed_checks.get(dfid, [])
                        d_attrs: dict[str, Any] = {}
                        if dfid == "ebitda":
                            d_attrs["ebitda_source"] = "DERIVED"
                        if dfid in derived_formulas_by_id:
                            d_attrs["formula"] = derived_formulas_by_id[dfid]
                        d_unit = derived_units_by_id.get(dfid, "EUR")
                        d_narrative = generate_field_narrative(
                            dfid,
                            d_val,
                            period,
                            field_type="DERIVED",
                            unit=d_unit,
                            source_document_name=primary_doc_name,
                            failed_checks=d_checks,
                            attributes=d_attrs,
                        )
                        cur.execute(
                            """
                            INSERT INTO fin.case_financial_state (
                                tenant_id, case_id, period, field_id, value, unit, scale, currency,
                                status, field_type, attributes, provenance, failed_checks, narrative,
                                source_document_id, source_document_name, method, updated_at
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s, 1, 'EUR',
                                %s, 'DERIVED', %s::jsonb, 'DERIVED', %s, %s,
                                %s, %s, 'COMPUTED', NOW()
                            )
                            ON CONFLICT (tenant_id, case_id, period, field_id)
                            DO UPDATE SET
                                value = EXCLUDED.value,
                                unit = EXCLUDED.unit,
                                status = EXCLUDED.status,
                                field_type = EXCLUDED.field_type,
                                attributes = EXCLUDED.attributes,
                                provenance = EXCLUDED.provenance,
                                failed_checks = EXCLUDED.failed_checks,
                                narrative = EXCLUDED.narrative,
                                source_document_id = EXCLUDED.source_document_id,
                                source_document_name = EXCLUDED.source_document_name,
                                method = EXCLUDED.method,
                                updated_at = NOW();
                            """,
                            (
                                tenant_id,
                                case_id,
                                period,
                                dfid,
                                d_val,
                                d_unit,
                                d_status,
                                json.dumps(d_attrs),
                                d_checks,
                                d_narrative,
                                primary_doc_id,
                                primary_doc_name,
                            ),
                        )

                    # Compute all 26 ratios for the period and persist with <100-word narratives
                    ratios_computed = self.ratio_calc.compute_all_ratios(
                        enriched_vals,
                        prior_values=prior_vals,
                        context=ctx,
                        case_inputs=c_inputs,
                        attributes=attrs_dict,
                        input_provenance=prov_dict,
                        check_results=chk_report,
                        period_id=period,
                        period_type=str(ctx.get("periodType", "FINAL")),
                    )

                    for rat in ratios_computed:
                        r_narrative = generate_ratio_narrative(rat)
                        cur.execute(
                            """
                            INSERT INTO fin.case_ratios (
                                tenant_id, case_id, period, ratio_id,
                                formula_id, registry_version, period_type,
                                value, unit, status, secondary_flags,
                                missing_inputs, computed_inputs, input_provenance,
                                failed_checks, policy_threshold, policy_gap,
                                period_basis, sub_metrics, narrative, updated_at
                            )
                            VALUES (
                                %s, %s, %s, %s,
                                %s, %s, %s,
                                %s, %s, %s, %s,
                                %s, %s::jsonb, %s::jsonb,
                                %s, %s::jsonb, %s,
                                %s, %s::jsonb, %s, NOW()
                            )
                            ON CONFLICT (tenant_id, case_id, period, ratio_id)
                            DO UPDATE SET
                                formula_id = EXCLUDED.formula_id,
                                registry_version = EXCLUDED.registry_version,
                                period_type = EXCLUDED.period_type,
                                value = EXCLUDED.value,
                                unit = EXCLUDED.unit,
                                status = EXCLUDED.status,
                                secondary_flags = EXCLUDED.secondary_flags,
                                missing_inputs = EXCLUDED.missing_inputs,
                                computed_inputs = EXCLUDED.computed_inputs,
                                input_provenance = EXCLUDED.input_provenance,
                                failed_checks = EXCLUDED.failed_checks,
                                policy_threshold = EXCLUDED.policy_threshold,
                                policy_gap = EXCLUDED.policy_gap,
                                period_basis = EXCLUDED.period_basis,
                                sub_metrics = EXCLUDED.sub_metrics,
                                narrative = EXCLUDED.narrative,
                                updated_at = NOW();
                            """,
                            (
                                tenant_id,
                                case_id,
                                period,
                                rat["ratio_id"],
                                rat.get("formula_id"),
                                rat.get("registry_version"),
                                rat.get("period_type"),
                                rat.get("value"),
                                rat.get("unit", "x"),
                                rat["status"],
                                rat.get("secondary_flags") or [],
                                rat.get("missing_inputs") or [],
                                json.dumps(rat.get("computed_inputs") or {}),
                                json.dumps(rat.get("input_provenance") or {}),
                                rat.get("failed_checks") or [],
                                json.dumps(rat["policy_threshold"])
                                if rat.get("policy_threshold") is not None
                                else None,
                                rat.get("policy_gap") or [],
                                rat.get("period_basis"),
                                json.dumps(rat["sub_metrics"])
                                if rat.get("sub_metrics") is not None
                                else None,
                                r_narrative,
                            ),
                        )

                conn.commit()
        logger.info("Case aggregation complete for '%s'.", case_id)
