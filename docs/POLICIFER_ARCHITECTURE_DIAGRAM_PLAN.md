# Policifer Financial Document Intelligence — Architecture Diagram Creation Plan & Technical Blueprint

> **Purpose**: This blueprint defines the exact creation plan, visual grammar, technical blocks, descriptive connector taxonomy, prompt-driven table/graph extraction strategy, and rendered Mermaid architecture diagrams for **Policifer Financial Document Intelligence**.
> **Primary Flow Narrative**: Information flows cleanly from **Step 1: Multi-Channel Document Collection & Flexible Schema Configuration (Web Portal or Any Channel)** through **AI-Powered Multi-Format Extraction (Tables, Graphs/Figures, Narratives)** and **Deterministic Validation & Ratio Calculation** to **Step N: Period-Wise Financial Summary, Specialist Verification & Downstream Delivery**.

---

## 1. Architecture Diagram Creation Plan

To ensure the diagram communicates both **executive clarity** (how documents from any intake channel become verified period-wise summaries) and **engineering precision** (every microservice, protocol, prompt, and database table), the diagram is constructed in **5 structured design steps**:

### Step 1 — Define the Directional Information Flow (Left-to-Right Narrative Spine)
Structure the canvas as a continuous **left-to-right data-flow pipeline** split into **6 technical zones**, so any viewer immediately traces the journey of a document from multi-channel collection to specialist review:
1. **Zone A — Client Channels & Governance Layer (Entry & Exit)**: Channel-agnostic intake via a **Web Portal, API, Email, CRM, or Any Upstream Channel** for document submission, flexible schema design & approval, specialist verification/override, and downstream handoff.
2. **Zone B — Storage & API Gateway Layer**: Cloud object storage (`AWS S3` multi-tenant staging) and the Modal-hosted FastAPI gateway (`fin-api`) handling job intake, schema CRUD, period-wise spread queries, and manual overrides.
3. **Zone C — Flexible Dynamic Schema Engine (Control Plane)**: Multi-tenant `CanonicalFieldRegistry` (`fin.canonical_fields`) supporting zero-training field addition, bilingual AI synonym generation, and AST formula validation.
4. **Zone D — Asynchronous Ingestion & Prompt-Driven Extraction Pipeline (`fin-orchestrator` + `policifer` VLM)**: Multi-format document classification, page/layout routing, table parsing, chart/graph VLM enrichment, and narrative indexing.
5. **Zone E — Deterministic Aggregation, Validation & Period-Wise Summarization**: Multi-document precedence merge (`CaseAggregator`), derived AST computation, 14 accounting checks (`C-01..C-14`), 26 credit ratios (`RatioCalculator`), and `<100-word` field/ratio/period summaries.
6. **Zone F — AI Inference & Persistence Foundation**: Dual-provider `LLMGateway` (OpenAI `gpt-4o-mini` / Modal vLLM `Mistral-Small-3.2-24B`), `EmbeddingGateway` (Modal GPU `jinaai/jina-embeddings-v3`), and PostgreSQL 16 + `pgvector` (HNSW `1024-d` + Dutch GIN `tsvector`).

### Step 2 — Standardize the Descriptive Connector Taxonomy
Every arrow between blocks MUST carry an explicit **protocol & payload label** and distinct visual line style so synchronous API calls, asynchronous workers, AI inference, and storage I/O are never confused:

| Connector Type | Line Style | Label Format Example | Where Used |
| :--- | :--- | :--- | :--- |
| **REST API (Sync)** | Solid Blue (`──▶`) | `REST API (POST /v1/jobs)` / `REST API (GET /v1/cases/{id}/spread)` | Web Portal / Any Channel ↔ `fin-api`, Schema CRUD, Overrides |
| **Object Storage I/O** | Solid Teal (`──▶`) | `S3 Upload (<case_id>_<stem>_<ts>.ext)` / `Boto3 S3 Get` | Intake Channel → AWS S3 → `fin-orchestrator` |
| **Async Orchestration** | Dashed Purple (`- -▶`) | `Modal Async Spawn (run_job)` / `Webhook (job.completed)` | `fin-api` → `fin-orchestrator` → Client Channel |
| **LLM / VLM Inference** | Bold Amber (`══▶`) | `LLM Inference (JSON Schema / xgrammar)` / `VLM Vision Inference` | Extractors / Registry / Enricher ↔ `LLMGateway` / Docling VLM |
| **Vector Embedding** | Dotted Cyan (`···▶`) | `Modal GPU RPC (Jina v3 1024-d)` | `NarrativeIndexer` / Search ↔ `fin-embedder` |
| **Database R/W** | Solid Slate (`──▶`) | `SQL Upsert (psycopg3)` / `pgvector HNSW + GIN` | Services ↔ PostgreSQL (`fin.*` schema) |
| **Downstream Sync** | Solid Indigo (`──▶`) | `REST API / Webhook Snapshot Delivery` | Specialist Review UI → Approval & Upstream Core Systems |

