"""
document_summarizer_service.py

Modal-deployed FastAPI service that:
1. Accepts a summarize request via POST /summarize
2. Downloads a policy PDF from Google Drive (service account auth)
3. Parses it in page-batches with Docling on a T4 GPU
4. Uploads each batch JSON to AWS S3
5. Provides retrieval endpoints to list and fetch results from S3
"""

import gc
import io
import json
import os
import tempfile
from pathlib import Path

import modal
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

# ── Pydantic Models ──────────────────────────────────────────────────────────


class SummarizeRequest(BaseModel):
    """Request body for POST /summarize."""

    document_name: str = Field(
        ..., description="Filename in Drive (e.g. 'Sample_Policy')"
    )
    shared_folder_id: str = Field(
        ..., description="Google Drive folder ID shared with the service account"
    )
    version: str = Field(default="1.2", description="Document version label")
    batch_size: int = Field(default=5, description="Pages per Docling batch")
    tenant_id: str = Field(
        default="default", description="Tenant identifier for S3 key scoping"
    )
    start_page: int = Field(
        default=1, description="Resume from this page (1-indexed). Use to skip already-processed pages."
    )


class BatchInfo(BaseModel):
    """Metadata for a single processed batch."""

    start_page: int
    end_page: int
    s3_key: str
    output_filename: str


class SummarizeResponse(BaseModel):
    """Response body for POST /summarize."""

    status: str
    document_name: str
    version: str
    total_pages: int
    batches: list[BatchInfo]
    s3_prefix: str


class S3FileInfo(BaseModel):
    """An individual file entry in an S3 listing."""

    key: str
    filename: str
    size_bytes: int


class ListResultsResponse(BaseModel):
    """Response body for GET /results listing."""

    s3_prefix: str
    files: list[S3FileInfo]


# ── Modal App & image ────────────────────────────────────────────────────────

app = modal.App("policifer-document-summarizer")

docling_image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("libgl1", "libglib2.0-0")
    .pip_install(
        "docling[vlm]",
        "torch",
        "torchvision",
        "pypdf",
        "huggingface_hub",
        "pydantic",
        "google-api-python-client",
        "google-auth",
        "rapidocr-onnxruntime",
        "onnxruntime",
        "boto3",
        "fastapi[standard]",
    )
)

web_app = FastAPI(
    title="Policifer Document Summarizer",
    description="Ingests policy PDFs from Google Drive, parses with Docling, stores results in S3.",
    version="0.2.0",
)


# ── Helper: Google Drive ─────────────────────────────────────────────────────


