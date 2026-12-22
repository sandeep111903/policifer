# Pega Financial Document Intelligence — Event Demo Video Script, Sequence & Subtitles

This production guide is structured for a **Large-Screen Cognizant Event Showcase** (4K / 1080p Giant TV display). You can trim and name your **7 modular screen-recording clips** (`Clip_01.mp4` – `Clip_07.mp4`) using the sequence below, and we will stitch them together with the **Cognizant-Branded Animated Slides (`Slide_01` – `Slide_03`)**, **Voiceover**, and **Subtitles**.

---

## 1. Cognizant Event Branding & Visual Styling Specification

All generated slides, lower-third banners, and subtitle overlays follow **Cognizant Brand Guidelines** optimized for high-contrast viewing on a large event screen:

* **Solution Name**: **Pega Financial Document Intelligence** *(no internal codenames)*
* **Color Palette**:
  * **Cognizant Deep Navy (Backgrounds & Headers)**: `#000048` (`rgb(0, 0, 72)`)
  * **Cognizant Primary Blue (Cards & Highlights)**: `#2F78C4` / `#0033A0`
  * **Cognizant Cyan / Aqua (Active Accents & Data Pulses)**: `#26EFE9` (`rgb(38, 239, 233)`)
  * **Surface & Typography**: Crisp White (`#FFFFFF`) & Soft Ice Slate (`#F4F6F9`)
* **Logo & Watermark Placement**:
  * **Full-Screen Slides (`Slide 01`, `Slide 02`, `Slide 03`)**: Official **Cognizant** logo in the top-left header bar alongside **"Pega Financial Document Intelligence"** badge in the top-right.
  * **UI Recording Clips (`Clip_01` – `Clip_07`)**: Persistent, subtle **Cognizant** corner bug (top-right or bottom-right) + high-contrast lower-third subtitle bar in Cognizant Deep Navy (`#000048` at 90% opacity) with `#26EFE9` cyan accent border.

---

## 2. Master Storyline & Clip Recording Sequence (File Naming Table)

Rename your trimmed video files to match the **Clip File Name** column below (`Clip_01.mp4` through `Clip_07.mp4`):