### Step 3 — Embed Concise Component Summaries Directly Inside Every Block
Each technical block in the diagram includes:
* **Component Name & Runtime** (e.g., `FinancialTableExtractor — Modal Python`).
* **1-Line Functional Summary** (what enters, what transforms, what exits).
* **Exact Artifact / Contract Tag** (e.g., `42 Extracted + 11 Derived + Custom`, `C-01..C-14`, `26 Ratios`).

### Step 4 — Explicitly Visualize Prompt-Driven Document, Table & Graph Reading
Because prompts are the core intelligence mechanism replacing rigid OCR templates, dedicate an explicit **Prompt & Document-Reading Callout Band** (and a zoomed sub-diagram) showing **how Policifer reads documents without hallucinating numbers**:
* **Document & Page Reading**: `classify-doc-v1.0` & `classify-page-v1.0` route PDFs/XLSX/CSV by document category and isolate primary financial statement pages (`BALANCE_SHEET`, `INCOME_STATEMENT`, `CASH_FLOW`, `NOTES`).
* **Table Structure, Scale & Semantic Reading**: `detect-scale-v1.0` extracts reporting units (`1`, `1,000`, `1,000,000`), currency, and fiscal period columns; `LabelPreprocessor` strips footnotes/accents; deterministic O(1) synonym matching runs first against `fin.canonical_fields`, escalating unmatched rows to `semantic-match-v1.0` / `map-v1.0` with **strict accounting disambiguation rules and a zero-number-generation rule** (the LLM outputs only `row_id → field_id` pointers; Python `ValueAssembler` computes all numeric values deterministically).
* **Graph, Chart & Embedded Figure Reading (Multimodal VLM Pipeline)**: `figure_enrichment_service.py` applies a 2-stage prompt funnel:
  1. `classify-v1.0` (lightweight multimodal LLM via LiteLLM) filters out non-analytical visuals (`LOGO`, `ICON`, `SIGNATURE`, `STAMP`, `DECORATIVE`) and retains analytical graphics (`DATA_CHART`, `TABLE_IMAGE`, `FLOWCHART`, `DECISION_TREE`, `AUTHORITY_MATRIX`).
  2. `enrich-v1.0` (Docling VLM / Gemini 2.0 Flash) extracts strict structured JSON containing `figure_type`, `title`, plain-English `summary`, every axis label/cell in `visible_text[]`, directed graph topology (`nodes[]`, `edges[]`), `uncertainties[]`, and `confidence` (flagging `< 0.6` for specialist review).
* **Narrative & Risk Reading**: `section-tag-v1.0`, `brief-v1.0`, and `facts-v1.0` extract page-cited section summaries, key risks, and verbatim quotes (Going Concern, Audit Opinion, Management Outlook, Subsequent Events, Customer Concentration).

### Step 5 — Render Multi-Level Deliverables for Different Audiences
1. **Master End-to-End Architecture Diagram** (Mermaid + Interactive SVG HTML) for executive & technical reviews.
2. **Table, Graph & Prompt Extraction Deep-Dive Diagram** showing exact prompt versions and deterministic guardrails.
3. **Flexible Schema Governance Loop Diagram** showing how any schema management portal dynamically updates extraction without retraining ML models.

---

## 2. Pipeline Component Inventory (Brief Reference)