def _build_drive_service(service_account_info: dict):
    """Returns an authenticated Google Drive API v3 service."""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    scopes = ["https://www.googleapis.com/auth/drive"]
    credentials = service_account.Credentials.from_service_account_info(
        service_account_info, scopes=scopes
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def _find_file_id(drive_service, folder_id: str, filename: str) -> str:
    """Looks up a file by name inside a Drive folder. Returns its file ID."""
    query = f"'{folder_id}' in parents and name = '{filename}' and trashed = false"
    response = (
        drive_service.files()
        .list(q=query, fields="files(id, name)", pageSize=5)
        .execute()
    )
    files = response.get("files", [])
    if not files:
        raise FileNotFoundError(
            f"'{filename}' not found in Drive folder '{folder_id}'."
        )
    return files[0]["id"]


def _download_file_bytes(drive_service, file_id: str) -> bytes:
    """Downloads a Drive file and returns raw bytes."""
    from googleapiclient.http import MediaIoBaseDownload

    request = drive_service.files().get_media(fileId=file_id)
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return buffer.getvalue()


# ── Helper: AWS S3 ───────────────────────────────────────────────────────────


def _build_s3_prefix(tenant_id: str, document_name: str, version: str) -> str:
    """Builds the S3 key prefix for a document's Docling outputs."""
    return f"tenants/{tenant_id}/documents/{document_name}/v{version}/docling"


def _upload_to_s3(s3_client, bucket: str, key: str, content: str) -> None:
    """Uploads a UTF-8 string as a JSON object to S3."""
    s3_client.put_object(
        Bucket=bucket,
        Key=key,
        Body=content.encode("utf-8"),
        ContentType="application/json",
    )


def _list_s3_objects(s3_client, bucket: str, prefix: str) -> list[dict]:
    """Lists objects under a prefix in S3. Returns a list of {Key, Size}."""
    response = s3_client.list_objects_v2(Bucket=bucket, Prefix=prefix)
    return [
        {"Key": obj["Key"], "Size": obj["Size"]}
        for obj in response.get("Contents", [])
    ]


def _get_s3_object(s3_client, bucket: str, key: str) -> str:
    """Downloads and returns an S3 object as a UTF-8 string."""
    response = s3_client.get_object(Bucket=bucket, Key=key)
    return response["Body"].read().decode("utf-8")


# ── Modal Service Class ──────────────────────────────────────────────────────


@app.cls(
    image=docling_image,
    gpu="T4",
    timeout=3600,
    secrets=[
        modal.Secret.from_name("google-drive-sa"),
        modal.Secret.from_name("aws-s3-credentials"),
    ],
)
class DocumentSummarizerService:

    @modal.enter()
    def setup(self):
        """
        Runs once when the container cold-starts.
        Initialises Docling, Google Drive credentials, and S3 client.
        """
        import boto3
        import torch
        from docling.datamodel.accelerator_options import (
            AcceleratorDevice,
            AcceleratorOptions,
        )
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            RapidOcrOptions,
            TableFormerMode,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption

        print("Container ready. CUDA available:", torch.cuda.is_available())

        # ── Docling pipeline ──
        opts = PdfPipelineOptions()
        opts.accelerator_options = AcceleratorOptions(
            device=AcceleratorDevice.CUDA, num_threads=6
        )
        opts.do_ocr = True
        opts.ocr_options = RapidOcrOptions()
        opts.do_table_structure = True
        opts.table_structure_options.mode = TableFormerMode.ACCURATE
        opts.table_structure_options.do_cell_matching = True
        opts.images_scale = 2.0
        opts.generate_picture_images = True
        opts.do_formula_enrichment = True

        self.converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}
        )

        # ── Google Drive credentials ──
        sa_json_str = os.environ["GOOGLE_SA_JSON"]
        self.sa_info = json.loads(sa_json_str)

        # ── AWS S3 client ──
        self.s3_bucket = os.environ["S3_PROCESSING_BUCKET"]
        self.s3_client = boto3.client(
            "s3",
            region_name=os.environ.get("AWS_DEFAULT_REGION", "eu-central-1"),
            aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        )

    @modal.method()
    def summarize_document(self, req: SummarizeRequest) -> SummarizeResponse:
        """
        Downloads PDF from Drive, processes with Docling, uploads batches to S3.
        """
        import torch
        from pypdf import PdfReader

        # 1. Connect to Drive and download PDF
        drive_service = _build_drive_service(self.sa_info)
        print(f"Connected to Drive. Looking for '{req.document_name}' ...")

        pdf_file_id = _find_file_id(
            drive_service, req.shared_folder_id, req.document_name
        )
        print(f"Found '{req.document_name}' (id={pdf_file_id}). Downloading ...")
        pdf_bytes = _download_file_bytes(drive_service, pdf_file_id)
        print(f"Download complete - {len(pdf_bytes):,} bytes.")

        # 2. Write to temp file for Docling
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
            tmp.write(pdf_bytes)
            tmp_path = Path(tmp.name)

        reader = PdfReader(tmp_path, strict=False)
        total_pages = len(reader.pages)
        print(f"Total pages: {total_pages}")

        # 3. Determine S3 prefix
        s3_prefix = _build_s3_prefix(req.tenant_id, req.document_name, req.version)

        batches: list[BatchInfo] = []

        # 4. Process in batches (resume support via req.start_page)
        for start in range(req.start_page, total_pages + 1, req.batch_size):
            end = min(start + req.batch_size - 1, total_pages)
            print(f"  Parsing pages {start}-{end} ...")

            try:
                doc = self.converter.convert(tmp_path, page_range=(start, end)).document

                # Serialize to JSON via temp file
                with tempfile.NamedTemporaryFile(delete=False, suffix=".json") as out_tmp:
                    out_path = Path(out_tmp.name)
                doc.save_as_json(out_path)
                with open(out_path, encoding="utf-8") as f:
                    json_content = f.read()
                out_path.unlink()

                import time
                pipeline_id = int(time.time())

                # 5. Upload to S3
                output_filename = f"{pipeline_id}_{req.document_name}_{req.version}_{start}_{end}.json"
                s3_key = f"{s3_prefix}/{output_filename}"
                _upload_to_s3(self.s3_client, self.s3_bucket, s3_key, json_content)
                print(f"  Uploaded to s3://{self.s3_bucket}/{s3_key}")

                batches.append(
                    BatchInfo(
                        start_page=start,
                        end_page=end,
                        s3_key=s3_key,
                        output_filename=output_filename,
                    )
                )

                del doc
            except Exception as batch_exc:
                print(f"  [ERROR] Failed batch pages {start}-{end}: {batch_exc}. Skipping.")

            import gc
            gc.collect()
            torch.cuda.empty_cache()

        tmp_path.unlink()
        print(f"Done. {len(batches)} batch(es) uploaded to S3.")

        return SummarizeResponse(
            status="completed",
            document_name=req.document_name,
            version=req.version,
            total_pages=total_pages,
            batches=batches,
            s3_prefix=f"s3://{self.s3_bucket}/{s3_prefix}",
        )

    @modal.method()
    def list_results(
        self, tenant_id: str, document_name: str, version: str
    ) -> ListResultsResponse:
        """Lists all batch JSON files in S3 for a given document version."""
        s3_prefix = _build_s3_prefix(tenant_id, document_name, version)
        objects = _list_s3_objects(self.s3_client, self.s3_bucket, s3_prefix)

        files = [
            S3FileInfo(
                key=obj["Key"],
                filename=obj["Key"].rsplit("/", 1)[-1],
                size_bytes=obj["Size"],
            )
            for obj in objects
        ]
        return ListResultsResponse(
            s3_prefix=f"s3://{self.s3_bucket}/{s3_prefix}", files=files
        )

    @modal.method()
    def get_result_file(
        self, tenant_id: str, document_name: str, version: str, filename: str
    ) -> dict:
        """Retrieves a specific batch JSON from S3 and returns it as parsed JSON."""
        s3_prefix = _build_s3_prefix(tenant_id, document_name, version)
        s3_key = f"{s3_prefix}/{filename}"
        content = _get_s3_object(self.s3_client, self.s3_bucket, s3_key)
        return json.loads(content)


