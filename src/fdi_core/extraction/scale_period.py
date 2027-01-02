"""Deterministic Decimal Scale, Currency, NL/EN/DE Number Normalization & Chronological Period Parsing (G-02).

Ported from `origin/main:src/fin/extraction/scale_period.py` and hardened to pure `decimal.Decimal`
so scale multipliers (`1000`, `1000000`, `1`), Dutch/English/German formatting, accounting brackets
`(1.234)`, and fiscal period lengths (`periodDays`) never drift or silently produce 1000x ratio errors.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

_SCALE_PATTERNS: tuple[tuple[re.Pattern[str], Decimal], ...] = (
    (
        re.compile(
            r"(?:\bin\s+miljoenen\b|\bin\s+millions\b|\bin\s+millionen\b|\beur\s*m\b|\bgbp\s*m\b|€\s*mln|£\s*m\b|\bmln\b|\bmio\.?\b|x\s*[€£$]?\s*1[.,]000[.,]000)",
            re.IGNORECASE,
        ),
        Decimal(1000000),
    ),
    (
        re.compile(
            r"(?:x\s*(?:€|£|\$|eur|gbp|usd)?\s*1[.,]?000\b|\bin\s+duizenden\b|\bin\s+thousands\b|\bin\s+tausend\b|[€£$]\s*'?\s*000\b|\bteur\b|\bt€\b|\b000\s*(?:eur|gbp|usd)\b|'000\b)",
            re.IGNORECASE,
        ),
        Decimal(1000),
    ),
    (
        re.compile(
            r"(?:\bin\s+euro(?:s|'s)?\b|\bin\s+eur\b|\bbedragen\s+in\s+euro\b|\bin\s+gbp\b|\bin\s+pounds\b)",
            re.IGNORECASE,
        ),
        Decimal(1),
    ),
)

_CURRENCY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:£|\bgbp\b|\bpounds?\s+sterling\b)", re.IGNORECASE), "GBP"),
    (re.compile(r"(?:\$|\busd\b|\bus\s+dollars?\b)", re.IGNORECASE), "USD"),
    (re.compile(r"(?:€|\beur\b|\beuro\b|\bteur\b)", re.IGNORECASE), "EUR"),
)

_PERIOD_YEAR_RE = re.compile(r"\b(20[0-3]\d|199\d)\b")
_QUARTER_RE = re.compile(r"\bQ([1-4])\s*[-/]?\s*(20[0-3]\d)\b|\b(20[0-3]\d)\s*[-/]?\s*Q([1-4])\b", re.IGNORECASE)
_HALF_RE = re.compile(r"\bH([12])\s*[-/]?\s*(20[0-3]\d)\b|\b(20[0-3]\d)\s*[-/]?\s*H([12])\b", re.IGNORECASE)
_MONTHS_COUNT_RE = re.compile(r"\b([1-9]|1[0-8])\s*(?:months?|maanden|monate)\b", re.IGNORECASE)
_DATE_RANGE_RE = re.compile(
    r"(\d{1,2})[-/.](\d{1,2})[-/.](20[0-3]\d)\s*(?:t/m|tot(?:\s+en\s+met)?|to|through|bis|-|–)\s*(\d{1,2})[-/.](\d{1,2})[-/.](20[0-3]\d)",
    re.IGNORECASE,
)


def detect_scale_and_currency(text: str, *, default_scale: Decimal = Decimal(1)) -> tuple[Decimal, str]:
    """Detect statement scale multiplier (`1`, `1000`, `1000000`) and ISO currency from table/page headers."""
    head = (text or "")[:1500]
    scale = default_scale
    for pat, mult in _SCALE_PATTERNS:
        if pat.search(head):
            scale = mult
            break
    currency = "EUR"
    for cpat, code in _CURRENCY_PATTERNS:
        if cpat.search(head):
            currency = code
            break
    return scale, currency


def parse_scale_multiplier(scale: str | Decimal | float | None) -> Decimal:
    """Normalize stored scale strings (`'1'`, `'1000'`, `'thousands'`, `'1e6'`, `'millions'`) into exact Decimal."""
    if scale is None:
        return Decimal(1)
    if isinstance(scale, Decimal):
        return scale if scale > 0 else Decimal(1)
    if isinstance(scale, (int, float)):
        d = Decimal(str(scale))
        return d if d > 0 else Decimal(1)
    s = str(scale).strip().lower()
    if not s:
        return Decimal(1)
    if s in {"k", "thousand", "thousands", "duizenden", "teur", "1,000", "1.000", "1e3"}:
        return Decimal(1000)
    if s in {"m", "mln", "mio", "million", "millions", "miljoenen", "1,000,000", "1.000.000", "1e6"}:
        return Decimal(1000000)
    try:
        d = Decimal(s.replace(",", "").replace(" ", ""))
        return d if d > 0 else Decimal(1)
    except InvalidOperation:
        return Decimal(1)


def apply_scale(value: Decimal, scale: str | Decimal | float | None) -> Decimal:
    """Multiply a parsed financial cell amount by the statement's scale multiplier cleanly."""
    mult = parse_scale_multiplier(scale)
    if mult == Decimal(1):
        return value
    scaled = value * mult
    return scaled.normalize() if scaled != 0 else Decimal(0)


