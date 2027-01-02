"""Deployable Modal Serverless Docling + RapidOCR HTTPS `/parse` & `/health` Endpoint (G-01).

Isolated cleanly under `infra/modal/` — ZERO `modal` SDK dependency inside `src/fdi_core/`.
Deploy with: `modal deploy infra/modal/docling_parser_app.py`
Implements the exact HTTPS contract expected by `HttpsDoclingParserAdapter` (`ai_http_adapters.py`):
  - `GET /health` -> `{"status": "ok", "engine": "docling+pypdf"}`
  - `POST /parse` -> `{"page_count", "language", "pages": [...], "tables": [...]}`
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel

from src.fdi_core.extraction.pdf_table_parser import LocalPdfFinancialParserAdapter
from src.fdi_core.ports.ai_ports import AiEndpointConfig


class ParseRequest(BaseModel):
    filename: str
    mime_type: str = "application/pdf"
    page_chunk_size: int = 25
    ocr_languages: list[str] = ["en", "nl"]
    content_b64: str


def build_parser_fastapi_app() -> FastAPI:
    """Create the standalone HTTPS `/health` + `/parse` ASGI app (runnable on Modal or Docker)."""
    api = FastAPI(title="FDI Docling Financial Parser Endpoint", version="1.0.0")
    adapter = LocalPdfFinancialParserAdapter()

    def _verify_auth(authorization: str | None, timestamp: str | None, signature: str | None, body: bytes) -> None:
        expected_token = os.getenv("FDI_PARSER_BEARER_TOKEN", "")
        if expected_token and authorization != f"Bearer {expected_token}":
            raise HTTPException(status_code=401, detail="Invalid bearer token.")
        hmac_secret = os.getenv("FDI_PARSER_HMAC_SECRET", "")
        if hmac_secret:
            if not timestamp or not signature or not signature.startswith("v1="):
                raise HTTPException(status_code=401, detail="Missing HMAC signature headers.")
            if abs(int(time.time()) - int(timestamp)) > 300:
                raise HTTPException(status_code=401, detail="Stale HMAC timestamp.")
            mac = hmac.new(hmac_secret.encode("utf-8"), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(f"v1={mac}", signature):
                raise HTTPException(status_code=401, detail="Invalid HMAC signature.")

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "engine": "fdi-docling-parser-v1"}

    @api.post("/parse")
    async def parse_pdf(
        request: Request,
        payload: ParseRequest,
        authorization: str | None = Header(default=None),
        x_fdi_timestamp: str | None = Header(default=None),
        x_fdi_signature: str | None = Header(default=None),
    ) -> dict[str, Any]:
        raw_body = await request.body()
        _verify_auth(authorization, x_fdi_timestamp, x_fdi_signature, raw_body)
        doc_bytes = base64.b64decode(payload.content_b64)
        cfg = AiEndpointConfig(
            tenant_id="modal",
            endpoint_role="PARSER",
            provider_type="MODAL_HTTPS",
            endpoint_url="https://internal.local",
            model_id="docling-v2",
            api_key="",
        )
        ast = adapter.parse_document(
            cfg,
            document_bytes=doc_bytes,
            mime_type=payload.mime_type,
            filename=payload.filename,
            page_chunk_size=payload.page_chunk_size,
        )
        return {
            "page_count": ast.page_count,
            "language": ast.language,
            "pages": [
                {
                    "page_no": p.page_no,
                    "page_type": p.page_type,
                    "text": p.text,
                    "has_text_layer": p.has_text_layer,
                    "hidden_text_flagged": p.hidden_text_flagged,
                }
                for p in ast.pages
            ],
            "tables": [
                {
                    "table_ref": t.table_ref,
                    "statement_type": t.statement_type,
                    "pages": list(t.pages),
                    "currency": t.currency,
                    "scale": t.scale,
                    "periods": list(t.periods),
                    "rows": [
                        {
                            "row_ref": r.row_ref,
                            "label_orig": r.label_orig,
                            "period_values": dict(r.period_values),
                            "bbox": (
                                {
                                    "page_no": r.bbox.page_no,
                                    "x0": r.bbox.x0,
                                    "y0": r.bbox.y0,
                                    "x1": r.bbox.x1,
                                    "y1": r.bbox.y1,
                                }
                                if r.bbox is not None
                                else None
                            ),
                        }
                        for r in t.rows
                    ],
                }
                for t in ast.tables
            ],
        }

    return api


try:
    import modal  # type: ignore[import-not-found]

    app = modal.App("fdi-docling-parser")
    image = modal.Image.debian_slim(python_version="3.12").pip_install("fastapi", "pydantic", "pypdf", "pyyaml")

    @app.function(image=image, timeout=300, scaledown_window=120)
    @modal.asgi_app()
    def parser_asgi() -> FastAPI:
        return build_parser_fastapi_app()
except ImportError:
    app = None