| Sequence # | Segment ID / Clip File Name | Scene Title & Storyline Arc | Target Duration | What Happens on Screen |
| :--- | :--- | :--- | :--- | :--- |
| **01** | **`Slide_01`** *(Generated Video Slide)* | **The Business Challenge: Manual Spreading & Legacy OCR vs. Pega Financial Document Intelligence** | `00:00 – 00:25` *(25s)* | **Generated Two-Column Animated Slide** (Cognizant Navy `#000048` & Cyan `#26EFE9`). Contrasts **Manual Verification + Training-Heavy Legacy OCR** against **Pega Financial Document Intelligence** (Zero-Training Dynamic Schema + Specialist Verification). |
| **02** | **`Clip_01.mp4`** *(UI Clip 1)* | **Pillar 1A — Inspecting the Canonical Schema & Raising a Field Change** | `00:25 – 01:05` *(40s)* | Open **Field Management** case in Pega -> browse the 53 canonical fields (`42 EXTRACTED`, `11 DERIVED`) in `Pega_Extensions_CanonicalSchemaManager` -> click **Add / Request New Field**. |
| **03** | **`Clip_02.mp4`** *(UI Clip 2)* | **Pillar 1B — Zero-Training Field Design (`operatingMargin`)** | `01:05 – 01:50` *(45s)* | In **Field Design** stage: enter `operatingMargin` (*Operating Margin*, *"Operating income as a percentage of revenue"*, Category: `Annual accounts`) -> click **Generate AI Synonyms** -> click **Submit for Governance Approval**. |
| **04** | **`Clip_03.mp4`** *(UI Clip 3)* | **Pillar 1C — Schema Governance Approval & Instant Publication** | `01:50 – 02:25` *(35s)* | Open the **Governance Decision** assignment -> review field definition & impact -> click **Approve**. Show `operatingMargin` immediately active in the live Canonical Field Catalog with zero model training or redeployment. |
| **05** | **`Slide_02`** *(Generated Video Slide)* | **Transition to Pillar 2: Intelligent Specialist Verification System** | `02:25 – 02:40` *(15s)* | **Generated Workflow Transition Slide**. Bridges from *Pillar 1 (Zero-Training Dynamic Schema)* to *Pillar 2 (Multi-Document Ingestion, Automated Reconciliation & Specialist Verification)*. |
| **06** | **`Clip_04.mp4`** *(UI Clip 4)* | **Pillar 2A — Multi-Document Ingestion & Real-Time Processing** | `02:40 – 03:25` *(45s)* | Create/open a **Financial Data Verification** case (`FDV-*`) for *De Groot Kaashandel B.V.* -> upload the supporting financial documents in `Pega_Extensions_SmartDocChecklist` -> show real-time progress polling (`EXTRACTING` -> `MAPPING` -> `VALIDATING` -> `COMPLETED`). |
| **07** | **`Clip_05.mp4`** *(UI Clip 5)* | **Pillar 2B — Multi-Year Spreads, `C-01..C-14` Checks, Ratios & Narratives** | `03:25 – 04:15` *(50s)* | Advance to **Confirm Or Override** (`Pega_Extensions_FinancialSpreadGrid`) -> showcase multi-year columns (`2024`, `2025`, `2026`, `2027`), the newly extracted **`Operating Margin`** field, `C-01..C-14` accounting checks, 26 credit ratios, and AI narratives. |
| **08** | **`Clip_06.mp4`** *(UI Clip 6)* | **Pillar 2C — Specialist Manual Override & Live Recalculation** | `04:15 – 05:00` *(45s)* | Click a metric cell in the spread -> enter a manual override value + audit justification -> save override -> highlight instant ratio/derived recalculation -> click **Submit** (persisting onto the Pega Clipboard). |
| **09** | **`Clip_07.mp4`** *(UI Clip 7)* | **Pillar 2D — Final Approver Sign-Off from Pega Clipboard** | `05:00 – 05:40` *(40s)* | Open **Approve Verified Values** assignment -> inspect the specialist-overridden values, audit trail (`OVERRIDDEN`), and updated credit ratios rendered natively from the Pega Clipboard -> click **Approve**. |
| **10** | **`Slide_03`** *(Generated Video Slide)* | **Closing Summary: Zero-Training Agility & Verified Credit Confidence** | `05:40 – 05:55` *(15s)* | **Generated Cognizant Event Closing Slide**. Summarizes the two core pillars: (1) Zero-Training Dynamic Schema Governance and (2) End-to-End Specialist Verification & Pega Clipboard Integrity. |

---

## 3. Generated Slide Specifications & Video Model Prompts (`Slide_01` – `Slide_03`)

These specifications are designed both for **Gemini Video Generation** and **Programmatic 4K Slide Rendering**:

### `Slide_01` — Opening Problem Statement & Two-Column Comparison (`00:00 – 00:25`)
* **Visual / Video Model Prompt**:
  > *16:9 4K corporate event presentation visual in Cognizant brand styling (`#000048` deep navy background, `#2F78C4` royal blue glass cards, `#26EFE9` luminous cyan accents, official Cognizant logo in top-left header, "Pega Financial Document Intelligence" title in bold white typography). A clean two-column comparison layout animates sequentially: from `00:00` to `00:13`, the Left Card illuminates in muted slate/amber showing "The Current Industry Bottleneck: Manual Spreading & Legacy OCR"; from `00:13` to `00:25`, the Right Card illuminates in glowing Cognizant Blue & Cyan showing "Pega Financial Document Intelligence: Zero-Training Schema & Specialist Verification".*
