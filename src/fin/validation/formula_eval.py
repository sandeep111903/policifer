"""
formula_eval.py

Safe formula normalizer, validator, and AST evaluator for DERIVED canonical fields.
Combines Lite LLM natural-language/label normalization with a deterministic Python AST
parser and evaluator so Pega UI users get clear error messages on invalid formulas and
accurate period-by-period computation during case aggregation.
"""

import ast
import difflib
import logging
import re
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

ALLOWED_FUNCTIONS = {"coalesce", "abs", "min", "max", "round", "sum"}

_PRIOR_PREFIX = "__PRIOR__"
_DOT_TOKEN = "__DOT__"


def _preprocess_expression_text(
    raw_formula: str,
    valid_fields: Optional[dict[str, str]] = None,
) -> str:
    """
    Normalizes unicode hyphens/minus signs, common natural-language operator words,
    and exact human-readable field labels (case-insensitive) into canonical field_ids.
    """
    s = (raw_formula or "").strip()
    if not s:
        return ""

    # 1. Normalize unicode minus / en-dash / em-dash / multiplication / division symbols
    s = (
        s.replace("\u2212", "-")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u00d7", "*")
        .replace("\u00f7", "/")
    )

    # 2. Strip trailing inline comments like "(where subordinated_to_bank == true)"
    s = re.sub(r"\(\s*where\s+[^)]+\)", "", s, flags=re.IGNORECASE).strip()

    # 3. Replace multi-word natural language operators first (case-insensitive, word-bounded)
    nl_op_patterns = [
        (r"\bdivided\s+by\b", " / "),
        (r"\bmultiplied\s+by\b", " * "),
        (r"\bsubtracted\s+from\b", " - "),
        (r"\bminus\b", " - "),
        (r"\bless\b", " - "),
        (r"\bplus\b", " + "),
        (r"\btimes\b", " * "),
    ]
    for pat, repl in nl_op_patterns:
        s = re.sub(pat, repl, s, flags=re.IGNORECASE)

    # 4. Map known labels or case-insensitive field_ids to exact canonical field_ids
    if valid_fields:
        # Sort labels longest first so "Other Operating Expenses" matches before "Operating Expenses"
        label_pairs: list[tuple[str, str]] = []
        for fid, label in valid_fields.items():
            if label and len(label.strip()) > 1:
                label_pairs.append((label.strip(), fid))
            label_pairs.append((fid, fid))
        label_pairs.sort(key=lambda item: len(item[0]), reverse=True)

        for lbl, fid in label_pairs:
            # Match whole label words when not already inside another identifier
            escaped = re.escape(lbl)
            pattern = rf"(?<![A-Za-z0-9_.]){escaped}(?![A-Za-z0-9_.])"
            s = re.sub(pattern, fid, s, flags=re.IGNORECASE)

    # Collapse extra spaces
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _encode_special_tokens(expr: str) -> str:
    """
    Rewrites:
      - fieldId.subField -> fieldId__DOT__subField
      - fieldId(t-1)     -> __PRIOR__fieldId
      - fieldId(t)       -> fieldId
    so Python's ast.parse treats them as simple ast.Name identifiers.
    """
    # Dotted field IDs like netDebt.reported_value
    encoded = re.sub(
        r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b",
        rf"\1{_DOT_TOKEN}\2",
        expr,
    )
    # Prior period: fieldId(t-1) or fieldId( t - 1 )
    encoded = re.sub(
        r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*t\s*-\s*1\s*\)",
        rf"{_PRIOR_PREFIX}\1",
        encoded,
    )
    # Current period: fieldId(t)
    encoded = re.sub(
        r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*t\s*\)",
        r"\1",
        encoded,
    )
    return encoded


def _decode_identifier(name: str) -> tuple[str, bool]:
    """
    Returns (canonical_field_id, is_prior_period).
    """
    is_prior = False
    clean = name
    if clean.startswith(_PRIOR_PREFIX):
        is_prior = True
        clean = clean[len(_PRIOR_PREFIX) :]
    clean = clean.replace(_DOT_TOKEN, ".")
    return clean, is_prior