| Zone | Technical Block | Runtime / Module | Brief Role in Pipeline |
| :--- | :--- | :--- | :--- |
| **1. Client Channels & Governance** | `Document Intake Channel` | Web Portal / API / Email / Any Channel | Channel-agnostic front end that collects multi-year borrower documents (PDF, XLSX, CSV), stages files in object storage, initiates ingestion jobs, and tracks job progress via polling or webhooks. |
| **1. Client Channels & Governance** | `Schema Management Portal` | Web Portal / Approval Workflow | Enables business users to propose custom `EXTRACTED`/`DERIVED` fields, preview AI-generated synonyms & AST-validated formulas, and publish approved definitions to the schema API. |
| **1. Client Channels & Governance** | `Specialist Review UI & Downstream Delivery` | Web Portal / Embedded Client / Core Systems | Renders period-wise summaries (`2024–2027`), confidence badges, `C-01..C-14` checks, 26 ratios, and narratives; supports manual cell overrides with audit trail and delivers approved snapshots to downstream systems. |
| **2. Storage & Gateway** | AWS S3 Processing Bucket | `policifer-rag-processing-dev` | Multi-tenant object store (`tenants/<tenant_id>/documents/fin_docs/<case_id>_<stem>_<ts>.<ext>`). |
| **2. Storage & Gateway** | Financial Intelligence API (`fin-api`) | Modal FastAPI (`src/fin/api/app.py`) | Stateless REST gateway for `/v1/jobs`, `/v1/schema/canonical-fields/*`, `/v1/cases/{id}/spread`, `/financials`, `/ratios`, `/fields/override`, and `/documents`. |
| **3. Flexible Schema** | `CanonicalFieldRegistry` & Formula Engine | `src/fin/mapping/registry.py`, `formula_eval.py` | Stores tenant-scoped active fields (`42` baseline extracted + `11` derived + custom fields like `operatingMargin`), generates Dutch/English synonyms, validates formulas via LLM + Python AST. |
| **4. Ingestion & Extraction** | `JobRunnerService` (`fin-orchestrator`) | Modal Async Class (`src/fin/orchestrator/job_runner.py`) | 7-step asynchronous workflow orchestrator tracking real-time state & step logs in `fin.jobs`. |
| **4. Ingestion & Extraction** | `DocumentDetector` & `StatementPageFinder` | `src/fin/preprocess/detect.py`, `page_finder.py` | SHA-256 deduplication, language detection (`nl`/`en`), 7-category classification, and statement page discovery (`BALANCE_SHEET`, `INCOME_STATEMENT`, `CASH_FLOW`, `NOTES`). |
| **4. Ingestion & Extraction** | `FinancialTableExtractor` + `SynonymMatcher` + `ValueAssembler` | `src/fin/extraction/table_extractor.py`, `src/fin/mapping/*` | Parses PDF/XLSX/CSV tables, detects scale/periods, normalizes labels, maps rows via O(1) dictionary + LLM semantic fallback, and deterministically computes scaled numeric values. |
| **4. Ingestion & Extraction** | `Docling Parser` & `FigureEnrichmentService` | `src/policifer/document_summarizer_service.py`, `figure_enrichment_service.py` | GPU Docling layout parsing + 2-stage multimodal VLM extraction for charts, graphs, table images, and decision flowcharts (`classify-v1.0` → `enrich-v1.0`). |
| **4. Ingestion & Extraction** | `NarrativeIndexer` + `BriefGenerator` + `FactExtractor` + `NoteLinker` | `src/fin/narrative/*` | Chunks non-table text, tags sections, links footnotes to fields, extracts page-cited briefs & qualitative facts, embeds passages into `1024-d` vectors. |
| **5. Validation & Summary** | `CaseAggregator` & `AccountingValidator` | `src/fin/ratios/case_aggregator.py`, `src/fin/validation/checks.py` | Merges multi-document fields per period by document precedence (`ANNUAL_REPORT > LE > MGMT_ACCOUNTS > PROJECTION`), evaluates custom/baseline derived fields, runs 14 checks (`C-01..C-14`). |
| **5. Validation & Summary** | `RatioCalculator` & `NarrativeSynthesizer` | `src/fin/ratios/ratios.py`, `src/fin/narrative/field_narrative.py` | Computes 26 versioned credit ratios (12-status taxonomy) and generates `<100-word` per-field, per-ratio, and period-wise executive summaries. |
| **6. AI & Data Foundation** | `LLMGateway`, `EmbeddingGateway` & PostgreSQL (`pgvector`) | `src/fin/llm/*`, `src/fin/embedding/*`, `db/migrations/fin/` | Routes structured JSON inference (`gpt-4o-mini` / Modal vLLM `Mistral-Small-3.2-24B` w/ `xgrammar`), GPU Jina v3 embeddings, and persists 16 `fin.*` relational + HNSW vector tables. |

