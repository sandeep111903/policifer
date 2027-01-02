"""Deterministic Multilingual Synonym Pre-Matcher & Canonical Field ID Validator (G-03).

Ported from `origin/main:src/fin/mapping/preprocess.py` & `prematch.py` and wired directly
to `fdi_core`'s seeded `BASELINE_PACK_SPECS` (NL BW2, EN IFRS, UK FRS 102, DE HGB) and
`config/fin/canonical_fields.yaml` (all 93 seeded platform canonical fields).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from src.fdi_core.validation.baseline_packs import BASELINE_PACK_SPECS
from src.fdi_core.validation.canonical_seed import PLATFORM_CANONICAL_FIELDS

REPO_ROOT = Path(__file__).resolve().parents[3]
CANONICAL_FIELDS_PATH = REPO_ROOT / "config" / "fin" / "canonical_fields.yaml"

_NOTE_REF_RE = re.compile(
    r"(?:\((?:zie\s+toelichting\s+|note\s+|toelichting\s+|anhang\s+)?(\d{1,3})\)|zie\s+toelichting\s+(\d{1,3})|note\s+(\d{1,3})|\btoelichting\s+(\d{1,3})\b)",
    re.IGNORECASE,
)
_LEADING_NUM_RE = re.compile(r"^\s*(?:\d+[\.\)]\s*|[a-z][\.\)]\s*)", re.IGNORECASE)
_TRAILING_NOTE_RE = re.compile(r"\s+(\d{1,3})$")

_SUBTOTAL_KEYWORDS: tuple[str, ...] = (
    "totaal",
    "total",
    "subtotaal",
    "subtotal",
    "summe",
    "somme",
    "som der",
    "totaal activa",
    "totaal passiva",
    "total assets",
    "total equity and liabilities",
)

# Comprehensive multilingual IFRS / NL BW2 / UK FRS 102 / DE HGB core synonym table
_CORE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "revenue": (
        "revenue", "turnover", "net turnover", "net sales", "sales", "operating revenue",
        "netto-omzet", "netto omzet", "omzet", "umsatzerlose", "umsatzerloese",
    ),
    "cogs": (
        "cost of sales", "cost of goods sold", "cogs", "kostprijs van de omzet",
        "inkoopwaarde van de omzet", "materialaufwand", "cost of revenue",
    ),
    "grossMargin": (
        "gross profit", "gross margin", "brutomarge", "bruto omzetresultaat", "bruto bedrijfsresultaat", "rohergebnis",
    ),
    "staffCosts": (
        "staff costs", "personnel expenses", "employee benefit expenses", "wages and salaries",
        "personeelskosten", "lonen en salarissen", "personalaufwand",
    ),
    "otherOperatingExpenses": (
        "other operating expenses", "operating expenses", "administrative expenses",
        "overige bedrijfskosten", "sonstige betriebliche aufwendungen",
    ),
    "ebitda": ("ebitda", "operating profit before depreciation", "bedrijfsresultaat voor afschrijvingen"),
    "depreciation": (
        "depreciation", "depreciation and amortisation", "depreciation and amortization",
        "afschrijvingen", "afschrijvingen op immateriele en materiele vaste activa", "abschreibungen",
    ),
    "ebit": (
        "ebit", "operating profit", "operating result", "bedrijfsresultaat", "betriebsergebnis",
    ),
    "financialIncome": ("financial income", "interest income", "finance income", "financiele baten", "rentebaten"),
    "interestExpense": (
        "interest expense", "finance costs", "interest payable", "rentelasten",
        "rentelasten en soortgelijke kosten", "zinsaufwendungen",
    ),
    "otherFinancialResult": ("other financial result", "other finance items", "overige financiele baten en lasten"),
    "resultBeforeTax": (
        "profit before tax", "result before tax", "earnings before tax", "ebt",
        "resultaat voor belastingen", "resultaat uit gewone bedrijfsuitoefening voor belastingen",
        "ergebnis vor steuern",
    ),
    "tax": ("income tax", "taxation", "tax on profit", "belastingen", "vennootschapsbelasting", "steuern vom einkommen und vom ertrag"),
    "netResult": (
        "net profit", "net income", "profit for the year", "net result",
        "nettoresultaat", "resultaat na belastingen", "jahresuberschuss", "jahresueberschuss",
    ),
    "intangibleFixedAssets": ("intangible assets", "intangible fixed assets", "immateriele vaste activa", "immaterielle vermogensgegenstande", "goodwill"),
    "tangibleFixedAssets": (
        "property plant and equipment", "tangible fixed assets", "tangible assets",
        "materiele vaste activa", "sachanlagen",
    ),
    "financialFixedAssets": ("financial fixed assets", "financial assets", "financiele vaste activa", "finanzanlagen"),
    "inventory": ("inventories", "inventory", "stocks", "voorraden", "vorrate"),
    "tradeReceivables": ("trade receivables", "trade debtors", "accounts receivable", "handelsdebiteuren", "debiteuren", "forderungen aus lieferungen und leistungen"),
    "otherReceivables": ("other receivables", "other debtors", "prepayments", "overige vorderingen", "overlopende activa"),
    "receivables": ("receivables", "total receivables", "vorderingen", "vorderingen en overlopende activa"),
    "cash": (
        "cash and cash equivalents", "cash at bank and in hand", "cash", "cash and bank",
        "liquide middelen", "kasmiddelen", "kassenbestand und guthaben bei kreditinstituten",
    ),
    "totalCurrentAssets": ("total current assets", "current assets", "vlottende activa", "umlaufvermogen"),
    "totalAssets": ("total assets", "totaal activa", "bilanzsumme", "summe aktiva"),
    "equity": ("total equity", "shareholders equity", "capital and reserves", "eigen vermogen", "eigenkapital"),
    "subordinatedDebt": ("subordinated debt", "subordinated loans", "achtergestelde leningen", "nachrangige verbindlichkeiten"),
    "provisions": ("provisions", "voorzieningen", "ruckstellungen"),
    "longTermDebt": ("long-term debt", "non-current borrowings", "long term loans", "langlopende schulden", "langfristige verbindlichkeiten"),
    "shortTermBankDebt": ("short-term bank debt", "bank overdrafts", "short-term borrowings", "schulden aan kredietinstellingen", "kredietinstellingen"),
    "currentPortionLongTermDebt": ("current portion of long-term debt", "aflossingsverplichtingen langlopende leningen"),
    "tradePayables": ("trade payables", "trade creditors", "accounts payable", "handelscrediteuren", "crediteuren", "verbindlichkeiten aus lieferungen und leistungen"),
    "otherCurrentLiabilities": ("other current liabilities", "accruals", "taxes and social security", "overige kortlopende schulden"),
    "totalCurrentLiabilities": ("total current liabilities", "current liabilities", "kortlopende schulden", "kurzfristige verbindlichkeiten"),
    "totalEquityAndLiabilities": ("total equity and liabilities", "total liabilities and equity", "totaal passiva", "summe passiva"),
    "netOperatingCashFlow": ("net cash from operating activities", "operating cash flow", "kasstroom uit operationele activiteiten"),
    "capitalExpenditure": ("capital expenditure", "capex", "additions to tangible fixed assets", "investeringen in materiele vaste activa"),
    "dividends": ("dividends paid", "dividends", "uitgekeerde dividenden", "dividenduitkering"),
}

# Total-line canonical fields that SHOULD still be mapped even though their label starts with "Total"
_MAPPABLE_TOTAL_FIELDS = frozenset({
    "totalAssets",
    "totalFixedAssets",
    "totalCurrentAssets",
    "totalEquityAndLiabilities",
    "totalNonCurrentLiabilities",
    "totalCurrentLiabilities",
    "equity",
    "grossMargin",
    "ebit",
    "ebitda",
    "resultBeforeTax",
    "netResult",
})


def clean_label(label: str) -> tuple[str, str, list[str]]:
    """Normalize a raw financial line-item label and extract footnote references."""
    orig = (label or "").strip()
    norm = orig.lower()

    notes: list[str] = []
    for match in _NOTE_REF_RE.finditer(norm):
        for grp in match.groups():
            if grp:
                notes.append(grp)
    norm = _NOTE_REF_RE.sub("", norm)

    m_trail = _TRAILING_NOTE_RE.search(norm)
    if m_trail:
        notes.append(m_trail.group(1))
        norm = _TRAILING_NOTE_RE.sub("", norm)

    norm = re.sub(r"\(\s*\)|\[\s*\]", "", norm)
    norm = _LEADING_NUM_RE.sub("", norm)
    norm = "".join(c for c in unicodedata.normalize("NFKD", norm) if not unicodedata.combining(c))
    norm = re.sub(r"[^a-z0-9\s-]", " ", norm)
    norm = re.sub(r"\s+", " ", norm).strip(" :-.")
    return norm, orig, notes


def is_subtotal_label(norm_label: str) -> bool:
    """Detect whether a normalized label represents a subtotal/total row."""
    low = (norm_label or "").strip().lower()
    return any(kw in low for kw in _SUBTOTAL_KEYWORDS)


@lru_cache(maxsize=1)
def load_canonical_field_ids() -> frozenset[str]:
    """Load the authoritative canonical field IDs from `PLATFORM_CANONICAL_FIELDS` & `canonical_fields.yaml`."""
    ids: set[str] = {f.field_id for f in PLATFORM_CANONICAL_FIELDS}
    if CANONICAL_FIELDS_PATH.exists():
        raw = yaml.safe_load(CANONICAL_FIELDS_PATH.read_text(encoding="utf-8")) or {}
        for entry in raw.get("fields", []):
            fid = entry.get("id") or entry.get("field_id")
            if isinstance(fid, str) and fid.strip():
                ids.add(fid.strip())
    return frozenset(ids)


@dataclass(frozen=True)
class SynonymMatch:
    row_ref: str
    field_id: str
    confidence: float
    method: str  # SYNONYM | LLM
    normalized_label: str
    note_refs: tuple[str, ...] = ()


class CanonicalSynonymMatcher:
    """Deterministic multilingual synonym pre-matcher backed by seeded NL/UK/DE/IFRS packs."""

    def __init__(
        self,
        *,
        extra_synonyms: dict[str, list[str] | tuple[str, ...]] | None = None,
    ) -> None:
        self._exact_index: dict[str, str] = {}
        self._token_index: list[tuple[frozenset[str], str]] = []
        self._canonical_ids = load_canonical_field_ids()

        merged: dict[str, set[str]] = {k: set(v) for k, v in _CORE_SYNONYMS.items()}
        for seed_f in PLATFORM_CANONICAL_FIELDS:
            merged.setdefault(seed_f.field_id, set()).update(seed_f.default_synonyms)
        for spec in BASELINE_PACK_SPECS:
            for fid, syns in spec.synonym_pack.items():
                if fid in self._canonical_ids:
                    merged.setdefault(fid, set()).update(syns)
        if extra_synonyms:
            for fid, extra_syns in extra_synonyms.items():
                if fid in self._canonical_ids:
                    merged.setdefault(fid, set()).update(extra_syns)

        for fid, merged_syns in merged.items():
            # Also index spaced camelCase form of field_id itself
            camel_spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", fid).lower()
            all_forms = set(merged_syns) | {camel_spaced, fid.lower()}
            for form in all_forms:
                norm, _, _ = clean_label(form)
                if not norm:
                    continue
                self._exact_index.setdefault(norm, fid)
                toks = frozenset(t for t in norm.split() if len(t) >= 2)
                if toks:
                    self._token_index.append((toks, fid))

    def is_valid_canonical_field(self, field_id: str) -> bool:
        return field_id in self._canonical_ids

    def match_label(self, raw_label: str) -> tuple[str | None, float, str, list[str]]:
        """Match a raw label deterministically. Returns `(field_id, confidence, norm_label, note_refs)`."""
        norm, _, notes = clean_label(raw_label)
        if not norm:
            return None, 0.0, norm, notes

        # 1. Exact normalized dictionary match -> high confidence 0.98
        if norm in self._exact_index:
            return self._exact_index[norm], 0.98, norm, notes

        # 2. High-overlap token-set match (Jaccard >= 0.75) -> medium-high confidence 0.85
        q_toks = frozenset(t for t in norm.split() if len(t) >= 2)
        if q_toks:
            best_fid: str | None = None
            best_score = 0.0
            for syn_toks, fid in self._token_index:
                inter = len(q_toks & syn_toks)
                if inter == 0:
                    continue
                union = len(q_toks | syn_toks)
                score = inter / union
                if score > best_score:
                    best_score = score
                    best_fid = fid
            if best_fid is not None and best_score >= 0.75:
                return best_fid, round(0.75 + 0.15 * best_score, 4), norm, notes

        return None, 0.0, norm, notes

    def pre_match_rows(
        self,
        rows: list[dict[str, Any]],
    ) -> tuple[list[SynonymMatch], list[dict[str, Any]]]:
        """Split extracted rows into deterministic synonym matches and rows needing LLM fallback."""
        matched: list[SynonymMatch] = []
        unmatched: list[dict[str, Any]] = []
        for r in rows:
            ref = str(r["row_ref"])
            lbl = str(r.get("label") or r.get("label_orig") or "")
            fid, conf, norm, notes = self.match_label(lbl)
            if fid is not None and (not is_subtotal_label(norm) or fid in _MAPPABLE_TOTAL_FIELDS):
                matched.append(
                    SynonymMatch(
                        row_ref=ref,
                        field_id=fid,
                        confidence=conf,
                        method="SYNONYM",
                        normalized_label=norm,
                        note_refs=tuple(notes),
                    )
                )
            else:
                unmatched.append(r)
        return matched, unmatched