* **On-Screen Text Layout**:
  * **Header**: `COGNIZANT` | **Pega Financial Document Intelligence**
  * **Main Headline**: **Transforming Commercial Credit Intake & Financial Verification**
  * **Left Column (`00:00 – 00:13`) — The Current Industry Bottleneck**:
    1. **Manual Spreading Overhead**: Analysts spend hours re-keying multi-year statements and cross-checking scattered schedules.
    2. **Rigid Legacy OCR & ML Parsers**: Locked to static schemas—adding a single new financial metric requires months of model training, labeled datasets, and IT redeployment.
    3. **Fragmented Verification**: Disconnected spreadsheets with no automated balance sheet reconciliation or audit trail.
  * **Right Column (`00:13 – 00:25`) — Pega Financial Document Intelligence**:
    1. **Pillar 1: Zero-Training Dynamic Schema**: Business users add new financial fields on demand—instantly adapting extraction without model retraining.
    2. **Pillar 2: Specialist Verification System**: Automated multi-document ingestion, `C-01..C-14` accounting checks, 26 credit ratios, and AI narratives.
    3. **End-to-End Pega Governance**: Full Pega workflow control from schema approval to specialist override and clipboard sign-off.

---

### `Slide_02` — Mid-Demo Storyline Transition Card (`02:25 – 02:40`)
* **Visual / Video Model Prompt**:
  > *16:9 4K Cognizant-branded transition card (`#000048` deep navy with flowing `#26EFE9` cyan data lines and Cognizant header logo). Displays a 3-step horizontal pipeline animation transitioning from Pillar 1 (Dynamic Schema Published) into Pillar 2 (Intelligent Specialist Verification).*
* **On-Screen Text Layout**:
  * **Header**: `COGNIZANT` | **Pillar 2: Intelligent Specialist Verification**
  * **Main Headline**: **From Governed Schema to Multi-Document Financial Verification**
  * **3 Animated Workflow Cards**:
    1. **Multi-Document Ingestion**: Automated classification & extraction across 7 financial document categories (`2024 – 2027`).
    2. **Automated Reconciliation**: Deterministic `C-01..C-14` accounting identity checks, 26 credit ratios, and `<100-word` executive narratives.
    3. **Specialist Override & Approval**: Interactive adjustments with instant ratio recalculation and native Pega Clipboard persistence.

---

### `Slide_03` — Event Closing Summary Card (`05:40 – 05:55`)
* **Visual / Video Model Prompt**:
  > *16:9 4K Cognizant event closing screen (`#000048` background, `#26EFE9` accent bar, Cognizant logo centered at top). Two prominent summary cards highlight the two primary pillars alongside key impact metrics.*
* **On-Screen Text Layout**:
  * **Header**: `COGNIZANT` | **Pega Financial Document Intelligence**
  * **Main Headline**: **Zero-Training Agility. Auditable Credit Confidence.**
  * **Two Primary Feature Callouts**:
    * **1. Zero-Training Dynamic Schema**: Add new financial metrics in minutes—eliminating legacy OCR retraining and IT deployment cycles.
    * **2. Specialist Verification Workspace**: Complete multi-year spreading, automated `C-01..C-14` checks, 26 ratios, and governed Pega Clipboard approval.

---

## 4. Scene-by-Scene Script, Presenter Voiceover & Timed Subtitles

### Scene 1: The Business Challenge & Two Core Pillars (`00:00 – 00:25` — **`Slide_01`**)
* **Presenter Voiceover**:
  > "In commercial lending, financial spreading faces a dual bottleneck. First, manual verification forces credit specialists to spend hours re-keying figures across complex financial statements. Second, organizations that use traditional OCR or legacy document parsers are locked into rigid schemas—where adding a single new financial metric requires extensive model retraining and IT redeployment. Built in Pega, Financial Document Intelligence solves both challenges: combining a zero-training dynamic schema with an end-to-end specialist verification workspace."
