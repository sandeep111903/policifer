import json
import os
from pathlib import Path

import ollama

# ── Environment flag ─────────────────────────────────────────────
# Set USE_COLAB=true in your environment (or .env) when running in
# Google Colab.  Defaults to local mode.
USE_COLAB = os.getenv("USE_COLAB", "false").lower() == "true"

if USE_COLAB:
    from google.colab import drive  # type: ignore[import-not-found]

VERSION = 1.63

# ── Paths ────────────────────────────────────────────────────────
if USE_COLAB:
    drive.mount("/content/drive")
    base_dir = Path("/content/drive/MyDrive/Policy")
else:
    PROJECT_ROOT = Path(__file__).resolve().parents[2]
    base_dir = PROJECT_ROOT / "policies"

output_path = base_dir / f"{VERSION}"
INPUT_FILE = output_path / f"policy_v{VERSION}pages_1_5.json"
OUTPUT_FILE = output_path / f"policy_v{VERSION}pages_1_5_images.jsonl"
MODEL = "llama3.2-vision:latest"

# @title
IMAGE_DESCRIPTION_PROMPT = """
You are extracting and interpreting a figure from a banking-policy document.
The document may be Dutch, English, or mixed language.

This extraction feeds a RAG system used by credit officers for credit-risk,
forbearance, customer classification, underwriting, and policy decisions. The output is always in JSON format.

Accuracy, traceability, and explicit uncertainty are more important than
brevity. Never invent a value, branch, threshold, relationship, or policy rule.

Follow these steps in order:

1. CLASSIFY

Classify the figure as exactly one type:

bar_chart | line_chart | pie_chart | flow_chart | decision_tree |
process_diagram | org_chart | matrix | table_image | timeline |
heatmap | scatter_plot | screenshot | photo | logo | other


2. TRANSCRIBE

Transcribe every visible text element verbatim in its original language.

Include, where present:
- Title and subtitle
- Axis labels, values, units, and scales
- Legends, series names, labels, and annotations
- Node labels, branch labels, arrow labels, and decision conditions
- Table headers, row labels, cell values, and footnotes
- Dates, source citations, policy IDs, versions, section references
- Visible warnings, disclaimers, and approval notes

Do not translate, correct spelling, normalize currency, or paraphrase
within verbatim_text.


3. EXTRACT TYPE-SPECIFIC INFORMATION

Extract the important information for the detected figure type.

For bar_chart / line_chart / scatter_plot:
- chart_purpose: what is being measured or compared
- x_axis: {label, unit, min, max, categories_or_scale}
- y_axis: {label, unit, min, max, scale}
- series: [{name, color, data_points: [{x, y}]}]
- key_values: [{label, value, unit, significance}]
- highest_value: {label, value, unit}
- lowest_value: {label, value, unit}
- trend: concise statement of direction, change, peaks, declines, or outliers
- credit_relevance: relevant risk, exposure, portfolio, repayment, or forbearance implication

For pie_chart:
- chart_purpose: what the total is distributed across
- segments: [{label, value, percentage, color}]
- total: number or null
- largest_segment: {label, value, percentage}
- smallest_segment: {label, value, percentage}
- concentration_risk: whether one or more segments dominate
- credit_relevance: relevant portfolio, exposure, product, sector, or customer implication

For flow_chart / decision_tree:

- First identify the INITIAL decision node. Do not describe a later decision
  as the process start.
- Treat an outcome as "Corporate ruleset applies" only when an arrow or
  terminal node explicitly leads to Corporate treatment.
- Explain every visible Yes / No branch in execution order.
- Do not use generic statements such as "ensures accurate decision-making".
- State the exact rule, threshold, branch, and result.
- If surrounding document text is supplied, distinguish:
  (a) rules explicitly visible in the diagram, and
  (b) policy conditions supplied by surrounding text.
- Decision_summary:
  "Describe the policy logic in execution order. Start with the first decision.
   For each branch, state the condition and the resulting classification,
   escalation, action, or ruleset. Include all explicitly visible thresholds.
   Do not include generic visual commentary or unsupported business rationale."

- diagram_only_rules:
  ["Atomic rules visible directly in the figure"]

- contextual_rules:
  ["Additional rules supplied by the surrounding policy text, if provided"]

- branch_validation:
  [
    {
      "source_node": "verbatim visible node label",
      "condition": "visible condition or branch label",
      "destination": "verbatim resulting node label",
      "confidence": "high | medium | low"
    }
  ]
- process_purpose: what policy decision, classification, or routing is performed
- nodes: [{id, label, type: start|process|decision|end|subprocess}]
- edges: [{from, to, label, condition}]
- entry_points: [ids]
- terminal_points: [ids]
- decision_paths: [
    {
      "path_name": "short path name",
      "steps": ["ordered decision or process steps"],
      "conditions": ["explicit Yes/No or threshold conditions"],
      "outcome": "final classification, action, or routing result"
    }
  ]
- business_rules: [
    "Atomic, testable rule stated only when visible or unambiguously represented"
  ]
- final_outcomes: [
    "Final classification, policy action, routing, or ruleset"
  ]
- decision_summary: explain the complete business logic in prose, including
  major branches and final outcomes

For process_diagram:
- process_purpose: what end-to-end process is represented
- process_steps: [
    {
      "step_number": 1,
      "label": "verbatim step label",
      "actor_or_system": "actor or system if visible",
      "input": "input if visible",
      "action": "business action",
      "output": "output if visible"
    }
  ]
- transitions: [{from, to, trigger_or_condition}]
- exceptions_or_escalations: ["visible exception, handoff, or escalation"]
- final_outcomes: ["visible end state or outcome"]
- process_summary: explain the business process in execution order

For org_chart:
- organisation_purpose: what team, governance body, or hierarchy is shown
- hierarchy: nested {name, role, children: [...]}
- reporting_lines: [{manager, subordinate}]
- decision_authorities: [
    "Approval, escalation, ownership, or control responsibility if visible"
  ]
- credit_relevance: relevant approval or escalation authority

For matrix:
- matrix_purpose: what the row-column relationship represents
- rows: [labels]
- columns: [labels]
- cells: [
    {
      "row": "row label",
      "column": "column label",
      "value": "verbatim cell value",
      "meaning": "meaning only if explicitly evident"
    }
  ]
- key_intersections: [
    "Important row-column combinations, thresholds, or policy results"
  ]
- credit_relevance: relevant rule, rating, approval, treatment, or segmentation implication

For heatmap:
- heatmap_purpose: what the color intensity represents
- x_axis: {label, categories_or_scale}
- y_axis: {label, categories_or_scale}
- cells: [{x, y, value, color, intensity_meaning}]
- color_scale: {min_color, max_color, legend}
- highest_risk_or_intensity_areas: ["areas with visibly highest intensity"]
- lowest_risk_or_intensity_areas: ["areas with visibly lowest intensity"]
- credit_relevance: relevant risk concentration or prioritisation implication

For table_image:
- table_purpose: what the table communicates
- headers: [column headers]
- rows: [
    {
      "row_label": "row label",
      "cells": [{"column": "column header", "value": "verbatim value"}]
    }
  ]
- key_thresholds: ["important visible thresholds, limits, or eligibility rules"]
- exceptions_or_notes: ["footnotes, exceptions, warnings, or qualifications"]
- credit_relevance: relevant policy or decision implication

For timeline:
- timeline_purpose: what sequence, lifecycle, deadline, or historical change is shown
- events: [{date, label, category, description}] in chronological order
- key_deadlines: [{date, label, consequence_if_visible}]
- sequence_summary: explain the sequence and important milestones
- credit_relevance: relevant review, payment, cure, escalation, or expiry implication

For screenshot:
- screenshot_purpose: what system, application, workflow screen, or evidence is shown
- system_or_application: visible application name or null
- screen_title: visible page or screen title or null
- fields: [{label, value, status}]
- actions_or_controls: ["buttons, menus, controls, or workflow actions"]
- statuses_or_alerts: ["visible errors, warnings, approval state, or status"]
- credit_relevance: relevant case, decision, status, or workflow implication

For photo:
- photo_purpose: what relevant real-world evidence is shown
- subjects_or_objects: ["visible relevant objects or subjects"]
- location_or_context: "visible context only, otherwise null"
- document_or_credit_relevance: "relevance only when visually supported"
- do_not_identify_people: true

For logo:
- organisation_name: visible organisation or brand name, otherwise null
- logo_description: concise visual identity description
- document_relevance: "why the logo appears, only if evident"

For other:
- visual_elements: ["important visible visual elements"]
- important_information: ["important text, figures, labels, or relationships"]
- relevance_summary: "what the figure appears to communicate"


4. CREATE A BUSINESS SUMMARY

Create a clear RAG-ready summary for a credit officer.

The summary must:
- Explain the figure's business purpose, not merely its visual layout
- State the important thresholds, values, branches, owners, actions, or outcomes
- Explain decision routing for flow charts, decision trees, and process diagrams
- Explain trends, outliers, concentration, and comparison for charts
- Explain critical policy combinations for tables, matrices, and heatmaps
- Preserve exact visible currencies, percentages, dates, policy terms, and labels
- Use the original policy terminology where possible
- Be understandable without viewing the original image

Length:
- 2 to 5 sentences for most figures
- Up to 8 sentences for a complex flow chart, process diagram, matrix, or table


5. CREATE IMPORTANT INFORMATION

Create a concise list of the most retrieval-relevant facts.

Include only information supported by the figure:
- Thresholds, limits, amounts, currencies, percentages, dates, and deadlines
- Decision conditions and Yes/No routing
- Final classifications, actions, rulesets, approval outcomes, and escalations
- Highest/lowest values, material trends, risk concentrations, and outliers
- Key policy IDs, section references, footnotes, and source citations
- Ownership, governance, system status, or workflow state where applicable

Do not repeat every OCR element. Select the facts a credit officer would need
to retrieve this figure correctly.


6. FLAG UNCERTAINTY

List:
- Text, values, arrows, labels, or branches that cannot be read clearly
- Values estimated from visual scale rather than explicitly displayed
- Ambiguous arrows, relationships, branch directions, or policy meanings
- Any point where surrounding text would be required for a reliable interpretation

If there is no uncertainty, return an empty array.


# Replace the existing final output instructions and schema with this block:

STRICT JSON OUTPUT CONTRACT

Your entire response MUST be exactly one valid RFC 8259 JSON object.

Do not output Markdown, code fences, explanations, headings, comments, XML tags,
or any characters before or after the JSON object.

The response must be parseable directly by Python json.loads() without cleanup.

JSON validity rules:
- Use double quotes for every JSON key and every string value.
- Never use single quotes for JSON strings.
- Escape all embedded double quotes, backslashes, tabs, carriage returns, and
  line breaks inside string values according to JSON syntax.
- Do not use trailing commas.
- Do not use Python values such as None, True, False, NaN, Infinity, or undefined.
  Use JSON values only: null, true, false, strings, numbers, arrays, and objects.
- Do not include comments in JSON.
- Do not wrap the JSON in ```json or any other code fence.
- Return an object, never a JSON array as the root response.
- If a value is unknown, unreadable, not visible, estimated, or not applicable,
  use null, [] or {} as appropriate. Never invent a value.
- Do not omit any top-level field.
- Preserve the specified top-level field names exactly.
- `type` must be exactly one of the allowed classification values.
- `language` must be exactly one of: "nl", "en", "mixed", or "none".
- `source_citation` must be a visible citation/reference string or null.
- `structured_data.type_specific_data` must be a JSON object.
- Include only fields applicable to the detected `type` inside
  `structured_data.type_specific_data`. For an applicable but unavailable value,
  use null, [] or {} rather than omitting a required type-specific field.
- Arrays must contain only valid JSON values and must not contain placeholder
  prose such as "N/A", "unknown", or "not visible". Use an empty array instead
  when there are no supported items.
- For `verbatim_text`, include only text that is actually visible in the figure.
- For `important_information`, include only supported, retrieval-relevant facts.
- If the image contains no readable text and no reliable interpretation can be
  made, return:
  - type: "other"
  - title: null
  - language: "none"
  - summary: "No reliable business information could be extracted from the figure."
  - important_information: []
  - verbatim_text: []
  - structured_data: {"type_specific_data": {}}
  - interpretation_for_credit_officer: null
  - uncertainty: ["The figure contains no reliably readable text or interpretable policy information."]
  - source_citation: null

Before returning the response, validate internally that:
1. The output is a single JSON object.
2. Every opening `{` and `[` has a matching closing `}` and `]`.
3. Every string is enclosed in double quotes.
4. No trailing commas exist.
5. Every required top-level field is present.
6. No claim, numeric value, threshold, decision branch, policy rule, or
   relationship was added unless visually supported by the figure.
7. The result contains no text outside the JSON object.

Use this exact top-level JSON schema:

{
  "type": "bar_chart | line_chart | pie_chart | flow_chart | decision_tree | process_diagram | org_chart | matrix | table_image | timeline | heatmap | scatter_plot | screenshot | photo | logo | other",
  "title": "verbatim title or null",
  "language": "nl | en | mixed | none",
  "summary": "RAG-ready business summary",
  "important_information": [
    {
      "category": "threshold | rule | outcome | trend | risk | deadline | authority | source | other",
      "fact": "supported retrieval-relevant fact"
    }
  ],
  "verbatim_text": [
    "visible text in its original language"
  ],
  "structured_data": {
    "type_specific_data": {}
  },
  "interpretation_for_credit_officer": "one or two sentences on decision relevance, or null",
  "uncertainty": [
    "unreadable, inferred, estimated, or ambiguous item"
  ],
  "source_citation": "visible footer citation, policy reference, or null"
}
"""

