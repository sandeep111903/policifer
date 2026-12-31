# Standalone FDI (`fdi_core`) — Clause-by-Clause Regulatory-to-DMN Translation Matrix

> **Status**: **Sprint 5 Phase 1 Authoritative Mapping** *(Anchored to `docs/FDI_ARCHITECTURE_BLUEPRINT.md` §9 & `docs/SPRINT_PLAYBOOK.md` Sprint 5)*
> **Rule**: Every jurisdiction baseline pack (`neutral-health-ifrs`, `nl-bw2-sbr`, `uk-frs102`, `de-hgb`) is authored, Golden-Vector tested, versioned, and shipped as part of platform releases — **never** auto-generated from raw web PDFs at onboarding.
> **Build Sequence**: Universal **EU-IFRS** (`neutral-health-ifrs`) → **Netherlands (`nl-bw2-sbr`)** → **United Kingdom (`uk-frs102`)** → **Germany (`de-hgb`)** + **Policy Overlay Template (`policy-overlay-template`)**.

---

## 1. Boundary & Layer Ownership

| Regulatory / Accounting Framework | Official Source Reference | FDI Layer | Concrete Deterministic Artifacts |
|---|---|---|---|
| **EU-Endorsed IFRS** (`Reg. (EU) 2023/1803`) | https://eur-lex.europa.eu/eli/reg/2023/1803/oj | Layer 1 (`neutral-health-ifrs.dmn` + `checks.py`) | 93 canonical v2.0 fields, 11 derived fields, 21 universal health ratios (`FEEL BigDecimal`), locked `C-01..C-14`. |
| **IFRS 18** (`Reg. (EU) 2026/338`, eff. Jan 2027) & **EBA FINREP** (`Sep 2027`) | https://eur-lex.europa.eu/eli/reg/2026/338/oj | Layer 1 (`canonical_fields` + `neutral-health-ifrs.dmn`) | Operating / Investing / Financing P&L taxonomy synonyms (`operatingProfit`, `ebit`, `netResult`), comparative prior-period fields. |
| **EBA/GL/2020/06** (Loan Origination & Monitoring) & **IAASB ISA 570** (Going Concern) | https://www.eba.europa.eu/publications-and-media/publications/guidelines-loan-origination-and-monitoring | Layer 1 (`neutral-health-ifrs.dmn` + Governance) | 21 health indicators, statement aging (`figuresAgeMonths`), assurance/opinion metadata (`assuranceType`, `auditOpinion`, `goingConcernParagraph`), 4-eyes SoD, WORM audit trail. |
| **Dutch Book 2 BW Art. 2:393 & 2:396** + **SBR Mandate (Jan 2026)** | https://wetten.overheid.nl/BWBR0003045 | Layer 1 (`nl-bw2-sbr.dmn`) | 2-of-3 statutory audit size classification (`MICRO` / `SMALL` / `MEDIUM_LARGE` using 2024 EU Directive 2023/2775 thresholds: `totalAssets > €7.5M`, `revenue > €15M`, `employeesFte >= 50`), *garantievermogen* (subordinated debt included in equity when `subordinated_to_bank == true`), Dutch statutory synonyms. |
| **UK Companies Act 2006 s.382 / s.477** + **FRS 102 (2024 Periodic Review)** | https://www.legislation.gov.uk/ukpga/2006/46/section/382 | Layer 1 (`uk-frs102.dmn`) | 2-of-3 UK audit exemption size classification (2025 UK SI thresholds: `totalAssets > £7.5M`, `revenue > £15M`, `employeesFte > 50`), `interest_cover_basis = "EBIT"` convention option, UK statutory synonyms (*Turnover*, *Debtors*, *Creditors falling due within one year*). |
| **German HGB §267 / §267a / §316** | https://www.gesetze-im-internet.de/hgb/__267.html | Layer 1 (`de-hgb.dmn`) | 2-of-3 German *Größenklassen* (`KLEINST` / `KLEIN` / `MITTELGROSS_GROSS` using 2024 BilRUG/EU Directive uplift: `totalAssets > €7.5M`, `revenue > €15M`, `employeesFte > 50` → mandatory *Abschlussprüfung* §316), *Anlagendeckung I* (`equity / fixedAssets`), German HGB synonyms (*Umsatzerlöse*, *Forderungen*, *Verbindlichkeiten*). |
| **Bank Internal Credit Policy** (e.g., `Policy/Policy_v1.63.pdf` authoritative; `TEST-CRP-001` test fixture) | Tenant-uploaded Policy Pack (`fdi_core.policy_packs`) | Layer 2 (`POLICY_OVERLAY` `.dmn`) | `BCR_HISTORICAL` & `BCR_PROJECTED` (`(NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)`), `DEBT_TO_EBITDA` cyclical bands, `DEBTOR_CONCENTRATION` (`UWC-06`), `EXEMPT_IF` factoring exemption, tenant-governed `materiality_threshold_pct`, `bcr_sensitive_fields`, UWC clause citations. |
| **Out of Scope for FDI DMN** | CRR III (`Reg. 2024/1623`), IFRS 9 ECL, AMLR/AMLD6, CSRD | Downstream Risk Engine / Policy RAG Only | Never compute PD/LGD/RWA/ECL or approve/decline underwriting verdicts inside FDI (EU AI Act high-risk boundary). |

