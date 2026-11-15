"""
parse_docling_to_postgres.py

Local script that:
1. Reads all Docling JSON files from the local Outputs/ directory
2. Parses them into structured PostgreSQL rows (documents, sections, blocks, figures)
3. Uploads decoded figure PNGs to S3 (same prefix as the source JSON in S3)
4. Stores raw base64 in the figures table for local-dev fallback

Usage:
    uv run python src/policifer/parse_docling_to_postgres.py [--outputs-dir Outputs]

Prerequisites:
    - Docker running: docker compose up -d
    - .env configured with DATABASE_URL and AWS credentials
"""

import argparse
import base64
import json
import logging
import os
import re
import sys
import unicodedata
from pathlib import Path
from uuid import UUID, uuid4

import boto3
import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger(__name__)

# ── Config ─────────────────────────────────────────────────────────────────────

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://rag_app:local_dev_only@localhost:5432/ragdb",
)
S3_BUCKET = os.getenv("S3_PROCESSING_BUCKET", "policifer-rag-processing-dev")
AWS_REGION = os.getenv("AWS_DEFAULT_REGION", "eu-north-1")
AWS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID", "")
AWS_SECRET = os.getenv("AWS_SECRET_ACCESS_KEY", "")

# ── Docling label → block_type mapping ─────────────────────────────────────────

LABEL_MAP: dict[str, str] = {
    "section_header": "HEADING",
    "sectionheader":  "HEADING",
    "text":           "PARAGRAPH",
    "paragraph":      "PARAGRAPH",
    "list_item":      "LIST_ITEM",
    "listitem":       "LIST_ITEM",
    "checkbox_selected":   "CHECKBOX",
    "checkbox_unselected": "CHECKBOX",
    "checkboxunselected":  "CHECKBOX",
    "checkboxselected":    "CHECKBOX",
    "page_header":    "PAGE_HEADER",
    "pageheader":     "PAGE_HEADER",
    "page_footer":    "PAGE_FOOTER",
    "pagefooter":     "PAGE_FOOTER",
    "caption":        "CAPTION",
    "table":          "TABLE",
    "figure_text":    "FIGURE_TEXT",
    "figuretext":     "FIGURE_TEXT",
}

# Which blocks are NOT retrieval-eligible
NON_RETRIEVAL = {"PAGE_HEADER", "PAGE_FOOTER", "HEADING", "FIGURE_TEXT"}

# ── Heading classification ──────────────────────────────────────────────────────

_POLICY_INSTRUCTION_RE = re.compile(
    r"^(policy\s+instruction|beleidsinstructie|bi\s*\d)", re.I
)
_POLICY_PRINCIPLE_RE = re.compile(
    r"^(policy\s+principle|beleidsuitgangspunt)", re.I
)
_POLICY_RULE_RE = re.compile(
    r"^(policy\s+rule|beleidsregel)", re.I
)
_AUTHORITY_RE = re.compile(
    r"(authority|bevoegdheid|matrix|approval)", re.I
)
_DEFINITION_RE = re.compile(
    r"^(definitions?|begrippen|begrippenlijst)", re.I
)
_PROCEDURE_RE = re.compile(
    r"^(procedure|stap|process|workflow)", re.I
)
_APPENDIX_RE = re.compile(
    r"^(annex|appendix|bijlage)", re.I
)


def classify_heading(title: str) -> str:
    """Map a heading text to a section_type enum value."""
    if _POLICY_INSTRUCTION_RE.search(title):
        return "POLICY_INSTRUCTION"
    if _POLICY_PRINCIPLE_RE.search(title):
        return "POLICY_PRINCIPLE"
    if _POLICY_RULE_RE.search(title):
        return "POLICY_RULE"
    if _AUTHORITY_RE.search(title):
        return "AUTHORITY_MATRIX"
    if _DEFINITION_RE.search(title):
        return "DEFINITION"
    if _PROCEDURE_RE.search(title):
        return "PROCEDURE"
    if _APPENDIX_RE.search(title):
        return "APPENDIX"
    return "GENERIC"


def _level_from_type(section_type: str, fallback: int) -> int:
    """Assign a canonical depth level based on section type."""
    return {
        "POLICY_INSTRUCTION": 1,
        "POLICY_PRINCIPLE":   2,
        "POLICY_RULE":        2,
        "AUTHORITY_MATRIX":   2,
        "DEFINITION":         2,
        "PROCEDURE":          2,
        "APPENDIX":           1,
        "GENERIC":            fallback,
    }.get(section_type, fallback)


