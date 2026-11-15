"""
registry.py

Database-backed Canonical Financial Field Registry seeded from config/fin/canonical_fields.yaml
and config/fin/synonyms/*.yaml.
Allows Pega UI users to perform full CRUD (Create, Read, Update, Delete, Bulk Sync, Reset)
on canonical fields, captures document_category so the pipeline knows which document category
to search, and automatically generates Dutch (NL) and English (EN) synonyms via Lite LLM.
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Optional
import psycopg
from psycopg.rows import dict_row
import yaml

logger = logging.getLogger(__name__)

VALID_DOCUMENT_CATEGORIES = {
    "Annual accounts",
    "Interim figures",
    "Latest estimate",
    "Business plan",
    "Transaction data",
    "FinancialForecast",
    "Supporting document",
    "All",
}


def _parse_synonym_input(val: Any) -> list[str]:
    """Normalizes a synonym input (either a list of strings or a comma-separated string) into a clean list of strings."""
    if val is None:
        return []
    if isinstance(val, str):
        return [s.strip() for s in val.split(",") if s.strip()]
    if isinstance(val, (list, tuple, set)):
        out: list[str] = []
        for item in val:
            if isinstance(item, str) and "," in item:
                out.extend(s.strip() for s in item.split(",") if s.strip())
            elif str(item).strip():
                out.append(str(item).strip())
        return out
    return []


def _camel_to_label(field_id: str) -> str:
    """Converts a camelCase field_id (e.g. 'otherOperatingExpenses') into 'Other Operating Expenses'."""
    clean = field_id.replace(".", " ").replace("_", " ")
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", clean)
    return spaced.strip().title()


def normalize_document_category(cat: Optional[str]) -> str:
    """Normalizes a user-supplied document_category string to one of the canonical categories."""
    if not cat or not str(cat).strip():
        return "Annual accounts"
    raw = str(cat).strip()
    lower = raw.lower()
    mapping = {
        "annual accounts": "Annual accounts",
        "annual_report": "Annual accounts",
        "interim figures": "Interim figures",
        "mgmt_accounts": "Interim figures",
        "trading_update": "Interim figures",
        "latest estimate": "Latest estimate",
        "le": "Latest estimate",
        "business plan": "Business plan",
        "business_plan": "Business plan",
        "transaction data": "Transaction data",
        "transaction_data": "Transaction data",
        "financialforecast": "FinancialForecast",
        "financial forecast": "FinancialForecast",
        "projection": "FinancialForecast",
        "supporting document": "Supporting document",
        "supporting_document": "Supporting document",
        "supporting": "Supporting document",
        "all": "All",
    }
    return mapping.get(lower, raw if raw in VALID_DOCUMENT_CATEGORIES else "Annual accounts")


def generate_bilingual_synonyms(
    field_id: str,
    definition: str,
    document_category: str = "Annual accounts",
    label: Optional[str] = None,
) -> dict[str, list[str]]:
    """
    Calls Lite LLM via LLMGateway ('generate_synonyms' task) to generate Dutch (synonyms_nl)
    and English (synonyms_en) financial statement line-item synonyms from the field_id,
    mandatory definition/description, and target document_category.
    Returns strictly: {"synonyms_nl": [...], "synonyms_en": [...]}
    """
    lbl = label or _camel_to_label(field_id)
    fallback_en = list(dict.fromkeys([lbl.lower(), field_id.lower()]))
    fallback_nl = [lbl.lower()]

    root_dir = Path(__file__).resolve().parent.parent.parent.parent
    prompt_candidates = [
        Path("prompts/fin/generate-synonyms-v1.0.txt"),
        Path("/root/prompts/fin/generate-synonyms-v1.0.txt"),
        root_dir / "prompts" / "fin" / "generate-synonyms-v1.0.txt",
    ]
    system_prompt = (
        "You are an expert Dutch GAAP and IFRS financial statement analyst. "
        "Return ONLY JSON with keys 'synonyms_nl' and 'synonyms_en' containing 5 to 10 "
        "lowercase line-item labels in Dutch and English."
    )
    for pc in prompt_candidates:
        if pc.exists():
            system_prompt = pc.read_text(encoding="utf-8")
            break

    user_msg = (
        f"Field ID: {field_id}\n"
        f"Label: {lbl}\n"
        f"Document Category: {document_category}\n"
        f"Mandatory Definition / Description: {definition}"
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_msg},
    ]
    schema = {
        "type": "object",
        "required": ["synonyms_nl", "synonyms_en"],
        "properties": {
            "synonyms_nl": {
                "type": "array",
                "items": {"type": "string"},
            },
            "synonyms_en": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
    }

    try:
        from src.fin.llm.gateway import LLMGateway
        gateway = LLMGateway()
        parsed, _, _ = gateway.complete_structured(
            "generate_synonyms", messages, schema=schema, max_retries=1
        )
        raw_nl = parsed.get("synonyms_nl") or []
        raw_en = parsed.get("synonyms_en") or []
        clean_nl = list(
            dict.fromkeys(
                s.strip().lower() for s in raw_nl if isinstance(s, str) and s.strip()
            )
        )
        clean_en = list(
            dict.fromkeys(
                s.strip().lower() for s in raw_en if isinstance(s, str) and s.strip()
            )
        )
        if lbl.lower() not in clean_en:
            clean_en.append(lbl.lower())
        return {
            "synonyms_nl": clean_nl or fallback_nl,
            "synonyms_en": clean_en or fallback_en,
        }
    except Exception as e:
        logger.warning(f"Lite LLM synonym generation fallback for '{field_id}': {e}")
        return {
            "synonyms_nl": fallback_nl,
            "synonyms_en": fallback_en,
        }


def load_yaml_baseline() -> tuple[dict[str, Any], dict[str, list[str]], dict[str, list[str]]]:
    """
    Loads the baseline canonical_fields.yaml plus nl_dutchgaap.yaml and en_ifrs.yaml synonyms.
    Returns: (canonical_cfg, nl_synonyms, en_synonyms)
    """
    root_dir = Path(__file__).resolve().parent.parent.parent.parent
    canon_candidates = [
        Path("config/fin/canonical_fields.yaml"),
        Path("/root/config/fin/canonical_fields.yaml"),
        root_dir / "config" / "fin" / "canonical_fields.yaml",
    ]
    nl_candidates = [
        Path("config/fin/synonyms/nl_dutchgaap.yaml"),
        Path("/root/config/fin/synonyms/nl_dutchgaap.yaml"),
        root_dir / "config" / "fin" / "synonyms" / "nl_dutchgaap.yaml",
    ]
    en_candidates = [
        Path("config/fin/synonyms/en_ifrs.yaml"),
        Path("/root/config/fin/synonyms/en_ifrs.yaml"),
        root_dir / "config" / "fin" / "synonyms" / "en_ifrs.yaml",
    ]

    canonical_cfg: dict[str, Any] = {"version": "2.0", "fields": [], "derived_fields": []}
    for p in canon_candidates:
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                canonical_cfg = yaml.safe_load(f) or canonical_cfg
            break

    nl_syns: dict[str, list[str]] = {}
    for p in nl_candidates:
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
                nl_syns = data.get("synonyms", {}) or {}
            break

    en_syns: dict[str, list[str]] = {}
    for p in en_candidates:
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
                en_syns = data.get("synonyms", {}) or {}
            break

    return canonical_cfg, nl_syns, en_syns


class CanonicalFieldRegistry:
    def __init__(self, db_url: Optional[str] = None):
        self.db_url = db_url or os.environ.get("DATABASE_URL", "")

    def _get_conn(self) -> psycopg.Connection:
        if not self.db_url:
            raise RuntimeError("DATABASE_URL environment variable is not set")
        return psycopg.connect(self.db_url, row_factory=dict_row)

    def ensure_table_and_seed(self, conn: psycopg.Connection, tenant_id: str = "default") -> None:
        """
        Ensures fin.canonical_fields exists (with document_category) and seeds the baseline
        42 extracted + 11 derived fields for the given tenant_id if no rows exist yet.
        """
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS fin.canonical_fields (
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    field_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    field_type TEXT NOT NULL DEFAULT 'EXTRACTED',
                    document_category TEXT NOT NULL DEFAULT 'Annual accounts',
                    statement TEXT,
                    definition TEXT NOT NULL DEFAULT '',
                    sign TEXT NOT NULL DEFAULT 'positive',
                    unit TEXT NOT NULL DEFAULT 'EUR',
                    multi_row BOOLEAN NOT NULL DEFAULT FALSE,
                    required BOOLEAN NOT NULL DEFAULT FALSE,
                    used_for TEXT,
                    attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
                    formula TEXT,
                    synonyms_nl JSONB NOT NULL DEFAULT '[]'::jsonb,
                    synonyms_en JSONB NOT NULL DEFAULT '[]'::jsonb,
                    is_system BOOLEAN NOT NULL DEFAULT FALSE,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    display_order INTEGER NOT NULL DEFAULT 100,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (tenant_id, field_id)
                );
                ALTER TABLE fin.canonical_fields
                ADD COLUMN IF NOT EXISTS document_category TEXT NOT NULL DEFAULT 'Annual accounts';
                """
            )
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM fin.canonical_fields WHERE tenant_id = %s",
                (tenant_id,),
            )
            row = cur.fetchone()
            cnt = int(row["cnt"]) if row else 0

            if cnt == 0:
                self._seed_defaults_in_tx(cur, tenant_id)
                conn.commit()
            else:
                conn.commit()

    def _seed_defaults_in_tx(self, cur: psycopg.Cursor, tenant_id: str = "default") -> int:
        canonical_cfg, nl_syns, en_syns = load_yaml_baseline()
        order_idx = 1
        inserted = 0

        for f in canonical_cfg.get("fields", []):
            fid = f["id"]
            syns_nl = list(nl_syns.get(fid, []))
            syns_en = list(en_syns.get(fid, []))
            if fid == "netDebt.reported_value":
                syns_nl = syns_nl or list(nl_syns.get("netDebt", []))
                syns_en = syns_en or list(en_syns.get("netDebt", []))

            cur.execute(
                """
                INSERT INTO fin.canonical_fields (
                    tenant_id, field_id, label, field_type, document_category, statement, definition,
                    sign, unit, multi_row, required, used_for, attributes, formula,
                    synonyms_nl, synonyms_en, is_system, is_active, display_order, updated_at
                )
                VALUES (
                    %s, %s, %s, 'EXTRACTED', 'Annual accounts', %s, %s,
                    %s, %s, %s, %s, %s, %s::jsonb, NULL,
                    %s::jsonb, %s::jsonb, TRUE, TRUE, %s, NOW()
                )
                ON CONFLICT (tenant_id, field_id) DO UPDATE SET
                    document_category = COALESCE(fin.canonical_fields.document_category, 'Annual accounts'),
                    statement = EXCLUDED.statement,
                    definition = EXCLUDED.definition,
                    sign = EXCLUDED.sign,
                    multi_row = EXCLUDED.multi_row,
                    required = EXCLUDED.required,
                    used_for = EXCLUDED.used_for,
                    attributes = EXCLUDED.attributes,
                    synonyms_nl = CASE
                        WHEN jsonb_array_length(fin.canonical_fields.synonyms_nl) = 0 THEN EXCLUDED.synonyms_nl
                        ELSE fin.canonical_fields.synonyms_nl
                    END,
                    synonyms_en = CASE
                        WHEN jsonb_array_length(fin.canonical_fields.synonyms_en) = 0 THEN EXCLUDED.synonyms_en
                        ELSE fin.canonical_fields.synonyms_en
                    END,
                    is_system = TRUE,
                    updated_at = NOW();
                """,
                (
                    tenant_id,
                    fid,
                    f.get("label") or _camel_to_label(fid),
                    f.get("statement") or "OTHER",
                    f.get("definition") or "",
                    f.get("sign") or "positive",
                    f.get("unit") or "EUR",
                    bool(f.get("multiRow", False)),
                    bool(f.get("required", False)),
                    f.get("usedFor") or "",
                    json.dumps(f.get("attributes") or {}),
                    json.dumps(syns_nl),
                    json.dumps(syns_en),
                    order_idx,
                ),
            )
            order_idx += 1
            inserted += 1

        for df in canonical_cfg.get("derived_fields", []):
            dfid = df["id"]
            cur.execute(
                """
                INSERT INTO fin.canonical_fields (
                    tenant_id, field_id, label, field_type, document_category, statement, definition,
                    sign, unit, multi_row, required, used_for, attributes, formula,
                    synonyms_nl, synonyms_en, is_system, is_active, display_order, updated_at
                )
                VALUES (
                    %s, %s, %s, 'DERIVED', 'Annual accounts', 'DERIVED', %s,
                    'signed', 'EUR', FALSE, FALSE, NULL, %s::jsonb, %s,
                    '[]'::jsonb, '[]'::jsonb, TRUE, TRUE, %s, NOW()
                )
                ON CONFLICT (tenant_id, field_id) DO UPDATE SET
                    definition = EXCLUDED.definition,
                    formula = EXCLUDED.formula,
                    attributes = EXCLUDED.attributes,
                    is_system = TRUE,
                    updated_at = NOW();
                """,
                (
                    tenant_id,
                    dfid,
                    df.get("label") or _camel_to_label(dfid),
                    df.get("definition") or "",
                    json.dumps(df.get("attributes") or {}),
                    df.get("formula") or "",
                    order_idx,
                ),
            )
            order_idx += 1
            inserted += 1

        return inserted

    def list_fields(
        self,
        tenant_id: str = "default",
        include_inactive: bool = False,
        field_type: Optional[str] = None,
        document_category: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Returns all canonical fields ordered by display_order, field_id."""
        with self._get_conn() as conn:
            self.ensure_table_and_seed(conn, tenant_id)
            with conn.cursor() as cur:
                sql = """
                    SELECT tenant_id, field_id, label, field_type, document_category,
                           definition, sign, unit, multi_row, required, used_for, attributes,
                           formula, synonyms_nl, synonyms_en, is_system, is_active, display_order,
                           created_at, updated_at
                    FROM fin.canonical_fields
                    WHERE tenant_id = %s
                """
                params: list[Any] = [tenant_id]
                if not include_inactive:
                    sql += " AND is_active = TRUE"
                if field_type:
                    sql += " AND field_type = %s"
                    params.append(field_type.upper())
                if document_category:
                    norm_cat = normalize_document_category(document_category)
                    sql += " AND (document_category = %s OR document_category = 'All')"
                    params.append(norm_cat)
                sql += " ORDER BY display_order ASC, field_id ASC"
                cur.execute(sql, params)
                return [dict(r) for r in cur.fetchall()]

    def get_field(self, field_id: str, tenant_id: str = "default") -> Optional[dict[str, Any]]:
        with self._get_conn() as conn:
            self.ensure_table_and_seed(conn, tenant_id)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT tenant_id, field_id, label, field_type, document_category,
                           definition, sign, unit, multi_row, required, used_for, attributes,
                           formula, synonyms_nl, synonyms_en, is_system, is_active, display_order,
                           created_at, updated_at
                    FROM fin.canonical_fields
                    WHERE tenant_id = %s AND field_id = %s
                    """,
                    (tenant_id, field_id),
                )
                row = cur.fetchone()
                return dict(row) if row else None

    def validate_formula_for_tenant(
        self,
        formula: str,
        tenant_id: str = "default",
        field_id: Optional[str] = None,
        use_llm: bool = True,
    ) -> dict[str, Any]:
        """
        Validates and normalizes a formula string against all active canonical fields
        for the given tenant_id.
        """
        from src.fin.validation.formula_eval import validate_and_normalize_formula

        rows = self.list_fields(tenant_id=tenant_id, include_inactive=False)
        valid_fields = {r["field_id"]: r["label"] for r in rows}
        return validate_and_normalize_formula(
            formula=formula,
            valid_fields=valid_fields,
            target_field_id=field_id,
            use_llm=use_llm,
        )

    def create_field(self, data: dict[str, Any], tenant_id: str = "default") -> dict[str, Any]:
        field_id = str(data.get("field_id") or "").strip()
        if not field_id:
            raise ValueError("field_id cannot be empty.")

        definition = str(data.get("definition") or data.get("description") or "").strip()
        if not definition:
            raise ValueError("definition (or description) is mandatory when creating a canonical field.")

        raw_formula = str(data.get("formula") or "").strip()
        explicit_type = str(data.get("field_type") or data.get("type") or "").strip().upper()
        if raw_formula:
            field_type = "DERIVED"
            val_res = self.validate_formula_for_tenant(
                raw_formula, tenant_id=tenant_id, field_id=field_id
            )
            if not val_res["is_valid"]:
                raise ValueError(val_res["message"])
            formula: Optional[str] = val_res["normalized_formula"]
        elif explicit_type == "DERIVED":
            raise ValueError(
                f"Formula is mandatory when creating a DERIVED field ('{field_id}')."
            )
        else:
            field_type = "EXTRACTED"
            formula = None

        with self._get_conn() as conn:
            self.ensure_table_and_seed(conn, tenant_id)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT field_id FROM fin.canonical_fields WHERE tenant_id = %s AND field_id = %s",
                    (tenant_id, field_id),
                )
                if cur.fetchone():
                    raise FileExistsError(
                        f"Canonical field '{field_id}' already exists for tenant '{tenant_id}'."
                    )

                cur.execute(
                    "SELECT COALESCE(MAX(display_order), 53) + 1 AS next_order FROM fin.canonical_fields WHERE tenant_id = %s",
                    (tenant_id,),
                )
                next_order = int(cur.fetchone()["next_order"])

                label = data.get("label") or _camel_to_label(field_id)
                doc_cat = normalize_document_category(
                    data.get("document_category") or data.get("statement")
                )
                statement = "DERIVED" if field_type == "DERIVED" else (data.get("statement") or "OTHER").upper()
                sign = data.get("sign") or ("signed" if field_type == "DERIVED" else "positive")
                unit = data.get("unit") or "EUR"
                multi_row = bool(data.get("multi_row", data.get("multiRow", False)))
                required = bool(data.get("required", False))
                used_for = data.get("used_for") or data.get("usedFor") or "Custom Pega extraction"
                attributes = data.get("attributes") or {}

                # Automatically generate bilingual synonyms via Lite LLM from mandatory definition + document_category
                provided_nl = _parse_synonym_input(data.get("synonyms_nl"))
                provided_en = _parse_synonym_input(data.get("synonyms_en"))
                if field_type == "DERIVED":
                    syns_nl = [s.strip().lower() for s in provided_nl if str(s).strip()]
                    syns_en = [s.strip().lower() for s in provided_en if str(s).strip()]
                elif not provided_nl and not provided_en:
                    gen_syns = generate_bilingual_synonyms(
                        field_id=field_id,
                        definition=definition,
                        document_category=doc_cat,
                        label=label,
                    )
                    syns_nl = gen_syns["synonyms_nl"]
                    syns_en = gen_syns["synonyms_en"]
                else:
                    syns_nl = [s.strip().lower() for s in provided_nl if str(s).strip()]
                    syns_en = [s.strip().lower() for s in provided_en if str(s).strip()]
                    if label.lower() not in syns_en:
                        syns_en.append(label.lower())

                is_active = bool(data.get("is_active", True))
                display_order = int(data.get("display_order") or next_order)

                cur.execute(
                    """
                    INSERT INTO fin.canonical_fields (
                        tenant_id, field_id, label, field_type, document_category, statement,
                        definition, sign, unit, multi_row, required, used_for, attributes,
                        formula, synonyms_nl, synonyms_en, is_system, is_active, display_order,
                        created_at, updated_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s::jsonb,
                        %s, %s::jsonb, %s::jsonb, FALSE, %s, %s,
                        NOW(), NOW()
                    )
                    RETURNING tenant_id, field_id, label, field_type, document_category,
                              definition, sign, unit, multi_row, required, used_for, attributes,
                              formula, synonyms_nl, synonyms_en, is_system, is_active, display_order,
                              created_at, updated_at
                    """,
                    (
                        tenant_id,
                        field_id,
                        label,
                        field_type,
                        doc_cat,
                        statement,
                        definition,
                        sign,
                        unit,
                        multi_row,
                        required,
                        used_for,
                        json.dumps(attributes),
                        formula,
                        json.dumps(syns_nl),
                        json.dumps(syns_en),
                        is_active,
                        display_order,
                    ),
                )
                created = dict(cur.fetchone())
                conn.commit()
                return created

    def update_field(
        self, field_id: str, data: dict[str, Any], tenant_id: str = "default"
    ) -> dict[str, Any]:
        with self._get_conn() as conn:
            self.ensure_table_and_seed(conn, tenant_id)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM fin.canonical_fields WHERE tenant_id = %s AND field_id = %s",
                    (tenant_id, field_id),
                )
                existing = cur.fetchone()
                if not existing:
                    raise KeyError(
                        f"Canonical field '{field_id}' not found for tenant '{tenant_id}'."
                    )

                label = data.get("label") if data.get("label") is not None else existing["label"]
                doc_cat = (
                    normalize_document_category(data["document_category"])
                    if data.get("document_category") is not None
                    else existing.get("document_category") or "Annual accounts"
                )
                statement = (
                    data.get("statement").upper()
                    if data.get("statement") is not None
                    else existing["statement"]
                )
                new_def = data.get("definition") or data.get("description")
                definition = new_def if new_def is not None else existing["definition"]
                sign = data.get("sign") if data.get("sign") is not None else existing["sign"]
                unit = data.get("unit") if data.get("unit") is not None else existing["unit"]
                multi_row = (
                    bool(data["multi_row"])
                    if "multi_row" in data and data["multi_row"] is not None
                    else (
                        bool(data["multiRow"])
                        if "multiRow" in data and data["multiRow"] is not None
                        else existing["multi_row"]
                    )
                )
                required = (
                    bool(data["required"])
                    if "required" in data and data["required"] is not None
                    else existing["required"]
                )
                used_for = (
                    data.get("used_for")
                    if data.get("used_for") is not None
                    else (
                        data.get("usedFor")
                        if data.get("usedFor") is not None
                        else existing["used_for"]
                    )
                )
                attributes = (
                    data.get("attributes")
                    if data.get("attributes") is not None
                    else existing["attributes"]
                )
                field_type = existing["field_type"]
                if "formula" in data and data["formula"] is not None:
                    raw_upd_formula = str(data["formula"]).strip()
                    if raw_upd_formula:
                        val_res = self.validate_formula_for_tenant(
                            raw_upd_formula, tenant_id=tenant_id, field_id=field_id
                        )
                        if not val_res["is_valid"]:
                            raise ValueError(val_res["message"])
                        formula = val_res["normalized_formula"]
                        field_type = "DERIVED"
                    else:
                        formula = None
                        field_type = "EXTRACTED"
                else:
                    formula = existing["formula"]

                # If definition changed and synonyms were not explicitly overridden, regenerate via Lite LLM
                if (
                    new_def is not None
                    and new_def.strip() != (existing["definition"] or "").strip()
                    and data.get("synonyms_nl") is None
                    and data.get("synonyms_en") is None
                    and field_type == "EXTRACTED"
                ):
                    gen_syns = generate_bilingual_synonyms(
                        field_id=field_id,
                        definition=definition,
                        document_category=doc_cat,
                        label=label,
                    )
                    syns_nl = gen_syns["synonyms_nl"]
                    syns_en = gen_syns["synonyms_en"]
                else:
                    syns_nl = (
                        [s.lower() for s in _parse_synonym_input(data["synonyms_nl"])]
                        if data.get("synonyms_nl") is not None
                        else existing["synonyms_nl"]
                    )
                    syns_en = (
                        [s.lower() for s in _parse_synonym_input(data["synonyms_en"])]
                        if data.get("synonyms_en") is not None
                        else existing["synonyms_en"]
                    )

                is_active = (
                    bool(data["is_active"])
                    if "is_active" in data and data["is_active"] is not None
                    else existing["is_active"]
                )
                display_order = (
                    int(data["display_order"])
                    if data.get("display_order") is not None
                    else existing["display_order"]
                )

                cur.execute(
                    """
                    UPDATE fin.canonical_fields
                    SET label = %s,
                        field_type = %s,
                        document_category = %s,
                        statement = %s,
                        definition = %s,
                        sign = %s,
                        unit = %s,
                        multi_row = %s,
                        required = %s,
                        used_for = %s,
                        attributes = %s::jsonb,
                        formula = %s,
                        synonyms_nl = %s::jsonb,
                        synonyms_en = %s::jsonb,
                        is_active = %s,
                        display_order = %s,
                        updated_at = NOW()
                    WHERE tenant_id = %s AND field_id = %s
                    RETURNING tenant_id, field_id, label, field_type, document_category,
                              definition, sign, unit, multi_row, required, used_for, attributes,
                              formula, synonyms_nl, synonyms_en, is_system, is_active, display_order,
                              created_at, updated_at
                    """,
                    (
                        label,
                        field_type,
                        doc_cat,
                        statement,
                        definition,
                        sign,
                        unit,
                        multi_row,
                        required,
                        used_for,
                        json.dumps(attributes),
                        formula,
                        json.dumps(syns_nl),
                        json.dumps(syns_en),
                        is_active,
                        display_order,
                        tenant_id,
                        field_id,
                    ),
                )
                updated = dict(cur.fetchone())
                conn.commit()
                return updated

    def delete_field(
        self, field_id: str, tenant_id: str = "default", force: bool = False
    ) -> dict[str, Any]:
        """
        Deletes a custom canonical field.
        If the field is a baseline system field (is_system=True) and force=False,
        soft-disables it (is_active=False) so ratio calculations never break.
        """
        with self._get_conn() as conn:
            self.ensure_table_and_seed(conn, tenant_id)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM fin.canonical_fields WHERE tenant_id = %s AND field_id = %s",
                    (tenant_id, field_id),
                )
                existing = cur.fetchone()
                if not existing:
                    raise KeyError(
                        f"Canonical field '{field_id}' not found for tenant '{tenant_id}'."
                    )

                if existing["is_system"] and not force:
                    cur.execute(
                        """
                        UPDATE fin.canonical_fields
                        SET is_active = FALSE, updated_at = NOW()
                        WHERE tenant_id = %s AND field_id = %s
                        RETURNING field_id, is_system, is_active
                        """,
                        (tenant_id, field_id),
                    )
                    conn.commit()
                    return {
                        "status": "SOFT_DISABLED",
                        "tenant_id": tenant_id,
                        "field_id": field_id,
                        "is_system": True,
                        "is_active": False,
                        "message": (
                            f"System field '{field_id}' was soft-disabled (is_active=false) to protect "
                            f"ratio and check dependencies. Re-enable anytime via PUT or reset."
                        ),
                    }

                cur.execute(
                    "DELETE FROM fin.canonical_fields WHERE tenant_id = %s AND field_id = %s",
                    (tenant_id, field_id),
                )
                conn.commit()
                return {
                    "status": "DELETED",
                    "tenant_id": tenant_id,
                    "field_id": field_id,
                    "is_system": bool(existing["is_system"]),
                    "is_active": False,
                    "message": f"Canonical field '{field_id}' was permanently deleted.",
                }

    def bulk_sync_fields(
        self, fields_list: list[dict[str, Any]], tenant_id: str = "default"
    ) -> list[dict[str, Any]]:
        """
        Upserts a list of canonical field definitions from Pega UI in a single transaction.
        Automatically generates synonyms via Lite LLM for new fields without explicit synonyms.
        """
        for item in fields_list:
            fid = str(item.get("field_id") or item.get("id") or "").strip()
            if not fid:
                continue
            existing = self.get_field(fid, tenant_id=tenant_id)
            if existing:
                self.update_field(fid, item, tenant_id=tenant_id)
            else:
                self.create_field({**item, "field_id": fid}, tenant_id=tenant_id)
        return self.list_fields(tenant_id=tenant_id, include_inactive=True)

    def reset_to_defaults(self, tenant_id: str = "default") -> list[dict[str, Any]]:
        """
        Resets the tenant's canonical fields registry back to the YAML baseline
        (removes custom fields and restores baseline definitions/synonyms/active state).
        """
        with self._get_conn() as conn:
            self.ensure_table_and_seed(conn, tenant_id)
            with conn.cursor() as cur:
                cur.execute("DELETE FROM fin.canonical_fields WHERE tenant_id = %s", (tenant_id,))
                self._seed_defaults_in_tx(cur, tenant_id)
                conn.commit()
        return self.list_fields(tenant_id=tenant_id, include_inactive=True)

    def get_canonical_fields_cfg(
        self, tenant_id: str = "default", include_inactive: bool = False
    ) -> dict[str, Any]:
        """
        Returns a dictionary matching the structure of canonical_fields.yaml:
          {"version": "2.0", "fields": [...], "derived_fields": [...]}
        Falls back gracefully to the YAML baseline if the database is unreachable.
        """
        try:
            rows = self.list_fields(tenant_id=tenant_id, include_inactive=include_inactive)
            fields = []
            derived_fields = []
            for r in rows:
                entry = {
                    "id": r["field_id"],
                    "label": r["label"],
                    "type": r["field_type"],
                    "document_category": r.get("document_category") or "Annual accounts",
                    "definition": r["definition"],
                    "sign": r["sign"],
                    "unit": r["unit"],
                    "multiRow": r["multi_row"],
                    "required": r["required"],
                    "usedFor": r["used_for"],
                    "attributes": r["attributes"] or {},
                    "formula": r["formula"],
                    "synonyms_nl": r["synonyms_nl"] or [],
                    "synonyms_en": r["synonyms_en"] or [],
                    "is_system": r["is_system"],
                    "is_active": r["is_active"],
                }
                if r["field_type"] == "DERIVED":
                    derived_fields.append(entry)
                else:
                    fields.append(entry)
            return {"version": "2.0", "fields": fields, "derived_fields": derived_fields}
        except Exception as e:
            logger.debug(f"Falling back to YAML canonical_fields baseline: {e}")
            canonical_cfg, _, _ = load_yaml_baseline()
            return canonical_cfg

    def get_synonyms_and_definitions(
        self,
        country: str = "nl",
        tenant_id: str = "default",
        document_category: Optional[str] = None,
    ) -> tuple[dict[str, list[str]], dict[str, str]]:
        """
        Returns (synonyms_map, definitions_map) for active EXTRACTED fields.
        When document_category is provided (e.g. 'Annual accounts', 'Interim figures', 'Business plan'),
        filters custom fields so the system searches for fields configured for that document_category
        (while baseline system fields remain available across financial statements).
        """
        canonical_cfg, nl_syns, en_syns = load_yaml_baseline()
        is_nl = country.lower() == "nl"
        base_syns = dict(nl_syns if is_nl else en_syns)
        defs_map: dict[str, str] = {
            f["id"]: f.get("definition", "") for f in canonical_cfg.get("fields", [])
        }
        norm_doc_cat = (
            normalize_document_category(document_category) if document_category else None
        )

        try:
            rows = self.list_fields(
                tenant_id=tenant_id, include_inactive=False, field_type="EXTRACTED"
            )
            merged_syns: dict[str, list[str]] = {}
            merged_defs: dict[str, str] = {}
            for r in rows:
                fid = r["field_id"]
                field_cat = normalize_document_category(r.get("document_category"))
                # If a specific document_category is being extracted and this is a custom field
                # scoped to a DIFFERENT specific document_category, skip it for this document
                if (
                    norm_doc_cat
                    and not r.get("is_system", False)
                    and field_cat not in ("All", norm_doc_cat)
                ):
                    continue

                merged_defs[fid] = r.get("definition") or defs_map.get(fid, "")
                db_syns = list((r.get("synonyms_nl") if is_nl else r.get("synonyms_en")) or [])
                other_syns = list((r.get("synonyms_en") if is_nl else r.get("synonyms_nl")) or [])
                combined = list(dict.fromkeys(db_syns + base_syns.get(fid, []) + other_syns))
                if r.get("label") and r["label"].lower() not in [s.lower() for s in combined]:
                    combined.append(r["label"].lower())
                merged_syns[fid] = combined
            return merged_syns, merged_defs
        except Exception as e:
            logger.debug(f"Falling back to YAML synonyms: {e}")
            return base_syns, defs_map