* **Subtitles**:
  * `00:00 – 00:08`: Commercial lending faces a dual bottleneck: manual spreading and rigid legacy OCR parsers.
  * `00:08 – 00:16`: Traditional document models require costly retraining whenever a new financial metric is needed.
  * `00:16 – 00:25`: Pega Financial Document Intelligence combines zero-training schema agility with specialist verification.

---

### Scene 2: Inspecting the Canonical Schema & Raising a Change (`00:25 – 01:05` — **`Clip_01.mp4`**)
* **UI Actions**:
  1. Open a **Field Management** case in Pega.
  2. Browse the **Canonical Schema Manager** showing the 53 baseline fields (`42 EXTRACTED`, `11 DERIVED`) across document categories.
  3. Click **Add / Request New Field**.
* **Presenter Voiceover**:
  > "Let's start with our first core pillar: zero-training schema agility. Inside Pega, the Canonical Schema Manager governs all extracted and derived financial metrics across document categories. When credit policy evolves, a business user can raise a Field Management request directly in Pega to introduce a new metric on demand."
* **Subtitles**:
  * `00:25 – 00:38`: Pillar 1: The Canonical Schema Manager governs all extracted and derived financial fields in Pega.
  * `00:38 – 00:52`: Metrics are organized across document categories such as Annual Accounts and Interim Figures.
  * `00:52 – 01:05`: Business users can initiate a Field Management request to add a new metric on demand.

---

### Scene 3: Zero-Training Field Design (`01:05 – 01:50` — **`Clip_02.mp4`**)
* **UI Actions**:
  1. Enter `operatingMargin` (Label: `Operating Margin`, Description: `Operating income as a percentage of revenue`, Category: `Annual accounts`).
  2. Click **Generate AI Synonyms** to auto-populate bilingual extraction mappings.
  3. Submit the field for governance approval.
* **Presenter Voiceover**:
  > "Unlike traditional OCR solutions that require hundreds of labeled training samples to learn a new field, the analyst simply defines the business description for Operating Margin and selects the target category. The platform automatically generates bilingual Dutch GAAP and English IFRS extraction mappings—requiring zero model training—before routing the request for governance approval."
* **Subtitles**:
  * `01:05 – 01:20`: Configuring a new metric—Operating Margin—requires only a business definition and category.
  * `01:20 – 01:36`: Unlike legacy OCR models, no training dataset or model retraining is required.
  * `01:36 – 01:50`: AI-assisted mappings are generated automatically and submitted for Pega governance review.

---

### Scene 4: Schema Governance Approval & Catalog Publication (`01:50 – 02:25` — **`Clip_03.mp4`**)
* **UI Actions**:
  1. Open the **Governance Decision** assignment.
  2. Review the proposed `operatingMargin` field definition and impact.
  3. Click **Approve** and show `operatingMargin` active in the live catalog.
* **Presenter Voiceover**:
  > "Every schema change is protected by Pega governance. A lead specialist reviews the proposed Operating Margin definition in the Governance Decision stage and approves it. Immediately upon approval, the new metric is published to the live extraction catalog with zero downtime."
* **Subtitles**:
  * `01:50 – 02:02`: Every schema modification requires formal sign-off in the Governance Decision stage.
  * `02:02 – 02:14`: The approver validates the field definition, target category, and downstream impact.
  * `02:14 – 02:25`: Upon approval, Operating Margin is published immediately to the live extraction catalog.

---

### Scene 5: Transition to Pillar 2 — Specialist Verification (`02:25 – 02:40` — **`Slide_02`**)
* **Presenter Voiceover**:
  > "Now let's move to our second primary pillar: the Specialist Financial Verification System—where multi-year financial statements are ingested, reconciled, and verified for underwriting."
* **Subtitles**:
  * `02:25 – 02:33`: Pillar 2: End-to-End Specialist Financial Verification and Automated Reconciliation.
  * `02:33 – 02:40`: Multi-document ingestion, deterministic accounting checks, and interactive Pega overrides.

---

