"""
parse_s3_to_postgres_service.py

Modal FastAPI service that:
1. Lists all Docling JSON files in the S3 bucket under a given prefix
2. Parses each JSON into PostgreSQL (documents, sections, blocks, figures)
3. Uploads decoded figure PNGs to S3 figures/ prefix

Endpoints:
  POST /parse                 Parse all JSON files for a document/version
  GET  /parse/status          Count rows in each table
  GET  /health                Health check

This service replaces the local `parse_docling_to_postgres.py` script.

Deployment:
  modal deploy src/policifer/parse_s3_to_postgres_service.py

Usage (HTTP):
  curl -X POST https://<url>/parse \\
    -H "Content-Type: application/json" \\
    -d '{"document_name": "Sample_Policy", "version": "1.2"}'
"""

import base64
import hashlib
import json
import logging
import os
import re
import sys
import unicodedata
from pathlib import Path
from uuid import UUID, uuid4

import modal
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")

# ── Pydantic Models ────────────────────────────────────────────────────────────


class ParseRequest(BaseModel):
    document_name: str = Field(..., description="e.g. 'Sample_Policy'")
    version: str = Field(..., description="e.g. '1.2'")
    tenant_id: str = Field(default="default")


class TableCounts(BaseModel):
    documents: int = 0
    sections: int = 0
    blocks: int = 0
    figures: int = 0
    chunks: int = 0


class ParseResponse(BaseModel):
    status: str
    document_name: str
    version: str
    files_processed: int
    table_counts: TableCounts


# ── Modal App ──────────────────────────────────────────────────────────────────

app = modal.App("policifer-parse-s3")

parse_image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "psycopg[binary]>=3.1.0",
        "boto3>=1.34.0",
        "pydantic>=2.0.0",
        "fastapi[standard]>=0.110.0",
        "python-dotenv>=1.0.0",
    )
)

web_app = FastAPI(
    title="Policifer S3-to-Postgres Parser",
    description="Reads Docling JSON from S3 and persists normalized records to PostgreSQL.",
    version="1.0.0",
)


# ── Label + Section helpers (imported logic from parse_docling_to_postgres) ────

LABEL_MAP: dict[str, str] = {
    "section_header": "HEADING", "sectionheader": "HEADING",
    "text": "PARAGRAPH", "paragraph": "PARAGRAPH",
    "list_item": "LIST_ITEM", "listitem": "LIST_ITEM",
    "checkbox_selected": "CHECKBOX", "checkbox_unselected": "CHECKBOX",
    "checkboxunselected": "CHECKBOX", "checkboxselected": "CHECKBOX",
    "page_header": "PAGE_HEADER", "pageheader": "PAGE_HEADER",
    "page_footer": "PAGE_FOOTER", "pagefooter": "PAGE_FOOTER",
    "caption": "CAPTION", "table": "TABLE",
    "figure_text": "FIGURE_TEXT", "figuretext": "FIGURE_TEXT",
}
NON_RETRIEVAL = {"PAGE_HEADER", "PAGE_FOOTER", "HEADING", "FIGURE_TEXT"}

import re as _re

_POLICY_INSTRUCTION_RE = _re.compile(r"^(policy\s+instruction|beleidsinstructie|bi\s*\d)", _re.I)
_POLICY_PRINCIPLE_RE = _re.compile(r"^(policy\s+principle|beleidsuitgangspunt)", _re.I)
_POLICY_RULE_RE = _re.compile(r"^(policy\s+rule|beleidsregel)", _re.I)
_AUTHORITY_RE = _re.compile(r"(authority|bevoegdheid|matrix|approval)", _re.I)
_DEFINITION_RE = _re.compile(r"^(definitions?|begrippen)", _re.I)
_PROCEDURE_RE = _re.compile(r"^(procedure|stap|process|workflow)", _re.I)
_APPENDIX_RE = _re.compile(r"^(annex|appendix|bijlage)", _re.I)


