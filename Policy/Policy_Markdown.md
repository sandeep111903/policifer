## Credit Risk Assessment Policy

Retail SME segment - Effective 01 January 2026

| Document ID       | TEST-CRP-001                                         |
|-------------------|------------------------------------------------------|
| Version           | 1.4 (supersedes 1.3 - 01 July 2025)                  |
| Owner             | Credit Risk Department, Risk & Compliance            |
| Geography         | Netherlands (situational - base policy)              |
| Effective from    | 01 January 2026                                      |
| Next review       | 01 January 2027                                      |
| Classification    | Internal - controlled distribution                   |
| Related documents | TEST-CRP-002 (Annex - Definitions and Lookup Tables) |

## 1. Purpose and scope

This document defines the credit risk assessment framework that applies to the Retail SME segment of the Bank. It specifies the customer classification logic, the rating model inputs and outputs, the underwriting criteria  (UWC) that must be satisfied for any financing application to proceed, and the affordability test based on the Banking Capacity Ratio (BCR).

This  policy  is  the  base  layer  in  the  situational  hierarchy.  Country-specific  overrides  (Germany,  France, Belgium) inherit from this policy and may tighten thresholds, never loosen them. Definitions, lookup tables, and the One-Obligor criteria are maintained in the companion Annex.

Cross-reference:  See TEST-CRP-002  -  Annex:  Definitions  and  Lookup  Tables ,  §A.1  for  the One-Obligor decision matrix and §A.4 for the LGD lookup tables referenced in §3.4 of this document.

## 1.1 Latest changes (v1.3 fi v1.4)

Three substantive changes were made between v1.3 and v1.4. The PD model parameter set has been refreshed using 2023 default data; the Starter PD floor moves from 3.40% to 3.20% (R16); and the UWC threshold for Debt-Service Coverage Ratio (DSCR) tightens from 1.20 to 1.25 for facilities greater than EUR 2.5 million. Earlier credit decisions remain governed by v1.3 until their three-month validity expires.

## 2. Customer classification

Before any financing application can be assessed, the customer must be classified as Retail or Corporate. The Retail segment is further divided into Retail Consumer and Retail SME. The classification drives which rating  model,  which  UWC  ruleset,  and  which  approval  matrix  applies.  Figure  2  below  summarises  the decision logic.

Figure 2 - Customer Classification Decision Tree (Retail vs Corporate)

<!-- image -->

One-Obligor grouping applieswhenacustomerispart ofaFunding Group(SFG).See§1.2-CustomerdefinitionandTEST-CRP-002sA.1forOne-Obligorcriteria.

Figure 2 - Customer Classification Decision Tree. Source: TEST-CRP-001 §2; One-Obligor grouping per TEST-CRP-002 §A.1.

## 2.1 Retail SME - defining criteria

A customer is classified as Retail SME when all of the following apply: total annual turnover is below EUR 5 million; the customer holds five or fewer investment-grade real estate objects; the customer is not part of a Funding Group whose consolidated exposure exceeds the Corporate threshold; and the legal form is not that of a regulated financial entity. Failure to meet any criterion triggers escalation to Corporate Banking.

Cross-reference: One-Obligor grouping rules and Funding Group thresholds are in TEST-CRP-002 §A.1 . Real-estate-count exemptions are in TEST-CRP-002 §A.2 .

## 3. Request types and assessment lanes

Every  financing  application  falls  into  one  of  four  request  types.  The  request  type,  combined  with  the customer's  current  Risk  Classification  (CRC),  determines  the  assessment  lane.  Lanes  range  from Automatic (system-only approval) to Full Material (senior specialist + dual approval).

## 3.1 Request type matrix

| Type                                                                                                          | Description Trigger                                                                                           | Default lane   |
|---------------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------|----------------|
| 1 New                                                                                                         | First-time facility for an existing or new customer Customer onboarding or new line                           | Full           |
| 2 RevisionMaterial change to an existing facility (limit, tenor, covenants) Customer request or annual review | 2 RevisionMaterial change to an existing facility (limit, tenor, covenants) Customer request or annual review | Focused / Full |
| 3 Service                                                                                                     | Non-material change (address, signatory, mandate) Operational request                                         | Automatic      |
| 4 Admin                                                                                                       | Internal housekeeping (re-classification, model refresh) Syst m or auditor request                            | Automatic      |