### Scene 6: Multi-Document Ingestion (`02:40 – 03:25` — **`Clip_04.mp4`**)
* **UI Actions**:
  1. Open the **Financial Data Verification** case (`FDV-*`) for **De Groot Kaashandel B.V.** (*De Groot Kaas*).
  2. Upload the supporting document package via `Pega_Extensions_SmartDocChecklist`.
  3. Show live progress polling through `COMPLETED`.
* **Presenter Voiceover**:
  > "A credit specialist opens a Financial Data Verification case for De Groot Kaashandel B.V. and uploads the borrower's supporting financial package—spanning annual accounts, interim figures, latest estimates, forecasts, and transaction data. Pega Financial Document Intelligence classifies each file and extracts multi-year data in real time."
* **Subtitles**:
  * `02:40 – 02:55`: A specialist uploads the borrower's financial document package into the Pega case.
  * `02:55 – 03:10`: Pega Financial Document Intelligence classifies all documents across seven categories.
  * `03:10 – 03:25`: Real-time status polling tracks table extraction, mapping, and accounting validation.

---

### Scene 7: Reviewing Spreads, Checks, Ratios & Narratives (`03:25 – 04:15` — **`Clip_05.mp4`**)
* **UI Actions**:
  1. In **Confirm Or Override** (`Pega_Extensions_FinancialSpreadGrid`), review extracted values across `2024`, `2025`, `2026`, and `2027`.
  2. Highlight the newly extracted **Operating Margin** (`6.77%` in 2025, `5.29%` in 2024).
  3. Show the `C-01..C-14` consistency checks, **26 Credit Ratios**, and AI narratives.
* **Presenter Voiceover**:
  > "In the Confirm Or Override workspace, the specialist reviews a unified multi-year financial spread from 2024 through 2027. Notice that our newly governed Operating Margin field has been automatically extracted from the annual accounts. Alongside the spread, the system runs 14 deterministic accounting checks, computes 26 credit ratios, and generates concise executive narratives."
* **Subtitles**:
  * `03:25 – 03:42`: The Financial Spread Grid unifies extracted and derived figures from 2024 through 2027.
  * `03:42 – 03:58`: The newly governed Operating Margin metric is extracted automatically at 100% confidence.
  * `03:58 – 04:15`: Automated C-01 to C-14 checks, 26 credit ratios, and AI narratives guide specialist review.

---

### Scene 8: Specialist Manual Override & Pega Clipboard Sync (`04:15 – 05:00` — **`Clip_06.mp4`**)
* **UI Actions**:
  1. Click a metric cell in the spread to apply a specialist override and audit justification.
  2. Save the override and show instant recalculation of dependent ratios and derived totals.
  3. Click **Submit** to persist the state onto the Pega Clipboard.
* **Presenter Voiceover**:
  > "If a specialist needs to adjust a figure based on an audit reclassification or supporting schedule, they override the cell directly in the grid and record an audit justification. Dependent derived fields and credit ratios recalculate instantly, and clicking Submit serializes every verified figure directly onto the Pega Clipboard."
* **Subtitles**:
  * `04:15 – 04:30`: Specialists can override any extracted metric directly in the grid with an audit reason.
  * `04:30 – 04:45`: Dependent derived fields and credit ratios recalculate instantaneously.
  * `04:45 – 05:00`: Submitting persists all verified figures and audit statuses onto the Pega Clipboard.

---

### Scene 9: Final Approver Sign-Off & Closing (`05:00 – 05:55` — **`Clip_07.mp4` + `Slide_03`**)
* **UI Actions**:
  1. Open **Approve Verified Values**, review the overridden fields (`OVERRIDDEN`) and updated ratios from the Pega Clipboard, and click **Approve**.
  2. Transition to **`Slide_03`** (`05:40 – 05:55`).
* **Presenter Voiceover**:
  > "Finally, the case routes to the approving specialist. Because all adjustments are persisted natively on the Pega Clipboard, the approver reviews the complete audit trail and updated ratios with full transparency before locking the verified financial snapshot for credit underwriting."