def classify_heading(title: str) -> str:
    if _POLICY_INSTRUCTION_RE.search(title): return "POLICY_INSTRUCTION"
    if _POLICY_PRINCIPLE_RE.search(title): return "POLICY_PRINCIPLE"
    if _POLICY_RULE_RE.search(title): return "POLICY_RULE"
    if _AUTHORITY_RE.search(title): return "AUTHORITY_MATRIX"
    if _DEFINITION_RE.search(title): return "DEFINITION"
    if _PROCEDURE_RE.search(title): return "PROCEDURE"
    if _APPENDIX_RE.search(title): return "APPENDIX"
    return "GENERIC"


def _level_from_type(section_type: str, fallback: int) -> int:
    return {"POLICY_INSTRUCTION": 1, "POLICY_PRINCIPLE": 2, "POLICY_RULE": 2,
            "AUTHORITY_MATRIX": 2, "DEFINITION": 2, "PROCEDURE": 2,
            "APPENDIX": 1, "GENERIC": fallback}.get(section_type, fallback)


def clean_text(raw: str | None) -> str | None:
    if not raw: return raw
    n = unicodedata.normalize("NFKC", raw)
    n = _re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", n)
    n = _re.sub(r"[ \t]+", " ", n)
    return n.strip() or None


def table_to_markdown(table_data: dict) -> str:
    grid = table_data.get("grid", [])
    if not grid: return ""
    rows_md = []
    for i, row in enumerate(grid):
        cells = [c.get("text", "").replace("|", "\\|") for c in row]
        rows_md.append("| " + " | ".join(cells) + " |")
        if i == 0:
            rows_md.append("| " + " | ".join(["---"] * len(cells)) + " |")
    return "\n".join(rows_md)


def build_resolver(docling_json: dict):
    index: dict[str, dict] = {}
    for key in ("texts", "pictures", "tables", "groups", "key_value_items", "form_items"):
        for item in docling_json.get(key, []):
            ref = item.get("self_ref")
            if ref: index[ref] = item

    def resolve(ref_obj):
        ref = ref_obj.get("$ref") if isinstance(ref_obj, dict) else ref_obj
        return index.get(ref)
    return resolve


def build_sections(doc_id, body_children, resolve) -> list[dict]:
    stack, sections, ordinal_counters = [], [], {}
    for ref_obj in body_children:
        item = resolve(ref_obj)
        if item is None: continue
        if item.get("label") not in ("section_header", "sectionheader"): continue
        title = (item.get("text") or "").strip()
        if not title: continue
        stype = classify_heading(title)
        level = _level_from_type(stype, item.get("level") or 2)
        while stack and stack[-1]["level"] >= level: stack.pop()
        parent = stack[-1] if stack else None
        parent_id = parent["id"] if parent else None
        key = (parent_id, level)
        ordinal_counters[key] = ordinal_counters.get(key, -1) + 1
        prov = (item.get("prov") or [{}])[0]
        sec = {
            "id": uuid4(), "document_id": doc_id, "parent_id": parent_id,
            "title": title, "section_type": stype, "level": level,
            "ordinal": ordinal_counters[key],
            "path": (parent["path"] if parent else []) + [title],
            "heading_docling_ref": item.get("self_ref"),
            "page_start": prov.get("page_no"), "page_end": prov.get("page_no"),
        }
        sections.append(sec)
        stack.append(sec)
    return sections