def _check_parentheses_balance(expr: str) -> Optional[str]:
    depth = 0
    for ch in expr:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return f"Unbalanced parentheses: unexpected closing ')' in '{expr}'."
    if depth > 0:
        return f"Unbalanced parentheses: missing {depth} closing ')' in '{expr}'."
    return None


def _parse_and_inspect_ast(expr: str) -> tuple[Optional[ast.AST], list[str], Optional[str]]:
    """
    Parses an expression into a Python AST and verifies that only safe mathematical
    constructs are used.
    Returns (tree, referenced_identifiers, syntax_error_message).
    """
    paren_err = _check_parentheses_balance(expr)
    if paren_err:
        return None, [], paren_err

    # Check for trailing or consecutive binary operators that users commonly mistype
    stripped = expr.strip()
    if re.search(r"[+\-*/]\s*$", stripped):
        return (
            None,
            [],
            f"Invalid mathematical syntax: formula '{expr}' ends with an incomplete operator.",
        )
    if re.search(r"^\s*[*/]", stripped):
        return (
            None,
            [],
            f"Invalid mathematical syntax: formula '{expr}' starts with a binary operator.",
        )
    if re.search(r"[+\-*/]\s*[*/]", stripped) or re.search(r"[+\-]\s*[+\-]\s*[+\-]", stripped):
        return (
            None,
            [],
            f"Invalid mathematical syntax: consecutive operators found in '{expr}'.",
        )

    encoded = _encode_special_tokens(expr)
    try:
        tree = ast.parse(encoded, mode="eval")
    except SyntaxError as exc:
        return (
            None,
            [],
            f"Invalid mathematical syntax in '{expr}': {exc.msg}.",
        )

    referenced: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Expression):
            continue
        elif isinstance(node, ast.BinOp):
            if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
                return (
                    None,
                    [],
                    f"Unsupported operator '{type(node.op).__name__}' in '{expr}'. Only +, -, *, / are allowed.",
                )
        elif isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.UAdd, ast.USub)):
                return (
                    None,
                    [],
                    f"Unsupported unary operator in '{expr}'.",
                )
        elif isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float)):
                return (
                    None,
                    [],
                    f"Unsupported literal '{node.value}' in '{expr}'. Only numeric constants are allowed.",
                )
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_FUNCTIONS:
                fn_name = getattr(node.func, "id", str(node.func))
                return (
                    None,
                    [],
                    f"Unsupported function '{fn_name}()' in '{expr}'. Allowed functions: {', '.join(sorted(ALLOWED_FUNCTIONS))}.",
                )
        elif isinstance(node, ast.Name):
            if node.id in ALLOWED_FUNCTIONS:
                continue
            fid, _ = _decode_identifier(node.id)
            if fid not in referenced:
                referenced.append(fid)
        elif isinstance(node, (ast.Load, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.UAdd, ast.USub)):
            continue
        else:
            return (
                None,
                [],
                f"Unsupported syntax construct '{type(node).__name__}' in '{expr}'.",
            )

    if not referenced and not any(isinstance(n, ast.Constant) for n in ast.walk(tree)):
        return None, [], f"Formula '{expr}' does not contain any fields or numbers."

    return tree, referenced, None