# ── FastAPI Endpoints ────────────────────────────────────────────────────────


@web_app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "ok", "service": "policifer-document-summarizer"}


@web_app.post("/summarize", response_model=SummarizeResponse)
async def summarize(req: SummarizeRequest):
    """
    Triggers document summarization.
    Downloads the PDF from Google Drive, processes it with Docling on GPU,
    and uploads the resulting JSON batches to S3.
    """
    try:
        service = DocumentSummarizerService()
        result = service.summarize_document.remote(req)
        return result
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@web_app.get("/results/{version}/{document_name}", response_model=ListResultsResponse)
async def list_results(
    version: str, document_name: str, tenant_id: str = "default"
):
    """Lists all processed batch JSON files stored in S3 for a document version."""
    try:
        service = DocumentSummarizerService()
        return service.list_results.remote(tenant_id, document_name, version)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@web_app.get("/results/{version}/{document_name}/{filename}")
async def get_result_file(
    version: str, document_name: str, filename: str, tenant_id: str = "default"
):
    """Retrieves a specific Docling JSON batch file from S3."""
    try:
        service = DocumentSummarizerService()
        content = service.get_result_file.remote(
            tenant_id, document_name, version, filename
        )
        return JSONResponse(content=content)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.function(
    image=docling_image,
    secrets=[
        modal.Secret.from_name("google-drive-sa"),
        modal.Secret.from_name("aws-s3-credentials"),
    ],
)
@modal.asgi_app()
def fastapi_app():
    """Serves the FastAPI application on Modal."""
    return web_app


# ── Local Entrypoint (kept for convenience) ──────────────────────────────────


@app.local_entrypoint()
def main(
    document_name: str = "Sample_Policy",
    shared_folder_id: str = "",
    version: str = "1.2",
    batch_size: int = 5,
    tenant_id: str = "default",
    start_page: int = 1,
):
    """
    CLI entrypoint for quick local testing via `modal run`.

    Usage:
        modal run src/policifer/document_summarizer_service.py \
            --document-name "policy_v1" \
            --shared-folder-id "1h7pu8iDXjB6KdwVytb9JO9P1JnEa2WOL" \
            --version "1.0" \
            --start-page 101
    """
    if not shared_folder_id:
        raise ValueError("Please supply --shared-folder-id")

    req = SummarizeRequest(
        document_name=document_name,
        shared_folder_id=shared_folder_id,
        version=version,
        batch_size=batch_size,
        tenant_id=tenant_id,
        start_page=start_page,
    )

    service = DocumentSummarizerService()
    print(f"Submitting '{document_name}' to Modal for GPU processing (start_page={start_page}) ...")
    result: SummarizeResponse = service.summarize_document.remote(req)

    print("\n-- Results --")
    print(f"Status: {result.status}")
    print(f"Total pages: {result.total_pages}")
    print(f"S3 prefix: {result.s3_prefix}")
    for batch in result.batches:
        print(f"  Pages {batch.start_page}-{batch.end_page} -> {batch.s3_key}")
    print("All done.")