* **Subtitles**:
  * `05:00 – 05:15`: The approving specialist reviews the verified spread and override audit trail in Pega.
  * `05:15 – 05:28`: All overridden values and recalculated credit ratios are rendered from the Pega Clipboard.
  * `05:28 – 05:40`: Approving the case locks the verified financial snapshot for credit decisioning.
  * `05:40 – 05:55`: Pega Financial Document Intelligence: Zero-Training Agility and Verified Credit Confidence.

---

## 5. Master `.srt` Subtitle Track (Cognizant Event Edition)

```srt
1
00:00:00,000 --> 00:00:08,000
Commercial lending faces a dual bottleneck: manual spreading and rigid legacy OCR parsers.

2
00:00:08,000 --> 00:00:16,000
Traditional document models require costly retraining whenever a new financial metric is needed.

3
00:00:16,000 --> 00:00:25,000
Pega Financial Document Intelligence combines zero-training schema agility with specialist verification.

4
00:00:25,000 --> 00:00:38,000
Pillar 1: The Canonical Schema Manager governs all extracted and derived financial fields in Pega.

5
00:00:38,000 --> 00:00:52,000
Metrics are organized across document categories such as Annual Accounts and Interim Figures.

6
00:00:52,000 --> 00:01:05,000
Business users can initiate a Field Management request to add a new metric on demand.

7
00:01:05,000 --> 00:01:20,000
Configuring a new metric—Operating Margin—requires only a business definition and category.

8
00:01:20,000 --> 00:01:36,000
Unlike legacy OCR models, no training dataset or model retraining is required.

9
00:01:36,000 --> 00:01:50,000
AI-assisted mappings are generated automatically and submitted for Pega governance review.

10
00:01:50,000 --> 00:02:02,000
Every schema modification requires formal sign-off in the Governance Decision stage.

11
00:02:02,000 --> 00:02:14,000
The approver validates the field definition, target category, and downstream impact.

12
00:02:14,000 --> 00:02:25,000
Upon approval, Operating Margin is published immediately to the live extraction catalog.

13
00:02:25,000 --> 00:02:33,000
Pillar 2: End-to-End Specialist Financial Verification and Automated Reconciliation.

14
00:02:33,000 --> 00:02:40,000
Multi-document ingestion, deterministic accounting checks, and interactive Pega overrides.

15
00:02:40,000 --> 00:02:55,000
A specialist uploads the borrower's financial document package into the Pega case.

16
00:02:55,000 --> 00:03:10,000
Pega Financial Document Intelligence classifies all documents across seven categories.

17
00:03:10,000 --> 00:03:25,000
Real-time status polling tracks table extraction, mapping, and accounting validation.

18
00:03:25,000 --> 00:03:42,000
The Financial Spread Grid unifies extracted and derived figures from 2024 through 2027.

19
00:03:42,000 --> 00:03:58,000
The newly governed Operating Margin metric is extracted automatically at 100% confidence.

20
00:03:58,000 --> 00:04:15,000
Automated C-01 to C-14 checks, 26 credit ratios, and AI narratives guide specialist review.

21
00:04:15,000 --> 00:04:30,000
Specialists can override any extracted metric directly in the grid with an audit reason.

22
00:04:30,000 --> 00:04:45,000
Dependent derived fields and credit ratios recalculate instantaneously.

23
00:04:45,000 --> 00:05:00,000
Submitting persists all verified figures and audit statuses onto the Pega Clipboard.

24
00:05:00,000 --> 00:05:15,000
The approving specialist reviews the verified spread and override audit trail in Pega.

25
00:05:15,000 --> 00:05:28,000
All overridden values and recalculated credit ratios are rendered from the Pega Clipboard.

26
00:05:28,000 --> 00:05:40,000
Approving the case locks the verified financial snapshot for credit decisioning.

27
00:05:40,000 --> 00:05:55,000
Pega Financial Document Intelligence: Zero-Training Agility and Verified Credit Confidence.
```