def _llm_normalize_formula(
    raw_formula: str,
    valid_fields: dict[str, str],
) -> tuple[str, Optional[str]]:
    """
    Calls Lite LLM ('validate_formula' task) to convert natural-language formula text
    or human-readable labels into canonical field_ids and standard math operators.
    Returns (normalized_formula, llm_syntax_error).
    """
    root_dir = Path(__file__).resolve().parent.parent.parent.parent
    prompt_candidates = [
        Path("prompts/fin/validate-formula-v1.0.txt"),
        Path("/root/prompts/fin/validate-formula-v1.0.txt"),
        root_dir / "prompts" / "fin" / "validate-formula-v1.0.txt",
    ]
    system_prompt = (
        "You are a financial formula normalizer. Convert the user's formula into a mathematical "
        "expression using exact canonical field_ids and +, -, *, /, (, ). "
        "Return JSON with keys: normalized_formula, is_valid_syntax, syntax_error."
    )
    for pc in prompt_candidates:
        if pc.exists():
            system_prompt = pc.read_text(encoding="utf-8")
            break

    fields_summary = "\n".join(
        f"- {fid}: {lbl}" for fid, lbl in sorted(valid_fields.items())
    )
    user_msg = (
        f"Allowed Canonical Fields:\n{fields_summary}\n\n"
        f"User Formula Input: {raw_formula}"
    )
    schema = {
        "type": "object",
        "required": ["normalized_formula", "is_valid_syntax", "syntax_error"],
        "properties": {
            "normalized_formula": {"type": "string"},
            "is_valid_syntax": {"type": "boolean"},
            "syntax_error": {"type": ["string", "null"]},
        },
    }

    try:
        from src.fin.llm.gateway import LLMGateway
        gateway = LLMGateway()
        parsed, _, _ = gateway.complete_structured(
            "validate_formula",
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_msg},
            ],
            schema=schema,
            max_retries=1,
        )
        norm = str(parsed.get("normalized_formula") or raw_formula).strip()
        is_ok = bool(parsed.get("is_valid_syntax", True))
        err = parsed.get("syntax_error")
        return norm, (str(err) if not is_ok and err else None)
    except Exception as exc:
        logger.warning(f"Lite LLM formula normalization fallback for '{raw_formula}': {exc}")
        return raw_formula, None