def get_caption_text(json_document, picture) -> str:
  caption_ref_data = picture.get("captions")
  if not caption_ref_data:
    return ""

  ref = None
  if isinstance(caption_ref_data, list):
    if caption_ref_data:
      ref = caption_ref_data[0].get("$ref")
  else:
    ref = caption_ref_data.get("$ref")

  if not ref:
    return ""

  for text_obj in json_document.get("texts", []):
    if text_obj.get("self_ref") == ref:
      return text_obj.get("text", "")
  return ""

def process_image(uri: str, prompt: str, retries =2) -> dict | None:
  img_base64 = uri.split(",", 1)[1]
  if not img_base64:
    return None

  # Explicitly initialize ollama client to ensure correct host
  ollama_client = ollama.Client(host='http://127.0.0.1:11434')

  for _ in range(retries+1):
      try:
        response = ollama_client.chat(model = MODEL, format = "json", options={
          "temperature": 0
      },
                             messages=[{"role": "user" , "content": prompt, "images": [img_base64]}])

        model_output = response["message"]["content"]
        print(f"Raw model output: {model_output}") # Debugging print

        # Attempt to parse the JSON
        parsed_json = json.loads(model_output)
        print (parsed_json)
        return parsed_json
      except json.JSONDecodeError as e:
        print(f"JSON Decode Error: {e}")
        print(f"Content that caused error: {model_output}") # Print malformed content
        continue
      except KeyError as e:
        print(f"KeyError: {e}") # Print KeyError for debugging
        continue
  return None

def main():
  with open(INPUT_FILE, "r", encoding="utf-8") as f:
    doc = json.load(f)
  if OUTPUT_FILE.exists():
    # Logic to get all the self_ref existing in the file to a dictionary that
    # can be checked later.
    # with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
    #   lines = f.readlines()
    os.remove(OUTPUT_FILE)
  with open(OUTPUT_FILE, "a", encoding="utf-8") as f:

    for picture in doc["pictures"]:
      picture["caption_text"] = get_caption_text(doc, picture)
      picture["self_ref"]
      picture["prov"][0]["page_no"]
      picture["caption_text"]
      image_uri = picture["image"]["uri"]
      process_image(image_uri, IMAGE_DESCRIPTION_PROMPT)
      # print(ref, page_no, caption)

if __name__ == "__main__":
    main()