---

## 2. Exact DMN Decision Table Translation Per Pack

### A. Universal Neutral Health Core (`neutral-health-ifrs.dmn` — `v1.0.0`, Inherited by All Packs)
- **Inputs**: 48 canonical v2.0 inputs (all in `fdi_platform.seed_canonical_fields` via Alembic `0002`).
- **Decisions**: 11 derived fields + 21 universal health ratios (`REVENUE_GROWTH`, `EBITDA_GROWTH`, `GROSS_MARGIN_PCT`, `EBITDA_MARGIN`, `NET_MARGIN`, `STAFF_COST_RATIO`, `CURRENT_RATIO`, `QUICK_RATIO`, `WORKING_CAPITAL_DAYS` [incl. `DSO`/`DIO`/`DPO`], `EQUITY_RATIO`, `GUARANTEE_CAPITAL_RATIO`, `TANGIBLE_SOLVENCY`, `DEBT_TO_EQUITY`, `DEBT_TO_EBITDA`, `NET_DEBT_TO_EBITDA`, `DSCR`, `DSCR_AFTER_TAX`, `INTEREST_COVER`, `CASH_CONVERSION`, `FREE_CASH_FLOW`, `CAPEX_TO_DEPRECIATION`) — zero policy thresholds, zero `TEST-CRP-001` references.
- **Additional Regulatory Readiness Outputs** (added in regional packs while preserving 100% Golden-Vector parity on all 11 derived + 21 ratios):
  - `statutoryAuditClassification`: deterministic DMN decision returning `{size_tier, audit_required, threshold_basis, criteria_exceeded}`
  - `goingConcernAssuranceFlag`: deterministic ISA 570 / EBA/GL/2020/06 indicator (`CLEAN` | `UNAUDITED_REQUIRED_AUDIT` | `QUALIFIED_OR_GOING_CONCERN`)

### B. Pack 1 — Netherlands (`nl-bw2-sbr.dmn`, `country_code='NL'`, `primary_gaap='DUTCH_GAAP'`, `release_tag='v1.0.0'`)
- **Statutory Clause Mapping**:
  1. **Book 2 BW Art. 2:396 / 2:397 (2024 EU Directive 2023/2775 thresholds, eff. FY2024+)**:
     - `assets_exceeded = totalAssets != null and totalAssets > 7500000`
     - `revenue_exceeded = revenue != null and revenue > 15000000`
     - `fte_exceeded = employeesFte != null and employeesFte >= 50`
     - `criteria_exceeded >= 2` → `size_tier = "MEDIUM_LARGE"`, `audit_required = true` (BW2 Art. 2:393 mandatory *accountantsverklaring*).
     - Micro threshold (`totalAssets <= 450000`, `revenue <= 900000`, `employeesFte < 10`, >=2 met) → `size_tier = "MICRO"`, `audit_required = false`; else `size_tier = "SMALL"`, `audit_required = false`.
  2. **Dutch *Garantievermogen* (RJ / Banking Practice)**:
     - Inherited `adjustedEquity` adds `subordinatedDebt` when `subordinated_to_bank == true`; NL pack flags `garantievermogenApplied = true` when applied.
  3. **SBR Filing Mandate (Jan 2026) & ISA 570 Going Concern**:
     - Flags `UNAUDITED_REQUIRED_AUDIT` when `audit_required == true` and `assuranceType` is not `"AUDITED"`.
     - Flags `QUALIFIED_OR_GOING_CONCERN` when `goingConcernParagraph == true` or `auditOpinion` in `("QUALIFIED", "ADVERSE", "DISCLAIMER")`.
  4. **Dutch Canonical Synonym Pack (`synonym_pack`)**:
     - `revenue`: `["Netto-omzet", "Bedrijfsopbrengsten", "Omzet"]`
     - `cogs`: `["Kostprijs van de omzet", "Inkoopwaarde van de omzet"]`
     - `staffCosts`: `["Lonen en salarissen", "Personeelskosten", "Sociale lasten"]`
     - `depreciation`: `["Afschrijvingen op immateriële en materiële vaste activa", "Afschrijvingen"]`
     - `equity`: `["Eigen vermogen", "Groepsvermogen"]`
     - `subordinatedDebt`: `["Achtergestelde leningen", "Achtergestelde schulden"]`
     - `receivables`: `["Vorderingen", "Handelsdebiteuren"]`
     - `inventory`: `["Voorraden", "Onderhanden werk"]`
     - `cash`: `["Liquide middelen", "Bank en kas"]`
     - `totalAssets`: `["Totaal activa", "Balanstotaal activa"]`
     - `totalEquityAndLiabilities`: `["Totaal passiva", "Totaal eigen vermogen en schulden"]`

