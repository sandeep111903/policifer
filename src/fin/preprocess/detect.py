import hashlib
import io
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Optional
import boto3
import psycopg
from psycopg.rows import dict_row
from botocore.exceptions import ClientError
from dotenv import load_dotenv
try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None  # type: ignore

try:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload
except ImportError:
    service_account = None  # type: ignore
    build = None  # type: ignore
    MediaIoBaseDownload = None  # type: ignore

from src.fin.extraction.scale_period import normalize_period
from src.fin.mapping.assemble import resolve_field_alias

load_dotenv()
logger = logging.getLogger(__name__)

DUTCH_STOPWORDS = {"van", "het", "de", "en", "in", "op", "voor", "met", "te", "om", "jaarrekening", "jaarverslag", "activa", "passiva", "overige"}
ENGLISH_STOPWORDS = {"the", "and", "of", "to", "in", "for", "with", "financial", "annual", "report", "assets", "liabilities", "statement", "company"}

DOCUMENT_CATEGORIES: dict[str, dict[str, str]] = {
    "ANNUAL_REPORT": {
        "category": "Annual accounts",
        "description": "Signed annual accounts, audited or compiled",
    },
    "MGMT_ACCOUNTS": {
        "category": "Interim figures",
        "description": "Year-to-date, quarterly or monthly management figures",
    },
    "TRADING_UPDATE": {
        "category": "Interim figures",
        "description": "Year-to-date, quarterly or monthly management figures",
    },
    "LE": {
        "category": "Latest estimate",
        "description": "Expected result for the current year",
    },
    "BUSINESS_PLAN": {
        "category": "Business plan",
        "description": "Strategy, turnaround plan, assumptions behind the forecast",
    },
    "TRANSACTION_DATA": {
        "category": "Transaction data",
        "description": "Account statements or transaction export used by the risk model",
    },
    "PROJECTION": {
        "category": "FinancialForecast",
        "description": "Forecast P&L, balance sheet and cash flow, one file per scenario",
    },
    "TAX_RETURN": {
        "category": "Annual accounts",
        "description": "Signed annual accounts, audited or compiled",
    },
    "SUPPORTING_DOCUMENT": {
        "category": "Supporting document",
        "description": "Supporting schedules, debtor ageing lists, debt schedules, meeting transcripts, email conversations, and waivers",
    },
    "OTHER": {
        "category": "Supporting document",
        "description": "Supporting schedules, debtor ageing lists, debt schedules, meeting transcripts, email conversations, and waivers",
    },
}


def get_document_category_info(doc_class: Optional[str]) -> tuple[str, str]:
    """Returns (document_category, document_category_description) for a doc_class code."""
    info = DOCUMENT_CATEGORIES.get((doc_class or "ANNUAL_REPORT").upper(), DOCUMENT_CATEGORIES["ANNUAL_REPORT"])
    return info["category"], info["description"]


def _split_camel_and_normalize(text: str) -> str:
    """Splits CamelCase identifiers and normalizes separators to single spaces."""
    if not text:
        return ""
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return re.sub(r"[\s._-]+", " ", spaced.lower()).strip()