def validate_and_normalize_formula(
    formula: str,
    valid_fields: dict[str, str],
    target_field_id: Optional[str] = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """
    Validates and normalizes a user-provided formula against valid_fields (field_id -> label).
    Returns a detailed dictionary:
      {
        "is_valid": bool,
        "field_type": "DERIVED" | "EXTRACTED",
        "original_formula": str,
        "normalized_formula": Optional[str],
        "referenced_fields": list[str],
        "unknown_fields": list[str],
        "suggestions": dict[str, list[str]],
        "error_type": Optional[str],
        "message": str,
      }
    """
    orig = (formula or "").strip()
    if not orig:
        return {
            "is_valid": False,
            "field_type": "EXTRACTED",
            "original_formula": orig,
            "normalized_formula": None,
            "referenced_fields": [],
            "unknown_fields": [],
            "suggestions": {},
            "error_type": "EMPTY_FORMULA",
            "message": "Formula is empty. When no formula is provided, field_type defaults to EXTRACTED.",
        }

    # Step 1: Deterministic preprocessing (unicode hyphens, 'minus'/'plus' words, exact labels)
    candidate = _preprocess_expression_text(orig, valid_fields=valid_fields)

    # Check structural syntax errors (unbalanced parentheses, trailing/consecutive operators) first
    # so broken math syntax is always reported to the user rather than silently rewritten
    paren_err = _check_parentheses_balance(candidate)
    if paren_err:
        return {
            "is_valid": False,
            "field_type": "DERIVED",
            "original_formula": orig,
            "normalized_formula": candidate,
            "referenced_fields": [],
            "unknown_fields": [],
            "suggestions": {},
            "error_type": "SYNTAX_ERROR",
            "message": paren_err,
        }

    tree, refs, syn_err = _parse_and_inspect_ast(candidate)
    unknown = [f for f in refs if f not in valid_fields]

    # Step 2: Only invoke Lite LLM if the input contained natural-language phrases that could not
    # be parsed as an AST (e.g. multi-word English descriptions), NOT when the user wrote a formula
    # with a misspelled single-token field_id or operator typo
    has_multiword_natural_language = bool(
        re.search(r"[A-Za-z_][A-Za-z0-9_]*\s+[A-Za-z_][A-Za-z0-9_]*", candidate)
    )
    if use_llm and syn_err is not None and has_multiword_natural_language:
        llm_norm, llm_err = _llm_normalize_formula(orig, valid_fields)
        if llm_err:
            syn_err = llm_err
        elif llm_norm:
            candidate_llm = _preprocess_expression_text(llm_norm, valid_fields=valid_fields)
            tree_llm, refs_llm, syn_err_llm = _parse_and_inspect_ast(candidate_llm)
            if syn_err_llm is None:
                candidate = candidate_llm
                tree = tree_llm
                refs = refs_llm
                syn_err = None
                unknown = [f for f in refs if f not in valid_fields]

    # Step 3: Report syntax error if expression is not valid arithmetic
    if syn_err is not None:
        return {
            "is_valid": False,
            "field_type": "DERIVED",
            "original_formula": orig,
            "normalized_formula": candidate,
            "referenced_fields": [],
            "unknown_fields": [],
            "suggestions": {},
            "error_type": "SYNTAX_ERROR",
            "message": syn_err,
        }

    # Step 4: Check circular self-reference
    if target_field_id and target_field_id in refs:
        return {
            "is_valid": False,
            "field_type": "DERIVED",
            "original_formula": orig,
            "normalized_formula": candidate,
            "referenced_fields": [f for f in refs if f in valid_fields],
            "unknown_fields": unknown,
            "suggestions": {},
            "error_type": "CIRCULAR_DEPENDENCY",
            "message": f"Circular dependency: formula for '{target_field_id}' cannot reference itself.",
        }

    # Step 5: Report unknown field IDs with fuzzy suggestions
    if unknown:
        all_valid_ids = list(valid_fields.keys())
        lower_to_id = {k.lower(): k for k in all_valid_ids}
        suggestions: dict[str, list[str]] = {}
        hint_parts: list[str] = []
        for u in unknown:
            matches_lower = difflib.get_close_matches(u.lower(), list(lower_to_id.keys()), n=3, cutoff=0.45)
            sug_ids = [lower_to_id[m] for m in matches_lower]
            if sug_ids:
                suggestions[u] = sug_ids
                hint_parts.append(f"'{u}' (did you mean {', '.join(repr(s) for s in sug_ids)}?)")
            else:
                suggestions[u] = []
                hint_parts.append(f"'{u}'")

        known_refs = [f for f in refs if f in valid_fields]
        return {
            "is_valid": False,
            "field_type": "DERIVED",
            "original_formula": orig,
            "normalized_formula": candidate,
            "referenced_fields": known_refs,
            "unknown_fields": unknown,
            "suggestions": suggestions,
            "error_type": "UNKNOWN_FIELD",
            "message": f"Unknown canonical field(s) in formula: {', '.join(hint_parts)}.",
        }

    return {
        "is_valid": True,
        "field_type": "DERIVED",
        "original_formula": orig,
        "normalized_formula": candidate,
        "referenced_fields": refs,
        "unknown_fields": [],
        "suggestions": {},
        "error_type": None,
        "message": (
            f"Valid formula referencing {len(refs)} canonical field(s): {', '.join(refs)}."
            if refs
            else "Valid constant formula."
        ),
    }


class _MissingOperandError(Exception):
    def __init__(self, missing_fields: list[str]):
        self.missing_fields = missing_fields
        super().__init__(f"Missing fields: {missing_fields}")


class _DivisionByZeroError(Exception):
    pass


def evaluate_formula(
    formula: str,
    current_values: dict[str, Any],
    prior_values: Optional[dict[str, Any]] = None,
) -> tuple[Optional[float], list[str]]:
    """
    Evaluates a canonical formula deterministically against current_values (period t)
    and prior_values (period t-1).
    Never defaults a missing required variable to 0 unless wrapped in coalesce(field, 0).
    Returns: (computed_float_or_None, missing_field_ids)
    """
    cleaned = _preprocess_expression_text(formula)
    if not cleaned:
        return None, ["empty_formula"]

    encoded = _encode_special_tokens(cleaned)
    try:
        tree = ast.parse(encoded, mode="eval")
    except SyntaxError:
        return None, ["syntax_error"]

    curr = current_values or {}
    prior = prior_values or {}
    missing_accum: list[str] = []

    def _eval_node(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval_node(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp):
            val = _eval_node(node.operand)
            if isinstance(node.op, ast.USub):
                return -val
            if isinstance(node.op, ast.UAdd):
                return +val
            raise ValueError("Unsupported unary op")
        if isinstance(node, ast.BinOp):
            # Evaluate both sides so we collect all missing fields if any are None
            left_val: Optional[float] = None
            right_val: Optional[float] = None
            left_missing: list[str] = []
            right_missing: list[str] = []
            try:
                left_val = _eval_node(node.left)
            except _MissingOperandError as e_left:
                left_missing = e_left.missing_fields
            try:
                right_val = _eval_node(node.right)
            except _MissingOperandError as e_right:
                right_missing = e_right.missing_fields

            if left_missing or right_missing:
                combined = list(dict.fromkeys(left_missing + right_missing))
                raise _MissingOperandError(combined)

            assert left_val is not None and right_val is not None
            if isinstance(node.op, ast.Add):
                return left_val + right_val
            if isinstance(node.op, ast.Sub):
                return left_val - right_val
            if isinstance(node.op, ast.Mult):
                return left_val * right_val
            if isinstance(node.op, ast.Div):
                if abs(right_val) < 1e-12:
                    raise _DivisionByZeroError()
                return left_val / right_val
            raise ValueError("Unsupported binary op")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            if fn == "coalesce":
                last_missing: list[str] = []
                for arg in node.args:
                    try:
                        return _eval_node(arg)
                    except _MissingOperandError as e_arg:
                        last_missing = e_arg.missing_fields
                        continue
                raise _MissingOperandError(last_missing)
            if fn == "sum":
                # e.g. sum(nonRecurringAdjustments)
                if len(node.args) == 1 and isinstance(node.args[0], ast.Name):
                    fid, is_p = _decode_identifier(node.args[0].id)
                    raw_list = (prior if is_p else curr).get(fid)
                    if isinstance(raw_list, list):
                        total = 0.0
                        for item in raw_list:
                            if isinstance(item, dict) and item.get("amount") is not None:
                                mult = -1.0 if item.get("sign") == "-" else 1.0
                                total += mult * float(item["amount"])
                            elif isinstance(item, (int, float)):
                                total += float(item)
                        return total
                    if isinstance(raw_list, (int, float)):
                        return float(raw_list)
                    return 0.0
                return sum(_eval_node(a) for a in node.args)
            eval_args = [_eval_node(a) for a in node.args]
            if fn == "abs":
                return abs(eval_args[0])
            if fn == "min":
                return min(eval_args)
            if fn == "max":
                return max(eval_args)
            if fn == "round":
                digits = int(eval_args[1]) if len(eval_args) > 1 else 0
                return round(eval_args[0], digits)
            raise ValueError(f"Unsupported function: {fn}")
        if isinstance(node, ast.Name):
            fid, is_prior = _decode_identifier(node.id)
            source = prior if is_prior else curr
            raw_v = source.get(fid)
            label_ref = f"{fid}(t-1)" if is_prior else fid
            if raw_v is None or isinstance(raw_v, bool) or not isinstance(raw_v, (int, float)):
                raise _MissingOperandError([label_ref])
            return float(raw_v)
        raise ValueError(f"Unsupported AST node: {type(node).__name__}")

    try:
        result = _eval_node(tree)
        return round(float(result), 6), []
    except _MissingOperandError as e_miss:
        for m in e_miss.missing_fields:
            if m not in missing_accum:
                missing_accum.append(m)
        return None, missing_accum
    except _DivisionByZeroError:
        return None, ["division_by_zero"]
    except Exception as exc:
        logger.debug(f"Formula evaluation failed for '{formula}': {exc}")
        return None, ["evaluation_error"]