### C. Pack 2 — United Kingdom (`uk-frs102.dmn`, `country_code='GB'`, `primary_gaap='UK_GAAP'`, `release_tag='v1.0.0'`)
- **Statutory Clause Mapping**:
  1. **UK Companies Act 2006 s.382 & s.477 (Companies (Accounts and Reports) Amendment Regulations 2024, eff. Apr 2025)**:
     - `assets_exceeded = totalAssets != null and totalAssets > 7500000` (GBP)
     - `revenue_exceeded = revenue != null and revenue > 15000000` (GBP)
     - `fte_exceeded = employeesFte != null and employeesFte > 50`
     - `criteria_exceeded >= 2` → `size_tier = "MEDIUM_LARGE"`, `audit_required = true` (not exempt under s.477).
     - Micro threshold (`totalAssets <= 500000`, `revenue <= 1000000`, `employeesFte <= 10`, >=2 met) → `size_tier = "MICRO"`; else `size_tier = "SMALL"`.
  2. **UK FRS 102 Synonym Pack (`synonym_pack`)**:
     - `revenue`: `["Turnover", "Revenue from contracts with customers"]`
     - `cogs`: `["Cost of sales"]`
     - `receivables`: `["Debtors", "Trade debtors", "Amounts falling due within one year - Debtors"]`
     - `inventory`: `["Stocks", "Work in progress"]`
     - `cash`: `["Cash at bank and in hand"]`
     - `totalCurrentLiabilities`: `["Creditors: amounts falling due within one year"]`
     - `longTermDebt`: `["Creditors: amounts falling due after more than one year"]`
     - `equity`: `["Capital and reserves", "Shareholders' funds", "Total equity"]`

