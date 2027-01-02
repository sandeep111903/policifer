"""Document Classification, 5-Tier European Assurance Precedence & 3-Tier Confidence Banding (G-04, G-09).

Implements Product Plan §3C (doc class vs period decoupling), §3E (5-tier assurance precedence,
clean upgrade, Conflict Card, Higher-Trust Source Available prompt), and §3G (confidence bands
`<0.70` Tier 1 block / `0.70-0.89` Tier 2 advisory / `>=0.90` Tier 3 auto-accept).
"""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import Literal

DocClass = Literal[
    "ANNUAL_REPORT",
    "MGMT_ACCOUNTS",
    "LE",
    "PROJECTION",
    "BUSINESS_PLAN",
    "TRANSACTION_DATA",
    "TAX_RETURN",
    "SUPPORTING_DOCUMENT",
]
AssuranceType = Literal["AUDITED", "REVIEWED", "COMPILED", "UNAUDITED", "INTERNAL"]
ConfidenceBand = Literal["TIER1_LOW", "TIER2_MEDIUM", "TIER3_HIGH"]
PrecedenceDecision = Literal["CLEAN_UPGRADE", "CONFLICT_CARD", "HIGHER_TRUST_PROMPT", "HOLD_EXISTING"]

# Product Plan §3E 5-tier European banking assurance hierarchy (1 = highest trust, 5 = lowest)
ASSURANCE_TO_TIER: MappingProxyType[str, int] = MappingProxyType({
    "AUDITED": 1,
    "REVIEWED": 2,
    "COMPILED": 3,
    "UNAUDITED": 4,
    "INTERNAL": 5,
})

CONFIDENCE_TIER1_THRESHOLD = 0.70
CONFIDENCE_TIER3_THRESHOLD = 0.90


def tier_for_assurance(assurance_type: str | None) -> int:
    """Map an assurance type string to its 1..5 trust tier (defaults to Tier 4 UNAUDITED)."""
    if not assurance_type:
        return 4
    return ASSURANCE_TO_TIER.get(assurance_type.strip().upper(), 4)


def classify_confidence_band(confidence: float | None) -> tuple[ConfidenceBand, str]:
    """Classify extraction/mapping confidence into Product Plan §3G 3-tier bands.

    Returns `(band, queue_action)`:
      - `< 0.70` -> `("TIER1_LOW", "BLOCK_FREEZE")`
      - `0.70..0.89` -> `("TIER2_MEDIUM", "ADVISORY_REVIEW")`
      - `>= 0.90` -> `("TIER3_HIGH", "AUTO_ACCEPTED")`
    """
    if confidence is None:
        return "TIER1_LOW", "BLOCK_FREEZE"
    if confidence < CONFIDENCE_TIER1_THRESHOLD:
        return "TIER1_LOW", "BLOCK_FREEZE"
    if confidence < CONFIDENCE_TIER3_THRESHOLD:
        return "TIER2_MEDIUM", "ADVISORY_REVIEW"
    return "TIER3_HIGH", "AUTO_ACCEPTED"


def decide_source_precedence(
    *,
    existing_tier: int,
    incoming_tier: int,
    is_override_locked: bool,
) -> PrecedenceDecision:
    """Apply Product Plan §3E assurance precedence & conditional override-lock rules.

    Lower integer tier = higher assurance (Tier 1 Audited > Tier 4 Draft > Tier 5 Interim).
    """
    if is_override_locked:
        if incoming_tier < existing_tier:
            # Strictly higher-trust document arrives over a specialist override lock -> never break silently;
            # raise a "Higher-Trust Source Available" Conflict Card!
            return "HIGHER_TRUST_PROMPT"
        # Equal or lower-tier document -> specialist lock holds automatically
        return "HOLD_EXISTING"

    if incoming_tier < existing_tier:
        # Strictly higher assurance replaces lower assurance cleanly (old source retained in history)
        return "CLEAN_UPGRADE"
    return "CONFLICT_CARD"


def classify_doc_class(file_name: str, sample_text: str = "") -> DocClass:
    """Classify a financial document's class strictly decoupled from fiscal period/year metadata."""
    raw = f"{(file_name or '').lower()} {(sample_text or '')[:3000].lower()}"
    combined = re.sub(r"[_-]+", " ", raw)
    if re.search(r"\b(bank\s+statement|transaction\s+data|mt940|camt\.053|rekeningafschrift)\b", combined):
        return "TRANSACTION_DATA"
    if re.search(r"\b(tax\s+return|vennootschapsbelasting|inkomstenbelasting|aangifte\s+vpb|corporation\s+tax)\b", combined):
        return "TAX_RETURN"
    if re.search(r"\b(business\s+plan|ondernemingsplan|turnaround\s+plan)\b", combined):
        return "BUSINESS_PLAN"
    if re.search(r"\b(forecast|prognose|projection|budget\s+20\d\d|liquidity\s+budget)\b", combined):
        return "PROJECTION"
    if re.search(r"\b(latest\s+estimate|\ble\s*20\d\d\b|verwachting\s+lopend)\b", combined):
        return "LE"
    if re.search(r"\b(management\s+accounts|interim|ytd|tussentijdse\s+cijfers|kwartaalcijfers|trial\s+balance)\b", combined):
        return "MGMT_ACCOUNTS"
    if re.search(r"\b(annual\s+report|annual\s+accounts|jaarrekening|jaarverslag|jahresabschluss|statutory\s+accounts|balance\s+sheet)\b", combined):
        return "ANNUAL_REPORT"
    return "SUPPORTING_DOCUMENT"
