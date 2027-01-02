"""Declarative Policy Overlay Rule Compiler & Policy Pack MVP Lifecycle Helpers (G-11, G-12).

Compiles tenant-authored declarative policy rule specifications (JSON) into OMG DMN 1.5 XML
using strictly neutral reference bands (`WITHIN_REFERENCE`, `ADVISORY_REFERENCE`,
`OUTSIDE_REFERENCE`, `NOT_APPLICABLE_EXEMPT`, `POLICY_UNDEFINED`) — zero hard-coded bank names
and zero `PASS`/`BREACH` credit verdict literals.

Also provides Policy Pack MVP lifecycle inspection (`effective_to`, `TEST_PROXY` / `SUPERSEDED`
flags, missing companion-document `POLICY_UNDEFINED` detector) and clause/decision diffs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import defusedxml.ElementTree as SafeET

from src.fdi_core.adapters.kie_dmn_adapter import validate_dmn_xml_safe
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.validation.formula_studio import DMN_NS, validate_formula_spec

_SAFE_CLAUSE_RE = re.compile(r"^[A-Za-z0-9_.\- /§]{1,80}$")
_COMPANION_DOC_REF_RE = re.compile(
    r"\b(?:Business Rules UWC|Factoring Policy|Sector Annex|External Annex|Companion Policy)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DeclarativeRuleSpec:
    ratio_id: str
    formula: str
    direction: str = "HIGHER_IS_BETTER"  # HIGHER_IS_BETTER | LOWER_IS_BETTER
    within_reference_threshold: Decimal | None = None
    advisory_reference_threshold: Decimal | None = None
    exempt_if_field: str | None = None
    exempt_clause: str | None = None
    uwc_clause: str | None = None
    staleness_months: int | None = None
    input_floors: dict[str, Decimal] | None = None


def compile_declarative_rules_to_dmn(
    *,
    model_name: str,
    rules: list[DeclarativeRuleSpec],
    materiality_threshold_pct: Decimal = Decimal("5.0"),
    bcr_sensitive_fields: tuple[str, ...] = ("netResult", "depreciation", "interestExpense", "ebitda", "equity"),
) -> tuple[str, str]:
    """Deterministically compile declarative policy rules into validated OMG DMN 1.5 XML.

    Returns `(dmn_xml, xml_sha256)`.
    """
    if not rules:
        raise FdiProblemError(
            status=422,
            error_code="EMPTY_DECLARATIVE_RULES",
            title="Empty Policy Rules",
            detail="At least one declarative policy rule is required to compile a policy overlay DMN.",
        )

    clean_model = re.sub(r"[^A-Za-z0-9_-]+", "-", model_name.strip()) or "tenant-policy-overlay"
    all_inputs: dict[str, str] = {}  # name -> typeRef
    decision_blocks: list[str] = []
    agg_reqs: list[str] = []
    agg_entries: list[str] = []

    for rule in rules:
        validated = validate_formula_spec(formula_id=rule.ratio_id, expression=rule.formula)
        for ref in validated.referenced_identifiers:
            all_inputs.setdefault(ref, "number")
        if rule.exempt_if_field:
            all_inputs[rule.exempt_if_field] = "boolean"
        if rule.uwc_clause and not _SAFE_CLAUSE_RE.match(rule.uwc_clause):
            raise FdiProblemError(
                status=422,
                error_code="INVALID_POLICY_CLAUSE",
                title="Invalid Policy Clause",
                detail=f"Policy clause reference '{rule.uwc_clause}' contains prohibited characters.",
            )

        req_lines: list[str] = []
        if rule.exempt_if_field:
            req_lines.append(f'    <informationRequirement id="_ir_{rule.ratio_id}_ex"><requiredInput href="#_in_{rule.exempt_if_field}"/></informationRequirement>')
        for idx_r, ref in enumerate(validated.referenced_identifiers, start=1):
            req_lines.append(f'    <informationRequirement id="_ir_{rule.ratio_id}_{idx_r}"><requiredInput href="#_in_{ref}"/></informationRequirement>')

        null_guard = " or ".join(f"{r} = null" for r in validated.referenced_identifiers)
        uwc_literal = f'"{rule.uwc_clause}"' if rule.uwc_clause else "null"
        ex_clause = f'"{rule.exempt_clause or "POL-EXEMPT"}"'

        # Neutral reference band FEEL classifier (ZERO PASS/BREACH literals)
        if rule.within_reference_threshold is None:
            band_expr = '"POLICY_UNDEFINED"'
        else:
            w_thr = str(rule.within_reference_threshold)
            a_thr = str(rule.advisory_reference_threshold) if rule.advisory_reference_threshold is not None else w_thr
            if rule.direction == "LOWER_IS_BETTER":
                band_expr = (
                    f'if val <= {w_thr} then "WITHIN_REFERENCE" '
                    f'else if val <= {a_thr} then "ADVISORY_REFERENCE" '
                    f'else "OUTSIDE_REFERENCE"'
                )
            else:
                band_expr = (
                    f'if val >= {w_thr} then "WITHIN_REFERENCE" '
                    f'else if val >= {a_thr} then "ADVISORY_REFERENCE" '
                    f'else "OUTSIDE_REFERENCE"'
                )

        # Optional input floor guard
        floor_guards = ""
        for fk, fv in (rule.input_floors or {}).items():
            floor_guards += f"if {fk} < {fv} then {{ value: null, status: \"INSUFFICIENT_DATA\", threshold_verdict: \"POLICY_UNDEFINED\", uwc_clause: {uwc_literal} }} else "

        exempt_prefix = (
            f'if {rule.exempt_if_field} = true then {{ value: null, status: "EXEMPT", threshold_verdict: "NOT_APPLICABLE_EXEMPT", uwc_clause: {ex_clause} }} else '
            if rule.exempt_if_field
            else ""
        )
        feel_body = (
            f"{exempt_prefix}"
            f'if {null_guard} then {{ value: null, status: "MISSING_INPUTS", threshold_verdict: "POLICY_UNDEFINED", uwc_clause: null }} else '
            f"{floor_guards}"
            f"{{ val: decimal(({validated.expression}), 4), band: ({band_expr}), res: {{ value: val, status: \"OK\", threshold_verdict: band, uwc_clause: {uwc_literal} }} }}.res"
        )
        decision_blocks.append(
            f'  <decision id="_dec_{rule.ratio_id}" name="{rule.ratio_id}">\n'
            f'    <variable name="{rule.ratio_id}" typeRef="Any"/>\n'
            + "\n".join(req_lines)
            + ("\n" if req_lines else "")
            + f'    <literalExpression id="_le_{rule.ratio_id}"><text><![CDATA[{feel_body}]]></text></literalExpression>\n'
            f"  </decision>"
        )
        agg_reqs.append(f'    <informationRequirement id="_ir_agg_{rule.ratio_id}"><requiredDecision href="#_dec_{rule.ratio_id}"/></informationRequirement>')
        agg_entries.append(f"            {rule.ratio_id}: {rule.ratio_id}")

    inputs_xml = "\n".join(
        f'  <inputData id="_in_{name}" name="{name}"><variable name="{name}" typeRef="{tref}"/></inputData>'
        for name, tref in sorted(all_inputs.items())
    )
    bcr_fields_feel = ", ".join(f'"{f}"' for f in bcr_sensitive_fields)
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/"
             xmlns:feel="https://www.omg.org/spec/DMN/20230324/FEEL/"
             id="_compiled_{clean_model}"
             name="{clean_model}"
             namespace="https://fdi-core.platform/dmn/{clean_model}/v1"
             expressionLanguage="https://www.omg.org/spec/DMN/20230324/FEEL/"
             typeLanguage="https://www.omg.org/spec/DMN/20230324/FEEL/"
             exporter="Standalone FDI Declarative Rule Compiler"
             exporterVersion="1.0.0">
{inputs_xml}
  <decision id="_dec_governanceConfig" name="governanceConfig">
    <variable name="governanceConfig" typeRef="Any"/>
    <literalExpression id="_le_governanceConfig">
      <text><![CDATA[{{ materiality_threshold_pct: {materiality_threshold_pct}, bcr_sensitive_fields: [{bcr_fields_feel}] }}]]></text>
    </literalExpression>
  </decision>
{chr(10).join(decision_blocks)}
  <decision id="_dec_policyOverlayResult" name="policyOverlayResult">
    <variable name="policyOverlayResult" typeRef="Any"/>
    <informationRequirement id="_ir_agg_gov"><requiredDecision href="#_dec_governanceConfig"/></informationRequirement>
{chr(10).join(agg_reqs)}
    <literalExpression id="_le_policyOverlayResult">
      <text><![CDATA[{{
          governance: governanceConfig,
          ratios: {{
{("," + chr(10)).join(agg_entries)}
          }}
        }}]]></text>
    </literalExpression>
  </decision>
</definitions>
"""
    xml_sha, _, _, _, _ = validate_dmn_xml_safe(xml)
    return xml, xml_sha