def classify_document_category(
    file_name: str,
    sample_text: str = "",
    periods: Optional[list[str]] = None,
) -> tuple[str, str, str]:
    """
    Classifies a financial document into one of the 7 categories:
      - Annual accounts (Signed or draft annual accounts, audited or compiled) -> ANNUAL_REPORT
      - Interim figures (Year-to-date, quarterly or monthly management figures) -> MGMT_ACCOUNTS
      - Latest estimate (Expected result for the current year) -> LE
      - Business plan (Strategy, turnaround plan, assumptions behind the forecast) -> BUSINESS_PLAN
      - Transaction data (Account statements or transaction export used by the risk model) -> TRANSACTION_DATA
      - FinancialForecast (Forecast P&L, balance sheet and cash flow, one file per scenario) -> PROJECTION
      - Supporting document (Debt schedules, debtor ageing lists, waivers, meeting transcripts, email threads) -> OTHER

    Returns: (doc_class, document_category, document_category_description)
    """
    fname = _split_camel_and_normalize(file_name or "")
    text_head = _split_camel_and_normalize((sample_text or "")[:3000])
    raw_head_lower = (sample_text or "")[:3000].lower()
    combined = f"{fname} {text_head}"

    # 1. Transaction data
    if re.search(
        r"\b(bank\s+transaction\s+data|transaction\s+(?:data|export|history)|account\s+statements?|"
        r"bank\s+statements?|rekeningafschrift(?:en)?|transactieoverzicht|mutatieoverzicht|"
        r"camt\s*053|mt\s*940)\b",
        combined,
    ):
        cat, desc = get_document_category_info("TRANSACTION_DATA")
        return "TRANSACTION_DATA", cat, desc

    # 2. Supporting document (debt schedule, debtor ageing, waiver, meeting transcript, email thread, other supporting)
    has_email_headers = bool(
        re.search(r"\bfrom\s*:.*?\bto\s*:.*?\bsubject\s*:", raw_head_lower, re.DOTALL)
        or re.search(r"\bvan\s*:.*?\baan\s*:.*?\bonderwerp\s*:", raw_head_lower, re.DOTALL)
    )
    if (
        re.search(
            r"\b(debt\s+schedule|lease\s+schedule|repayment\s+schedule|leningoverzicht|aflossingsschema|"
            r"debtor\s+age?ing(?:\s+list)?|age?ing\s+list|debiteurenlijst|ouderdomsanalyse|"
            r"waiver\s+(?:evidence|request|letter)|dispensatieverzoek|"
            r"meeting\s+transcript|interview\s+transcript|gespreksverslag|klantgesprek|"
            r"email\s+(?:thread|conversation|summary|exchange)|mailwisseling|"
            r"other\s+supporting|supporting\s+document|marketing\s+brochure)\b",
            combined,
        )
        or has_email_headers
        or (file_name or "").lower().endswith((".eml", ".msg"))
    ):
        cat, desc = get_document_category_info("OTHER")
        return "OTHER", cat, desc

    # 3. Business plan
    if re.search(
        r"\b(business\s*plan|ondernemingsplan|turnaround\s+plan|herstructureringsplan|"
        r"strategic\s+plan|strategisch\s+plan)\b",
        fname,
    ) or (
        re.search(r"\b(business\s+plan|ondernemingsplan|turnaround\s+plan)\b", text_head)
        and not re.search(r"\b(annual\s+report|annual\s+accounts|jaarrekening|jaarverslag|interim)\b", fname)
    ):
        cat, desc = get_document_category_info("BUSINESS_PLAN")
        return "BUSINESS_PLAN", cat, desc

    # 4. Latest estimate (Expected result for the current year)
    if re.search(
        r"\b(latest\s+estimate|expected\s+result|verwacht\s+resultaat|"
        r"full\s+year\s+estimate|prognose\s+huidig\s+jaar|le\s+20\d{2})\b",
        combined,
    ):
        cat, desc = get_document_category_info("LE")
        return "LE", cat, desc

    # 5. FinancialForecast (Forecast P&L, balance sheet and cash flow, one file per scenario)
    if re.search(
        r"\b(financial\s*forecast|forecast|projection|meerjarenprognose|prognose|scenario\s+model)\b",
        fname,
    ) and not re.search(r"\b(annual\s+report|annual\s+accounts|jaarrekening|jaarverslag|interim)\b", fname):
        cat, desc = get_document_category_info("PROJECTION")
        return "PROJECTION", cat, desc

    # 6. Interim figures (Year-to-date, quarterly or monthly management figures)
    if (
        re.search(
            r"\b(interim|interim\s+figures|h\s*1|h\s*2|1\s*h|2\s*h|q\s*1|q\s*2|q\s*3|q\s*4|"
            r"half\s*year|halfjaar|kwartaal|trading\s+update|management\s+(?:accounts|figures)|"
            r"tussentijdse|ytd|year\s+to\s+date|monthly|maandcijfers)\b",
            fname,
        )
        or any(
            str(p).upper().startswith(("H1", "H2", "Q1", "Q2", "Q3", "Q4", "YTD", "M"))
            for p in (periods or [])
        )
    ):
        cat, desc = get_document_category_info("MGMT_ACCOUNTS")
        return "MGMT_ACCOUNTS", cat, desc

    # 7. Default: Annual accounts (Signed annual accounts, audited or compiled)
    cat, desc = get_document_category_info("ANNUAL_REPORT")
    return "ANNUAL_REPORT", cat, desc


