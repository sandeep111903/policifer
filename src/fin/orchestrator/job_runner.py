"""
job_runner.py

Orchestrator for financial document ingestion.
Runs as a Modal service 'fin-orchestrator' or locally.
Executes the full pipeline step-by-step and records progress in fin.jobs.
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional
import modal
import psycopg
from psycopg.rows import dict_row

from src.fin.preprocess.detect import (
    DocumentDetector,
    build_case_documents_and_job_summaries,
)
from src.fin.preprocess.page_finder import StatementPageFinder
from src.fin.extraction.scale_period import ScalePeriodExtractor, normalize_period
from src.fin.mapping.preprocess import LabelPreprocessor
from src.fin.mapping.prematch import SynonymMatcher
from src.fin.mapping.schema import build_schema
from src.fin.mapping.validate import MappingValidator
from src.fin.mapping.assemble import ValueAssembler
from src.fin.validation.checks import AccountingValidator
from src.fin.ratios.case_aggregator import CaseAggregator
from src.fin.extraction.table_extractor import FinancialTableExtractor
from src.fin.narrative.indexer import NarrativeIndexer
from src.fin.narrative.section_tagger import SectionTagger
from src.fin.narrative.note_linker import NoteLinker
from src.fin.narrative.briefs import BriefGenerator
from src.fin.narrative.facts import FactExtractor
from src.fin.embedding.gateway import EmbeddingGateway
from src.fin.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "psycopg[binary]>=3.1.0",
        "boto3>=1.34.0",
        "pypdf>=5.0.0",
        "openpyxl>=3.1.0",
        "google-api-python-client>=2.100.0",
        "google-auth>=2.20.0",
        "pyyaml>=6.0.0",
        "jsonschema>=4.20.0",
        "httpx>=0.27.0",
        "openai>=1.20.0",
        "python-dotenv>=1.0.0",
        "pydantic>=2.0.0",
    )
    .add_local_python_source("src")
    .add_local_dir("config", remote_path="/root/config")
    .add_local_dir("prompts", remote_path="/root/prompts")
)

app = modal.App("fin-orchestrator", image=image)

class FinancialPipelineOrchestrator:
    def __init__(self, db_url: str = None):
        self._init_services(db_url)

    def _init_services(self, db_url: str = None):
        self.db_url = db_url or os.environ.get("DATABASE_URL", "")
        self.detector = DocumentDetector()
        self.page_finder = StatementPageFinder()
        self.scale_extractor = ScalePeriodExtractor()
        self.label_prep = LabelPreprocessor()
        self.aggregator = CaseAggregator(db_url=self.db_url)
        self.embedder = EmbeddingGateway()
        self.brief_gen = BriefGenerator()
        self.fact_extractor = FactExtractor()

    def _update_job(self, job_id: str, step: str, progress: int, status: str = "EXTRACTING", error: str = None, step_detail: dict = None, tenant_id: str = "default", case_id: str = "default"):
        with psycopg.connect(self.db_url) as conn:
            with conn.cursor() as cur:
                log_item = {"step": step, "status": "FAILED" if error else "SUCCESS", "timestamp": time.time(), "detail": step_detail or {}}
                cur.execute(
                    """
                    INSERT INTO fin.jobs (id, tenant_id, case_id, current_step, progress_pct, status, error, step_log, created_at, updated_at)
                    VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW(), NOW())
                    ON CONFLICT (id) DO UPDATE
                    SET current_step = EXCLUDED.current_step,
                        progress_pct = EXCLUDED.progress_pct,
                        status = EXCLUDED.status,
                        error = COALESCE(EXCLUDED.error, fin.jobs.error),
                        step_log = COALESCE(fin.jobs.step_log, '[]'::jsonb) || %s::jsonb,
                        updated_at = NOW();
                    """,
                    (job_id, tenant_id, case_id, step, progress, status, error, json.dumps([log_item]), json.dumps([log_item])),
                )
                conn.commit()

    def run_job(self, job_id: str, job_spec: dict) -> dict:
        """
        Executes the full pipeline for a job:
        1. Download from S3 (policifer-rag-processing-dev/tenants/<tenant_id>/documents/fin_docs/<file_name>) & detect metadata
        2. Classify document & find statement pages
        3. Extract layout / tables
        4. Map table labels to canonical fields
        5. Validate accounting & aggregate case state (fill in the blanks + dynamic ratios)
        6. Chunker narrative, link notes, extract qualitative facts & section briefs, embed with Jina v3
        7. Webhook notification
        """
        tenant_id = job_spec.get("tenant_id", "default")
        case_id = job_spec["case_id"]
        file_name = job_spec["file_name"]
        s3_bucket = job_spec.get("s3_bucket") or os.environ.get("S3_PROCESSING_BUCKET", "policifer-rag-processing-dev")
        s3_key = job_spec.get("s3_key")
        drive_file_id = job_spec.get("drive_file_id")
        webhook_url = job_spec.get("webhook_url")

        local_dir = Path("data/fin/raw") / tenant_id / case_id
        local_dir.mkdir(parents=True, exist_ok=True)
        local_pdf = local_dir / file_name

        # Check if already running or completed to prevent duplicate concurrent workers
        try:
            with psycopg.connect(self.db_url) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT status FROM fin.jobs WHERE id = %s", (job_id,))
                    job_row = cur.fetchone()
                    if job_row and job_row[0] in ("EXTRACTING", "MAPPING", "VALIDATING", "NARRATIVE", "COMPLETED"):
                        logger.info(f"Job {job_id} already has active status '{job_row[0]}'. Skipping duplicate execution.")
                        return {"status": "SUCCESS", "job_id": job_id}
        except Exception as check_e:
            logger.warning(f"Status check exception: {check_e}")

        try:
            # ------------------------------------------------------------------
            # Step 1: Download & Detect
            # ------------------------------------------------------------------
            self._update_job(job_id, "download_and_detect", 10, status="PREPROCESSING")
            s3_uri = None
            if drive_file_id and not s3_key:
                # Legacy Google Drive fallback if drive_file_id explicitly specified
                if not local_pdf.exists() or local_pdf.stat().st_size == 0:
                    self.detector.download_from_drive(drive_file_id, local_pdf)
            else:
                # Primary S3 download: policifer-rag-processing-dev/tenants/<tenant_id>/documents/fin_docs/<file_name>
                local_pdf, s3_uri = self.detector.download_from_s3(
                    local_path=local_pdf,
                    tenant_id=tenant_id,
                    case_id=case_id,
                    bucket=s3_bucket,
                    s3_key=s3_key,
                )

            pdf_meta = self.detector.analyze_pdf(local_pdf)
            s3_uris_json = json.dumps({"raw_pdf": s3_uri} if s3_uri else {})

            # Insert into fin.documents
            doc_id = None
            doc_class_val = pdf_meta.get("doc_class", "ANNUAL_REPORT")
            if doc_class_val not in (
                "ANNUAL_REPORT",
                "LE",
                "MGMT_ACCOUNTS",
                "TAX_RETURN",
                "TRADING_UPDATE",
                "PROJECTION",
                "BUSINESS_PLAN",
                "TRANSACTION_DATA",
                "OTHER",
            ):
                doc_class_val = "OTHER"

            with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO fin.documents (
                            tenant_id, case_id, file_name, drive_file_id, sha256,
                            page_count, has_text_layer, language, doc_class, s3_uris
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                        ON CONFLICT (tenant_id, case_id, sha256)
                        DO UPDATE SET
                            file_name = EXCLUDED.file_name,
                            page_count = EXCLUDED.page_count,
                            doc_class = EXCLUDED.doc_class,
                            s3_uris = EXCLUDED.s3_uris,
                            updated_at = NOW()
                        RETURNING id::text
                        """,
                        (
                            tenant_id,
                            case_id,
                            file_name,
                            drive_file_id,
                            pdf_meta["sha256"],
                            pdf_meta["page_count"],
                            pdf_meta["has_text_layer"],
                            pdf_meta["language"],
                            doc_class_val,
                            s3_uris_json,
                        ),
                    )
                    doc_id = cur.fetchone()["id"]
                    cur.execute("UPDATE fin.jobs SET document_id = %s WHERE id = %s", (doc_id, job_id))
                    # G4: Record draft/concept assuranceType context hint when detected
                    if pdf_meta.get("assurance_type_hint"):
                        target_period = normalize_period(job_spec.get("period", "2025"))
                        cur.execute(
                            """
                            INSERT INTO fin.case_inputs (tenant_id, case_id, period, inputs, context_overrides, updated_at)
                            VALUES (%s, %s, %s, '{}'::jsonb, %s::jsonb, NOW())
                            ON CONFLICT (tenant_id, case_id, period)
                            DO UPDATE SET context_overrides = COALESCE(fin.case_inputs.context_overrides, '{}'::jsonb) || EXCLUDED.context_overrides,
                                          updated_at = NOW()
                            """,
                            (
                                tenant_id,
                                case_id,
                                target_period,
                                json.dumps({"assuranceType": pdf_meta["assurance_type_hint"]}),
                            ),
                        )
                    conn.commit()

            # ------------------------------------------------------------------
            # Step 2: Classify Pages & Find Statements
            # ------------------------------------------------------------------
            self._update_job(job_id, "find_statement_pages", 25, status="EXTRACTING")
            pages_dict = self.page_finder.find_statement_pages(local_pdf, language=pdf_meta["language"])

            with psycopg.connect(self.db_url) as conn:
                with conn.cursor() as cur:
                    for pno, pdata in pages_dict.items():
                        cur.execute(
                            """
                            INSERT INTO fin.pages (document_id, page_no, page_type, confidence)
                            VALUES (%s, %s, %s, %s)
                            ON CONFLICT (document_id, page_no)
                            DO UPDATE SET page_type = EXCLUDED.page_type;
                            """,
                            (doc_id, pno, pdata["page_type"], pdata["confidence"]),
                        )
                    conn.commit()

            # ------------------------------------------------------------------
            # Step 3 & 4: Extraction & Label Mapping
            # ------------------------------------------------------------------
            self._update_job(job_id, "mapping_and_assembly", 60, status="MAPPING")
            country = "nl"
            gaap = "dutchgaap" if pdf_meta["language"] == "nl" else "ifrs"
            table_extractor = FinancialTableExtractor(
                db_url=self.db_url,
                country=country,
                gaap=gaap,
                use_lite_llm=True,
                tenant_id=tenant_id,
                document_category=pdf_meta.get("document_category"),
            )
            extracted_vals = table_extractor.extract_from_document(
                document_id=doc_id,
                pdf_path=local_pdf,
                statement_pages=pages_dict,
                language=pdf_meta["language"],
                case_id=case_id,
            )
            logger.info(f"Extracted {len(extracted_vals)} field values from tables.")

            # ------------------------------------------------------------------
            # Step 5: Validation & Case Aggregation (Fill in the blanks!)
            # ------------------------------------------------------------------
            self._update_job(job_id, "validation_and_aggregation", 80, status="VALIDATING")
            self.aggregator.aggregate_case(tenant_id, case_id)

            # ------------------------------------------------------------------
            # Step 6: Narrative Indexing & Qualitative Facts
            # ------------------------------------------------------------------
            self._update_job(job_id, "narrative_indexing", 95, status="NARRATIVE")
            try:
                narrative_indexer = NarrativeIndexer(
                    db_url=self.db_url,
                    language=pdf_meta["language"],
                )
                narrative_indexer.index_document(
                    tenant_id=tenant_id,
                    case_id=case_id,
                    document_id=doc_id,
                    pdf_path=local_pdf,
                    fiscal_year=normalize_period(job_spec.get("period", "2024")),
                    statement_pages=pages_dict,
                )
            except Exception as ne:
                logger.warning(f"Narrative indexing encountered error (non-fatal): {ne}")

            # ------------------------------------------------------------------
            # Step 7: Completed (Compute & persist document/job summary in result)
            # ------------------------------------------------------------------
            job_result = None
            try:
                with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
                    summaries = build_case_documents_and_job_summaries(
                        conn, tenant_id, case_id, target_document_id=str(doc_id)
                    )
                    job_result = summaries.get(str(doc_id))
                    if job_result:
                        with conn.cursor() as cur:
                            cur.execute(
                                "UPDATE fin.jobs SET result = %s::jsonb WHERE id = %s",
                                (json.dumps(job_result), job_id),
                            )
                            conn.commit()
            except Exception as res_e:
                logger.warning(f"Could not persist job result summary for {job_id}: {res_e}")

            self._update_job(
                job_id, "completed", 100, status="COMPLETED", step_detail=job_result or {}
            )

            # Fire webhook if requested
            if webhook_url:
                try:
                    import httpx
                    httpx.post(
                        webhook_url,
                        json={
                            "event": "job.completed",
                            "job_id": job_id,
                            "case_id": case_id,
                            "document_id": doc_id,
                            "result": job_result,
                        },
                        timeout=10,
                    )
                except Exception as we:
                    logger.warning(f"Webhook delivery failed: {we}")

            return {"status": "SUCCESS", "job_id": job_id, "document_id": doc_id, "result": job_result}

        except Exception as e:
            logger.error(f"Job {job_id} failed: {e}", exc_info=True)
            self._update_job(job_id, "failed", 0, status="FAILED", error=str(e))
            return {"status": "FAILED", "job_id": job_id, "error": str(e)}


@app.cls(
    timeout=3600,
    secrets=[
        modal.Secret.from_name("postgres-secret"),
        modal.Secret.from_name("openai-secret"),
        modal.Secret.from_name("aws-s3-credentials"),
        modal.Secret.from_name("google-drive-sa"),
    ],
)
class JobRunnerService:
    @modal.enter()
    def setup(self):
        self.orchestrator = FinancialPipelineOrchestrator()

    @modal.method()
    def run_job(self, job_id: str, job_spec: dict) -> dict:
        return self.orchestrator.run_job(job_id, job_spec)