# ── Text cleaning ───────────────────────────────────────────────────────────────

def clean_text(raw: str | None) -> str | None:
    """Normalize unicode, collapse whitespace, strip control characters."""
    if not raw:
        return raw
    normalized = unicodedata.normalize("NFKC", raw)
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", normalized)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    return cleaned.strip() or None


# ── Markdown generation for tables ─────────────────────────────────────────────

def table_to_markdown(table_data: dict) -> str:
    """Convert Docling table grid into a Markdown table string."""
    grid = table_data.get("grid", [])
    if not grid:
        return ""

    rows_md = []
    for row_idx, row in enumerate(grid):
        cells = [cell.get("text", "").replace("|", "\\|") for cell in row]
        rows_md.append("| " + " | ".join(cells) + " |")
        if row_idx == 0:
            rows_md.append("| " + " | ".join(["---"] * len(cells)) + " |")

    return "\n".join(rows_md)


# ── S3 helpers ──────────────────────────────────────────────────────────────────

def _s3_client():
    return boto3.client(
        "s3",
        region_name=AWS_REGION,
        aws_access_key_id=AWS_KEY_ID,
        aws_secret_access_key=AWS_SECRET,
    )


def upload_figure_to_s3(
    s3,
    image_bytes: bytes,
    mime_type: str,
    json_s3_key: str,
    figure_ref: str,
) -> str:
    """
    Upload a decoded figure PNG to S3.
    Key is derived from the source JSON key by replacing 'docling/' with 'figures/'.
    Returns the full S3 URI.
    """
    # Derive prefix: tenants/.../figures/<safe_ref>.png
    prefix = json_s3_key.rsplit("/", 1)[0]   # strip filename
    prefix = prefix.replace("/docling", "/figures")
    ext = "png" if "png" in mime_type else "jpg"
    safe_ref = figure_ref.lstrip("#/").replace("/", "_")
    key = f"{prefix}/{safe_ref}.{ext}"
    s3.put_object(
        Bucket=S3_BUCKET,
        Key=key,
        Body=image_bytes,
        ContentType=mime_type,
    )
    uri = f"s3://{S3_BUCKET}/{key}"
    log.info("  Uploaded figure → %s", uri)
    return uri


# ── Docling reference resolver ──────────────────────────────────────────────────

def build_resolver(docling_json: dict):
    """
    Returns a callable that resolves a Docling $ref string to its item dict.
    e.g. "#/texts/5" → docling_json["texts"][5]
    """
    index: dict[str, dict] = {}
    for key in ("texts", "pictures", "tables", "groups", "key_value_items", "form_items"):
        for item in docling_json.get(key, []):
            ref = item.get("self_ref")
            if ref:
                index[ref] = item

    def resolve(ref_obj: dict) -> dict | None:
        ref = ref_obj.get("$ref") if isinstance(ref_obj, dict) else ref_obj
        return index.get(ref)

    return resolve


# ── Section builder (Pass 1) ────────────────────────────────────────────────────

def build_sections(doc_id: UUID, body_children: list, resolve) -> list[dict]:
    """
    Iterates body.children and builds a hierarchical section tree from all
    sectionheader items.  Returns list of section dicts ready for DB insert.
    """
    stack: list[dict] = []
    sections: list[dict] = []
    ordinal_counters: dict[tuple, int] = {}

    for ref_obj in body_children:
        item = resolve(ref_obj)
        if item is None:
            continue
        if item.get("label") not in ("section_header", "sectionheader"):
            continue

        title = (item.get("text") or "").strip()
        if not title:
            continue

        stype = classify_heading(title)
        docling_level = item.get("level") or 2
        level = _level_from_type(stype, docling_level)

        # Pop stack to find parent
        while stack and stack[-1]["level"] >= level:
            stack.pop()

        parent = stack[-1] if stack else None
        parent_id = parent["id"] if parent else None
        key = (parent_id, level)
        ordinal_counters[key] = ordinal_counters.get(key, -1) + 1

        prov = (item.get("prov") or [{}])[0]

        sec: dict = {
            "id": uuid4(),
            "document_id": doc_id,
            "parent_id": parent_id,
            "title": title,
            "section_type": stype,
            "level": level,
            "ordinal": ordinal_counters[key],
            "path": (parent["path"] if parent else []) + [title],
            "heading_docling_ref": item.get("self_ref"),
            "page_start": prov.get("page_no"),
            "page_end": prov.get("page_no"),
        }
        sections.append(sec)
        stack.append(sec)

    return sections


