"""Sprint 5.6 Real Numbers Extraction Core for Standalone FDI (`fdi_core`).

Ported & hardened from frozen legacy `origin/main:src/fin/extraction/` and `src/fin/mapping/`
with pure `decimal.Decimal` arithmetic, NL/EN/DE/UK number normalization, scale application,
true chronological period linking, deterministic synonym pre-matching, 3-tier confidence bands,
5-tier assurance precedence, unmapped residual calculation, and real PDF coordinate bboxes.
"""

from src.fdi_core.extraction.doc_metadata import (
    ASSURANCE_TO_TIER,
    classify_confidence_band,
    classify_doc_class,
    decide_source_precedence,
    tier_for_assurance,
)
from src.fdi_core.extraction.pdf_table_parser import LocalPdfFinancialParserAdapter
from src.fdi_core.extraction.scale_period import (
    apply_scale,
    detect_period_days,
    detect_scale_and_currency,
    normalize_period,
    parse_numeric_cell,
    sort_periods_chronologically,
)
from src.fdi_core.extraction.synonym_matcher import (
    CanonicalSynonymMatcher,
    SynonymMatch,
    clean_label,
    is_subtotal_label,
    load_canonical_field_ids,
)

__all__ = [
    "ASSURANCE_TO_TIER",
    "CanonicalSynonymMatcher",
    "LocalPdfFinancialParserAdapter",
    "SynonymMatch",
    "apply_scale",
    "classify_confidence_band",
    "classify_doc_class",
    "clean_label",
    "decide_source_precedence",
    "detect_period_days",
    "detect_scale_and_currency",
    "is_subtotal_label",
    "load_canonical_field_ids",
    "normalize_period",
    "parse_numeric_cell",
    "sort_periods_chronologically",
    "tier_for_assurance",
]
