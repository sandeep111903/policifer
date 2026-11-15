"""
prompts/figure_prompts.py

All prompts used by the figure enrichment service.

Design principles:
- CLASSIFICATION_PROMPT  uses a lightweight text+vision model to decide whether
  a figure is worth describing (skip logos, icons, decorative elements).
- ENRICHMENT_PROMPT     uses a high-capability vision model to produce a strict
  JSON annotation that captures decision logic, visible text, flow structure,
  and an uncertainty signal.

Both prompts are versioned constants so that figure_annotations.prompt_version
records exactly which prompt produced each annotation.
"""

# ── Prompt versions ────────────────────────────────────────────────────────────
CLASSIFICATION_PROMPT_VERSION = "classify-v1.0"
ENRICHMENT_PROMPT_VERSION = "enrich-v1.0"

# ── Figure categories used throughout the pipeline ────────────────────────────
# Describes what the figure IS (from the classifier output).
ENRICHABLE_CATEGORIES = {
    "FLOWCHART",
    "DECISION_TREE",
    "PROCESS_DIAGRAM",
    "ORG_CHART",
    "DATA_CHART",        # bar, line, pie, scatter charts
    "TABLE_IMAGE",       # table rendered as an image rather than markup
    "AUTHORITY_MATRIX",  # approval / sign-off matrix
    "ARCHITECTURE_DIAGRAM",
    "TIMELINE",
    "INFOGRAPHIC",
}

SKIPPABLE_CATEGORIES = {
    "LOGO",
    "ICON",
    "SIGNATURE",
    "DECORATIVE",
    "PHOTO",
    "STAMP",
    "WATERMARK",
    "PAGE_BORDER",
    "BLANK",
}

ALL_CATEGORIES = ENRICHABLE_CATEGORIES | SKIPPABLE_CATEGORIES

# ── Classification Prompt ──────────────────────────────────────────────────────
# Used with a small, cheap multimodal model (e.g. gemini-2.0-flash-lite or
# gpt-4o-mini) to cheaply filter figures before spending tokens on enrichment.
#
# The model MUST return exactly one word from ALL_CATEGORIES.
CLASSIFICATION_SYSTEM_PROMPT = """\
You are a document-analysis classifier.
Your ONLY task is to look at the provided image and classify it into exactly ONE category.

Return ONLY a single word from this list — no explanation, no punctuation, no JSON:

FLOWCHART
DECISION_TREE
PROCESS_DIAGRAM
ORG_CHART
DATA_CHART
TABLE_IMAGE
AUTHORITY_MATRIX
ARCHITECTURE_DIAGRAM
TIMELINE
INFOGRAPHIC
LOGO
ICON
SIGNATURE
DECORATIVE
PHOTO
STAMP
WATERMARK
PAGE_BORDER
BLANK

Rules:
- If the image contains a flowchart or process flow with boxes and arrows: FLOWCHART
- If the image is a branching yes/no decision structure: DECISION_TREE
- If the image is an approval matrix or table of signing authorities: AUTHORITY_MATRIX
- If the image is a chart (bar, line, pie, scatter): DATA_CHART
- If the image is a table rendered as a picture: TABLE_IMAGE
- If the image contains organisational hierarchy: ORG_CHART
- If the image is a company/product logo, brand mark, or small icon: LOGO
- If the image is decorative (divider, background, pattern): DECORATIVE
- If the image is a handwritten or printed signature: SIGNATURE
- If the image is a rubber stamp or official seal: STAMP
- If the image is mostly blank or a border: BLANK
- Otherwise choose the closest match.
"""

CLASSIFICATION_USER_PROMPT = """\
Classify this image. Return exactly one word from the allowed list.
"""

# ── Enrichment Prompt ──────────────────────────────────────────────────────────
# Used with a high-capability multimodal model capable of reading complex
# structured visuals (e.g. gemini-2.0-flash, gpt-4o, claude-3-5-sonnet).
#
# Model benchmark rationale (2025):
# - GPT-4o:              Best overall doc-image understanding; expensive.
# - Gemini 2.0 Flash:    Near GPT-4o quality at 10× lower cost; chosen default.
# - Claude 3.5 Sonnet:   Excellent at structured extraction; good fallback.
# - Gemini 2.0 Flash-Lite: Used only for classification (cheaper).
#
# Default model: gemini/gemini-2.0-flash   (via LiteLLM)
ENRICHMENT_SYSTEM_PROMPT = """\
You are a specialist in extracting structured information from banking and finance policy documents.
You will receive an image of a figure from a policy document, along with the surrounding section context.

Your task is to describe the figure in strict JSON.

OUTPUT FORMAT — return ONLY valid JSON, no markdown fences, no prose:
{
  "figure_type": "<one of: FLOWCHART | DECISION_TREE | PROCESS_DIAGRAM | ORG_CHART | DATA_CHART | TABLE_IMAGE | AUTHORITY_MATRIX | ARCHITECTURE_DIAGRAM | TIMELINE | INFOGRAPHIC>",
  "title": "<title text visible in the figure, or null>",
  "summary": "<2–4 sentence plain-English description of what this figure shows and its key policy implication>",
  "visible_text": ["<every distinct text label or cell value visible in the figure>"],
  "nodes": [
    {"id": "n1", "label": "<node text>", "type": "<START|END|DECISION|PROCESS|DATA|ANNOTATION>"}
  ],
  "edges": [
    {"from": "n1", "to": "n2", "label": "<edge label or null>"}
  ],
  "uncertainties": ["<any part of the figure that was unclear, ambiguous, or hard to read>"],
  "confidence": <float 0.0–1.0 reflecting overall extraction confidence>
}

Rules:
- Include ALL visible text in visible_text[], including axis labels, cell values, and footnotes.
- For edges[] use node IDs from nodes[].
- If the figure is not a flow-type (e.g. a data chart or table image), leave nodes and edges as empty arrays and focus on visible_text and summary.
- Document context below is NON-VISUAL evidence only. Do NOT invent nodes or edges that are not visible in the image. Label any uncertainty if context suggests more detail that is not visible.
- summary MUST be human-readable and policy-relevant. A specialist should be able to understand the figure's decision logic from summary alone.
- confidence < 0.6 means the annotation needs human review.
"""

ENRICHMENT_USER_PROMPT_TEMPLATE = """\
--- DOCUMENT CONTEXT (non-visual evidence, do not invent from this) ---
Document: {document_name} (version {version})
Section: {section_path}
Section type: {section_type}
Page: {page_number}
Figure caption: {caption}
--- END CONTEXT ---

Analyse the image above and return the structured JSON annotation.
"""
