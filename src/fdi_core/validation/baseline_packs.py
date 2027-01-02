"""Curated Jurisdiction & GAAP Regulatory Baseline Packs (`NL -> UK -> DE`) and Policy Overlay Reference.

All baseline packs are authored, Golden-Vector tested, versioned, and shipped as platform releases
(never fetched from the web or LLM-generated at onboarding).
"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

import defusedxml.ElementTree as SafeET

from src.fdi_core.validation.neutral_reference import compute_neutral_health_reference

DMN_RESOURCES_DIR = (
    Path(__file__).resolve().parents[3]
    / "infra"
    / "dmn-service"
    / "src"
    / "main"
    / "resources"
)


@dataclass(frozen=True)
class BaselinePackSpec:
    template_key: str
    version: int
    release_tag: str
    country_code: str | None  # None => universal EU-IFRS fallback
    primary_gaap: str
    effective_from: str  # ISO date YYYY-MM-DD
    effective_to: str | None
    resource_filename: str
    display_name: str
    source_references: tuple[dict[str, str], ...]
    synonym_pack: dict[str, tuple[str, ...]]
    regulatory_notes: str

    @property
    def dmn_path(self) -> Path:
        return DMN_RESOURCES_DIR / self.resource_filename

    def load_xml(self) -> str:
        return self.dmn_path.read_text(encoding="utf-8")

    def xml_sha256(self) -> str:
        return hashlib.sha256(self.load_xml().encode("utf-8")).hexdigest()


UNIVERSAL_IFRS_REFERENCES: tuple[dict[str, str], ...] = (
    {
        "code": "EU_IFRS_2023_1803",
        "title": "Commission Regulation (EU) 2023/1803 — EU-Endorsed IFRS",
        "url": "https://eur-lex.europa.eu/eli/reg/2023/1803/oj",
    },
    {
        "code": "IFRS_18_2026_338",
        "title": "Commission Regulation (EU) 2026/338 — IFRS 18 Presentation and Disclosure",
        "url": "https://eur-lex.europa.eu/eli/reg/2026/338/oj",
    },
    {
        "code": "EBA_GL_2020_06",
        "title": "EBA Guidelines on Loan Origination and Monitoring (EBA/GL/2020/06)",
        "url": "https://www.eba.europa.eu/publications-and-media/publications/guidelines-loan-origination-and-monitoring",
    },
    {
        "code": "IAASB_ISA_570",
        "title": "IAASB ISA 570 (Revised) — Going Concern",
        "url": "https://www.iaasb.org/publications/international-standard-auditing-isa-570-revised-going-concern",
    },
)


BASELINE_PACK_SPECS: tuple[BaselinePackSpec, ...] = (
    BaselinePackSpec(
        template_key="neutral-health-ifrs",
        version=1,
        release_tag="v1.0.0",
        country_code=None,
        primary_gaap="IFRS",
        effective_from="2026-01-01",
        effective_to=None,
        resource_filename="neutral-health-ifrs.dmn",
        display_name="Universal EU-Endorsed IFRS Neutral Financial Health Baseline",
        source_references=UNIVERSAL_IFRS_REFERENCES,
        synonym_pack={
            "revenue": ("Revenue", "Revenue from contracts with customers", "Net turnover"),
            "ebit": ("Operating profit", "Profit from operating activities", "Operating income"),
            "netResult": ("Profit for the year", "Net profit", "Profit or loss"),
            "equity": ("Total equity", "Equity attributable to owners of the parent"),
            "totalAssets": ("Total assets",),
            "totalEquityAndLiabilities": ("Total equity and liabilities",),
        },
        regulatory_notes="Universal Layer 1 baseline: 11 derived fields and 21 neutral financial health ratios with zero bank policy thresholds.",
    ),
    BaselinePackSpec(
        template_key="nl-bw2-sbr",
        version=1,
        release_tag="v1.0.0",
        country_code="NL",
        primary_gaap="DUTCH_GAAP",
        effective_from="2026-01-01",
        effective_to=None,
        resource_filename="nl-bw2-sbr.dmn",
        display_name="Netherlands — Book 2 BW Art. 2:393/2:396 & SBR Baseline Pack",
        source_references=(
            *UNIVERSAL_IFRS_REFERENCES,
            {
                "code": "NL_BW2_TITLE9",
                "title": "Burgerlijk Wetboek Boek 2 Titel 9 (Art. 2:393, 2:396, 2:397)",
                "url": "https://wetten.overheid.nl/BWBR0003045",
            },
            {
                "code": "EU_DIR_2023_2775",
                "title": "Commission Delegated Directive (EU) 2023/2775 — Size Criteria Adjustment",
                "url": "https://eur-lex.europa.eu/eli/dir_del/2023/2775/oj",
            },
        ),
        synonym_pack={
            "revenue": ("Netto-omzet", "Bedrijfsopbrengsten", "Omzet"),
            "cogs": ("Kostprijs van de omzet", "Inkoopwaarde van de omzet"),
            "staffCosts": ("Lonen en salarissen", "Personeelskosten", "Sociale lasten"),
            "depreciation": ("Afschrijvingen op immateriële en materiële vaste activa", "Afschrijvingen"),
            "equity": ("Eigen vermogen", "Groepsvermogen"),
            "subordinatedDebt": ("Achtergestelde leningen", "Achtergestelde schulden"),
            "receivables": ("Vorderingen", "Handelsdebiteuren"),
            "inventory": ("Voorraden", "Onderhanden werk"),
            "cash": ("Liquide middelen", "Bank en kas"),
            "totalAssets": ("Totaal activa", "Balanstotaal activa"),
            "totalEquityAndLiabilities": ("Totaal passiva", "Totaal eigen vermogen en schulden"),
        },
        regulatory_notes="Dutch BW2 2-of-3 statutory audit thresholds (>7.5M assets, >15M revenue, >=50 FTE), garantievermogen flag, ISA 570 / SBR assurance checks.",
    ),
    BaselinePackSpec(
        template_key="uk-frs102",
        version=1,
        release_tag="v1.0.0",
        country_code="GB",
        primary_gaap="UK_GAAP",
        effective_from="2025-04-06",
        effective_to=None,
        resource_filename="uk-frs102.dmn",
        display_name="United Kingdom — Companies Act 2006 s.382/s.477 & FRS 102 Baseline Pack",
        source_references=(
            *UNIVERSAL_IFRS_REFERENCES,
            {
                "code": "UK_CA2006_S382",
                "title": "UK Companies Act 2006 Section 382 & Section 477 (2025 Threshold Uplift)",
                "url": "https://www.legislation.gov.uk/ukpga/2006/46/section/382",
            },
            {
                "code": "FRC_FRS_102",
                "title": "FRC FRS 102 — The Financial Reporting Standard applicable in the UK and Republic of Ireland",
                "url": "https://www.frc.org.uk/library/standards-codes-policy/accounting-and-reporting/uk-accounting-standards/frs-102/",
            },
        ),
        synonym_pack={
            "revenue": ("Turnover", "Revenue from contracts with customers"),
            "cogs": ("Cost of sales",),
            "receivables": ("Debtors", "Trade debtors", "Amounts falling due within one year - Debtors"),
            "inventory": ("Stocks", "Work in progress"),
            "cash": ("Cash at bank and in hand",),
            "totalCurrentLiabilities": ("Creditors: amounts falling due within one year",),
            "longTermDebt": ("Creditors: amounts falling due after more than one year",),
            "equity": ("Capital and reserves", "Shareholders' funds", "Total equity"),
        },
        regulatory_notes="UK Companies Act 2006 s.382/s.477 2-of-3 statutory audit exemption thresholds (>7.5M assets, >15M turnover, >50 FTE) & FRS 102 synonyms.",
    ),
    BaselinePackSpec(
        template_key="de-hgb",
        version=1,
        release_tag="v1.0.0",
        country_code="DE",
        primary_gaap="HGB",
        effective_from="2024-04-17",
        effective_to=None,
        resource_filename="de-hgb.dmn",
        display_name="Germany — HGB §267/§316 & Anlagendeckung I Baseline Pack",
        source_references=(
            *UNIVERSAL_IFRS_REFERENCES,
            {
                "code": "DE_HGB_267_316",
                "title": "Handelsgesetzbuch (HGB) §267, §267a, §316 — Größenklassen & Prüfungspflicht",
                "url": "https://www.gesetze-im-internet.de/hgb/__267.html",
            },
            {
                "code": "EU_DIR_2023_2775",
                "title": "Commission Delegated Directive (EU) 2023/2775 — Size Criteria Adjustment",
                "url": "https://eur-lex.europa.eu/eli/dir_del/2023/2775/oj",
            },
        ),
        synonym_pack={
            "revenue": ("Umsatzerlöse", "Gesamtleistung"),
            "cogs": ("Materialaufwand", "Herstellungskosten der zur Erzielung der Umsatzerlöse erbrachten Leistungen"),
            "staffCosts": ("Personalaufwand", "Löhne und Gehälter"),
            "depreciation": ("Abschreibungen auf immaterielle Vermögensgegenstände und Sachanlagen",),
            "equity": ("Eigenkapital", "Gezeichnetes Kapital und Rücklagen"),
            "receivables": ("Forderungen aus Lieferungen und Leistungen", "Forderungen und sonstige Vermögensgegenstände"),
            "inventory": ("Vorräte", "Roh-, Hilfs- und Betriebsstoffe"),
            "cash": ("Kassenbestand, Bundesbankguthaben, Guthaben bei Kreditinstituten und Schecks", "Flüssige Mittel"),
            "totalAssets": ("Bilanzsumme Aktiva", "Summe Aktiva"),
            "totalEquityAndLiabilities": ("Bilanzsumme Passiva", "Summe Passiva"),
        },
        regulatory_notes="German HGB §267/§316 Größenklassen (>7.5M Bilanzsumme, >15M Umsatzerlöse, >50 Arbeitnehmer), Anlagendeckung I ratio, and HGB synonyms.",
    ),
)

BASELINE_PACKS_BY_KEY: dict[str, BaselinePackSpec] = {p.template_key: p for p in BASELINE_PACK_SPECS}
POLICY_OVERLAY_TEMPLATE_PATH = DMN_RESOURCES_DIR / "policy-overlay-template.dmn"

# Platform-locked prompt anchors seeded into fdi_platform.locked_prompts (Alembic 0003)
LOCKED_PLATFORM_PROMPTS: tuple[dict[str, Any], ...] = (
    {
        "prompt_key": "fdi.extraction.table_mapper",
        "tier": "PLATFORM_LOCKED",
        "country_code": None,
        "language_code": "en",
        "version": 1,
        "template_text": (
            "Map extracted financial statement line items strictly to approved canonical field IDs using "
            "provided document coordinates and synonym packs. Never fabricate, interpolate, or calculate "
            "numeric values; emit exact extracted strings with page and row provenance."
        ),
    },
    {
        "prompt_key": "fdi.narrative.non_advisory_brief",
        "tier": "PLATFORM_LOCKED",
        "country_code": None,
        "language_code": "en",
        "version": 1,
        "template_text": (
            "Draft a concise, strictly factual, non-advisory financial summary under 100 words citing only "
            "the provided deterministic ratios and validation flags. Never output credit scores, ratings, "
            "pricing recommendations, or approve/decline verdicts. Placeholders: {{period_label}}, {{ratios_json}}, {{checks_json}}."
        ),
    },
    {
        "prompt_key": "fdi.policy_rag.citation_grounder",
        "tier": "PLATFORM_LOCKED",
        "country_code": None,
        "language_code": "en",
        "version": 1,
        "template_text": (
            "Return only verbatim policy excerpts with exact document name, section path, and page number "
            "from the retrieved tenant policy chunks. Never invent thresholds or cite unretrieved clauses. "
            "Placeholders: {{query}}, {{retrieved_chunks}}."
        ),
    },
)


def resolve_baseline_pack(country_code: str | None, primary_gaap: str | None) -> BaselinePackSpec:
    """Resolve the best curated platform baseline pack for `(country_code, primary_gaap)`.

    Exact `(country, gaap)` match -> country match for local GAAP -> universal `neutral-health-ifrs`.
    """
    cc = (country_code or "").strip().upper()
    gaap = (primary_gaap or "").strip().upper()

    if gaap == "IFRS":
        return BASELINE_PACKS_BY_KEY["neutral-health-ifrs"]

    for spec in BASELINE_PACK_SPECS:
        if spec.country_code == cc and spec.primary_gaap == gaap:
            return spec

    # Country fallback when local GAAP alias is used (e.g. NL + RJ, GB + FRS102, DE + LOCAL_GAAP)
    for spec in BASELINE_PACK_SPECS:
        if spec.country_code == cc:
            return spec

    return BASELINE_PACKS_BY_KEY["neutral-health-ifrs"]


def _d(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    return Decimal(str(val))


def _q(val: Decimal, places: int = 4) -> str:
    fmt = Decimal(1).scaleb(-places)
    return str(val.quantize(fmt, rounding=ROUND_HALF_EVEN))


def compute_regional_baseline_reference(model_key: str, inp: dict[str, Any]) -> dict[str, Any]:
    """Pure-Decimal reference matching `neutral-health-ifrs`, `nl-bw2-sbr`, `uk-frs102`, and `de-hgb`."""
    base = compute_neutral_health_reference(inp)
    key = (model_key or "neutral-health-ifrs").strip().lower()
    if key not in ("nl-bw2-sbr", "uk-frs102", "de-hgb"):
        return {**base, "regulatory_metadata": {}}

    ta = _d(inp.get("totalAssets"))
    rev = _d(inp.get("revenue"))
    fte = _d(inp.get("employeesFte"))
    assurance = inp.get("assuranceType")
    opinion = inp.get("auditOpinion")
    gc_para = inp.get("goingConcernParagraph") is True

    known_count = int(ta is not None) + int(rev is not None) + int(fte is not None)

    if key == "nl-bw2-sbr":
        exceeded = (
            int(ta is not None and ta > Decimal(7500000))
            + int(rev is not None and rev > Decimal(15000000))
            + int(fte is not None and fte >= Decimal(50))
        )
        met_micro = (
            int(ta is not None and ta <= Decimal(450000))
            + int(rev is not None and rev <= Decimal(900000))
            + int(fte is not None and fte < Decimal(10))
        )
        basis = "NL_BW2_ART_2_396_397_2024"
        med_tier, small_tier, micro_tier = "MEDIUM_LARGE", "SMALL", "MICRO"
    elif key == "uk-frs102":
        exceeded = (
            int(ta is not None and ta > Decimal(7500000))
            + int(rev is not None and rev > Decimal(15000000))
            + int(fte is not None and fte > Decimal(50))
        )
        met_micro = (
            int(ta is not None and ta <= Decimal(500000))
            + int(rev is not None and rev <= Decimal(1000000))
            + int(fte is not None and fte <= Decimal(10))
        )
        basis = "UK_CA2006_S382_S477_2025"
        med_tier, small_tier, micro_tier = "MEDIUM_LARGE", "SMALL", "MICRO"
    else:  # de-hgb
        exceeded = (
            int(ta is not None and ta > Decimal(7500000))
            + int(rev is not None and rev > Decimal(15000000))
            + int(fte is not None and fte > Decimal(50))
        )
        met_micro = (
            int(ta is not None and ta <= Decimal(450000))
            + int(rev is not None and rev <= Decimal(900000))
            + int(fte is not None and fte <= Decimal(10))
        )
        basis = "DE_HGB_267_316_2024"
        med_tier, small_tier, micro_tier = "MITTELGROSS_GROSS", "KLEIN", "KLEINST"

    if known_count < 2:
        audit_cls: dict[str, Any] = {
            "size_tier": "UNKNOWN",
            "audit_required": None,
            "threshold_basis": basis,
            "criteria_exceeded": str(exceeded),
        }
    elif exceeded >= 2:
        audit_cls = {
            "size_tier": med_tier,
            "audit_required": True,
            "threshold_basis": basis,
            "criteria_exceeded": str(exceeded),
        }
    elif met_micro >= 2:
        audit_cls = {
            "size_tier": micro_tier,
            "audit_required": False,
            "threshold_basis": basis,
            "criteria_exceeded": str(exceeded),
        }
    else:
        audit_cls = {
            "size_tier": small_tier,
            "audit_required": False,
            "threshold_basis": basis,
            "criteria_exceeded": str(exceeded),
        }

    if gc_para or opinion in ("QUALIFIED", "ADVERSE", "DISCLAIMER"):
        gc_flag = "QUALIFIED_OR_GOING_CONCERN"
    elif audit_cls["audit_required"] is True and assurance != "AUDITED":
        gc_flag = "UNAUDITED_REQUIRED_AUDIT"
    else:
        gc_flag = "CLEAN"

    reg_meta: dict[str, Any] = {
        "pack_key": key,
        "statutoryAuditClassification": audit_cls,
        "goingConcernAssuranceFlag": gc_flag,
    }

    if key == "nl-bw2-sbr":
        sub_debt = _d(inp.get("subordinatedDebt"))
        sub_to_bank = inp.get("subordinated_to_bank") is True
        reg_meta["garantievermogenApplied"] = bool(sub_debt is not None and sub_debt > 0 and sub_to_bank)

    ratios = dict(base["ratios"])
    if key == "de-hgb":
        eq = _d(inp.get("equity"))
        tfa = _d(inp.get("tangibleFixedAssets"))
        ifa = _d(inp.get("intangibleFixedAssets"))
        ffa = _d(inp.get("financialFixedAssets"))
        if eq is None or (tfa is None and ifa is None and ffa is None):
            anl = {"value": None, "status": "MISSING_INPUTS"}
        else:
            fixed = (tfa or Decimal(0)) + (ifa or Decimal(0)) + (ffa or Decimal(0))
            if fixed <= 0:
                anl = {"value": None, "status": "DIVISION_BY_ZERO"}
            elif eq < 0:
                anl = {"value": _q(eq / fixed, 4), "status": "NEGATIVE_EQUITY"}
            else:
                anl = {"value": _q(eq / fixed, 4), "status": "OK"}
        ratios["ANLAGENDECKUNG_I"] = anl
        reg_meta["ANLAGENDECKUNG_I"] = anl

    return {"derived": base["derived"], "ratios": ratios, "regulatory_metadata": reg_meta}


DEFAULT_BCR_SENSITIVE_FIELDS: tuple[str, ...] = (
    "netResult",
    "depreciation",
    "interestExpense",
    "privateWithdrawals",
    "profitNormalizationCorrection",
    "postFinancingInterest",
    "postFinancingPrincipalRepayments",
    "otherAnnualObligations",
    "ebitda",
    "debtService",
    "equity",
    "totalAssets",
)


def extract_governance_config_from_xml(dmn_xml: str | None) -> dict[str, Any]:
    """Deterministically parse `governanceConfig` (`materiality_threshold_pct`, `bcr_sensitive_fields`) from DMN XML."""
    default_cfg: dict[str, Any] = {
        "materiality_threshold_pct": Decimal("5.0"),
        "bcr_sensitive_fields": list(DEFAULT_BCR_SENSITIVE_FIELDS),
    }
    if not dmn_xml:
        return default_cfg
    try:
        root = SafeET.fromstring(dmn_xml.encode("utf-8"))
    except (SafeET.ParseError, ValueError):
        return default_cfg

    for elem in root.iter():
        if elem.tag.endswith("}decision") and elem.attrib.get("name") == "governanceConfig":
            text = "".join(elem.itertext())
            m_pct = re.search(r"materiality_threshold_pct\s*:\s*([0-9]+(?:\.[0-9]+)?)", text)
            if m_pct:
                default_cfg["materiality_threshold_pct"] = Decimal(m_pct.group(1))
            m_fields = re.search(r"bcr_sensitive_fields\s*:\s*\[([^\]]*)\]", text, re.DOTALL)
            if m_fields:
                parsed = re.findall(r'"([^"]+)"', m_fields.group(1))
                if parsed:
                    default_cfg["bcr_sensitive_fields"] = parsed
            break
    return default_cfg


def compute_policy_overlay_reference(
    inp: dict[str, Any],
    *,
    dmn_xml: str | None = None,
) -> dict[str, Any]:
    """Exact Decimal reference matching `policy-overlay-template.dmn` (authoritative `Policy_v1.63.pdf` BCR)."""
    gov_raw = extract_governance_config_from_xml(dmn_xml)
    gov = {
        "materiality_threshold_pct": str(gov_raw["materiality_threshold_pct"]),
        "bcr_sensitive_fields": list(gov_raw["bcr_sensitive_fields"]),
    }

    is_fact_only = inp.get("isFactoringOnly") is True
    net_res = _d(inp.get("netResult"))
    depr = _d(inp.get("depreciation"))
    int_exp = _d(inp.get("interestExpense"))
    po = _d(inp.get("privateWithdrawals"))
    ch = _d(inp.get("profitNormalizationCorrection"))
    rn = _d(inp.get("postFinancingInterest"))
    aln = _d(inp.get("postFinancingPrincipalRepayments"))
    other_o = _d(inp.get("otherAnnualObligations"))

    # 1. BCR_HISTORICAL — Policy_v1.63.pdf pp. 20-21, 63-64: (NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)
    if is_fact_only:
        bcr_res: dict[str, Any] = {
            "value": None,
            "status": "EXEMPT",
            "threshold_verdict": "NOT_APPLICABLE_EXEMPT",
            "uwc_clause": "POL-FACTORING-EXEMPT",
        }
    elif any(x is None for x in (net_res, depr, int_exp, rn, aln)):
        bcr_res = {
            "value": None,
            "status": "MISSING_INPUTS",
            "threshold_verdict": "POLICY_UNDEFINED",
            "uwc_clause": None,
        }
    else:
        assert net_res is not None and depr is not None and int_exp is not None
        assert rn is not None and aln is not None
        num = net_res + depr + int_exp - (po or Decimal(0)) + (ch or Decimal(0))
        den = rn + aln + (other_o or Decimal(0))
        if den <= 0:
            bcr_res = {
                "value": None,
                "status": "DIVISION_BY_ZERO",
                "threshold_verdict": "POLICY_UNDEFINED",
                "uwc_clause": None,
            }
        else:
            val = (num / den).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
            if val < Decimal("1.10"):
                verdict, clause = "OUTSIDE_REFERENCE", "UWC-BCR-110"
            elif val < Decimal("1.20"):
                verdict, clause = "ADVISORY_REFERENCE", "UWC-BCR-120"
            else:
                verdict, clause = "WITHIN_REFERENCE", "UWC-BCR-REF-120"
            bcr_res = {
                "value": str(val),
                "status": "OK",
                "threshold_verdict": verdict,
                "uwc_clause": clause,
            }

    # 2. BCR_PROJECTED — Policy_v1.63.pdf pp. 20-21, 63-64: (NW_P + AS_P + R_P - PO + C_H) / (R_N + AL_N + O)
    p_net_res = _d(inp.get("projectedNetResult"))
    p_depr = _d(inp.get("projectedDepreciation"))
    p_int_exp = _d(inp.get("projectedInterestExpense"))
    if is_fact_only:
        bcr_proj_res: dict[str, Any] = {
            "value": None,
            "status": "EXEMPT",
            "threshold_verdict": "NOT_APPLICABLE_EXEMPT",
            "uwc_clause": "POL-FACTORING-EXEMPT",
        }
    elif any(x is None for x in (p_net_res, p_depr, p_int_exp, rn, aln)):
        bcr_proj_res = {
            "value": None,
            "status": "MISSING_INPUTS",
            "threshold_verdict": "POLICY_UNDEFINED",
            "uwc_clause": None,
        }
    else:
        assert p_net_res is not None and p_depr is not None and p_int_exp is not None
        assert rn is not None and aln is not None
        num_p = p_net_res + p_depr + p_int_exp - (po or Decimal(0)) + (ch or Decimal(0))
        den_p = rn + aln + (other_o or Decimal(0))
        if den_p <= 0:
            bcr_proj_res = {
                "value": None,
                "status": "DIVISION_BY_ZERO",
                "threshold_verdict": "POLICY_UNDEFINED",
                "uwc_clause": None,
            }
        else:
            val_p = (num_p / den_p).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
            if val_p < Decimal("1.10"):
                verdict_p, clause_p = "OUTSIDE_REFERENCE", "UWC-BCRP-110"
            elif val_p < Decimal("1.20"):
                verdict_p, clause_p = "ADVISORY_REFERENCE", "UWC-BCRP-120"
            else:
                verdict_p, clause_p = "WITHIN_REFERENCE", "UWC-BCRP-REF-120"
            bcr_proj_res = {
                "value": str(val_p),
                "status": "OK",
                "threshold_verdict": verdict_p,
                "uwc_clause": clause_p,
            }

    # 3. DEBT_TO_EBITDA_POLICY
    gd = _d(inp.get("grossDebt"))
    ebitda_in = _d(inp.get("ebitda"))
    ebit_in = _d(inp.get("ebit"))
    eff_ebitda = ebitda_in if ebitda_in is not None else (ebit_in + depr if (ebit_in is not None and depr is not None) else None)
    cyclical = inp.get("isCyclicalSector") is True

    if gd is None or eff_ebitda is None:
        lev_res: dict[str, Any] = {
            "value": None,
            "status": "MISSING_INPUTS",
            "threshold_verdict": "POLICY_UNDEFINED",
            "uwc_clause": None,
        }
    elif eff_ebitda <= 0:
        lev_res = {
            "value": None,
            "status": "NEGATIVE_OR_ZERO_EBITDA",
            "threshold_verdict": "OUTSIDE_REFERENCE",
            "uwc_clause": "UWC-LEV-NEG-EBITDA",
        }
    else:
        val = (gd / eff_ebitda).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
        within_lim = Decimal("3.0") if cyclical else Decimal("4.0")
        adv_lim = Decimal("4.0") if cyclical else Decimal("5.0")
        clause = "UWC-LEV-CYC" if cyclical else "UWC-LEV-STD"
        verdict = "WITHIN_REFERENCE" if val <= within_lim else ("ADVISORY_REFERENCE" if val <= adv_lim else "OUTSIDE_REFERENCE")
        lev_res = {
            "value": str(val),
            "status": "OK",
            "threshold_verdict": verdict,
            "uwc_clause": clause,
        }

    # 4. DEBTOR_CONCENTRATION
    largest = _d(inp.get("largestDebtorExposure"))
    book = _d(inp.get("debtorBookTotal"))
    if largest is None or book is None:
        dc_res: dict[str, Any] = {
            "value": None,
            "status": "MISSING_INPUTS",
            "threshold_verdict": "NOT_APPLICABLE_EXEMPT",
            "uwc_clause": None,
        }
    elif book <= 0:
        dc_res = {
            "value": None,
            "status": "DIVISION_BY_ZERO",
            "threshold_verdict": "POLICY_UNDEFINED",
            "uwc_clause": None,
        }
    else:
        val = (largest / book).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
        dc_res = {
            "value": str(val),
            "status": "OK",
            "threshold_verdict": "WITHIN_REFERENCE" if val <= Decimal("0.25") else "OUTSIDE_REFERENCE",
            "uwc_clause": "UWC-06",
        }

    # 5. FIGURES_TIMELINESS_MONTHS
    age = _d(inp.get("figuresAgeMonths"))
    if age is None:
        age_res: dict[str, Any] = {
            "value": None,
            "status": "MISSING_INPUTS",
            "threshold_verdict": "NOT_APPLICABLE_EXEMPT",
            "uwc_clause": None,
        }
    else:
        val_age = age.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        verdict = "WITHIN_REFERENCE" if age <= Decimal(18) else ("ADVISORY_REFERENCE" if age <= Decimal(24) else "OUTSIDE_REFERENCE")
        age_res = {
            "value": str(val_age),
            "status": "OK",
            "threshold_verdict": verdict,
            "uwc_clause": "POL-AGE-24M",
        }

    # 6. OPERATING_HISTORY_YEARS
    hist = _d(inp.get("operatingHistoryYears"))
    if hist is None:
        hist_res: dict[str, Any] = {
            "value": None,
            "status": "MISSING_INPUTS",
            "threshold_verdict": "NOT_APPLICABLE_EXEMPT",
            "uwc_clause": None,
        }
    else:
        val_hist = hist.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        if hist >= Decimal(3):
            verdict, clause = "WITHIN_REFERENCE", "POL-HIST-3Y"
        elif hist >= Decimal(1):
            verdict, clause = "ADVISORY_REFERENCE", "STARTER_MONITOR"
        else:
            verdict, clause = "OUTSIDE_REFERENCE", "POL-HIST-1Y"
        hist_res = {
            "value": str(val_hist),
            "status": "OK",
            "threshold_verdict": verdict,
            "uwc_clause": clause,
        }

    return {
        "governance": gov,
        "ratios": {
            "BCR_HISTORICAL": bcr_res,
            "BCR_PROJECTED": bcr_proj_res,
            "DEBT_TO_EBITDA_POLICY": lev_res,
            "DEBTOR_CONCENTRATION": dc_res,
            "FIGURES_TIMELINESS_MONTHS": age_res,
            "OPERATING_HISTORY_YEARS": hist_res,
        },
    }


def _extract_decisions_map(dmn_xml: str) -> dict[str, str]:
    root = SafeET.fromstring(dmn_xml.encode("utf-8"))
    out: dict[str, str] = {}
    for elem in root.iter():
        if elem.tag.endswith("}decision"):
            name = elem.attrib.get("name", "")
            if name:
                out[name] = " ".join("".join(elem.itertext()).split())
    return out


def diff_dmn_xml(
    current_xml: str,
    target_xml: str,
    *,
    original_base_xml: str | None = None,
) -> dict[str, Any]:
    """Compute structured decision-level diff, unified XML diff, and conflict detection for baseline upgrades."""
    cur_decs = _extract_decisions_map(current_xml)
    tgt_decs = _extract_decisions_map(target_xml)
    orig_decs = _extract_decisions_map(original_base_xml) if original_base_xml else {}

    added = sorted(set(tgt_decs) - set(cur_decs))
    removed = sorted(set(cur_decs) - set(tgt_decs))
    modified: list[str] = []
    conflicts: list[dict[str, Any]] = []

    for name in sorted(set(cur_decs) & set(tgt_decs)):
        if cur_decs[name] != tgt_decs[name]:
            modified.append(name)
            if original_base_xml and name in orig_decs:
                tenant_edited = cur_decs[name] != orig_decs[name]
                platform_changed = tgt_decs[name] != orig_decs[name]
                if tenant_edited and platform_changed:
                    conflicts.append(
                        {
                            "decision_name": name,
                            "reason": "BOTH_TENANT_AND_PLATFORM_MODIFIED",
                            "tenant_expression": cur_decs[name][:200],
                            "platform_expression": tgt_decs[name][:200],
                        }
                    )

    unified = "\n".join(
        difflib.unified_diff(
            current_xml.splitlines(),
            target_xml.splitlines(),
            fromfile="tenant-active.dmn",
            tofile="platform-target.dmn",
            lineterm="",
            n=2,
        )
    )
    return {
        "added_decisions": added,
        "removed_decisions": removed,
        "modified_decisions": modified,
        "conflicts": conflicts,
        "has_conflicts": len(conflicts) > 0,
        "unified_diff": unified[:16000],
    }


def merge_dmn_xml_preserving_tenant_edits(
    current_xml: str,
    target_xml: str,
    *,
    original_base_xml: str | None = None,
) -> tuple[str, list[str]]:
    """3-way XML decision merge: preserve non-conflicting tenant decision edits on top of upgraded platform XML."""
    import xml.etree.ElementTree as ET

    if not original_base_xml:
        return target_xml, []

    cur_decs = _extract_decisions_map(current_xml)
    tgt_decs = _extract_decisions_map(target_xml)
    orig_decs = _extract_decisions_map(original_base_xml)

    # Identify decisions modified ONLY by the tenant (platform left unchanged vs original base)
    tenant_only_edits: set[str] = set()
    for name, cur_expr in cur_decs.items():
        if name in orig_decs and name in tgt_decs:
            tenant_edited = cur_expr != orig_decs[name]
            platform_changed = tgt_decs[name] != orig_decs[name]
            if tenant_edited and not platform_changed:
                tenant_only_edits.add(name)

    if not tenant_only_edits:
        return target_xml, []

    cur_root = SafeET.fromstring(current_xml.encode("utf-8"))
    tgt_root = SafeET.fromstring(target_xml.encode("utf-8"))

    cur_elems = {
        elem.attrib["name"]: elem
        for elem in cur_root
        if elem.tag.endswith("}decision") and "name" in elem.attrib
    }
    preserved: list[str] = []
    for idx, elem in enumerate(list(tgt_root)):
        if elem.tag.endswith("}decision"):
            dname = elem.attrib.get("name", "")
            if dname in tenant_only_edits and dname in cur_elems:
                tgt_root.remove(elem)
                tgt_root.insert(idx, cur_elems[dname])
                preserved.append(dname)

    merged_xml = ET.tostring(tgt_root, encoding="unicode", xml_declaration=True)
    return merged_xml, sorted(preserved)