# ── Block + figure builders (Pass 2) ───────────────────────────────────────────

def _prov_first(item: dict) -> dict:
    return (item.get("prov") or [{}])[0]


def _active_section(
    item: dict, sections_by_ref: dict[str, dict]
) -> dict | None:
    """Walk parent refs upwards until we find a section."""
    parent_ref = (item.get("parent") or {}).get("$ref")
    if parent_ref and parent_ref in sections_by_ref:
        return sections_by_ref[parent_ref]
    return None


def build_blocks_and_figures(
    doc_id: UUID,
    body_children: list,
    resolve,
    sections: list[dict],
    docling_json: dict,
    s3,
    json_s3_key: str,
) -> tuple[list[dict], list[dict]]:
    """
    Single pass over body.children.
    - Tracks active section by watching sectionheader items.
    - Emits a block dict for each text / table reference.
    - Emits a figure dict for each picture reference (uploads PNG to S3).
    Returns (blocks, figures).
    """
    # Map heading_docling_ref → section for active-section tracking
    heading_ref_to_section = {
        sec["heading_docling_ref"]: sec
        for sec in sections
        if sec.get("heading_docling_ref")
    }

    blocks: list[dict] = []
    figures: list[dict] = []
    active_section: dict | None = None
    reading_order = 0

    def _make_block(item: dict, block_type: str, retrieval: bool = True, metadata_extra: dict | None = None) -> dict:
        prov = _prov_first(item)
        meta = {
            "label": item.get("label"),
            "charspan": prov.get("charspan"),
            **(metadata_extra or {}),
        }
        raw = item.get("text")
        return {
            "id": uuid4(),
            "document_id": doc_id,
            "section_id": active_section["id"] if active_section else None,
            "docling_ref": item.get("self_ref"),
            "parent_docling_ref": (item.get("parent") or {}).get("$ref"),
            "block_type": block_type,
            "reading_order": reading_order,
            "page_number": prov.get("page_no"),
            "bbox": prov.get("bbox"),
            "text_raw": raw,
            "text_clean": clean_text(raw),
            "is_retrieval_eligible": retrieval,
            "metadata": meta,
        }

    def _process_children(children: list):
        nonlocal active_section, reading_order
        for ref_obj in children:
            item = resolve(ref_obj)
            if item is None:
                continue

            label = item.get("label", "")
            ref = item.get("self_ref", "")

            # ── section heading → update active section ──
            if label in ("section_header", "sectionheader"):
                if ref in heading_ref_to_section:
                    active_section = heading_ref_to_section[ref]
                blocks.append(_make_block(item, "HEADING", retrieval=False))
                reading_order += 1
                continue

            # ── picture ──
            if label == "picture" or ref.startswith("#/pictures/"):
                _handle_picture(item)
                # Capture child figure_text items
                for child_ref in item.get("children", []):
                    child = resolve(child_ref)
                    if child:
                        blocks.append(_make_block(
                            child, "FIGURE_TEXT", retrieval=False,
                            metadata_extra={"figure_ref": ref}
                        ))
                        reading_order += 1
                continue

            # ── table ──
            if label == "table" or ref.startswith("#/tables/"):
                _handle_table(item)
                reading_order += 1
                continue

            # ── group (list, form area, etc.) — recurse into children ──
            if label in ("list", "group", "formarea", "form_area") or ref.startswith("#/groups/"):
                _process_children(item.get("children", []))
                continue

            # ── all other text elements ──
            btype = LABEL_MAP.get(label, "PARAGRAPH")
            non_retrieval = btype in NON_RETRIEVAL
            blocks.append(_make_block(item, btype, retrieval=not non_retrieval))
            reading_order += 1

    def _handle_picture(item: dict):
        prov = _prov_first(item)
        img = item.get("image") or {}
        uri_data: str = img.get("uri", "")
        image_base64: str | None = None
        image_bytes: bytes | None = None
        s3_uri: str | None = None

        # Decode base64 data URI
        if uri_data.startswith("data:"):
            try:
                header, b64 = uri_data.split(",", 1)
                image_bytes = base64.b64decode(b64)
                image_base64 = b64
            except Exception as exc:
                log.warning("  Failed to decode base64 for %s: %s", item.get("self_ref"), exc)

        # Caption text
        caption_text: str | None = None
        for cap_ref in item.get("captions", []):
            cap_item = resolve(cap_ref) if isinstance(cap_ref, dict) else None
            if cap_item and cap_item.get("text"):
                caption_text = cap_item["text"]
                break

        # Upload to S3
        if image_bytes and json_s3_key:
            try:
                s3_uri = upload_figure_to_s3(
                    s3, image_bytes,
                    img.get("mimetype", "image/png"),
                    json_s3_key,
                    item.get("self_ref", "figure"),
                )
            except Exception as exc:
                log.warning("  S3 upload failed for %s: %s", item.get("self_ref"), exc)

        fig = {
            "id": uuid4(),
            "document_id": doc_id,
            "section_id": active_section["id"] if active_section else None,
            "docling_ref": item.get("self_ref"),
            "page_number": prov.get("page_no"),
            "bbox": prov.get("bbox"),
            "mime_type": img.get("mimetype", "image/png"),
            "image_s3_uri": s3_uri,
            "image_base64": image_base64,   # raw base64 string (no data: prefix)
            "width_px": (img.get("size") or {}).get("width"),
            "height_px": (img.get("size") or {}).get("height"),
            "dpi": img.get("dpi"),
            "caption": caption_text,
            "description_status": "PENDING",
            "is_human_verified": False,
        }
        figures.append(fig)

    def _handle_table(item: dict):
        prov = _prov_first(item)
        markdown = table_to_markdown(item.get("data") or {})
        caption_text: str | None = None
        for cap_ref in item.get("captions", []):
            cap_item = resolve(cap_ref) if isinstance(cap_ref, dict) else None
            if cap_item and cap_item.get("text"):
                caption_text = cap_item["text"]
                break

        meta = {
            "label": "table",
            "num_rows": (item.get("data") or {}).get("num_rows"),
            "num_cols": (item.get("data") or {}).get("num_cols"),
            "markdown": markdown,
            "caption": caption_text,
        }
        block = {
            "id": uuid4(),
            "document_id": doc_id,
            "section_id": active_section["id"] if active_section else None,
            "docling_ref": item.get("self_ref"),
            "parent_docling_ref": (item.get("parent") or {}).get("$ref"),
            "block_type": "TABLE",
            "reading_order": reading_order,
            "page_number": prov.get("page_no"),
            "bbox": prov.get("bbox"),
            "text_raw": None,
            "text_clean": None,
            "is_retrieval_eligible": True,
            "metadata": meta,
        }
        blocks.append(block)

    _process_children(body_children)
    return blocks, figures


