# HyperCred

## Agent memory

HyperCred is a Pega-based research and prototype for banking credit and factoring workflows, combining policy-grounded retrieval with structured financial analysis and specialist-facing support.

Its product direction includes standalone Financial Document Intelligence (FDI), independent of the credit-report workflow and intended for integration with other solutions.

The reported build supports:

- Document ingestion
- Connector integration
- Extraction of more than 50 financial-analysis fields
- Ratio calculation
- Extraction confidence
- Document summaries
- A policy bot

Risk modeling and underwriting remain undeveloped.

## How it works

HyperCred connects policy evidence, financial-document extraction, deterministic calculations, and specialist review. These components support credit work without presenting the current demo as an end-to-end credit decision4.

The financial-data and factoring domains are detailed in financial data capture and factoring data capture.

## Design decisions

- **Reusable workflow with bank-specific policy** — The design separates a common workflow from each bank's policy citations, thresholds, integrations, and decision parameters so the approach can support more than one bank.
- **Standalone document-intelligence boundary** — The user specifies FDI as independent of the credit-report workflow and intended to integrate with other solutions. The reported build covers document/connector ingestion, financial-field extraction, ratio calculation, confidence and summary display, and policy Q&A. Risk modeling and underwriting are outside the current build.
- **Pega-native extraction route** — The user preferred Pega GenAI Connect/DocAI for the initial document-analysis route over Azure Document Intelligence. The proposed design finds relevant financial-report pages before scoped extraction and preserves page provenance.
- **Deterministic, policy-versioned financial logic** — Field checks and ratios are calculated outside AI-written report prose. The ratio engine reads formulas from a versioned policy registry and returns values and statuses rather than underwriting verdicts4.
- **Human-reviewed assistance** — The Pega specialist-assistant design uses policy evidence and case context to prepare reviewable answers, follow-up questions, and report drafts. Case-changing actions remain subject to specialist approval5.
- **Bounded report drafting** — The proposed first AI-drafted sections are Introduction, Business Analysis, and historical Financial Analysis. Prompts use code-supplied numeric values, source citations, structured output, and deterministic checks. The AI does not set ratings or underwriting outcomes5.
- **Risk recalculation and overrides are separate** — Changes to RSME inputs require a new versioned risk snapshot, while a final-RRR override is a separately documented and independently approved action5.
- **Repeatable synthetic test data** — The proposed generator makes company and sector configurable and varies cases, financial profiles, document coverage, formats, and seeded defects. A fixed seed supports regeneration of the same dataset.
- **Competitor context beside the credit case** — A planned Azure AI agent gathers cited public information on the applicant's competitors for Specialist acceptance. It does not score or recommend credit decisions8.

## Notes

- The PDFBox page-splitting utility was tested outside Pega. That test does not establish that the splitting path is integrated in the Pega runtime.