"""
pipeline_service.py

Modal FastAPI service — Pipeline Orchestrator for the HyperCred ingestion pipeline.

Orchestrates all services in sequence for a single document:
  1. Document Summarizer   → parse PDF from Google Drive to S3
  2. S3-to-Postgres Parser → ingest Docling JSONs from S3 into PostgreSQL
  3. Figure Enrichment     → classify and VLM-describe PENDING figures
  4. Chunking              → build narrative + diagram chunks
  5. Embedding             → embed all PENDING chunks + build HNSW index

Endpoints:
  POST /ingest   Run full pipeline for a document
  GET  /health

Deployment:
  uv run modal deploy src/policifer/pipeline_service.py

CLI test:
  uv run modal run src/policifer/pipeline_service.py \
      --document-name "Policy_v1" \
      --folder-id "1h7pu8iDXjB6KdwVytb9JO9P1JnEa2WOL" \
      --version "1.0"
"""

import logging
import os
import time

import modal
import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")
log = logging.getLogger(__name__)

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "pydantic>=2.0.0",
        "fastapi[standard]>=0.110.0",
        "httpx>=0.27.0",
    )
)

app = modal.App("policifer-pipeline", image=image)

# Service base URLs (set after deploying each service)
SUMMARIZER_URL = "https://sandeep-111903--policifer-document-summarizer-fastapi-app.modal.run"
PARSER_URL = "https://sandeep-111903--policifer-parse-s3-fastapi-app.modal.run"
ENRICHMENT_URL = "https://sandeep-111903--policifer-figure-enrichment-fastapi-app.modal.run"
CHUNKING_URL = "https://sandeep-111903--policifer-chunking-embedding-fastapi-app.modal.run"


class IngestRequest(BaseModel):
    document_name: str = Field(..., description="Document name e.g. 'Policy_v1'")
    version: str = Field(..., description="Version label e.g. '1.0'")
    folder_id: str = Field(..., description="Google Drive folder ID")
    tenant_id: str = Field(default="default")
    batch_size: int = Field(default=5, description="Pages per Docling batch")


class StepResult(BaseModel):
    step: str
    status: str
    duration_s: float
    detail: dict = {}


class IngestResponse(BaseModel):
    status: str
    document_name: str
    version: str
    total_duration_s: float
    steps: list[StepResult]


@app.cls(
    secrets=[
        modal.Secret.from_name("postgres-secret"),
        modal.Secret.from_name("openai-secret"),
    ],
    timeout=7200,
)
class PipelineService:

    @modal.enter()
    def setup(self):
        log.info("PipelineService ready.")

    @modal.method()
    def ingest(self, req: IngestRequest) -> IngestResponse:
        """
        Run the full ingestion pipeline for a document.
        Calls each downstream service in sequence via HTTP.
        """
        steps: list[StepResult] = []
        pipeline_start = time.time()

        def _call(step_name: str, url: str, payload: dict) -> dict:
            t0 = time.time()
            log.info(f"Step: {step_name} -> POST {url}")
            try:
                with httpx.Client(timeout=3600, follow_redirects=True) as client:
                    resp = client.post(url, json=payload)
                    resp.raise_for_status()
                    result = resp.json()
            except Exception as e:
                result = {"error": str(e)}
                steps.append(StepResult(
                    step=step_name,
                    status="FAILED",
                    duration_s=round(time.time() - t0, 2),
                    detail=result,
                ))
                raise RuntimeError(f"{step_name} failed: {e}") from e

            steps.append(StepResult(
                step=step_name,
                status="SUCCESS",
                duration_s=round(time.time() - t0, 2),
                detail=result,
            ))
            log.info(f"  Done in {steps[-1].duration_s}s")
            return result

        try:
            # Step 1: Document Summarizer (PDF -> Docling JSON -> S3)
            _call(
                "summarize",
                f"{SUMMARIZER_URL}/summarize",
                {
                    "document_name": req.document_name,
                    "shared_folder_id": req.folder_id,
                    "version": req.version,
                    "batch_size": req.batch_size,
                    "tenant_id": req.tenant_id,
                },
            )

            # Step 2: S3 -> Postgres parser
            _call(
                "parse",
                f"{PARSER_URL}/parse",
                {
                    "document_name": req.document_name,
                    "version": req.version,
                    "tenant_id": req.tenant_id,
                },
            )

            # Step 3: Figure Enrichment
            _call(
                "enrich",
                f"{ENRICHMENT_URL}/enrich",
                {},
            )

            # Step 4: Chunking
            _call(
                "chunk",
                f"{CHUNKING_URL}/chunk",
                {
                    "document_name": req.document_name,
                    "version": req.version,
                },
            )

            # Step 5: Embedding + HNSW index
            _call(
                "embed",
                f"{CHUNKING_URL}/embed",
                {},
            )

        except RuntimeError:
            return IngestResponse(
                status="FAILED",
                document_name=req.document_name,
                version=req.version,
                total_duration_s=round(time.time() - pipeline_start, 2),
                steps=steps,
            )

        return IngestResponse(
            status="SUCCESS",
            document_name=req.document_name,
            version=req.version,
            total_duration_s=round(time.time() - pipeline_start, 2),
            steps=steps,
        )


# ── FastAPI ────────────────────────────────────────────────────────────────────

web_app = FastAPI(title="Policifer Pipeline API", version="1.0.0")


@web_app.get("/health")
def health():
    return {"status": "ok", "service": "pipeline"}


@web_app.post("/ingest", response_model=IngestResponse)
def ingest(req: IngestRequest):
    """Run the complete ingestion pipeline for a document."""
    try:
        svc = PipelineService()
        return svc.ingest.remote(req)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.function(
    secrets=[
        modal.Secret.from_name("postgres-secret"),
        modal.Secret.from_name("openai-secret"),
    ],
)
@modal.asgi_app()
def fastapi_app():
    return web_app


@app.local_entrypoint()
def main(
    document_name: str = "Policy_v1",
    folder_id: str = "1h7pu8iDXjB6KdwVytb9JO9P1JnEa2WOL",
    version: str = "1.0",
    tenant_id: str = "default",
    batch_size: int = 5,
):
    """
    CLI: run full pipeline for a document.
      uv run modal run src/policifer/pipeline_service.py \
          --document-name "Policy_v1" \
          --folder-id "1h7pu8iDXjB6KdwVytb9JO9P1JnEa2WOL" \
          --version "1.0"
    """
    req = IngestRequest(
        document_name=document_name,
        folder_id=folder_id,
        version=version,
        tenant_id=tenant_id,
        batch_size=batch_size,
    )
    svc = PipelineService()
    print(f"\nStarting full ingestion pipeline for '{document_name}' v{version} ...")
    result = svc.ingest.remote(req)
    print(f"\nPipeline {result.status} in {result.total_duration_s}s")
    for step in result.steps:
        icon = "OK" if step.status == "SUCCESS" else "FAIL"
        print(f"  [{icon}] {step.step:<12} {step.duration_s:6.1f}s")
        if step.status == "FAILED":
            print(f"         {step.detail}")
    print("\nDone.")