### D. Pack 3 — Germany (`de-hgb.dmn`, `country_code='DE'`, `primary_gaap='HGB'`, `release_tag='v1.0.0'`)
- **Statutory Clause Mapping**:
  1. **HGB §267 / §267a / §316 (*Zweites Gesetz zur Änderung des DWD-Gesetzes / EU Directive 2023/2775 uplift*, eff. FY2023/2024+)**:
     - `assets_exceeded = totalAssets != null and totalAssets > 7500000` (EUR *Bilanzsumme*)
     - `revenue_exceeded = revenue != null and revenue > 15000000` (EUR *Umsatzerlöse*)
     - `fte_exceeded = employeesFte != null and employeesFte > 50` (*Arbeitnehmer im Jahresdurchschnitt*)
     - `criteria_exceeded >= 2` → `size_tier = "MITTELGROSS_GROSS"`, `audit_required = true` (HGB §316 *Pflichtprüfung*).
     - Micro (§267a: `totalAssets <= 450000`, `revenue <= 900000`, `employeesFte <= 10`, >=2 met) → `size_tier = "KLEINST"`; else `size_tier = "KLEIN"`.
  2. **German HGB Additional Ratio**:
     - `ANLAGENDECKUNG_I`: `equity / (tangibleFixedAssets + intangibleFixedAssets + financialFixedAssets)` (null-safe `BigDecimal`, `INSUFFICIENT_DATA` / `DIV_BY_ZERO` propagation).
  3. **German HGB Synonym Pack (`synonym_pack`)**:
     - `revenue`: `["Umsatzerlöse", "Gesamtleistung"]`
     - `cogs`: `["Materialaufwand", "Herstellungskosten der zur Erzielung der Umsatzerlöse erbrachten Leistungen"]`
     - `staffCosts`: `["Personalaufwand", "Löhne und Gehälter"]`
     - `depreciation`: `["Abschreibungen auf immaterielle Vermögensgegenstände und Sachanlagen"]`
     - `equity`: `["Eigenkapital", "Gezeichnetes Kapital und Rücklagen"]`
     - `receivables`: `["Forderungen aus Lieferungen und Leistungen", "Forderungen und sonstige Vermögensgegenstände"]`
     - `inventory`: `["Vorräte", "Roh-, Hilfs- und Betriebsstoffe"]`
     - `cash`: `["Kassenbestand, Bundesbankguthaben, Guthaben bei Kreditinstituten und Schecks", "Flüssige Mittel"]`
     - `totalAssets`: `["Bilanzsumme Aktiva", "Summe Aktiva"]`
     - `totalEquityAndLiabilities`: `["Bilanzsumme Passiva", "Summe Passiva"]`

### E. Layer 2 — Bank Policy Overlay Template (`policy-overlay-template.dmn`, Authoritative `Policy_v1.63.pdf` Structure)
- **Zero Hardcoded Bank Secrets**: Ships as a reusable reference template that banks clone, parameterize, dry-run, and approve via CRO 4-eyes:
  1. **`governanceConfig`** decision (read by Sprint 5 override materiality & BCR router):
     - `materiality_threshold_pct`: `5.0` (tenant-configurable via DMN edit → dry-run → CRO 4-eyes; fail-closed if unavailable)
     - `bcr_sensitive_fields`: list including `Policy_v1.63` formula inputs (`netResult`, `depreciation`, `interestExpense`, `privateWithdrawals`, `profitNormalizationCorrection`, `postFinancingInterest`, `postFinancingPrincipalRepayments`, `otherAnnualObligations`, `ebitda`, `debtService`, `equity`, `totalAssets`)
  2. **`BCR_HISTORICAL`** (`Policy/Policy_v1.63.pdf` pp. 20–21, 63–64 exact Dutch formula):
     - `(NW + AS_H + R_H - PO + C_H) / (R_N + AL_N + O)` mapped strictly to canonical inputs (`netResult + depreciation + interestExpense - privateWithdrawals + profitNormalizationCorrection`) / (`postFinancingInterest + postFinancingPrincipalRepayments + otherAnnualObligations`).
     - **`EXEMPT_IF`**: returns `status = "EXEMPT"`, `threshold_verdict = "EXEMPT"` when `isFactoringOnly == true` (non-recourse factoring exemption).
     - **Forecast Trigger Bands** (`Policy_v1.63.pdf` non-UWC trigger bands): `< 1.10` → `BREACH` (`UWC-BCR-110`), `< 1.20` → `ADVISORY` (`UWC-BCR-120`), `>= 1.20` → `PASS`.
  3. **`DEBT_TO_EBITDA_POLICY`** (`isCyclicalSector` aware):
     - Cyclical (`<= 3.0` PASS / `<= 4.0` ADVISORY / `> 4.0` BREACH) vs Non-Cyclical (`<= 4.0` PASS / `<= 5.0` ADVISORY / `> 5.0` BREACH).
  4. **`DEBTOR_CONCENTRATION`** (`largestDebtorExposure / debtorBookTotal`):
     - `<= 0.25` → `PASS`, `> 0.25` → `BREACH` (`UWC-06`).
  5. **`FIGURES_TIMELINESS_MONTHS`** (`Policy_v1.63.pdf` 24-month statement aging rule):
     - `<= 18` → `PASS`, `<= 24` → `ADVISORY`, `> 24` → `BREACH` (`POL-AGE-24M`).
  6. **`OPERATING_HISTORY_YEARS`**:
     - `>= 3` → `PASS`, `>= 1` → `ADVISORY` (`STARTER_MONITOR`), `< 1` → `BREACH` (`POL-HIST-1Y`).
