"""
figure_enrichment_service.py

Modal FastAPI service — Step 5 of the HyperCred ingestion pipeline.

Responsibilities:
1. Fetch figures with description_status = 'PENDING' from PostgreSQL.
2. Classify each figure with a lightweight multimodal LLM (LiteLLM — configurable model).
   - Logos, icons, decorative elements → description_status = 'SKIPPED'.
3. Enrich qualifying figures using Docling's built-in VLM pipeline (HuggingFace, GPU).
   - Returns strict JSON: {figure_type, title, summary, visible_text[], nodes[], edges[], uncertainties[], confidence}
4. Write annotation to figure_annotations (with dedicated summary column).
5. Update figures.description_status → 'ENRICHED' | 'SKIPPED' | 'FAILED'.

Endpoints:
  POST /enrich          Trigger enrichment run (processes all PENDING figures)
  GET  /enrich/status   Count of figures per description_status
  GET  /health          Health check

Deployment:
  modal deploy src/policifer/figure_enrichment_service.py

CLI test:
  uv run modal run src/policifer/figure_enrichment_service.py \\
      --database-url "postgresql://rag_app:local_dev_only@host.docker.internal:5432/ragdb"

Model choices:
  Classification: lightweight multimodal model via LiteLLM
    Default: openai/gpt-4o-mini (API-based, fast, cheap, can be swapped via env var)
    Configure: CLASSIFICATION_MODEL env var
  Enrichment VLM: docling[vlm] with HuggingFace granite-vision model (GPU, no external API cost)
    Model pulled from HuggingFace Hub via HF_TOKEN Modal secret
"""

import base64
import hashlib
import io
import json
import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import modal
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

# Import prompts from the separate module (mounted into Modal container via local file mount)
from prompts.figure_prompts import (
    ALL_CATEGORIES,
    CLASSIFICATION_PROMPT_VERSION,
    CLASSIFICATION_SYSTEM_PROMPT,
    CLASSIFICATION_USER_PROMPT,
    ENRICHABLE_CATEGORIES,
    ENRICHMENT_PROMPT_VERSION,
    ENRICHMENT_SYSTEM_PROMPT,
    ENRICHMENT_USER_PROMPT_TEMPLATE,
    SKIPPABLE_CATEGORIES,
)

log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")

# ── Pydantic Models ────────────────────────────────────────────────────────────


class FigureRecord(BaseModel):
    id: str
    document_id: str
    docling_ref: str
    page_number: int | None = None
    image_base64: str | None = None
    image_s3_uri: str | None = None
    mime_type: str = "image/png"
    caption: str | None = None
    document_name: str | None = None
    version: str | None = None
    section_path: list[str] = Field(default_factory=list)
    section_type: str | None = None


class ClassificationResult(BaseModel):
    figure_id: str
    category: str
    is_enrichable: bool
    model_name: str


class VLMAnnotation(BaseModel):
    figure_type: str = "UNKNOWN"
    title: str | None = None
    summary: str = ""
    visible_text: list[str] = Field(default_factory=list)
    nodes: list[dict] = Field(default_factory=list)
    edges: list[dict] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    confidence: float = 0.5


class EnrichmentResult(BaseModel):
    figure_id: str
    status: str          # ENRICHED | SKIPPED | FAILED
    category: str | None = None
    confidence: float | None = None
    error: str | None = None


class EnrichmentResponse(BaseModel):
    processed: int
    enriched: int
    skipped: int
    failed: int
    results: list[EnrichmentResult]


class StatusResponse(BaseModel):
    PENDING: int = 0
    ENRICHED: int = 0
    SKIPPED: int = 0
    FAILED: int = 0


# ── Modal App & Container Image ────────────────────────────────────────────────

app = modal.App("policifer-figure-enrichment")

# GPU container: Docling VLM for enrichment (same base image as document summarizer)
enrichment_image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("libgl1", "libglib2.0-0")
    .pip_install(
        "docling[vlm]",
        "torch",
        "torchvision",
        "litellm>=1.55.0",
        "psycopg[binary]>=3.1.0",
        "boto3>=1.34.0",
        "pydantic>=2.0.0",
        "fastapi[standard]>=0.110.0",
        "python-dotenv>=1.0.0",
        "tenacity>=8.2.0",
        "pillow>=10.0.0",
    )
    .add_local_dir(Path(__file__).parent / "prompts", remote_path="/root/prompts")
)

# Separate lightweight image for the FastAPI web layer (no GPU libs)
api_image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "psycopg[binary]>=3.1.0",
        "boto3>=1.34.0",
        "pydantic>=2.0.0",
        "fastapi[standard]>=0.110.0",
        "litellm>=1.55.0",
        "tenacity>=8.2.0",
    )
)

