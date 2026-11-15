import re
from typing import Any

SUBTOTAL_KEYWORDS = [
    "totaal", "total", "subtotaal", "subtotal", "som", "somme",
    "bruto marge", "gross margin", "bedrijfsresultaat", "operating result",
    "resultaat voor belasting", "profit before tax", "nettoresultaat", "net profit"
]

NOTE_REF_REGEX = r"(?:\((?:zie\s+toelichting\s+|note\s+|toelichting\s+)?(\d{1,3})\)|zie\s+toelichting\s+(\d{1,3})|note\s+(\d{1,3})|\btoelichting\s+(\d{1,3})\b)"
LEADING_NUMBER_REGEX = r"^\s*(?:\d+[\.\)]\s*|[a-z][\.\)]\s*)"

import unicodedata

TRAILING_NOTE_REGEX = r"\s+(\d{1,3})$"

class LabelPreprocessor:
    def clean_label(self, label: str) -> tuple[str, str, list[str]]:
        """
        Cleans a table row label:
        Returns: (normalized_label, original_label, extracted_note_refs)
        """
        orig = label.strip()
        norm = orig.lower()

        # Extract note references before stripping
        notes = []
        for match in re.finditer(NOTE_REF_REGEX, norm):
            for group in match.groups():
                if group:
                    notes.append(group)

        # Check for trailing note number (common in Dutch financial tables, e.g. "Immateriële vaste activa 1")
        m_trail = re.search(TRAILING_NOTE_REGEX, norm)
        if m_trail:
            notes.append(m_trail.group(1))
            norm = re.sub(TRAILING_NOTE_REGEX, "", norm)

        # Remove note references from normalized string
        norm = re.sub(NOTE_REF_REGEX, "", norm)

        # Remove any empty parens left behind
        norm = re.sub(r"\(\s*\)|\[\s*\]", "", norm)

        # Remove leading numbering (e.g. '1. ', 'a. ')
        norm = re.sub(LEADING_NUMBER_REGEX, "", norm)

        # Collapse whitespace and punctuation
        norm = re.sub(r"\s+", " ", norm).strip(": -.")

        # Normalize unicode accents (e.g. 'vóór' -> 'voor', 'immateriële' -> 'immateriele')
        norm = "".join(
            c for c in unicodedata.normalize("NFKD", norm)
            if not unicodedata.combining(c)
        )

        return norm, orig, notes

    def detect_subtotal(self, norm_label: str, row_values: dict[str, float] = None, previous_rows: list[dict] = None) -> bool:
        """
        Determines whether a row is a subtotal based on keywords or sum of preceding rows.
        """
        # Keyword check
        for kw in SUBTOTAL_KEYWORDS:
            if kw in norm_label:
                return True

        # Arithmetic check: does value equal sum of preceding rows in current block?
        if row_values and previous_rows:
            for period, val in row_values.items():
                if val is not None and val != 0:
                    prev_sum = sum(r.get("values", {}).get(period, 0.0) for r in previous_rows if not r.get("is_subtotal"))
                    if abs(val - prev_sum) < 0.01:
                        return True

        return False
