import re
from typing import Optional

SCALE_PATTERNS = [
    # Millions
    (r"\b(?:in\s+miljoenen|in\s+millions|eur\s*m|€\s*mln|\bmln\b)\b", 1_000_000.0),
    # Thousands
    (r"\b(?:x\s*€?\s*1\.?000|in\s+duizenden|in\s+thousands|€'?000|teur|\b000\s*eur\b)\b", 1_000.0),
    # Units
    (r"\b(?:in\s+euro|in\s+eur|bedragen\s+in\s+euro)\b", 1.0),
]

PERIOD_YEAR_PATTERN = r"\b(20[12]\d)\b"
PERIOD_DATE_PATTERN = r"\b(\d{1,2}[-/.]\d{1,2}[-/.]20[12]\d)\b"

def normalize_period(p: str) -> str:
    """
    Normalizes period strings to standard 4-digit year, e.g.:
      'FY2025' -> '2025'
      '2025'   -> '2025'
      '31-12-2024' -> '2024'
    """
    if not p:
        return ""
    clean = p.strip()
    match = re.search(r"\b(20[12]\d)\b", clean)
    if match:
        return match.group(1)
    return clean.upper().replace("FY", "").strip()


class ScalePeriodExtractor:
    def detect_scale_with_slm(self, text: str) -> float:
        """
        Uses multilingual Lite LLM to extract scale multiplier when ambiguous in header.
        """
        from src.fin.llm.gateway import LLMGateway
        gateway = LLMGateway()
        prompt = open("prompts/fin/detect-scale-v1.0.txt", encoding="utf-8").read()
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Statement Header:\n{text[:500]}"},
        ]
        schema = {
            "type": "object",
            "required": ["scale", "currency"],
            "properties": {
                "scale": {"type": "number"},
                "currency": {"type": "string"},
                "period": {"type": "string"},
                "confidence": {"type": "number"}
            }
        }
        try:
            parsed, _, _ = gateway.complete_structured("detect_scale", messages, schema=schema)
            return float(parsed.get("scale", 1000.0))
        except Exception:
            return 1000.0

    def detect_scale(self, text: str, use_slm: bool = False) -> float:
        """
        Detects financial scale multiplier from table headers or page titles.
        Defaults to 1000.0 if ambiguous or typical thousands report, or 1.0 if explicit euros.
        """
        text_lower = text.lower()
        for pattern, scale in SCALE_PATTERNS:
            if re.search(pattern, text_lower):
                return scale
        if use_slm and len(text.strip()) > 10:
            return self.detect_scale_with_slm(text)
        # Default typical corporate reporting scale in NL/EU is thousands
        return 1000.0

    def parse_periods(self, column_headers: list[str]) -> list[str]:
        """
        Extracts fiscal periods from table column headers and sorts current vs prior year.
        E.g. ['2025', '2024'] -> ['2025', '2024']
        """
        periods = []
        for col in column_headers:
            match = re.search(PERIOD_YEAR_PATTERN, col)
            if match:
                periods.append(match.group(1))
            else:
                date_match = re.search(PERIOD_DATE_PATTERN, col)
                if date_match:
                    year_only = date_match.group(1).split(".")[-1].split("/")[-1].split("-")[-1]
                    periods.append(year_only)
                else:
                    norm = normalize_period(col)
                    periods.append(norm if norm else col.strip())

        # Filter and deduplicate while preserving order
        seen = set()
        clean_periods = []
        for p in periods:
            if p and p not in seen:
                clean_periods.append(p)
                seen.add(p)

        return clean_periods

    def parse_numeric_cell(self, cell_str: str, language: str = "nl") -> Optional[float]:
        """
        Parses accounting numbers in Dutch (9.870 / (9.870)) or English (9,870 / (9,870)) formats.
        Parentheses denote negative values: (9.870) -> -9870.0
        """
        if not cell_str or not isinstance(cell_str, str):
            return None

        clean = cell_str.strip()
        if not clean or clean in ("-", "—", "–", "n/a", "N/A", ""):
            return 0.0

        is_negative = False
        if clean.startswith("(") and clean.endswith(")"):
            is_negative = True
            clean = clean[1:-1].strip()
        elif clean.startswith("-") or clean.startswith("–"):
            is_negative = True
            clean = clean[1:].strip()

        # Remove currency symbols and whitespace
        clean = re.sub(r"[€$£\s]", "", clean)

        # Dutch number format: 1.234,56 (dot thousands, comma decimal)
        # English number format: 1,234.56 (comma thousands, dot decimal)
        if "," in clean and "." in clean:
            if clean.rfind(",") > clean.rfind("."):
                # Dutch
                clean = clean.replace(".", "").replace(",", ".")
            else:
                # English
                clean = clean.replace(",", "")
        elif "," in clean:
            # Ambiguous comma: if 3 digits after comma, could be thousands separator e.g. 1,000
            parts = clean.split(",")
            if len(parts) >= 2 and all(len(p) == 3 for p in parts[1:]) and language == "en":
                clean = clean.replace(",", "")
            else:
                clean = clean.replace(",", ".")
        elif "." in clean:
            parts = clean.split(".")
            if len(parts) > 2 and language == "nl":
                clean = clean.replace(".", "")
            elif len(parts) == 2 and len(parts[1]) == 3 and language == "nl":
                clean = clean.replace(".", "")

        try:
            val = float(clean)
            return -val if is_negative else val
        except ValueError:
            return None


def parse_numeric_cell(cell_str: str, language: str = "nl") -> Optional[float]:
    return ScalePeriodExtractor().parse_numeric_cell(cell_str, language=language)

