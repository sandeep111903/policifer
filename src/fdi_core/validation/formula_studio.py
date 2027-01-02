"""Formula Studio 4-Layer Consistency Gate & OMG DMN 1.5 Compiler (G-10).

Enforces deterministic formula governance before any Admin custom field or ratio enters DMN DRAFT:
  Layer 1: Safe Python/FEEL AST parser + multi-hop DAG circular-dependency detector (`422 FORMULA_CYCLE_DETECTED`).
  Layer 2: Algebraic unit/dimension compatibility checker (`422 FORMULA_UNIT_MISMATCH`) backed by
           `PLATFORM_CANONICAL_FIELDS` (`EUR`, `FTE`, `RATIO`, `DAYS`, `SCALAR`).
  Layer 3: Locked-check boundary guard (never permits editing/overriding `C-01..C-14`).
  Layer 4: Deterministic OMG DMN 1.5 `<decision>` XML compilation & IFRS default revert helper
           (downstream Golden-Vector dry-run & CRO 4-eyes approval still required for activation).
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree as StdET

import defusedxml.ElementTree as SafeET

from src.fdi_core.adapters.kie_dmn_adapter import (
    DEFAULT_BASELINE_DMN_PATH,
    validate_dmn_xml_safe,
)
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.validation.canonical_seed import PLATFORM_CANONICAL_FIELDS

DMN_NS = "https://www.omg.org/spec/DMN/20230324/MODEL/"

LOCKED_CHECK_IDS: frozenset[str] = frozenset({f"C-{i:02d}" for i in range(1, 15)})

# Immutable IFRS Default Formula Catalog (side-by-side reference for Formula Studio UI)
IMMUTABLE_IFRS_FORMULAS: tuple[dict[str, str], ...] = (
    {"id": "grossDebt", "category": "DERIVED", "unit": "EUR", "expression": "longTermDebt + currentPortionLongTermDebt + currentPortionLeaseLiabilities + shortTermBankDebt"},
    {"id": "netDebt", "category": "DERIVED", "unit": "EUR", "expression": "grossDebt - cash"},
    {"id": "debtService", "category": "DERIVED", "unit": "EUR", "expression": "interestExpense + currentPortionLongTermDebt + currentPortionLeaseLiabilities"},
    {"id": "operatingWorkingCapital", "category": "DERIVED", "unit": "EUR", "expression": "inventory + tradeReceivables - tradePayables"},
    {"id": "tangibleNetWorth", "category": "DERIVED", "unit": "EUR", "expression": "equity - intangibleFixedAssets"},
    {"id": "guaranteeCapital", "category": "DERIVED", "unit": "EUR", "expression": "equity + subordinatedDebt"},
    {"id": "GROSS_MARGIN_PCT", "category": "RATIO", "unit": "RATIO", "expression": "grossMargin / revenue"},
    {"id": "EBITDA_MARGIN", "category": "RATIO", "unit": "RATIO", "expression": "ebitda / revenue"},
    {"id": "NET_MARGIN", "category": "RATIO", "unit": "RATIO", "expression": "netResult / revenue"},
    {"id": "STAFF_COST_RATIO", "category": "RATIO", "unit": "RATIO", "expression": "staffCosts / revenue"},
    {"id": "CURRENT_RATIO", "category": "RATIO", "unit": "RATIO", "expression": "totalCurrentAssets / totalCurrentLiabilities"},
    {"id": "QUICK_RATIO", "category": "RATIO", "unit": "RATIO", "expression": "(totalCurrentAssets - inventory) / totalCurrentLiabilities"},
    {"id": "EQUITY_RATIO", "category": "RATIO", "unit": "RATIO", "expression": "equity / totalAssets"},
    {"id": "GUARANTEE_CAPITAL_RATIO", "category": "RATIO", "unit": "RATIO", "expression": "guaranteeCapital / totalAssets"},
    {"id": "TANGIBLE_SOLVENCY", "category": "RATIO", "unit": "RATIO", "expression": "tangibleNetWorth / (totalAssets - intangibleFixedAssets)"},
    {"id": "DEBT_TO_EQUITY", "category": "RATIO", "unit": "RATIO", "expression": "grossDebt / equity"},
    {"id": "DEBT_TO_EBITDA", "category": "RATIO", "unit": "RATIO", "expression": "grossDebt / ebitda"},
    {"id": "NET_DEBT_TO_EBITDA", "category": "RATIO", "unit": "RATIO", "expression": "netDebt / ebitda"},
    {"id": "DSCR", "category": "RATIO", "unit": "RATIO", "expression": "ebitda / debtService"},
    {"id": "INTEREST_COVER", "category": "RATIO", "unit": "RATIO", "expression": "ebit / interestExpense"},
    {"id": "FREE_CASH_FLOW", "category": "RATIO", "unit": "EUR", "expression": "netOperatingCashFlow - capitalExpenditure"},
)

_ALLOWED_SAFE_FUNCS: frozenset[str] = frozenset({"abs", "min", "max"})
_VALID_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,63}$")


def _build_base_unit_registry() -> dict[str, str]:
    units: dict[str, str] = {}
    for f in PLATFORM_CANONICAL_FIELDS:
        u = f.unit.upper()
        if u in {"EUR", "GBP", "USD", "CURRENCY"}:
            units[f.field_id] = "CURRENCY"
        elif u in {"FTE", "COUNT"}:
            units[f.field_id] = "FTE"
        elif u in {"DAYS", "YEARS", "MONTHS"}:
            units[f.field_id] = u
        elif u in {"RATIO", "PERCENT", "SCALE"}:
            units[f.field_id] = "RATIO"
        else:
            units[f.field_id] = "SCALAR"
    for item in IMMUTABLE_IFRS_FORMULAS:
        units.setdefault(item["id"], "CURRENCY" if item["unit"] == "EUR" else item["unit"])
    return units


BASE_FIELD_UNITS: dict[str, str] = _build_base_unit_registry()


@dataclass(frozen=True)
class FormulaValidationOutput:
    formula_id: str
    expression: str
    referenced_identifiers: tuple[str, ...]
    inferred_unit: str
    feel_expression: str
    valid: bool = True


def _parse_safe_ast(expression: str) -> tuple[ast.expr, list[str]]:
    """Layer 1: Parse arithmetic formula strictly via Python AST (blocks calls/imports/attrs)."""
    expr_str = (expression or "").strip()
    if not expr_str:
        raise FdiProblemError(
            status=422,
            error_code="INVALID_FORMULA_SYNTAX",
            title="Invalid Formula Expression",
            detail="Formula expression cannot be empty.",
        )
    try:
        tree = ast.parse(expr_str, mode="eval")
    except SyntaxError as exc:
        raise FdiProblemError(
            status=422,
            error_code="INVALID_FORMULA_SYNTAX",
            title="Invalid Formula Expression",
            detail=f"Formula syntax error: {exc.msg}.",
        ) from exc

    refs: list[str] = []

    def _visit(node: ast.AST) -> None:
        if isinstance(node, ast.Expression):
            _visit(node.body)
        elif isinstance(node, ast.BinOp):
            if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
                raise FdiProblemError(
                    status=422,
                    error_code="UNSUPPORTED_FORMULA_OPERATOR",
                    title="Unsupported Formula Operator",
                    detail=f"Operator {type(node.op).__name__} is not allowed in Formula Studio.",
                )
            _visit(node.left)
            _visit(node.right)
        elif isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.UAdd, ast.USub)):
                raise FdiProblemError(
                    status=422,
                    error_code="UNSUPPORTED_FORMULA_OPERATOR",
                    title="Unsupported Formula Operator",
                    detail=f"Unary operator {type(node.op).__name__} is not allowed.",
                )
            _visit(node.operand)
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_SAFE_FUNCS:
                raise FdiProblemError(
                    status=422,
                    error_code="UNSAFE_FORMULA_FUNCTION",
                    title="Unsafe Formula Function",
                    detail="Only pure arithmetic functions (abs, min, max) are allowed in Formula Studio.",
                )
            if node.keywords:
                raise FdiProblemError(
                    status=422,
                    error_code="INVALID_FORMULA_SYNTAX",
                    title="Invalid Formula Expression",
                    detail="Keyword arguments are not supported in Formula Studio functions.",
                )
            for arg in node.args:
                _visit(arg)
        elif isinstance(node, ast.Name):
            if node.id not in refs:
                refs.append(node.id)
        elif isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float)) or isinstance(node.value, bool):
                raise FdiProblemError(
                    status=422,
                    error_code="INVALID_FORMULA_LITERAL",
                    title="Invalid Formula Literal",
                    detail="Only numeric literals are allowed in Formula Studio expressions.",
                )
        else:
            raise FdiProblemError(
                status=422,
                error_code="UNSAFE_FORMULA_NODE",
                title="Unsafe Formula Construct",
                detail=f"Unsupported formula AST construct: {type(node).__name__}.",
            )

    _visit(tree)
    return tree.body, refs


def _combine_units_add_sub(left: str, right: str) -> str:
    if left == right:
        return left
    if "SCALAR" in (left, right):
        other = right if left == "SCALAR" else left
        if other in {"RATIO", "SCALAR"}:
            return other
    raise FdiProblemError(
        status=422,
        error_code="FORMULA_UNIT_MISMATCH",
        title="Formula Unit Mismatch",
        detail=f"Cannot add or subtract incompatible units: {left} and {right}.",
    )


def _combine_units_mul(left: str, right: str) -> str:
    if left in {"SCALAR", "RATIO"}:
        return right
    if right in {"SCALAR", "RATIO"}:
        return left
    if left == "CURRENCY_PER_FTE" and right == "FTE":
        return "CURRENCY"
    if left == "FTE" and right == "CURRENCY_PER_FTE":
        return "CURRENCY"
    raise FdiProblemError(
        status=422,
        error_code="FORMULA_UNIT_MISMATCH",
        title="Formula Unit Mismatch",
        detail=f"Cannot multiply incompatible dimensions: {left} * {right}.",
    )


def _combine_units_div(left: str, right: str) -> str:
    if right in {"SCALAR", "RATIO"}:
        return left
    if left == right:
        return "RATIO"
    if left == "CURRENCY" and right == "FTE":
        return "CURRENCY_PER_FTE"
    if left == "CURRENCY" and right == "DAYS":
        return "CURRENCY_PER_DAY"
    if left == "DAYS" and right == "RATIO":
        return "DAYS"
    raise FdiProblemError(
        status=422,
        error_code="FORMULA_UNIT_MISMATCH",
        title="Formula Unit Mismatch",
        detail=f"Cannot divide incompatible dimensions: {left} / {right}.",
    )


def _infer_unit(node: ast.AST, unit_map: dict[str, str]) -> str:
    """Layer 2: Algebraic unit/dimension inference & compatibility checker."""
    if isinstance(node, ast.Constant):
        return "SCALAR"
    if isinstance(node, ast.Name):
        if node.id not in unit_map:
            raise FdiProblemError(
                status=422,
                error_code="UNKNOWN_FORMULA_IDENTIFIER",
                title="Unknown Formula Identifier",
                detail=f"Identifier '{node.id}' is not a known canonical or custom field.",
            )
        return unit_map[node.id]
    if isinstance(node, ast.UnaryOp):
        return _infer_unit(node.operand, unit_map)
    if isinstance(node, ast.Call):
        arg_units = [_infer_unit(a, unit_map) for a in node.args]
        if not arg_units:
            return "SCALAR"
        first = arg_units[0]
        for u in arg_units[1:]:
            first = _combine_units_add_sub(first, u)
        return first
    if isinstance(node, ast.BinOp):
        lu = _infer_unit(node.left, unit_map)
        ru = _infer_unit(node.right, unit_map)
        if isinstance(node.op, (ast.Add, ast.Sub)):
            return _combine_units_add_sub(lu, ru)
        if isinstance(node.op, ast.Mult):
            return _combine_units_mul(lu, ru)
        if isinstance(node.op, ast.Div):
            return _combine_units_div(lu, ru)
    return "SCALAR"


def detect_formula_cycles(dependency_graph: dict[str, list[str]]) -> list[str] | None:
    """Layer 1: Multi-hop DAG cycle detector (DFS 3-color). Returns cycle path or None."""
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    stack: list[str] = []

    def _dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for dep in dependency_graph.get(node, []):
            if dep not in dependency_graph:
                continue
            st = state.get(dep, 0)
            if st == 1:
                idx = stack.index(dep)
                return [*stack[idx:], dep]
            if st == 0:
                cyc = _dfs(dep)
                if cyc is not None:
                    return cyc
        stack.pop()
        state[node] = 2
        return None

    for n in dependency_graph:
        if state.get(n, 0) == 0:
            cyc = _dfs(n)
            if cyc is not None:
                return cyc
    return None


def validate_formula_spec(
    *,
    formula_id: str,
    expression: str,
    existing_custom_formulas: dict[str, str] | None = None,
    custom_units: dict[str, str] | None = None,
) -> FormulaValidationOutput:
    """Run all 4 Formula Studio consistency checks (syntax, locked-checks, DAG cycles, unit dimensions)."""
    fid = (formula_id or "").strip()
    if fid.upper() in LOCKED_CHECK_IDS or fid.upper().startswith("C-"):
        raise FdiProblemError(
            status=403,
            error_code="LOCKED_ACCOUNTING_CHECK_IMMUTABLE",
            title="Locked Accounting Check",
            detail=f"Locked accounting check '{fid}' cannot be modified in Formula Studio.",
        )
    if not _VALID_ID_RE.match(fid):
        raise FdiProblemError(
            status=422,
            error_code="INVALID_FORMULA_ID",
            title="Invalid Formula Identifier",
            detail="Formula identifier must match ^[A-Za-z][A-Za-z0-9_]{1,63}$.",
        )

    expr_node, refs = _parse_safe_ast(expression)

    # Layer 1: Multi-hop DAG cycle check across all custom formulas + candidate
    dep_graph: dict[str, list[str]] = {}
    for cf_id, cf_expr in (existing_custom_formulas or {}).items():
        _, cf_refs = _parse_safe_ast(cf_expr)
        dep_graph[cf_id] = cf_refs
    dep_graph[fid] = refs
    cycle = detect_formula_cycles(dep_graph)
    if cycle is not None:
        raise FdiProblemError(
            status=422,
            error_code="FORMULA_CYCLE_DETECTED",
            title="Circular Formula Dependency",
            detail=f"Circular dependency detected: {' -> '.join(cycle)}.",
        )

    # Layer 2: Algebraic unit compatibility check
    unit_map = dict(BASE_FIELD_UNITS)
    for cf_id, u_val in (custom_units or {}).items():
        unit_map[cf_id] = u_val.upper()
    # Resolve any custom formulas in topological order if their unit wasn't pre-supplied
    for cf_id, cf_expr in (existing_custom_formulas or {}).items():
        if cf_id not in unit_map and cf_id != fid:
            c_node, _ = _parse_safe_ast(cf_expr)
            unit_map[cf_id] = _infer_unit(c_node, unit_map)

    inferred_unit = _infer_unit(expr_node, unit_map)

    # Compile safe null-guarded FEEL expression
    null_guards = " or ".join(f"{r} = null" for r in refs)
    feel_expr = (
        f"if {null_guards} then null else decimal(({expression.strip()}), 4)"
        if null_guards
        else f"decimal(({expression.strip()}), 4)"
    )

    return FormulaValidationOutput(
        formula_id=fid,
        expression=expression.strip(),
        referenced_identifiers=tuple(refs),
        inferred_unit=inferred_unit,
        feel_expression=feel_expr,
        valid=True,
    )


def compile_custom_formula_into_dmn_xml(
    base_dmn_xml: str,
    validated: FormulaValidationOutput,
) -> str:
    """Inject or update a validated custom formula `<decision>` inside a DMN 1.5 XML model."""
    validate_dmn_xml_safe(base_dmn_xml)
    StdET.register_namespace("", DMN_NS)
    StdET.register_namespace("feel", "https://www.omg.org/spec/DMN/20230324/FEEL/")
    root = SafeET.fromstring(base_dmn_xml.encode("utf-8"))

    # Remove existing decision with same name if updating
    for child in list(root):
        if child.tag == f"{{{DMN_NS}}}decision" and child.attrib.get("name") == validated.formula_id:
            root.remove(child)

    dec_el = StdET.Element(
        f"{{{DMN_NS}}}decision",
        {"id": f"_dec_custom_{validated.formula_id}", "name": validated.formula_id},
    )
    StdET.SubElement(dec_el, f"{{{DMN_NS}}}variable", {"name": validated.formula_id, "typeRef": "number"})

    # Add informationRequirements matching existing inputs/decisions by name
    existing_inputs = {
        el.attrib.get("name"): el.attrib.get("id")
        for el in root.findall(f"{{{DMN_NS}}}inputData")
        if el.attrib.get("name") and el.attrib.get("id")
    }
    existing_decisions = {
        el.attrib.get("name"): el.attrib.get("id")
        for el in root.findall(f"{{{DMN_NS}}}decision")
        if el.attrib.get("name") and el.attrib.get("id")
    }
    for idx, ref in enumerate(validated.referenced_identifiers, start=1):
        if ref in existing_inputs:
            ir = StdET.SubElement(dec_el, f"{{{DMN_NS}}}informationRequirement", {"id": f"_ir_cf_{validated.formula_id}_{idx}"})
            StdET.SubElement(ir, f"{{{DMN_NS}}}requiredInput", {"href": f"#{existing_inputs[ref]}"})
        elif ref in existing_decisions:
            ir = StdET.SubElement(dec_el, f"{{{DMN_NS}}}informationRequirement", {"id": f"_ir_cf_{validated.formula_id}_{idx}"})
            StdET.SubElement(ir, f"{{{DMN_NS}}}requiredDecision", {"href": f"#{existing_decisions[ref]}"})

    le = StdET.SubElement(dec_el, f"{{{DMN_NS}}}literalExpression", {"id": f"_le_custom_{validated.formula_id}"})
    txt = StdET.SubElement(le, f"{{{DMN_NS}}}text")
    txt.text = validated.feel_expression

    # Insert before neutralHealthResult so DAG stays clean
    insert_idx = len(list(root))
    for i, child in enumerate(list(root)):
        if child.tag == f"{{{DMN_NS}}}decision" and child.attrib.get("name") == "neutralHealthResult":
            insert_idx = i
            break
    root.insert(insert_idx, dec_el)

    xml_out = StdET.tostring(root, encoding="unicode", xml_declaration=True)
    validate_dmn_xml_safe(xml_out)
    return xml_out


def revert_decision_to_ifrs_default(current_dmn_xml: str, decision_name: str) -> str:
    """Revert a single customized decision back to the immutable platform IFRS baseline definition."""
    validate_dmn_xml_safe(current_dmn_xml)
    baseline_xml = DEFAULT_BASELINE_DMN_PATH.read_text(encoding="utf-8")
    StdET.register_namespace("", DMN_NS)
    StdET.register_namespace("feel", "https://www.omg.org/spec/DMN/20230324/FEEL/")

    base_root = SafeET.fromstring(baseline_xml.encode("utf-8"))
    cur_root = SafeET.fromstring(current_dmn_xml.encode("utf-8"))

    target_base = None
    for el in base_root.findall(f"{{{DMN_NS}}}decision"):
        if el.attrib.get("name") == decision_name:
            target_base = el
            break
    if target_base is None:
        raise FdiProblemError(
            status=404,
            error_code="IFRS_DEFAULT_NOT_FOUND",
            title="IFRS Default Formula Not Found",
            detail=f"Decision '{decision_name}' does not exist in the immutable IFRS baseline.",
        )

    replaced = False
    for idx, child in enumerate(list(cur_root)):
        if child.tag == f"{{{DMN_NS}}}decision" and child.attrib.get("name") == decision_name:
            cur_root.remove(child)
            cur_root.insert(idx, target_base)
            replaced = True
            break
    if not replaced:
        cur_root.append(target_base)

    xml_out = StdET.tostring(cur_root, encoding="unicode", xml_declaration=True)
    validate_dmn_xml_safe(xml_out)
    return xml_out


def build_formula_studio_catalog(current_dmn_xml: str) -> list[dict[str, Any]]:
    """Return immutable IFRS defaults alongside current tenant DMN expressions & customization flag."""
    cur_root = SafeET.fromstring(current_dmn_xml.encode("utf-8"))
    base_root = SafeET.fromstring(DEFAULT_BASELINE_DMN_PATH.read_text(encoding="utf-8").encode("utf-8"))

    def _dec_text_map(root: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        for el in root.findall(f"{{{DMN_NS}}}decision"):
            nm = el.attrib.get("name")
            if nm:
                out[nm] = " ".join("".join(el.itertext()).split())
        return out

    cur_map = _dec_text_map(cur_root)
    base_map = _dec_text_map(base_root)

    catalog: list[dict[str, Any]] = []
    known_names: set[str] = set()
    for item in IMMUTABLE_IFRS_FORMULAS:
        nm = item["id"]
        known_names.add(nm)
        base_txt = base_map.get(nm, item["expression"])
        cur_txt = cur_map.get(nm, base_txt)
        catalog.append({
            "formula_id": nm,
            "category": item["category"],
            "unit": item["unit"],
            "ifrs_default_expression": item["expression"],
            "is_customized": cur_txt != base_txt,
            "active_feel_snippet": cur_txt[:240],
        })

    # Include any tenant-added custom decisions not in IFRS baseline
    for nm, cur_txt in cur_map.items():
        if nm not in base_map and nm not in known_names:
            catalog.append({
                "formula_id": nm,
                "category": "TENANT_CUSTOM",
                "unit": "CUSTOM",
                "ifrs_default_expression": None,
                "is_customized": True,
                "active_feel_snippet": cur_txt[:240],
            })
    return catalog