# ── Section page range backfill ─────────────────────────────────────────────────

def backfill_section_pages(sections: list[dict], blocks: list[dict]):
    """Set page_start/page_end on each section from its assigned blocks."""
    sec_pages: dict[UUID, list[int]] = {sec["id"]: [] for sec in sections}
    for blk in blocks:
        sid = blk.get("section_id")
        pg = blk.get("page_number")
        if sid and pg is not None:
            sec_pages.setdefault(sid, []).append(pg)

    for sec in sections:
        pages = sec_pages.get(sec["id"], [])
        if pages:
            if sec.get("page_start") is None:
                sec["page_start"] = min(pages)
            sec["page_end"] = max(pages)


# ── Database insertion ──────────────────────────────────────────────────────────

def upsert_document(conn, doc_row: dict) -> UUID:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            INSERT INTO documents (
                id, pipeline_id, document_name, version,
                original_filename, binary_hash, mime_type,
                docling_json_s3_uri, total_pages, page_start, page_end, status
            ) VALUES (
                %(id)s, %(pipeline_id)s, %(document_name)s, %(version)s,
                %(original_filename)s, %(binary_hash)s, %(mime_type)s,
                %(docling_json_s3_uri)s, %(total_pages)s, %(page_start)s, %(page_end)s, %(status)s
            )
            ON CONFLICT (document_name, version, page_start, page_end)
            DO UPDATE SET
                pipeline_id = EXCLUDED.pipeline_id,
                original_filename = EXCLUDED.original_filename,
                binary_hash = EXCLUDED.binary_hash,
                docling_json_s3_uri = EXCLUDED.docling_json_s3_uri,
                total_pages = EXCLUDED.total_pages,
                status = EXCLUDED.status,
                updated_at = now()
            RETURNING id
        """, doc_row)
        row = cur.fetchone()
        return row["id"]


def insert_sections(conn, sections: list[dict]):
    if not sections:
        return
    with conn.cursor() as cur:
        for sec in sections:
            cur.execute("""
                INSERT INTO sections (
                    id, document_id, parent_id, title, section_type,
                    level, ordinal, path, heading_docling_ref, page_start, page_end
                ) VALUES (
                    %(id)s, %(document_id)s, %(parent_id)s, %(title)s, %(section_type)s,
                    %(level)s, %(ordinal)s, %(path)s, %(heading_docling_ref)s,
                    %(page_start)s, %(page_end)s
                )
                ON CONFLICT DO NOTHING
            """, {**sec, "id": str(sec["id"]),
                  "document_id": str(sec["document_id"]),
                  "parent_id": str(sec["parent_id"]) if sec.get("parent_id") else None})


def insert_blocks(conn, blocks: list[dict]):
    if not blocks:
        return
    with conn.cursor() as cur:
        for blk in blocks:
            cur.execute("""
                INSERT INTO blocks (
                    id, document_id, section_id, docling_ref, parent_docling_ref,
                    block_type, reading_order, page_number, bbox,
                    text_raw, text_clean, is_retrieval_eligible, metadata
                ) VALUES (
                    %(id)s, %(document_id)s, %(section_id)s, %(docling_ref)s, %(parent_docling_ref)s,
                    %(block_type)s, %(reading_order)s, %(page_number)s, %(bbox)s,
                    %(text_raw)s, %(text_clean)s, %(is_retrieval_eligible)s, %(metadata)s
                )
                ON CONFLICT (document_id, docling_ref) DO NOTHING
            """, {
                **blk,
                "id": str(blk["id"]),
                "document_id": str(blk["document_id"]),
                "section_id": str(blk["section_id"]) if blk.get("section_id") else None,
                "bbox": json.dumps(blk["bbox"]) if blk.get("bbox") else None,
                "metadata": json.dumps(blk["metadata"]),
            })


def insert_figures(conn, figures: list[dict]):
    if not figures:
        return
    with conn.cursor() as cur:
        for fig in figures:
            cur.execute("""
                INSERT INTO figures (
                    id, document_id, section_id, docling_ref,
                    page_number, bbox, mime_type,
                    image_s3_uri, image_base64,
                    width_px, height_px, dpi, caption,
                    description_status, is_human_verified
                ) VALUES (
                    %(id)s, %(document_id)s, %(section_id)s, %(docling_ref)s,
                    %(page_number)s, %(bbox)s, %(mime_type)s,
                    %(image_s3_uri)s, %(image_base64)s,
                    %(width_px)s, %(height_px)s, %(dpi)s, %(caption)s,
                    %(description_status)s, %(is_human_verified)s
                )
                ON CONFLICT (document_id, docling_ref) DO NOTHING
            """, {
                **fig,
                "id": str(fig["id"]),
                "document_id": str(fig["document_id"]),
                "section_id": str(fig["section_id"]) if fig.get("section_id") else None,
                "bbox": json.dumps(fig["bbox"]) if fig.get("bbox") else None,
            })


# ── Filename metadata extraction ────────────────────────────────────────────────

def parse_filename(filename: str) -> dict:
    """
    Extract document_name, version, page_start, page_end from a filename.
    Supports both formats:
      - {pipeline_id}_{document_name}_{version}_{start}_{end}.json  (new)
      - policy_v{version}_pages_{start}_{end}.json                  (legacy)
    """
    stem = Path(filename).stem

    # New format: {pipeline_id}_{document_name}_{version}_{start}_{end}
    new_re = re.match(r"^(\d+)_(.+)_([\d.]+)_(\d+)_(\d+)$", stem)
    if new_re:
        return {
            "pipeline_id": new_re.group(1),
            "document_name": new_re.group(2),
            "version": new_re.group(3),
            "page_start": int(new_re.group(4)),
            "page_end": int(new_re.group(5)),
        }

    # Legacy format: policy_v{version}_pages_{start}_{end}
    old_re = re.match(r"^policy_v([\d.]+)_pages_(\d+)_(\d+)$", stem)
    if old_re:
        return {
            "pipeline_id": "legacy",
            "document_name": "policy",
            "version": old_re.group(1),
            "page_start": int(old_re.group(2)),
            "page_end": int(old_re.group(3)),
        }

    return {
        "pipeline_id": "unknown",
        "document_name": stem,
        "version": "0.0",
        "page_start": 0,
        "page_end": 0,
    }


# ── Derive S3 key for a local file ─────────────────────────────────────────────

def derive_s3_key(meta: dict, filename: str) -> str:
    """Build the expected S3 key for the JSON file based on metadata."""
    return (
        f"tenants/default/documents/{meta['document_name']}"
        f"/v{meta['version']}/docling/{filename}"
    )


# ── Main processing loop ────────────────────────────────────────────────────────

def process_file(
    json_path: Path,
    conn,
    s3,
) -> None:
    """Process a single Docling JSON file and persist to Postgres."""
    log.info("Processing: %s", json_path.name)

    with open(json_path, encoding="utf-8") as fh:
        docling_json = json.load(fh)

    meta = parse_filename(json_path.name)
    json_s3_key = derive_s3_key(meta, json_path.name)

    origin = docling_json.get("origin", {})
    pages = docling_json.get("pages", {})
    total_pages = len(pages) if isinstance(pages, dict) else len(pages)

    # ── 1. Upsert document row ──
    doc_row = {
        "id": str(uuid4()),
        "pipeline_id": meta["pipeline_id"],
        "document_name": meta["document_name"],
        "version": meta["version"],
        "original_filename": origin.get("filename"),
        "binary_hash": origin.get("binary_hash"),
        "mime_type": origin.get("mimetype", "application/pdf"),
        "docling_json_s3_uri": f"s3://{S3_BUCKET}/{json_s3_key}",
        "total_pages": total_pages,
        "page_start": meta["page_start"],
        "page_end": meta["page_end"],
        "status": "normalizing",
    }
    doc_id = upsert_document(conn, doc_row)
    conn.commit()
    log.info("  Document id=%s  pages %s-%s", doc_id, meta["page_start"], meta["page_end"])

    # ── Build resolver ──
    resolve = build_resolver(docling_json)
    body_children = (docling_json.get("body") or {}).get("children", [])

    # ── 2. Pass 1: sections ──
    sections = build_sections(doc_id, body_children, resolve)
    log.info("  Sections found: %d", len(sections))

    # ── 3. Pass 2: blocks + figures ──
    blocks, figures = build_blocks_and_figures(
        doc_id, body_children, resolve, sections, docling_json, s3, json_s3_key
    )
    log.info("  Blocks: %d  Figures: %d", len(blocks), len(figures))

    # ── 4. Backfill section page ranges ──
    backfill_section_pages(sections, blocks)

    # ── 5. Persist ──
    insert_sections(conn, sections)
    insert_blocks(conn, blocks)
    insert_figures(conn, figures)

    # ── 6. Update document status ──
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE documents SET status = 'normalized', updated_at = now() WHERE id = %s",
            (str(doc_id),)
        )
    conn.commit()
    log.info("  Done: %s", json_path.name)


def main():
    parser = argparse.ArgumentParser(
        description="Parse Docling JSON files from local Outputs/ directory into PostgreSQL."
    )
    parser.add_argument(
        "--outputs-dir", default="Outputs",
        help="Local directory containing Docling JSON files (default: Outputs)"
    )
    parser.add_argument(
        "--pattern", default="*.json",
        help="Glob pattern to match JSON files (default: *.json)"
    )
    args = parser.parse_args()

    outputs_dir = Path(args.outputs_dir)
    json_files = sorted(outputs_dir.glob(args.pattern))
    if not json_files:
        log.error("No JSON files found in %s", outputs_dir)
        sys.exit(1)

    log.info("Found %d JSON file(s) to process", len(json_files))

    s3 = _s3_client()

    with psycopg.connect(DATABASE_URL, autocommit=False) as conn:
        for path in json_files:
            try:
                process_file(path, conn, s3)
            except Exception as exc:
                conn.rollback()
                log.error("Failed to process %s: %s", path.name, exc, exc_info=True)

    log.info("All files processed.")


if __name__ == "__main__":
    main()