## 3.2 Lane selection by CRC

| CRC status                                      | New (Type 1)                                    | Revision (Type 2) Service (Type 3)   | Revision (Type 2) Service (Type 3)   | Admin (Type 4)   |
|-------------------------------------------------|-------------------------------------------------|--------------------------------------|--------------------------------------|------------------|
| Good                                            | Full                                            | Focused                              | Automatic                            | Automatic        |
| Early Warning                                   | Full                                            | Full                                 | Automatic                            | Automatic        |
| Financial Difficulty - Commercial Full Material | Financial Difficulty - Commercial Full Material | Full Material                        | Focused                              | Automatic        |
| Default                                         | Out of scope                                    | FR&R intake                          | Focused                              | Automatic        |

Cross-reference: Lane operational definitions, source documentation requirements, and minimum analyst seniority per lane are in TEST-CRP-002 §A.3 - Lane operating manual .

## 4. Probability of Default (PD) - RSME 2.0

The Retail SME PD model is RSME 2.0, replacing RSME 1.0 as of 01 January 2024. The model takes 12 to 13 months of payment-transaction data (TRX), the most recent concept and final annual figures, the customer's sector code (NACE), and the Starter flag. It returns a PD in the 12-month horizon and a Rabo Risk Rating in the range R1 (best) to R20 (worst), with D reserved for default.

## 4.1 Starter rule

A customer is treated as a Starter when fewer than 12 months of TRX is available AND no final annual figures exist, OR when the Chamber of Commerce registration age is below 365 days. Starters receive a fixed PD of 3.20% (R16) for non-lease facilities and a sector-specific PD lookup for lease facilities.

## 4.2 Portfolio distribution

Figure 1 below shows the actual distribution of the Retail SME portfolio across RRR bands at Q4 2024, together with the indicative PD per band. Two thirds of the portfolio sits in R6-R15, which is consistent with a healthy retail book.

Figure 1 - Retail portfolio distribution by RRR band (2024 Q4)

<!-- image -->

Figure 1 - Retail SME portfolio distribution by RRR band, Q4 2024. Source: TEST-CRP-001 §4.2; underlying PD calibration in TEST-CRP-002 §A.5.

## 5. Loss Given Default (LGD)

LGD is determined per facility type and collateral category. Standard LGD values apply when collateral satisfies the eligibility criteria in §5.2. Where guarantees from a sovereign (Dutch State only) are present, LGD is reduced according to the guarantee coverage percentage. Facility-specific LGD values are listed in Table 3.

## 5.1 Standard LGD by facility type

Table 3 - Standard LGD values per facility type. Source: TEST-CRP-001 §5.1.

| Facility type               | LGD floor   | LGD ceiling   | Standard LGD   | Conditions                           |
|-----------------------------|-------------|---------------|----------------|--------------------------------------|
| BBS - Business loan secured | 5%          | 45%           | By collateral  | Mortgage on CRE eligible             |
| Lease - equipment           | 5%          | 12%           | 7%             | RV haircut applied per asset class   |
| Factoring                   | 5%          | 9%            | 7%             | Debtors credit-insured + asset-based |
| Working capital - unsecured | 25%         | 45%           | 35%            | No collateral or guarantee           |
| Real-estate mortgage (CRE)  | 5%          | 35%           | By LTV band    | RICS valuation required              |

## 5.2 Collateral eligibility

Collateral is eligible only when it is legally enforceable, valued by an independent appraiser meeting RICS standards  (or  equivalent  national  body),  and  revalued  at  least  every  three  years.  Inventory  and accounts-receivable  assignments  require  credit  insurance  to  be  recognised.  For  factoring,  the  debtor portfolio must show concentration below 25% on any single debtor.

Cross-reference: Detailed LGD lookup tables by sector and collateral class, including the guarantee-coverage adjustment formula, are in TEST-CRP-002 §A.4 .

## 6. Exposure at Default (EAD)

EAD equals the drawn balance at the assessment date, plus a Credit Conversion Factor (CCF) applied to the undrawn portion of any committed facility. CCFs vary by product type - see Table 4.

Table 4 - CCF and EAD formula by product. Source: TEST-CRP-001 §6.