web_app = FastAPI(
    title="Policifer Figure Enrichment Service",
    description="Step 5 — Classify and VLM-describe PENDING figures from the PostgreSQL database.",
    version="1.0.0",
)

# Prompts are imported locally and Modal will auto-mount them


# ── Database helpers ───────────────────────────────────────────────────────────


def _get_conn(database_url: str):
    import psycopg
    return psycopg.connect(database_url, autocommit=False)


def fetch_pending_figures(conn, limit: int = 50) -> list[FigureRecord]:
    """Fetch PENDING figures joined to their document and section context."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT
                f.id::text,
                f.document_id::text,
                f.docling_ref,
                f.page_number,
                f.image_base64,
                f.image_s3_uri,
                f.mime_type,
                f.caption,
                d.document_name,
                d.version,
                COALESCE(s.path, '{}')  AS section_path,
                s.section_type
            FROM figures f
            JOIN documents d ON d.id = f.document_id
            LEFT JOIN sections s ON s.id = f.section_id
            WHERE f.description_status = 'PENDING'
            ORDER BY f.created_at
            LIMIT %s
        """, (limit,))
        rows = cur.fetchall()
        cols = [desc[0] for desc in cur.description]
        return [FigureRecord(**dict(zip(cols, row))) for row in rows]


def update_figure_status(conn, figure_id: str, status: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE figures SET description_status = %s WHERE id = %s",
            (status, figure_id),
        )