---

## 3. Master End-to-End Architecture Diagram (Mermaid)

```mermaid
flowchart LR
    %% Styling
    classDef channel fill:#EFF6FF,stroke:#1D4ED8,stroke-width:2px,color:#0F172A
    classDef gateway fill:#F0FDF4,stroke:#15803D,stroke-width:2px,color:#0F172A
    classDef schema fill:#FAF5FF,stroke:#7E22CE,stroke-width:2px,color:#0F172A
    classDef pipeline fill:#FFF7ED,stroke:#C2410C,stroke-width:2px,color:#0F172A
    classDef ai fill:#FEFCE8,stroke:#CA8A04,stroke-width:2px,color:#0F172A
    classDef db fill:#F1F5F9,stroke:#334155,stroke-width:2px,color:#0F172A

    %% ZONE 1: CLIENT CHANNELS & GOVERNANCE
    subgraph Z1["1. Client Channels & Governance (Web Portal or Any Channel)"]
        C_Upload["Document Intake Channel (Web Portal / API / Email / Any Channel) — Collects PDF, XLSX, CSV"]:::channel
        C_Schema["Schema Management Portal (Governance Workflow) — Zero-Training Field Design & Approval"]:::channel
    end

    %% ZONE 2: STORAGE & API GATEWAY
    subgraph Z2["2. Cloud Storage & API Gateway"]
        S3[("AWS S3 Bucket (policifer-rag-processing-dev) — tenants/id/fin_docs/")]:::gateway
        API["fin-api (Modal FastAPI) — /v1/jobs | /v1/schema/* | /v1/cases/id/spread | /override"]:::gateway
    end

    %% ZONE 3: FLEXIBLE SCHEMA ENGINE
    subgraph Z3["3. Flexible Schema Engine"]
        Reg["CanonicalFieldRegistry — 42 Base + 11 Derived + Custom | Bilingual Synonyms & AST Formulas"]:::schema
    end

    %% ZONE 4: INGESTION & PROMPT-DRIVEN EXTRACTION
    subgraph Z4["4. Async Document Extraction Pipeline (fin-orchestrator + VLM)"]
        Det["Step 1-2: Detect & Route — DocumentDetector + PageFinder (7 Categories, NL/EN, Statement Pages)"]:::pipeline
        Tab["Step 3A: Table Extraction — FinancialTableExtractor (PDF/XLSX/CSV) | Scale/Period + Synonym + LLM Map + Assembler"]:::pipeline
        Fig["Step 3B: Graph & Figure VLM — Docling + FigureEnrichmentService | Filter Logos to VLM JSON Charts & Flows"]:::pipeline
        Nar["Step 4: Narrative & Facts — SectionTagger + Briefs + FactExtractor | NoteLinker + 1024-d Embeddings"]:::pipeline
    end

    %% ZONE 5: VALIDATION, RATIOS & PERIOD-WISE SUMMARY
    subgraph Z5["5. Validation, Ratios & Period-Wise Summary"]
        Agg["Step 5: CaseAggregator — Doc Precedence Merge (2024-2027) | Derived AST + C-01..C-14 Checks"]:::pipeline
        Rat["RatioCalculator & Summarizer — 26 Versioned Credit Ratios | Sub-100-Word Period & Field Narratives"]:::pipeline
    end

    %% ZONE 6: AI INFERENCE & PERSISTENCE
    subgraph Z6["6. AI Inference & Data Store"]
        LLM["LLMGateway — OpenAI gpt-4o-mini / Modal vLLM Mistral-Small-3.2-24B (xgrammar JSON)"]:::ai
        VLM["Vision Models (Modal GPU) — LiteLLM Filter + Docling VLM / Gemini Flash"]:::ai
        EMB["fin-embedder (Modal GPU) — jinaai/jina-embeddings-v3 (1024-d)"]:::ai
        PG[("PostgreSQL 16 + pgvector — 16 fin.* Tables + HNSW + GIN (canonical_fields, case_financial_state, case_ratios, case_chunks, figure_annotations)")]:::db
    end

    %% ZONE 7: SPECIALIST SUMMARY & APPROVAL
    subgraph Z7["7. Specialist Verification & Downstream Delivery (Web Portal / Any Channel)"]
        C_Grid["Period-Wise Spread & Review UI — Multi-Year Summary, Checks, Ratios & Overrides"]:::channel
        C_App["Approval & Downstream Delivery — Verified Snapshot to Credit Risk, Underwriting & Core Systems"]:::channel
    end

    %% CONNECTORS: COLLECTION -> STORAGE & API
    C_Upload -->|"S3 Upload (case_stem_ts.ext)"| S3
    C_Upload -->|"REST API: POST /v1/jobs (202)"| API
    C_Upload -.->|"REST Poll / Webhook: GET /v1/jobs/id"| API

    %% CONNECTORS: FLEXIBLE SCHEMA FLOW
    C_Schema -->|"REST API: POST /generate-synonyms & /validate-formula"| API
    C_Schema -->|"On Approval REST API: POST /v1/schema/canonical-fields"| API
    API -->|"Registry CRUD"| Reg
    Reg <==>|"LLM Inference (generate-synonyms / validate-formula)"| LLM
    Reg -->|"SQL Upsert: fin.canonical_fields"| PG

    %% CONNECTORS: ORCHESTRATION & EXTRACTION
    API -.->|"Modal Async Spawn: run_job"| Det
    S3 -->|"Boto3 S3 Fetch"| Det
    Det -->|"Statement Pages"| Tab
    Det -->|"Embedded Charts & Images"| Fig
    Det -->|"Non-Table Pages"| Nar

    %% SCHEMA + AI INFERENCE CONNECTIONS
    PG -->|"Load Active Tenant Schema & Bilingual Synonyms"| Tab
    Det <==>|"LLM Inference (classify-doc / classify-page)"| LLM
    Tab <==>|"LLM Inference Fallback (detect-scale / semantic-match / map)"| LLM
    Fig <==>|"VLM Vision Inference (classify-v1.0 to enrich-v1.0)"| VLM
    Nar <==>|"LLM Inference (section-tag / brief / facts)"| LLM
    Nar <==>|"Modal GPU RPC (embed_passage 1024-d)"| EMB

    %% PERSISTENCE & AGGREGATION
    Tab -->|"SQL Upsert: fin_tables & field_values"| PG
    Fig -->|"SQL Upsert: figure_annotations"| PG
    Nar -->|"SQL Upsert: case_chunks, briefs, facts"| PG
    Tab -->|"Trigger Aggregation"| Agg
    PG -->|"Read Multi-Doc Values & Custom Formulas"| Agg
    Agg -->|"Enriched Period State & C-01..C-14 Results"| Rat
    Rat -->|"SQL Persist: case_financial_state & case_ratios"| PG

    %% SUMMARY DELIVERY TO SPECIALIST
    PG -->|"Query Period-Wise Spread"| API
    API -->|"REST API: GET /v1/cases/id/spread"| C_Grid
    C_Grid -->|"REST API Manual Override: PUT /v1/cases/id/fields/override"| API
    C_Grid -->|"Verified Snapshot Sync / Webhook"| C_App
```