def build_blocks_and_figures(doc_id, body_children, resolve, sections, docling_json, s3, s3_bucket, json_s3_key):
    heading_ref_to_section = {s["heading_docling_ref"]: s for s in sections if s.get("heading_docling_ref")}
    blocks, figures, active_section, reading_order = [], [], None, 0

    def prov_first(item): return (item.get("prov") or [{}])[0]

    def make_block(item, block_type, retrieval=True, meta_extra=None):
        prov = prov_first(item)
        raw = item.get("text")
        return {
            "id": uuid4(), "document_id": doc_id,
            "section_id": active_section["id"] if active_section else None,
            "docling_ref": item.get("self_ref"),
            "parent_docling_ref": (item.get("parent") or {}).get("$ref"),
            "block_type": block_type, "reading_order": reading_order,
            "page_number": prov.get("page_no"), "bbox": prov.get("bbox"),
            "text_raw": raw, "text_clean": clean_text(raw),
            "is_retrieval_eligible": retrieval,
            "metadata": {"label": item.get("label"), "charspan": prov.get("charspan"), **(meta_extra or {})},
        }

    def handle_picture(item):
        prov = prov_first(item)
        img = item.get("image") or {}
        uri_data = img.get("uri", "")
        image_base64 = None
        image_bytes = None
        s3_uri = None
        if uri_data.startswith("data:"):
            try:
                _, b64 = uri_data.split(",", 1)
                image_bytes = base64.b64decode(b64)
                image_base64 = b64
            except Exception as e:
                log.warning("base64 decode failed: %s", e)

        # Upload PNG to S3 figures/ prefix
        if image_bytes and json_s3_key:
            try:
                prefix = json_s3_key.rsplit("/", 1)[0].replace("/docling", "/figures")
                ext = "png" if "png" in img.get("mimetype", "image/png") else "jpg"
                safe_ref = (item.get("self_ref", "fig") or "fig").lstrip("#/").replace("/", "_")
                key = f"{prefix}/{safe_ref}.{ext}"
                s3.put_object(Bucket=s3_bucket, Key=key, Body=image_bytes, ContentType=img.get("mimetype", "image/png"))
                s3_uri = f"s3://{s3_bucket}/{key}"
                log.info("  Uploaded figure to %s", s3_uri)
            except Exception as e:
                log.warning("  S3 upload failed: %s", e)

        caption_text = None
        for cap_ref in item.get("captions", []):
            cap = resolve(cap_ref) if isinstance(cap_ref, dict) else None
            if cap and cap.get("text"):
                caption_text = cap["text"]
                break

        figures.append({
            "id": uuid4(), "document_id": doc_id,
            "section_id": active_section["id"] if active_section else None,
            "docling_ref": item.get("self_ref"),
            "page_number": prov.get("page_no"), "bbox": prov.get("bbox"),
            "mime_type": img.get("mimetype", "image/png"),
            "image_s3_uri": s3_uri, "image_base64": image_base64,
            "width_px": (img.get("size") or {}).get("width"),
            "height_px": (img.get("size") or {}).get("height"),
            "dpi": img.get("dpi"), "caption": caption_text,
            "description_status": "PENDING", "is_human_verified": False,
        })

    def handle_table(item):
        prov = prov_first(item)
        markdown = table_to_markdown(item.get("data") or {})
        caption_text = None
        for cap_ref in item.get("captions", []):
            cap = resolve(cap_ref) if isinstance(cap_ref, dict) else None
            if cap and cap.get("text"): caption_text = cap["text"]; break
        blocks.append({
            "id": uuid4(), "document_id": doc_id,
            "section_id": active_section["id"] if active_section else None,
            "docling_ref": item.get("self_ref"),
            "parent_docling_ref": (item.get("parent") or {}).get("$ref"),
            "block_type": "TABLE", "reading_order": reading_order,
            "page_number": prov.get("page_no"), "bbox": prov.get("bbox"),
            "text_raw": None, "text_clean": None, "is_retrieval_eligible": True,
            "metadata": {"label": "table", "num_rows": (item.get("data") or {}).get("num_rows"),
                         "num_cols": (item.get("data") or {}).get("num_cols"),
                         "markdown": markdown, "caption": caption_text},
        })

    def process_children(children):
        nonlocal active_section, reading_order
        for ref_obj in children:
            item = resolve(ref_obj)
            if item is None: continue
            label = item.get("label", "")
            ref = item.get("self_ref", "")
            if label in ("section_header", "sectionheader"):
                if ref in heading_ref_to_section: active_section = heading_ref_to_section[ref]
                blocks.append(make_block(item, "HEADING", retrieval=False))
                reading_order += 1; continue
            if label == "picture" or ref.startswith("#/pictures/"):
                handle_picture(item)
                for child_ref in item.get("children", []):
                    child = resolve(child_ref)
                    if child:
                        blocks.append(make_block(child, "FIGURE_TEXT", retrieval=False, meta_extra={"figure_ref": ref}))
                        reading_order += 1
                continue
            if label == "table" or ref.startswith("#/tables/"):
                handle_table(item); reading_order += 1; continue
            if label in ("list", "group", "formarea", "form_area") or ref.startswith("#/groups/"):
                process_children(item.get("children", [])); continue
            btype = LABEL_MAP.get(label, "PARAGRAPH")
            blocks.append(make_block(item, btype, retrieval=btype not in NON_RETRIEVAL))
            reading_order += 1

    process_children(body_children)
    return blocks, figures