def insert_annotation(
    conn,
    figure_id: str,
    annotation: VLMAnnotation,
    category: str,
    vlm_model: str,
    classification_model: str,
    source_hash: str,
) -> None:
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO figure_annotations (
                figure_id, annotation_type, model_name, prompt_version,
                source_hash, annotation, summary,
                figure_category, classification_model, confidence
            ) VALUES (
                %s, 'VLM_DIAGRAM_JSON', %s, %s,
                %s, %s, %s,
                %s, %s, %s
            )
            ON CONFLICT DO NOTHING
        """, (
            figure_id,
            vlm_model,
            ENRICHMENT_PROMPT_VERSION,
            source_hash,
            json.dumps(annotation.model_dump()),
            annotation.summary,
            category,
            classification_model,
            annotation.confidence,
        ))


def get_status_counts(conn) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute("SELECT description_status, COUNT(*) FROM figures GROUP BY description_status")
        return {row[0]: row[1] for row in cur.fetchall()}


# ── Image helpers ──────────────────────────────────────────────────────────────


def _get_image_bytes(fig: FigureRecord, s3_client) -> bytes | None:
    """Return raw image bytes from base64 DB field or S3."""
    if fig.image_base64:
        try:
            return base64.b64decode(fig.image_base64)
        except Exception as exc:
            log.warning("base64 decode failed for %s: %s", fig.id, exc)

    if fig.image_s3_uri and s3_client:
        try:
            without_prefix = fig.image_s3_uri[len("s3://"):]
            bucket, key = without_prefix.split("/", 1)
            resp = s3_client.get_object(Bucket=bucket, Key=key)
            return resp["Body"].read()
        except Exception as exc:
            log.warning("S3 fetch failed for %s: %s", fig.id, exc)

    return None


def _image_to_data_uri(image_bytes: bytes, mime_type: str = "image/png") -> str:
    b64 = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime_type};base64,{b64}"


def _image_hash(image_bytes: bytes) -> str:
    return hashlib.sha256(image_bytes).hexdigest()


# ── Classification step (lightweight API-based model) ──────────────────────────


def classify_figure(
    fig: FigureRecord,
    image_data_uri: str,
    classification_model: str,
) -> ClassificationResult:
    """
    Uses a lightweight multimodal model via LiteLLM to classify the figure.
    Default: openai/gpt-4o-mini (fast, cheap, supports vision).
    Can be swapped to any LiteLLM-supported model via the CLASSIFICATION_MODEL env var.
    """
    from litellm import completion
    from tenacity import retry, stop_after_attempt, wait_exponential

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=8))
    def _call() -> str:
        response = completion(
            model=classification_model,
            messages=[
                {"role": "system", "content": CLASSIFICATION_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": image_data_uri, "detail": "low"},
                        },
                        {"type": "text", "text": CLASSIFICATION_USER_PROMPT},
                    ],
                },
            ],
            max_tokens=20,
        )
        return response.choices[0].message.content.strip()

    raw = _call().strip().upper().rstrip(".")
    category = raw.split()[0] if raw else "DECORATIVE"
    if category not in ALL_CATEGORIES:
        log.warning("Unknown category '%s' for figure %s — defaulting to DECORATIVE", category, fig.id)
        category = "DECORATIVE"

    return ClassificationResult(
        figure_id=fig.id,
        category=category,
        is_enrichable=category in ENRICHABLE_CATEGORIES,
        model_name=classification_model,
    )


# ── Enrichment step (Docling VLM on GPU) ──────────────────────────────────────


def enrich_figure_with_docling_vlm(
    fig: FigureRecord,
    image_bytes: bytes,
    vlm_model_id: str,
) -> VLMAnnotation:
    """
    Use Docling's built-in VLM pipeline (SmolVLM / granite-vision) to describe
    the figure.

    Docling's PictureDescriptionVlmOptions runs the HF model locally on GPU and
    produces a plain-English description. We then post-process it into our
    required structured JSON using a second lightweight text call.
    """
    import tempfile
    from PIL import Image as PILImage

    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        PdfPipelineOptions,
        PictureDescriptionVlmOptions,
        AcceleratorOptions,
        AcceleratorDevice,
    )
    from docling.document_converter import DocumentConverter, PdfFormatOption

    # ── Build a minimal single-page PDF from the PNG for Docling ──
    # Docling operates on documents; we wrap the image in a 1-page PDF.
    img = PILImage.open(io.BytesIO(image_bytes)).convert("RGB")
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_pdf:
        img.save(tmp_pdf.name, "PDF", resolution=144)
        tmp_pdf_path = tmp_pdf.name

    # ── Configure Docling VLM pipeline ──
    vlm_options = PictureDescriptionVlmOptions(
        repo_id=vlm_model_id,
        prompt=ENRICHMENT_USER_PROMPT_TEMPLATE.format(
            document_name=fig.document_name or "Policy Document",
            version=fig.version or "?",
            section_path=" > ".join(fig.section_path) if fig.section_path else "Unknown",
            section_type=fig.section_type or "GENERIC",
            page_number=fig.page_number or "?",
            caption=fig.caption or "None",
        ),
    )

    pipeline_opts = PdfPipelineOptions()
    pipeline_opts.accelerator_options = AcceleratorOptions(
        device=AcceleratorDevice.CUDA, num_threads=4
    )
    pipeline_opts.do_picture_description = True
    pipeline_opts.picture_description_options = vlm_options
    pipeline_opts.generate_picture_images = False   # Already have the image
    pipeline_opts.do_ocr = False                    # Not needed for single figure
    pipeline_opts.do_table_structure = False

    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_opts)}
    )

    result = converter.convert(tmp_pdf_path)
    Path(tmp_pdf_path).unlink(missing_ok=True)

    # ── Extract VLM description from Docling output ──
    # Docling stores picture descriptions in pictures[].annotations
    vlm_description = ""
    for pic in result.document.pictures:
        for ann in pic.annotations:
            if hasattr(ann, "text") and ann.text:
                vlm_description = ann.text
                break
        if vlm_description:
            break

    if not vlm_description:
        # Fallback: use the document text body
        vlm_description = result.document.export_to_markdown()[:1000]

    # ── Structure the VLM description into our JSON schema ──
    # Use a lightweight text-only call to convert prose → structured JSON
    structured = _structure_vlm_description(vlm_description, fig)
    return structured


def _structure_vlm_description(description: str, fig: FigureRecord) -> VLMAnnotation:
    """
    Convert a free-text VLM description into the structured VLMAnnotation schema
    using a lightweight text-only LLM call (no image needed here).
    """
    from litellm import completion
    from tenacity import retry, stop_after_attempt, wait_exponential

    structuring_prompt = f"""
You are a JSON formatter. Convert the following figure description into a strict JSON object.

Figure description:
\"\"\"{description}\"\"\"

Context:
- Document: {fig.document_name or 'Policy Document'}
- Section: {' > '.join(fig.section_path) if fig.section_path else 'Unknown'}
- Page: {fig.page_number or '?'}
- Caption: {fig.caption or 'None'}