---

## 4. Deep-Dive: How Prompts Read Documents, Tables & Graphs

The diagram below details **how Policifer reads unstructured documents, financial tables, and embedded charts/graphs** using versioned prompts paired with deterministic code guardrails so numbers are never hallucinated.

```mermaid
flowchart TD
    classDef input fill:#EFF6FF,stroke:#1D4ED8,stroke-width:2px,color:#0F172A
    classDef det fill:#F0FDF4,stroke:#15803D,stroke-width:2px,color:#0F172A
    classDef prompt fill:#FEFCE8,stroke:#CA8A04,stroke-width:2px,color:#0F172A
    classDef guard fill:#FAF5FF,stroke:#7E22CE,stroke-width:2px,color:#0F172A
    classDef out fill:#F1F5F9,stroke:#334155,stroke-width:2px,color:#0F172A

    DOC["Incoming Borrower Document from Web Portal / Any Channel (PDF / XLSX / CSV)"]:::input

    subgraph P1["Path 1: Structural & Financial Table Reading"]
        C1["Prompt: classify-doc-v1.0 & classify-page-v1.0 — Identifies Doc Category & Isolates P&L, Balance Sheet, Cash Flow, Notes"]:::prompt
        C2["ScalePeriodExtractor + Prompt: detect-scale-v1.0 — Reads Header Scale (1 / 1,000 / 1,000,000), Currency & Period Columns (2024..2027)"]:::prompt
        C3["Deterministic Row Parser & LabelPreprocessor — Extracts Raw Cells, Strips Footnote Refs, Normalizes Accents"]:::det
        C4["Tier 1: O(1) Exact Synonym Match — Matches Against Tenant fin.canonical_fields (NL + EN)"]:::det
        C5["Tier 2 (Unmatched Rows Only): Prompts semantic-match-v1.0 & map-v1.0 — Disambiguates Accounting Meaning | STRICT RULE: Outputs row_id to field_id ONLY; Never Outputs Numbers"]:::prompt
        C6["Deterministic ValueAssembler (Python) — Applies Sign Conventions (expense/signed_expense) & Scale Multiplier"]:::guard
    end

    subgraph P2["Path 2: Embedded Graph, Chart & Diagram Reading (VLM)"]
        G1["Docling Layout Extractor (GPU) — Crops Embedded Images, Data Charts, Table Images & Flowcharts"]:::det
        G2["Stage 1 Prompt: figure classify-v1.0 (LiteLLM gpt-4o-mini) — Drops Logos, Stamps, Signatures -> Keeps DATA_CHART, TABLE_IMAGE, FLOWCHART"]:::prompt
        G3["Stage 2 Prompt: figure enrich-v1.0 (Docling VLM / Gemini Flash) — Extracts Strict JSON: figure_type, visible_text (Axes/Values), nodes, edges, summary, confidence"]:::prompt
        G4["Confidence Guardrail — Flags confidence below 0.6 & uncertainties for Specialist Review"]:::guard
    end

    subgraph P3["Path 3: Narrative, Risks & Audit Quotes"]
        N1["Prompt: section-tag-v1.0 — Tags Directors Report, Outlook, Accounting Policies, Going Concern, Auditor Report"]:::prompt
        N2["Prompts: brief-v1.0 & facts-v1.0 — Synthesizes Page-Cited Summaries, Risks & Verbatim Quotes (Audit Opinion, Going Concern)"]:::prompt
        N3["NoteLinker + Jina v3 (1024-d) — Links Footnote Numbers to Canonical Fields & Indexes Hybrid HNSW + GIN Search"]:::det
    end

    OUT[("Unified Case Knowledge — Period-Wise Financial State + Verified Ratios + Annotated Figures + Page-Cited Narratives")]:::out

    DOC --> C1 --> C2 --> C3 --> C4
    C4 -->|"Exact Match (1.0)"| C6
    C4 -->|"No Exact Match"| C5 --> C6 --> OUT

    DOC --> G1 --> G2 -->|"Enrichable Category"| G3 --> G4 --> OUT
    DOC --> N1 --> N2 --> N3 --> OUT
```

