# Financial Data Capture and Risk Review

## Agent memory

HyperCred captures financial data from documents, preserves traceability to source values, separates extracted values from derived measures, and calculates policy-versioned ratios for specialist review before risk modeling.

## Current build and proposed design

- **Reported current build:** Identifies more than 50 financial-analysis fields, calculates ratios, and displays extraction confidence and document summaries. Document ingestion and connector integration are also reported.
- **Initial design:** Specifies 42 extracted fields and a wider capture model covering income-statement and balance-sheet values, debt and equity movements, period context, and specialist-provided case inputs.
- Treat current-build statements as reported capabilities, not confirmation that every part of the proposed workflow has shipped.

## Data and calculation principles

- Keep evidence-backed extracted values distinct from derived calculations, policy lookups, and narrative drafting.
- Preserve document and page identity, source labels, confidence, and provenance through extraction, deterministic checks, and specialist review.
- Keep policy-specific formulas in a versioned registry. Do not assume one bank's formula set is universal; surface undefined policy terms rather than silently selecting a formula.
- The design narrows an unspecified field to overdrafts and drawn credit lines, separates current maturities, makes another unspecified measure derived, distinguishes trade from other receivables, adds subordinated debt, and renames an unspecified field. Verify the omitted field names and mapping before implementation.

## Policy-specific ratios and affordability

- For policy `TEST-CRP-001` version `1.4`, the design specifies:
  - `DSCR = EBITDA / debt service`
  - `Debt-to-EBITDA = gross debt / EBITDA`
- Banking Capacity Ratio (BCR) is the policy's formal affordability test. DSCR is a separate financial-analysis indicator; do not conflate them.
- The source note describes BCR measures for the last 12 months and a three-year forecast, based on nine case-level or specialist-provided inputs. The actual formulas are missing; verify them against the policy before use.
- Factoring-only cases are not subject to BCR.
- Do not use BCR results in draft reports until the registry matches policy. A review found proposed historical and projected BCR entries using DSCR thresholds, while the cited policy uses facility-type- and size-specific BCR thresholds.

## Documents and specialist review

- The Pega-first design locates relevant report pages before scoped extraction and retains page-level source context for deterministic checks and specialist review.
- The current build is reported to support document ingestion and connector integration and to show specialists extraction confidence and document summaries.
- The proposed Constellation workflow adds categorized fields and ratios, an exception-first work queue, source pages, and specialist completion of missing values before risk modeling.
- Document category should be separate from period metadata. The proposed model stores fiscal year, period type, scenario, audit status, and receipt date as metadata.
- Fiscal-year-relative slots should support older final accounts and multi-year forecasts, not just current, previous, and next periods.
- A separately described PDFBox page-splitting utility was tested outside Pega; do not treat it as part of the Pega implementation.

## Risk outputs and snapshots

- The Phase 1 design assigns probability of default (PD) and RRR to RSME 2.0. LGD and EAD are derived separately from policy and facility data.
- A changed RSME input requires a new versioned risk snapshot.
- A final-RRR override is a separate documented approval flow.

## Open verification points

- Confirm the current field inventory and reconcile the initial 42-field design with the reported build of more than 50 fields.
- Recover the missing BCR formulas, nine input definitions, and omitted field names/mapping from the source policy or implementation.
- Verify that the policy registry uses the correct facility-type- and size-specific BCR thresholds before BCR output is used in reports.