Return ONLY valid JSON (no markdown, no prose) matching this schema:
{{
  "figure_type": "<FLOWCHART|DECISION_TREE|PROCESS_DIAGRAM|ORG_CHART|DATA_CHART|TABLE_IMAGE|AUTHORITY_MATRIX|ARCHITECTURE_DIAGRAM|TIMELINE|INFOGRAPHIC|UNKNOWN>",
  "title": "<visible title or null>",
  "summary": "<2-4 sentence plain English description of what this figure shows and its policy implication>",
  "visible_text": ["<every distinct text label visible>"],
  "nodes": [{{"id": "n1", "label": "<text>", "type": "<START|END|DECISION|PROCESS|DATA|ANNOTATION>"}}],
  "edges": [{{"from": "n1", "to": "n2", "label": "<label or null>"}}],
  "uncertainties": ["<anything unclear>"],
  "confidence": <float 0.0-1.0>
}}
"""

    structuring_model = os.environ.get("CLASSIFICATION_MODEL", "openai/gpt-4o-mini")

    @retry(stop=stop_after_attempt(2), wait=wait_exponential(min=1, max=5))
    def _call():
        response = completion(
            model=structuring_model,
            messages=[{"role": "user", "content": structuring_prompt}],
            max_tokens=1200,
        )
        return response.choices[0].message.content.strip()

    raw = _call()
    cleaned = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.MULTILINE)
    cleaned = re.sub(r"\s*```$", "", cleaned, flags=re.MULTILINE).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group())
            except json.JSONDecodeError:
                parsed = {}
        else:
            parsed = {}

    return VLMAnnotation(
        figure_type=parsed.get("figure_type", "UNKNOWN"),
        title=parsed.get("title"),
        summary=parsed.get("summary", description[:500]),
        visible_text=parsed.get("visible_text", []),
        nodes=parsed.get("nodes", []),
        edges=parsed.get("edges", []),
        uncertainties=parsed.get("uncertainties", []),
        confidence=float(parsed.get("confidence", 0.5)),
    )


# ── Modal Service Class ────────────────────────────────────────────────────────


@app.cls(
    image=enrichment_image,
    gpu="T4",           # Required for Docling VLM (HuggingFace model on CUDA)
    cpu=2,
    memory=8192,
    timeout=3600,
    secrets=[
        modal.Secret.from_name("aws-s3-credentials"),
        modal.Secret.from_name("huggingface-secret"),   # HF_TOKEN for model download
        modal.Secret.from_name("openai-secret"),         # OPENAI_API_KEY for classification
        modal.Secret.from_name("postgres-secret"),       # DATABASE_URL for cloud Postgres
    ],
)
class FigureEnrichmentService:

    @modal.enter()
    def setup(self):
        import boto3
        import torch

        print("CUDA available:", torch.cuda.is_available())

        self.database_url = os.environ.get(
            "DATABASE_URL",
            "postgresql://rag_app:local_dev_only@host.docker.internal:5432/ragdb",
        )

        self.s3_client = boto3.client(
            "s3",
            region_name=os.environ.get("AWS_DEFAULT_REGION", "eu-north-1"),
            aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        )

        # Classification: lightweight API-based model (requires OPENAI_API_KEY or similar)
        # Swap via env var: e.g. "gemini/gemini-2.0-flash-lite", "anthropic/claude-haiku-3-5"
        self.classification_model = os.environ.get(
            "CLASSIFICATION_MODEL", "openai/gpt-4o-mini"
        )

        # Enrichment VLM: HuggingFace model run locally on GPU via Docling
        # SmolVLM-Instruct is the default and fully supported by Docling VLM
        self.vlm_model_id = os.environ.get(
            "VLM_MODEL_ID",
            "HuggingFaceTB/SmolVLM-Instruct",  # HF model ID
        )

        log.info(
            "Ready. classification_model=%s  vlm_model_id=%s",
            self.classification_model,
            self.vlm_model_id,
        )

    @modal.method()
    def run_enrichment(self, limit: int = 50) -> EnrichmentResponse:
        results: list[EnrichmentResult] = []
        enriched = skipped = failed = 0

        with _get_conn(self.database_url) as conn:
            figures = fetch_pending_figures(conn, limit=limit)
            log.info("Fetched %d PENDING figure(s).", len(figures))

            for fig in figures:
                log.info(
                    "Figure %s | page=%s | doc=%s",
                    fig.id[:8], fig.page_number, fig.document_name
                )
                try:
                    # Get image bytes
                    image_bytes = _get_image_bytes(fig, self.s3_client)
                    if not image_bytes:
                        raise ValueError("No image data (no base64, no S3 URI)")

                    data_uri = _image_to_data_uri(image_bytes, fig.mime_type)
                    source_hash = _image_hash(image_bytes)

                    # Step 1: Classify (cheap API call)
                    log.info("  Classifying with %s ...", self.classification_model)
                    clf = classify_figure(fig, data_uri, self.classification_model)
                    log.info("  category=%s enrichable=%s", clf.category, clf.is_enrichable)

                    if not clf.is_enrichable:
                        update_figure_status(conn, fig.id, "SKIPPED")
                        conn.commit()
                        skipped += 1
                        results.append(EnrichmentResult(
                            figure_id=fig.id, status="SKIPPED", category=clf.category
                        ))
                        continue

                    # Step 2: Enrich with Docling VLM (GPU)
                    log.info("  Enriching with Docling VLM (%s) ...", self.vlm_model_id)
                    annotation = enrich_figure_with_docling_vlm(
                        fig, image_bytes, self.vlm_model_id
                    )
                    log.info(
                        "  figure_type=%s confidence=%.2f | summary=%s",
                        annotation.figure_type, annotation.confidence,
                        annotation.summary[:80]
                    )

                    # Step 3: Persist
                    insert_annotation(
                        conn,
                        figure_id=fig.id,
                        annotation=annotation,
                        category=clf.category,
                        vlm_model=self.vlm_model_id,
                        classification_model=clf.model_name,
                        source_hash=source_hash,
                    )
                    update_figure_status(conn, fig.id, "ENRICHED")
                    conn.commit()

                    enriched += 1
                    results.append(EnrichmentResult(
                        figure_id=fig.id,
                        status="ENRICHED",
                        category=clf.category,
                        confidence=annotation.confidence,
                    ))

                except Exception as exc:
                    conn.rollback()
                    log.error("Failed for figure %s: %s", fig.id, exc, exc_info=True)
                    update_figure_status(conn, fig.id, "FAILED")
                    conn.commit()
                    failed += 1
                    results.append(EnrichmentResult(
                        figure_id=fig.id, status="FAILED", error=str(exc)
                    ))

        return EnrichmentResponse(
            processed=len(results),
            enriched=enriched,
            skipped=skipped,
            failed=failed,
            results=results,
        )

    @modal.method()
    def get_status(self) -> StatusResponse:
        with _get_conn(self.database_url) as conn:
            counts = get_status_counts(conn)
        return StatusResponse(**counts)


# ── FastAPI Endpoints ──────────────────────────────────────────────────────────


@web_app.get("/health")
async def health():
    return {"status": "ok", "service": "policifer-figure-enrichment"}


@web_app.post("/enrich", response_model=EnrichmentResponse)
async def enrich(limit: int = 50):
    """
    Trigger enrichment for up to `limit` PENDING figures.
    Runs cheap classification first, then Docling VLM on qualifying figures.
    """
    try:
        service = FigureEnrichmentService()
        return service.run_enrichment.remote(limit)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@web_app.get("/enrich/status", response_model=StatusResponse)
async def get_enrichment_status():
    """Return count of figures in each description_status."""
    try:
        service = FigureEnrichmentService()
        return service.get_status.remote()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.function(
    image=enrichment_image,
    secrets=[
        modal.Secret.from_name("aws-s3-credentials"),
        modal.Secret.from_name("huggingface-secret"),
        modal.Secret.from_name("openai-secret"),
        modal.Secret.from_name("postgres-secret"),
    ],
)
@modal.asgi_app()
def fastapi_app():
    return web_app


# ── Local Entrypoint ───────────────────────────────────────────────────────────


@app.local_entrypoint()
def main(
    limit: int = 10,
    database_url: str = "",
):
    """
    CLI entrypoint:
      uv run modal run src/policifer/figure_enrichment_service.py \\
          --limit 10 \\
          --database-url "postgresql://rag_app:local_dev_only@host.docker.internal:5432/ragdb"
    """
    if database_url:
        os.environ["DATABASE_URL"] = database_url

    service = FigureEnrichmentService()
    print(f"Running enrichment for up to {limit} PENDING figure(s) ...")
    result: EnrichmentResponse = service.run_enrichment.remote(limit)

    print(f"\n── Results ─────────────────────────────────────")
    print(f"  Processed : {result.processed}")
    print(f"  Enriched  : {result.enriched}")
    print(f"  Skipped   : {result.skipped}")
    print(f"  Failed    : {result.failed}")
    for r in result.results:
        icon = {"ENRICHED": "OK", "SKIPPED": "--", "FAILED": "!!"}.get(r.status, "??")
        parts = [f"[{icon}]", r.figure_id[:8] + "...", r.status]
        if r.category:
            parts.append(f"category={r.category}")
        if r.confidence is not None:
            parts.append(f"conf={r.confidence:.2f}")
        if r.error:
            parts.append(f"err={r.error[:60]}")
        print("  " + "  ".join(parts))
    print("Done.")