def build_case_documents_and_job_summaries(
    conn: psycopg.Connection,
    tenant_id: str,
    case_id: str,
    target_document_id: Optional[str] = None,
) -> dict[str, dict[str, Any]]:
    """
    Computes rich ingestion metadata for every document in (tenant_id, case_id):
      - periods (sorted descending list of periods identified in the document)
      - document_category & document_category_description (one of the 6 categories)
      - doc_class
      - total_pages
      - fields_found_count, fields_found, fields_by_period
      - average_confidence
      - has_cross_document_conflict & cross_document_conflicts
    Returns a map: {document_id_str: summary_dict}
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id::text AS document_id, file_name, doc_class, language,
                   page_count, fiscal_year, s3_uris, created_at
            FROM fin.documents
            WHERE tenant_id = %s AND case_id = %s
            ORDER BY created_at ASC
            """,
            (tenant_id, case_id),
        )
        doc_rows = cur.fetchall()

        if not doc_rows:
            return {}

        cur.execute(
            """
            SELECT fv.document_id::text AS document_id,
                   fv.field_id,
                   fv.period,
                   fv.value,
                   fv.confidence,
                   d.file_name,
                   d.doc_class,
                   fv.created_at
            FROM fin.field_values fv
            JOIN fin.documents d ON fv.document_id = d.id
            WHERE d.tenant_id = %s AND d.case_id = %s
            ORDER BY
                CASE d.doc_class
                    WHEN 'ANNUAL_REPORT' THEN 1
                    WHEN 'LE' THEN 2
                    WHEN 'MGMT_ACCOUNTS' THEN 3
                    WHEN 'TRADING_UPDATE' THEN 3
                    WHEN 'PROJECTION' THEN 4
                    WHEN 'BUSINESS_PLAN' THEN 5
                    WHEN 'TRANSACTION_DATA' THEN 6
                    ELSE 7
                END ASC,
                fv.created_at ASC
            """,
            (tenant_id, case_id),
        )
        fv_rows = cur.fetchall()

    # Map document info
    docs_by_id: dict[str, dict[str, Any]] = {}
    for d in doc_rows:
        did = d["document_id"]
        # Determine category (re-evaluating filename if doc_class was left at default)
        raw_doc_class = d.get("doc_class") or "ANNUAL_REPORT"
        inferred_class, cat_name, cat_desc = classify_document_category(d.get("file_name") or "")
        effective_class = inferred_class if raw_doc_class == "ANNUAL_REPORT" and inferred_class != "ANNUAL_REPORT" else raw_doc_class
        cat_name, cat_desc = get_document_category_info(effective_class)
        docs_by_id[did] = {
            **d,
            "doc_class": effective_class,
            "document_category": cat_name,
            "document_category_description": cat_desc,
        }

    # Track per-document extracted fields and cross-document values per (period, canonical_field_id)
    doc_periods: dict[str, set[str]] = {did: set() for did in docs_by_id}
    doc_fields_set: dict[str, set[str]] = {did: set() for did in docs_by_id}
    doc_fields_by_period: dict[str, dict[str, set[str]]] = {did: {} for did in docs_by_id}
    doc_confidences: dict[str, list[float]] = {did: [] for did in docs_by_id}

    # (period, fid) -> list of {"document_id": did, "value": float, "file_name": str, "category": str}
    cross_doc_map: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for r in fv_rows:
        did = r["document_id"]
        if did not in docs_by_id:
            continue
        p = normalize_period(r["period"])
        fid, _ = resolve_field_alias(r["field_id"])
        val = float(r["value"]) if r["value"] is not None else None
        conf = float(r["confidence"]) if r.get("confidence") is not None else None

        doc_periods[did].add(p)
        if val is not None:
            doc_fields_set[did].add(fid)
            doc_fields_by_period[did].setdefault(p, set()).add(fid)
            if conf is not None:
                doc_confidences[did].append(conf)

            key = (p, fid)
            entries = cross_doc_map.setdefault(key, [])
            # Record first occurrence per document for this (period, fid)
            if not any(e["document_id"] == did for e in entries):
                entries.append(
                    {
                        "document_id": did,
                        "value": val,
                        "file_name": docs_by_id[did]["file_name"],
                        "document_category": docs_by_id[did]["document_category"],
                    }
                )

    # Identify cross-document conflicts per document
    doc_conflicts: dict[str, list[dict[str, Any]]] = {did: [] for did in docs_by_id}
    for (p, fid), entries in cross_doc_map.items():
        if len(entries) < 2:
            continue
        winner = entries[0]  # First in precedence order
        for entry in entries:
            did = entry["document_id"]
            val_this = entry["value"]
            for other in entries:
                if other["document_id"] == did:
                    continue
                val_other = other["value"]
                denom = max(abs(val_this), abs(val_other), 1.0)
                if abs(val_this - val_other) / denom > 0.005:
                    doc_conflicts[did].append(
                        {
                            "field_id": fid,
                            "period": p,
                            "document_value": val_this,
                            "conflicting_document_id": other["document_id"],
                            "conflicting_document_name": other["file_name"],
                            "conflicting_document_category": other["document_category"],
                            "conflicting_value": val_other,
                            "selected_value": winner["value"],
                            "selected_document_id": winner["document_id"],
                            "resolution": (
                                f"Selected {winner['value']:,.2f} from '{winner['file_name']}' "
                                f"({winner['document_category']}) based on document category precedence."
                            ),
                        }
                    )

    summaries: dict[str, dict[str, Any]] = {}
    for did, dinfo in docs_by_id.items():
        if target_document_id and did != str(target_document_id):
            continue
        periods_sorted = sorted(doc_periods[did], reverse=True)
        if not periods_sorted and dinfo.get("fiscal_year"):
            periods_sorted = [normalize_period(dinfo["fiscal_year"])]

        # Re-check if periods indicate Interim figures
        if dinfo["doc_class"] == "ANNUAL_REPORT" and any(
            str(p).upper().startswith(("H1", "H2", "Q1", "Q2", "Q3", "Q4", "YTD", "M"))
            for p in periods_sorted
        ):
            dinfo["doc_class"] = "MGMT_ACCOUNTS"
            dinfo["document_category"], dinfo["document_category_description"] = get_document_category_info("MGMT_ACCOUNTS")

        fields_sorted = sorted(doc_fields_set[did])
        fbp = {
            p_k: sorted( doc_fields_by_period[did].get(p_k, set()) )
            for p_k in periods_sorted
            if p_k in doc_fields_by_period[did]
        }
        confs = doc_confidences[did]
        avg_conf = round(sum(confs) / len(confs), 4) if confs else None
        conflicts = doc_conflicts[did]

        summaries[did] = {
            "document_id": did,
            "file_name": dinfo["file_name"],
            "periods": periods_sorted,
            "document_category": dinfo["document_category"],
            "document_category_description": dinfo["document_category_description"],
            "doc_class": dinfo["doc_class"],
            "total_pages": dinfo["page_count"],
            "fields_found_count": len(fields_sorted),
            "fields_found": fields_sorted,
            "fields_by_period": fbp,
            "average_confidence": avg_conf,
            "has_cross_document_conflict": len(conflicts) > 0,
            "cross_document_conflicts": conflicts,
        }

    return summaries