| Product                | Drawn balance         | Undrawn × CCF    | Total EAD formula       |
|------------------------|-----------------------|------------------|-------------------------|
| Term loan (amortising) | Outstanding principal | 0% (fully drawn) | Outstanding principal   |
| Revolving credit       | Drawn amount          | 60%              | Drawn + 0.60 × undrawn  |
| Overdraft              | Drawn amount          | 75%              | Drawn + 0.75 × undrawn  |
| Factoring line         | Funded amount         | 50%              | Funded + 0.50 × undrawn |
| Bank guarantee         | 0                     | 100%             | Guarantee face value    |

## 6.1 Aggregation at the obligor level

EAD is aggregated at the obligor level. When the customer is part of a Funding Group (SFG), the obligor EAD is the sum of all entity-level EADs within the group. Where guarantees, netting agreements, or set-off rights exist between entities, they may be applied subject to the legal opinion held on file.

## 6.2 Expected Loss

Expected Loss is calculated at the facility level as EL = PD × LGD × EAD. The obligor-level EL is the sum of  facility  ELs.  EL  feeds  the  pricing  model  (Raroc)  and  the  loan-loss  provisioning  model  under  IFRS  9 Stage 1 and Stage 2.

## 7. Underwriting Criteria (UWC)

Every financing application must satisfy the applicable UWC. A 'Reject' verdict on any mandatory criterion blocks  the  financing  unless  an  explicit  deviation  is  approved  in  writing  by  the  second  line.  The  current UWC ruleset for  Retail  SME  is  summarised  below;  full  rule  definitions  are  maintained  in  the  Business Rules Underwriting Criteria Financing document.

Table 5 - UWC ruleset for Retail SME. Source: TEST-CRP-001 §7.

| #      | Criterion                                      | Threshold                                          | Severity   |
|--------|------------------------------------------------|----------------------------------------------------|------------|
| UWC-01 | Debt-Service Coverage Ratio (DSCR)             | ‡ 1.25 for facilities > EUR 2.5M; ‡ 1.20 otherwise | Mandatory  |
| UWC-02 | Debt-to-EBITDA leverage                        | £ 4.0× ( £ 3.0× for cyclical sectors)              | Mandatory  |
| UWC-03 | Interest-coverage ratio                        | ‡ 3.0×                                             | Mandatory  |
| UWC-04 | Current ratio                                  | ‡ 1.0                                              | Advisory   |
| UWC-05 | Equity ratio (NW / Total assets)               | ‡ 20%                                              | Mandatory  |
| UWC-06 | Concentration - single debtor (factoring only) | £ 25% of debtor book                               | Mandatory  |
| UWC-07 | Years of operating history                     | ‡ 3 years OR Starter rule applied                  | Mandatory  |
| UWC-08 | Audited annual figures                         | Latest year submitted within 9 months of year-end  | Advisory   |

Cross-reference: Deviation routing, second-line approval matrix, and the catalogue of  accepted compensating measures are in TEST-CRP-002 §A.6 - Deviations and compensating measures .

## 8. Banking Capacity Ratio (BCR)

The BCR is the bank's primary affordability test. Two BCRs are computed for every Full or Full Material application: Historical BCR (last 12 months actuals) and Projected BCR (3-year forecast). Both must clear the thresholds in Table 6.

## 8.1 Formula

<!-- image -->

Where NW = Net operating cashflow; AS = Asset sale proceeds (committed); R = Reserves released; H = Headroom  buffer  required;  PO  =  Payouts  to  shareholders;  C  =  Capital  injection  (committed);  R n = Required principal repayments; AL n = Asset-lease repayments; O = Other contractual obligations.

## 8.2 Thresholds

Table 6 - BCR thresholds by facility type. Source: TEST-CRP-001 §8.2.

| Facility type               | Historical BCR ‡             | Projected BCR ‡   |
|-----------------------------|------------------------------|-------------------|
| Term loan £ EUR 1M          | 1.10                         | 1.05              |
| Term loan EUR 1M - 2.5M     | 1.20                         | 1.10              |
| Term loan > EUR 2.5M        | 1.30                         | 1.20              |
| Working capital / revolving | 1.10                         | 1.10              |
| Lease                       | 1.15                         | 1.10              |
| Factoring                   | Not applicable (asset-based) | Not applicable    |