def backfill_section_pages(sections, blocks):
    sec_pages = {s["id"]: [] for s in sections}
    for b in blocks:
        sid, pg = b.get("section_id"), b.get("page_number")
        if sid and pg is not None: sec_pages.setdefault(sid, []).append(pg)
    for s in sections:
        pages = sec_pages.get(s["id"], [])
        if pages:
            if s.get("page_start") is None: s["page_start"] = min(pages)
            s["page_end"] = max(pages)


def parse_filename(filename: str) -> dict:
    stem = Path(filename).stem
    new_re = _re.match(r"^(\d+)_(.+)_([\d.]+)_(\d+)_(\d+)$", stem)
    if new_re:
        return {"pipeline_id": new_re.group(1), "document_name": new_re.group(2),
                "version": new_re.group(3), "page_start": int(new_re.group(4)), "page_end": int(new_re.group(5))}
    old_re = _re.match(r"^policy_v([\d.]+)_pages_(\d+)_(\d+)$", stem)
    if old_re:
        return {"pipeline_id": "legacy", "document_name": "policy",
                "version": old_re.group(1), "page_start": int(old_re.group(2)), "page_end": int(old_re.group(3))}
    return {"pipeline_id": "unknown", "document_name": stem, "version": "0.0", "page_start": 0, "page_end": 0}


# ── DB insert helpers ──────────────────────────────────────────────────────────