class DocumentDetector:
    def __init__(self, sa_path: str = "secrets/policifer-7efb48c1f055.json"):
        self.sa_path = sa_path
        self._drive_service = None
        self._s3_client = None

    def _get_s3(self):
        if not self._s3_client:
            self._s3_client = boto3.client(
                "s3",
                region_name=os.environ.get("AWS_DEFAULT_REGION", "eu-north-1"),
                aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID"),
                aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY"),
            )
        return self._s3_client

    def _find_matching_s3_key(
        self,
        candidate_keys: list[str],
        file_name: str,
        case_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Matches a requested file_name against S3 keys, handling:
        1. Exact match (case-insensitive)
        2. Pega timestamp pattern: <case_id>_<stem>_<timestamp>.<ext>
        3. Pega prefix without timestamp: <case_id>_<stem>.<ext>
        4. Timestamp suffix without case_id: <stem>_<timestamp>.<ext>
        5. Space/underscore/dash variations
        6. Fuzzy normalized stem containment with case_id
        """
        stem = Path(file_name).stem
        ext = Path(file_name).suffix
        clean_ext = ext if ext else ".pdf"

        # 1. Exact match (case-insensitive)
        for k in candidate_keys:
            b = Path(k).name
            if b.lower() == file_name.lower():
                return k

        # 2. Pega timestamp patterns (e.g. C-24003_SKE.-H1-2026-Results_20261019141718.pdf)
        patterns = []
        flexible_stem = re.escape(stem).replace(r"\ ", r"[\s_-]")

        if case_id:
            clean_case = re.escape(case_id.strip())
            patterns.extend([
                # Strict: <case_id>_<stem>_<digits>.<ext>
                re.compile(rf"^{clean_case}_{re.escape(stem)}_\d+{re.escape(clean_ext)}$", re.IGNORECASE),
                # <case_id>_<stem>.<ext>
                re.compile(rf"^{clean_case}_{re.escape(stem)}{re.escape(clean_ext)}$", re.IGNORECASE),
                # Flexible spaces/separators with timestamp
                re.compile(rf"^{clean_case}[_-]{flexible_stem}[_-]\d+{re.escape(clean_ext)}$", re.IGNORECASE),
                # Flexible spaces/separators without timestamp
                re.compile(rf"^{clean_case}[_-]{flexible_stem}{re.escape(clean_ext)}$", re.IGNORECASE),
            ])

        # Without case_id in filename, but with timestamp suffix
        patterns.extend([
            re.compile(rf"^{re.escape(stem)}_\d+{re.escape(clean_ext)}$", re.IGNORECASE),
            re.compile(rf"^{flexible_stem}[_-]\d+{re.escape(clean_ext)}$", re.IGNORECASE),
        ])

        for pat in patterns:
            matched = []
            for k in candidate_keys:
                b = Path(k).name
                if pat.match(b):
                    matched.append(k)
            if matched:
                matched.sort(reverse=True)  # Newest timestamp first
                return matched[0]

        # 3. Fuzzy normalized alphanumeric stem containment
        norm_stem = re.sub(r"[^a-zA-Z0-9]", "", stem.lower())
        if norm_stem:
            fuzzy_matched = []
            for k in candidate_keys:
                b = Path(k).name
                norm_b = re.sub(r"[^a-zA-Z0-9]", "", b.lower())
                if case_id and case_id.lower() not in b.lower():
                    continue
                if norm_stem in norm_b:
                    fuzzy_matched.append(k)
            if fuzzy_matched:
                fuzzy_matched.sort(reverse=True)
                return fuzzy_matched[0]

        return None

    def download_from_s3(
        self,
        local_path: Path,
        tenant_id: str = "default",
        case_id: Optional[str] = None,
        bucket: Optional[str] = None,
        s3_key: Optional[str] = None,
    ) -> tuple[Path, str]:
        """
        Downloads a PDF document from S3 bucket:
        s3://<bucket>/tenants/<tenant_id>/documents/fin_docs/<file_name>
        Automatically resolves Pega naming conventions:
        <case_id>_<file_name_stem>_<timestamp>.<ext>
        Returns (local_path, s3_uri).
        """
        local_path.parent.mkdir(parents=True, exist_ok=True)
        file_name = local_path.name

        raw_bucket = (bucket or os.environ.get("S3_PROCESSING_BUCKET") or "policifer-rag-processing-dev").strip()
        # Handle if bucket was passed as 'policifer-rag-processing-dev/tenants/...'
        if "/" in raw_bucket:
            parts = raw_bucket.split("/", 1)
            s3_bucket = parts[0]
            if not s3_key:
                s3_key = parts[1]
        else:
            s3_bucket = raw_bucket

        default_prefix = f"tenants/{tenant_id}/documents/fin_docs"
        if not s3_key:
            resolved_key = f"{default_prefix}/{file_name}"
        else:
            s3_key = s3_key.strip().lstrip("/")
            if s3_key.startswith(f"s3://{s3_bucket}/"):
                s3_key = s3_key[len(f"s3://{s3_bucket}/"):]
            known_exts = (".pdf", ".xlsx", ".xls", ".csv", ".eml", ".msg", ".txt", ".docx", ".zip")
            if s3_key.endswith("/") or not s3_key.lower().endswith(known_exts):
                resolved_key = f"{s3_key.rstrip('/')}/{file_name}"
            else:
                resolved_key = s3_key

        s3 = self._get_s3()
        s3_uri = f"s3://{s3_bucket}/{resolved_key}"

        def _target_for_key(key: str) -> Path:
            key_ext = Path(key).suffix
            if key_ext and not local_path.suffix:
                return local_path.with_suffix(key_ext)
            return local_path

        # 1. Attempt direct download if exact key exists
        try:
            target_path = _target_for_key(resolved_key)
            logger.info(f"Downloading from S3: {s3_uri} -> {target_path}...")
            s3.download_file(s3_bucket, resolved_key, str(target_path))
            logger.info(f"S3 download complete: {target_path} ({target_path.stat().st_size} bytes)")
            return target_path, s3_uri
        except ClientError as e:
            err_code = e.response.get("Error", {}).get("Code", "")
            if err_code not in ("404", "NoSuchKey", "403"):
                raise

        # 2. Key was not found directly - search under prefix for matching Pega files
        logger.info(f"Direct key '{resolved_key}' not found; searching for matching Pega files under {default_prefix}/...")
        prefix_search = f"{default_prefix}/"
        resp = s3.list_objects_v2(Bucket=s3_bucket, Prefix=prefix_search)
        available_keys = [obj["Key"] for obj in resp.get("Contents", []) if not obj["Key"].endswith("/")]

        matched_key = self._find_matching_s3_key(
            candidate_keys=available_keys,
            file_name=file_name,
            case_id=case_id,
        )

        if matched_key:
            target_path = _target_for_key(matched_key)
            logger.info(f"Resolved Pega S3 file: '{matched_key}' for requested '{file_name}' (case: {case_id})")
            s3.download_file(s3_bucket, matched_key, str(target_path))
            resolved_s3_uri = f"s3://{s3_bucket}/{matched_key}"
            logger.info(f"S3 download complete: {target_path} ({target_path.stat().st_size} bytes)")
            return target_path, resolved_s3_uri

        raise FileNotFoundError(
            f"File '{file_name}' (case: {case_id}) not found at {s3_uri}. "
            f"Available files in s3://{s3_bucket}/{prefix_search}: {available_keys}"
        )

    def _get_drive(self):
        if not self._drive_service:
            if "GOOGLE_SA_JSON" in os.environ and os.environ["GOOGLE_SA_JSON"].strip():
                sa_info = json.loads(os.environ["GOOGLE_SA_JSON"])
            elif Path(self.sa_path).exists():
                with open(self.sa_path, "r", encoding="utf-8") as f:
                    sa_info = json.load(f)
            else:
                raise FileNotFoundError(
                    f"Neither GOOGLE_SA_JSON environment variable nor service account file '{self.sa_path}' was found."
                )
            creds = service_account.Credentials.from_service_account_info(
                sa_info, scopes=["https://www.googleapis.com/auth/drive"]
            )
            self._drive_service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return self._drive_service

    def download_from_drive(self, file_id: str, local_path: Path) -> Path:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        if local_path.exists() and local_path.stat().st_size > 0:
            logger.info(f"File already exists locally at {local_path}")
            return local_path

        drive = self._get_drive()
        logger.info(f"Downloading Drive file {file_id} to {local_path}...")
        request = drive.files().get_media(fileId=file_id, supportsAllDrives=True)
        with open(local_path, "wb") as f:
            downloader = MediaIoBaseDownload(f, request)
            done = False
            while not done:
                status, done = downloader.next_chunk()
                if status:
                    logger.info(f"Download progress: {int(status.progress() * 100)}%")
        logger.info(f"Download complete: {local_path}")
        return local_path

    def analyze_pdf(self, pdf_path: Path) -> dict:
        """
        Analyzes a financial document (.pdf, .xlsx, .csv, .eml/.txt):
        sha256, page_count (or sheet count), text layer presence, language,
        document_category, and draft/concept status.
        """
        hasher = hashlib.sha256()
        with open(pdf_path, "rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        sha256_hash = hasher.hexdigest()

        suffix = pdf_path.suffix.lower()
        extracted_text = ""
        page_count = 1
        has_text_layer = True

        if suffix in (".xlsx", ".xls"):
            try:
                import openpyxl
                wb = openpyxl.load_workbook(str(pdf_path), data_only=True, read_only=True)
                page_count = max(len(wb.sheetnames), 1)
                sample_chunks = [ " ".join(wb.sheetnames) ]
                for sheet_name in wb.sheetnames[:4]:
                    ws = wb[sheet_name]
                    for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                        if r_idx >= 40:
                            break
                        row_str = " ".join(str(cell) for cell in row if cell is not None)
                        if row_str.strip():
                            sample_chunks.append(row_str.strip())
                wb.close()
                extracted_text = "\n".join(sample_chunks)
            except Exception as exc:
                logger.warning(f"Failed to sample XLSX {pdf_path.name}: {exc}")
        elif suffix == ".csv":
            try:
                raw_text = pdf_path.read_text(encoding="utf-8", errors="ignore")
                lines = raw_text.splitlines()[:60]
                extracted_text = "\n".join(lines)
                page_count = 1
            except Exception as exc:
                logger.warning(f"Failed to sample CSV {pdf_path.name}: {exc}")
        elif suffix in (".eml", ".msg", ".txt"):
            try:
                extracted_text = pdf_path.read_text(encoding="utf-8", errors="ignore")[:10000]
                page_count = 1
            except Exception as exc:
                logger.warning(f"Failed to sample text/email {pdf_path.name}: {exc}")
        else:
            reader = PdfReader(str(pdf_path))
            page_count = len(reader.pages)
            sample_pages = min(page_count, 10)
            pages_with_text = 0
            for i in range(sample_pages):
                page_text = reader.pages[i].extract_text() or ""
                if len(page_text.strip()) > 50:
                    pages_with_text += 1
                extracted_text += " " + page_text
            has_text_layer = (pages_with_text / max(sample_pages, 1)) >= 0.5

        # Detect language
        words = set(re.findall(r"[a-zA-Z]+", extracted_text.lower()))
        nl_count = len(words.intersection(DUTCH_STOPWORDS))
        en_count = len(words.intersection(ENGLISH_STOPWORDS))
        detected_language = "nl" if nl_count >= en_count else "en"

        doc_class, doc_category, doc_category_desc = classify_document_category(
            pdf_path.name, extracted_text
        )

        # G4: Detect draft / concept status for annual accounts
        norm_combined = f"{_split_camel_and_normalize(pdf_path.name)} {extracted_text[:2000].lower()}"
        is_draft = bool(re.search(r"\b(draft|concept|ontwerp|voorlopig|unaudited)\b", norm_combined))

        return {
            "file_name": pdf_path.name,
            "sha256": sha256_hash,
            "page_count": page_count,
            "has_text_layer": has_text_layer,
            "language": detected_language,
            "doc_class": doc_class,
            "document_category": doc_category,
            "document_category_description": doc_category_desc,
            "is_draft": is_draft,
            "assurance_type_hint": "NONE" if is_draft else None,
            "sample_text_preview": extracted_text[:500].strip(),
        }