def analyze_policy_pack_lifecycle(
    *,
    name: str,
    status: str,
    effective_from: str | None = None,
    effective_to: str | None = None,
    indexed_texts: list[str] | None = None,
    attached_companion_docs: list[str] | None = None,
) -> dict[str, Any]:
    """Classify Policy Pack authority (`AUTHORITATIVE | TEST_PROXY | SUPERSEDED`) & missing companion annexes."""
    upper_name = (name or "").upper()
    is_test_proxy = upper_name.startswith("TEST-") or "TEST-CRP" in upper_name or "SAMPLE" in upper_name
    expired = False
    if effective_to:
        try:
            expired = date.fromisoformat(effective_to[:10]) < date.today()
        except ValueError:
            expired = False

    if status in {"ARCHIVED", "SUPERSEDED"} or expired:
        lifecycle_flag = "SUPERSEDED"
    elif is_test_proxy:
        lifecycle_flag = "TEST_PROXY"
    else:
        lifecycle_flag = "AUTHORITATIVE"

    attached_low = " ".join(attached_companion_docs or []).lower()
    missing_companions: list[str] = []
    for txt in indexed_texts or []:
        for m in _COMPANION_DOC_REF_RE.finditer(txt or ""):
            ref = m.group(0)
            if ref.lower() not in attached_low and ref not in missing_companions:
                missing_companions.append(ref)

    return {
        "lifecycle_flag": lifecycle_flag,
        "is_test_proxy": is_test_proxy,
        "effective_from": effective_from,
        "effective_to": effective_to,
        "is_expired": expired,
        "policy_undefined_companions": missing_companions,
    }


def diff_policy_pack_dmn_xml(old_xml: str | None, new_xml: str | None) -> dict[str, Any]:
    """Compute a deterministic decision/clause diff between two Policy Pack DMN models."""
    def _extract_decisions(xml_str: str | None) -> dict[str, str]:
        if not xml_str:
            return {}
        root = SafeET.fromstring(xml_str.encode("utf-8"))
        out: dict[str, str] = {}
        for el in root.findall(f"{{{DMN_NS}}}decision"):
            nm = el.attrib.get("name")
            if nm and nm != "policyOverlayResult":
                out[nm] = " ".join("".join(el.itertext()).split())
        return out

    old_map = _extract_decisions(old_xml)
    new_map = _extract_decisions(new_xml)

    added = sorted(k for k in new_map if k not in old_map)
    removed = sorted(k for k in old_map if k not in new_map)
    changed = sorted(k for k in new_map if k in old_map and new_map[k] != old_map[k])
    unchanged = sorted(k for k in new_map if k in old_map and new_map[k] == old_map[k])

    return {
        "added_decisions": added,
        "removed_decisions": removed,
        "changed_decisions": changed,
        "unchanged_decisions": unchanged,
        "has_changes": bool(added or removed or changed),
    }