def upsert_document(conn, doc_row: dict) -> UUID:
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO documents (id,pipeline_id,document_name,version,original_filename,
                binary_hash,mime_type,docling_json_s3_uri,total_pages,page_start,page_end,status)
            VALUES (%(id)s,%(pipeline_id)s,%(document_name)s,%(version)s,%(original_filename)s,
                %(binary_hash)s,%(mime_type)s,%(docling_json_s3_uri)s,%(total_pages)s,%(page_start)s,%(page_end)s,%(status)s)
            ON CONFLICT (document_name,version,page_start,page_end)
            DO UPDATE SET pipeline_id=EXCLUDED.pipeline_id,docling_json_s3_uri=EXCLUDED.docling_json_s3_uri,
                status=EXCLUDED.status,updated_at=now()
            RETURNING id
        """, doc_row)
        return conn.cursor().fetchone()[0] if False else cur.fetchone()[0]


def insert_sections(conn, sections):
    if not sections: return
    with conn.cursor() as cur:
        for s in sections:
            cur.execute("""
                INSERT INTO sections (id,document_id,parent_id,title,section_type,level,ordinal,path,heading_docling_ref,page_start,page_end)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
            """, (str(s["id"]), str(s["document_id"]), str(s["parent_id"]) if s.get("parent_id") else None,
                  s["title"], s["section_type"], s["level"], s["ordinal"], s["path"],
                  s["heading_docling_ref"], s["page_start"], s["page_end"]))


def insert_blocks(conn, blocks):
    if not blocks: return
    with conn.cursor() as cur:
        for b in blocks:
            cur.execute("""
                INSERT INTO blocks (id,document_id,section_id,docling_ref,parent_docling_ref,block_type,
                    reading_order,page_number,bbox,text_raw,text_clean,is_retrieval_eligible,metadata)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (document_id,docling_ref) DO NOTHING
            """, (str(b["id"]), str(b["document_id"]), str(b["section_id"]) if b.get("section_id") else None,
                  b["docling_ref"], b["parent_docling_ref"], b["block_type"], b["reading_order"],
                  b["page_number"], json.dumps(b["bbox"]) if b.get("bbox") else None,
                  b["text_raw"], b["text_clean"], b["is_retrieval_eligible"], json.dumps(b["metadata"])))


def insert_figures(conn, figures):
    if not figures: return
    with conn.cursor() as cur:
        for f in figures:
            cur.execute("""
                INSERT INTO figures (id,document_id,section_id,docling_ref,page_number,bbox,mime_type,
                    image_s3_uri,image_base64,width_px,height_px,dpi,caption,description_status,is_human_verified)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (document_id,docling_ref) DO NOTHING
            """, (str(f["id"]), str(f["document_id"]), str(f["section_id"]) if f.get("section_id") else None,
                  f["docling_ref"], f["page_number"], json.dumps(f["bbox"]) if f.get("bbox") else None,
                  f["mime_type"], f["image_s3_uri"], f["image_base64"],
                  f["width_px"], f["height_px"], f["dpi"], f["caption"],
                  f["description_status"], f["is_human_verified"]))


def get_table_counts(conn) -> TableCounts:
    counts = {}
    with conn.cursor() as cur:
        for tbl in ("documents", "sections", "blocks", "figures", "chunks"):
            cur.execute(f"SELECT COUNT(*) FROM {tbl}")
            counts[tbl] = cur.fetchone()[0]
    return TableCounts(**counts)


# ── Modal Service Class ────────────────────────────────────────────────────────


@app.cls(
    image=parse_image,
    cpu=2,
    memory=2048,
    timeout=3600,
    secrets=[
        modal.Secret.from_name("aws-s3-credentials"),
        modal.Secret.from_name("postgres-secret"),
    ],
)
class ParseS3Service:

    @modal.enter()
    def setup(self):
        import boto3
        import psycopg

        self.database_url = os.environ["DATABASE_URL"]
        self.s3_bucket = os.environ["S3_PROCESSING_BUCKET"]
        self.s3_client = boto3.client(
            "s3",
            region_name=os.environ.get("AWS_DEFAULT_REGION", "eu-north-1"),
            aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        )
        log.info("ParseS3Service ready. DB=%s  Bucket=%s", self.database_url[:40], self.s3_bucket)

    @modal.method()
    def parse(self, req: ParseRequest) -> ParseResponse:
        import psycopg

        s3_prefix = f"tenants/{req.tenant_id}/documents/{req.document_name}/v{req.version}/docling/"
        log.info("Listing S3 objects under %s ...", s3_prefix)
        resp = self.s3_client.list_objects_v2(Bucket=self.s3_bucket, Prefix=s3_prefix)
        objects = [o for o in resp.get("Contents", []) if o["Key"].endswith(".json")]

        if not objects:
            raise ValueError(f"No JSON files found in s3://{self.s3_bucket}/{s3_prefix}")

        log.info("Found %d JSON file(s) to process.", len(objects))
        files_processed = 0

        with psycopg.connect(self.database_url, autocommit=False) as conn:
            for obj in objects:
                key = obj["Key"]
                filename = key.rsplit("/", 1)[-1]
                log.info("Processing: %s", filename)

                try:
                    body = self.s3_client.get_object(Bucket=self.s3_bucket, Key=key)["Body"].read()
                    docling_json = json.loads(body)
                    meta = parse_filename(filename)
                    origin = docling_json.get("origin", {})
                    pages = docling_json.get("pages", {})
                    total_pages = len(pages) if isinstance(pages, dict) else len(pages)

                    doc_row = {
                        "id": str(uuid4()), "pipeline_id": meta["pipeline_id"],
                        "document_name": meta["document_name"], "version": meta["version"],
                        "original_filename": origin.get("filename"),
                        "binary_hash": str(origin.get("binary_hash")) if origin.get("binary_hash") is not None else None,
                        "mime_type": origin.get("mimetype", "application/pdf"),
                        "docling_json_s3_uri": f"s3://{self.s3_bucket}/{key}",
                        "total_pages": total_pages,
                        "page_start": meta["page_start"], "page_end": meta["page_end"],
                        "status": "normalizing",
                    }
                    doc_id = upsert_document(conn, doc_row)
                    conn.commit()

                    resolve = build_resolver(docling_json)
                    body_children = (docling_json.get("body") or {}).get("children", [])
                    sections = build_sections(doc_id, body_children, resolve)
                    blocks, figures = build_blocks_and_figures(
                        doc_id, body_children, resolve, sections, docling_json,
                        self.s3_client, self.s3_bucket, key
                    )
                    backfill_section_pages(sections, blocks)
                    insert_sections(conn, sections)
                    insert_blocks(conn, blocks)
                    insert_figures(conn, figures)

                    with conn.cursor() as cur:
                        cur.execute("UPDATE documents SET status='normalized', updated_at=now() WHERE id=%s", (str(doc_id),))
                    conn.commit()
                    files_processed += 1
                    log.info("  Done. sections=%d blocks=%d figures=%d", len(sections), len(blocks), len(figures))

                except Exception as exc:
                    conn.rollback()
                    log.error("Failed %s: %s", filename, exc, exc_info=True)

            counts = get_table_counts(conn)

        return ParseResponse(
            status="completed", document_name=req.document_name,
            version=req.version, files_processed=files_processed, table_counts=counts
        )

    @modal.method()
    def get_status(self) -> TableCounts:
        import psycopg
        with psycopg.connect(self.database_url, autocommit=True) as conn:
            return get_table_counts(conn)


# ── FastAPI ────────────────────────────────────────────────────────────────────


@web_app.get("/health")
async def health():
    return {"status": "ok", "service": "policifer-parse-s3"}


@web_app.post("/parse", response_model=ParseResponse)
async def parse(req: ParseRequest):
    try:
        svc = ParseS3Service()
        return svc.parse.remote(req)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@web_app.get("/parse/status", response_model=TableCounts)
async def parse_status():
    try:
        svc = ParseS3Service()
        return svc.get_status.remote()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.function(
    image=parse_image,
    secrets=[
        modal.Secret.from_name("aws-s3-credentials"),
        modal.Secret.from_name("postgres-secret"),
    ],
)
@modal.asgi_app()
def fastapi_app():
    return web_app


@app.local_entrypoint()
def main(
    document_name: str = "Sample_Policy",
    version: str = "1.2",
    tenant_id: str = "default",
):
    """
    CLI:
      uv run modal run src/policifer/parse_s3_to_postgres_service.py \\
          --document-name "Sample_Policy" --version "1.2"
    """
    req = ParseRequest(document_name=document_name, version=version, tenant_id=tenant_id)
    svc = ParseS3Service()
    print(f"Parsing s3 JSONs for {document_name} v{version} ...")
    result: ParseResponse = svc.parse.remote(req)
    print(f"Status: {result.status}")
    print(f"Files processed: {result.files_processed}")
    print(f"Table counts: {result.table_counts}")