---

## 5. Prompt Engineering Specification Matrix

| Prompt Version | Pipeline Block | Model / Decoding | Core Extraction Instruction & Guardrail |
| :--- | :--- | :--- | :--- |
| `classify-doc-v1.0.txt` | `DocumentDetector` | `gpt-4o-mini` / JSON | Classifies document into 7 financial categories from opening text & TOC when filename heuristics are ambiguous. |
| `classify-page-v1.0.txt` | `StatementPageFinder` | `gpt-4o-mini` / JSON | Tags each PDF page (`BALANCE_SHEET`, `INCOME_STATEMENT`, `CASH_FLOW`, `NOTES`, `AUDITOR_REPORT`, `DIRECTORS_REPORT`). |
| `detect-scale-v1.0.txt` | `ScalePeriodExtractor` | `gpt-4o-mini` / JSON | Reads table headers to determine exact reporting multiplier (`1`, `1,000`, `1,000,000`), currency, and fiscal year. |
| `semantic-match-v1.0.txt` | `SynonymMatcher` | `gpt-4o-mini` / JSON | Maps unmatched row labels by accounting meaning (e.g., strictly separates `shortTermBankDebt` from `currentPortionLongTermDebt`, excludes derived fields). |
| `map-v1.0.txt` | `MappingValidator` | `Mistral-Small-3.2-24B` / `xgrammar` JSON | Maps table rows (`row_id`) to canonical fields; **strictly forbids outputting numbers** or double-counting subtotals with component rows. |
| `generate-synonyms-v1.0.txt` | `CanonicalFieldRegistry` | `gpt-4o-mini` / JSON | Generates 5–10 lowercase Dutch GAAP (`synonyms_nl`) and English IFRS (`synonyms_en`) table labels from a business definition & target document category. |
| `validate-formula-v1.0.txt` | `formula_eval.py` | `gpt-4o-mini` + Python AST | Normalizes human-readable formulas (`"EBITDA minus CapEx"`) into exact canonical `field_id` math expressions verified by a safe Python AST parser. |
| `figure classify-v1.0` | `FigureEnrichmentService` | LiteLLM Vision (`gpt-4o-mini`) | Fast 1-word multimodal filter eliminating logos, stamps, signatures, and borders while retaining `DATA_CHART`, `TABLE_IMAGE`, `FLOWCHART`, `AUTHORITY_MATRIX`. |
| `figure enrich-v1.0` | `FigureEnrichmentService` | Docling VLM / `gemini-2.0-flash` | Reads charts, graphs, and table images into strict JSON (`visible_text[]` axis/cell values, `nodes[]`, `edges[]`, `summary`, `uncertainties[]`, `confidence`). |
| `section-tag-v1.0.txt` | `SectionTagger` | `gpt-4o-mini` / JSON | Tags narrative headings into standardized credit-memo sections (`OUTLOOK`, `GOING_CONCERN`, `OFF_BALANCE`, `SUBSEQUENT_EVENTS`). |
| `brief-v1.0.txt` | `BriefGenerator` | `Mistral-Small-3.2-24B` / JSON | Produces structured section summaries, `key_statements[]`, and `risks[]` with mandatory exact source page citations. |
| `facts-v1.0.txt` | `FactExtractor` | `Mistral-Small-3.2-24B` / JSON | Extracts 5 credit-critical qualitative facts (Going Concern, Audit Opinion, Outlook, Subsequent Events, >10% Customer Dependency) with verbatim quotes & page numbers. |