Cross-reference: Worked BCR examples and the standard treatment of non-recurring items (asset sales, one-off provisions) are in TEST-CRP-002 §A.7 - BCR worked examples .

## 9. Approval authority and decision validity

Every credit decision is recorded by a first-line approver and validated by the second line if the materiality threshold  is  exceeded.  Credit  decisions  are  valid  for  a  maximum  of  three  months  from  the  date  of approval; if drawdown has not occurred within that window, the application must be re-assessed against the current model run.

## 9.1 Authorisation matrix

Table 7 - Authorisation matrix. Source: TEST-CRP-001 §9.1.

| Exposure (obligor)   | First line            | Second line                 | Required for   |
|----------------------|-----------------------|-----------------------------|----------------|
| £ EUR 500K           | Credit Officer        | Not required (auto-monitor) | Yes            |
| EUR 500K - 2.5M      | Senior Credit Officer | Director CB                 | Yes            |
| EUR 2.5M - 10M       | Director CB           | Risk Committee (delegated)  | Yes            |
| > EUR 10M            | Director CB           | Risk Committee (in person)  | Yes            |

## 9.2 Forbearance and trial periods

Where the customer is in (or near) Financial Difficulty, any concession granted constitutes Forbearance. A handover to the FR&amp;R; team is mandatory, a six-month trial period must be set, and the NPL Status is updated to Performing Forborne. The CRC may be upgraded to Early Warning at the end of the trial period only if all milestones are met and a fresh BCR clears the relevant thresholds.

Cross-reference: Definitions of Performing Forborne and Non-Performing Forborne, and the catalogue of approved concession types, are in TEST-CRP-002 §A.8 - Forbearance catalogue .

Required for Financial Difficulty

## 10. Glossary and change log

## 10.1 Glossary of terms used in this policy

| Term     | Definition                                                                                     |
|----------|------------------------------------------------------------------------------------------------|
| BCR      | Banking Capacity Ratio - affordability test, see §8                                            |
| CCF      | Credit Conversion Factor - applied to undrawn portion of committed facilities                  |
| CRC      | Customer Risk Classification - Good / Early Warning / Financial Difficulty / Default           |
| DSCR     | Debt-Service Coverage Ratio - EBITDA / debt service                                            |
| EAD      | Exposure at Default - drawn + CCF × undrawn                                                    |
| EL       | Expected Loss = PD × LGD × EAD                                                                 |
| FR&R     | Financial Restructuring & Recovery - second-line team owning customers in Financial Difficulty |
| LGD      | Loss Given Default - % lost if customer defaults                                               |
| NPL      | Non-Performing Loan, per EBA definition                                                        |
| PD       | Probability of Default in the 12-month horizon                                                 |
| RRR      | Rabo Risk Rating, R1 (best) - R20 (worst), D = default                                         |
| RSME 2.0 | Retail SME rating model, version 2.0 (effective 01-01-2024)                                    |
| SFG      | Same Funding Group - obligor-grouping classification                                           |
| UWC      | Underwriting Criteria - pass/fail rules per §7                                                 |

## 10.2 Change log

Table 8 - Version history. Source: TEST-CRP-001 §10.2.

|   Version | Date       | Owner             | Summary of changes                                                          |
|-----------|------------|-------------------|-----------------------------------------------------------------------------|
|       1.4 | 2026-01-01 | Credit Risk Dept. | PD parameter refresh; DSCR threshold tightened; Starter PD lowered to 3.20% |
|       1.3 | 2025-07-01 | Credit Risk Dept. | Factoring LGD standardised at 7%; new UWC-06 concentration rule             |
|       1.2 | 2025-01-01 | Credit Risk Dept. | Migration to RSME 2.0; Annex split into TEST-CRP-002                        |
|       1.1 | 2024-07-01 | Credit Risk Dept. | Authorization matrix re-baselined                                           |
|       1.0 | 2024-01-01 | Credit Risk Dept. | First publication under v1.x numbering                                      |

End  of  TEST-CRP-001.  Companion  document: TEST-CRP-002 - Annex: Definitions  and  Lookup  Tables ,  3 pages, published in parallel.