def parse_numeric_cell(cell_str: str | Decimal | float | None, *, language: str = "nl") -> Decimal | None:
    """Parse accounting numbers in Dutch/German (`1.234,56`, `(9.870)`) or English (`1,234.56`, `(9,870)`) into exact Decimal."""
    if cell_str is None or isinstance(cell_str, bool):
        return None
    if isinstance(cell_str, Decimal):
        return cell_str
    if isinstance(cell_str, (int, float)):
        return Decimal(str(cell_str))

    clean = str(cell_str).strip()
    if not clean:
        return None
    if clean in {"n/a", "N/A", "na", "NA", "not applicable"}:
        return None
    if clean in {"-", "—", "–", "nil", "NIL", "nihil"}:
        return Decimal(0)

    is_negative = False
    if clean.startswith("(") and clean.endswith(")"):
        is_negative = True
        clean = clean[1:-1].strip()
    elif clean.startswith(("-", "–", "−")):
        is_negative = True
        clean = clean[1:].strip()
    elif clean.endswith("-"):
        is_negative = True
        clean = clean[:-1].strip()

    clean = re.sub(r"[€$£\s\u00a0]", "", clean)
    if not clean or clean.endswith("%"):
        return None

    lang = (language or "nl").lower()[:2]
    is_continental = lang in {"nl", "de", "fr", "be"}

    if "," in clean and "." in clean:
        if clean.rfind(",") > clean.rfind("."):
            # Continental: 1.234.567,89
            clean = clean.replace(".", "").replace(",", ".")
        else:
            # English: 1,234,567.89
            clean = clean.replace(",", "")
    elif "," in clean:
        parts = clean.split(",")
        if len(parts) >= 2 and all(len(p) == 3 and p.isdigit() for p in parts[1:]) and not is_continental:
            clean = clean.replace(",", "")
        elif len(parts) > 2:
            # Multiple commas -> definitely thousands separators (e.g. 1,234,567)
            clean = clean.replace(",", "")
        else:
            clean = clean.replace(",", ".")
    elif "." in clean:
        parts = clean.split(".")
        if len(parts) > 2:
            # Multiple dots -> thousands separators (e.g. 1.234.567)
            clean = clean.replace(".", "")
        elif len(parts) == 2 and len(parts[1]) == 3 and parts[1].isdigit() and is_continental:
            clean = clean.replace(".", "")

    try:
        val = Decimal(clean)
        return -val if is_negative else val
    except InvalidOperation:
        return None


def normalize_period(raw: str) -> str:
    """Normalize period header (`'31-12-2024'`, `'FY 2025'`, `'Q3 2025'`, `'H1 2025'`) cleanly."""
    clean = (raw or "").strip()
    if not clean:
        return ""
    mq = _QUARTER_RE.search(clean)
    if mq:
        q = mq.group(1) or mq.group(4)
        yr = mq.group(2) or mq.group(3)
        return f"Q{q}-{yr}"
    mh = _HALF_RE.search(clean)
    if mh:
        h = mh.group(1) or mh.group(4)
        yr = mh.group(2) or mh.group(3)
        return f"H{h}-{yr}"
    my = _PERIOD_YEAR_RE.search(clean)
    if my:
        return f"FY{my.group(1)}" if clean.upper().startswith("FY") else my.group(1)
    return clean


def _period_sort_key(label: str) -> tuple[int, int, str]:
    """Chronological sort key handling FY2024, 2024, H1-2025, Q3-2025, 2025-YTD."""
    s = (label or "").strip()
    mq = _QUARTER_RE.search(s)
    if mq:
        q = int(mq.group(1) or mq.group(4))
        yr = int(mq.group(2) or mq.group(3))
        return (yr, q * 3, s)
    mh = _HALF_RE.search(s)
    if mh:
        h = int(mh.group(1) or mh.group(4))
        yr = int(mh.group(2) or mh.group(3))
        return (yr, h * 6, s)
    my = _PERIOD_YEAR_RE.search(s)
    if my:
        yr = int(my.group(1))
        month_rank = 12
        if "YTD" in s.upper() or "INTERIM" in s.upper():
            month_rank = 6
        return (yr, month_rank, s)
    return (9999, 99, s)


def sort_periods_chronologically(periods: list[str] | tuple[str, ...]) -> list[str]:
    """Sort fiscal period labels in true chronological order (oldest -> newest) for prior-period linking."""
    return sorted(periods, key=_period_sort_key)


def detect_period_days(text: str, period_label: str = "") -> int:
    """Detect actual fiscal period length in days from date ranges, interim headers, or leap years."""
    src = f"{period_label} {(text or '')[:1500]}"
    m_rng = _DATE_RANGE_RE.search(src)
    if m_rng:
        try:
            d1 = date(int(m_rng.group(3)), int(m_rng.group(2)), int(m_rng.group(1)))
            d2 = date(int(m_rng.group(6)), int(m_rng.group(5)), int(m_rng.group(4)))
            delta = (d2 - d1).days + 1
            if 28 <= delta <= 550:
                return delta
        except ValueError:
            pass

    if _QUARTER_RE.search(period_label):
        return 91
    if _HALF_RE.search(period_label):
        return 182

    m_mo = _MONTHS_COUNT_RE.search(src)
    if m_mo:
        months = int(m_mo.group(1))
        if 1 <= months <= 18:
            return round(months * 30.4167)

    my = _PERIOD_YEAR_RE.search(period_label)
    if my:
        yr = int(my.group(1))
        is_leap = (yr % 4 == 0 and yr % 100 != 0) or (yr % 400 == 0)
        return 366 if is_leap else 365
    return 365