---

## 6. Flexible Dynamic Schema Governance Loop (Mermaid)

```mermaid
sequenceDiagram
    actor Analyst as Business / Credit Analyst
    participant Portal as Web Portal / Schema Management Channel
    participant API as fin-api (Modal FastAPI)
    participant LLM as LLMGateway + AST Evaluator
    participant PG as PostgreSQL (fin.canonical_fields)
    participant Ext as FinancialTableExtractor & CaseAggregator

    Analyst->>Portal: Define Custom Field (e.g., operatingMargin) - Label, Category, Definition/Formula
    Portal->>API: REST API: POST /v1/schema/canonical-fields/generate-synonyms
    API->>LLM: LLM Inference (generate-synonyms-v1.0)
    LLM-->>API: Bilingual Dutch GAAP & English IFRS Synonyms
    API-->>Portal: Populate synonyms_nl & synonyms_en

    opt If Field Type = DERIVED
        Portal->>API: REST API: POST /v1/schema/canonical-fields/validate-formula
        API->>LLM: LLM Normalization (validate-formula-v1.0) + Python AST Check
        LLM-->>Portal: Normalized Formula & Validation Status
    end

    Analyst->>Portal: Submit Schema Change Request for Governance Approval
    Note over Portal: Approver Reviews Field Impact & Clicks Approve
    Portal->>API: REST API: POST /v1/schema/canonical-fields
    API->>PG: SQL Upsert into fin.canonical_fields (is_active = TRUE)
    PG-->>API: 201 Created / Updated

    Note over Ext,PG: Next Document Ingestion (Zero Model Retraining!)
    Ext->>PG: Load Active Tenant Fields, Synonyms & Derived Formulas
    Ext-->>Portal: Period-Wise Spread Automatically Includes Custom Field
```
