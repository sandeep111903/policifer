import logging
import yaml
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEPRECATED_FIELD_ALIASES = {
    "totalLiabilities": "totalEquityAndLiabilities",
}


def resolve_field_alias(field_id: str) -> tuple[str, bool]:
    """
    Resolves deprecated field aliases (e.g. totalLiabilities -> totalEquityAndLiabilities)
    and logs a warning when used.
    Returns (resolved_field_id, was_deprecated).
    """
    if field_id in DEPRECATED_FIELD_ALIASES:
        target = DEPRECATED_FIELD_ALIASES[field_id]
        logger.warning(
            f"Deprecated field ID '{field_id}' used; automatically mapped to '{target}'."
        )
        return target, True
    return field_id, False


class ValueAssembler:
    def __init__(
        self,
        canonical_fields_cfg: Optional[dict] = None,
        tenant_id: str = "default",
    ):
        if canonical_fields_cfg is None:
            try:
                from src.fin.mapping.registry import CanonicalFieldRegistry
                canonical_fields_cfg = CanonicalFieldRegistry().get_canonical_fields_cfg(
                    tenant_id=tenant_id
                )
            except Exception as e:
                logger.debug(f"ValueAssembler falling back to YAML canonical_fields: {e}")
                candidates = [
                    Path("config/fin/canonical_fields.yaml"),
                    Path("/root/config/fin/canonical_fields.yaml"),
                    Path(__file__).resolve().parent.parent.parent.parent
                    / "config"
                    / "fin"
                    / "canonical_fields.yaml",
                ]
                canonical_fields_cfg = {"fields": []}
                for cp in candidates:
                    if cp.exists():
                        with open(cp, "r", encoding="utf-8") as f:
                            canonical_fields_cfg = yaml.safe_load(f)
                        break
        self.fields_by_id = {f["id"]: f for f in canonical_fields_cfg.get("fields", [])}
        self.derived_by_id = {f["id"]: f for f in canonical_fields_cfg.get("derived_fields", [])}

    def assemble_value(
        self,
        raw_value: float,
        field_id: str,
        statement_type: str = "OTHER",
        scale: float = 1.0,
        orig_label: str = "",
    ) -> float:
        resolved_id, _ = resolve_field_alias(field_id)
        field_def = self.fields_by_id.get(resolved_id, {})
        sign_rule = field_def.get("sign", "positive")
        val = float(raw_value)

        if sign_rule == "expense" and val < 0:
            val = abs(val)
        elif sign_rule == "signed_expense" and val < 0:
            # For tax: expense = positive, tax benefit = negative.
            # In financial tables where expenses are printed in parentheses (negative),
            # convert to positive unless label explicitly indicates a benefit/credit.
            lbl_lower = (orig_label or "").lower()
            if not any(kw in lbl_lower for kw in ("benefit", "credit", "bate", "teruggaaf")):
                val = abs(val)

        return val * scale

    def assemble(self, mapping: dict, table: dict, period: str) -> dict[str, Any]:
        """
        Computes the canonical field value deterministically in code from table numbers.
        No numbers are ever produced by the LLM.
        """
        rows = [r for r in table["rows"] if r["id"] in mapping["rows"]]
        raw_val = sum(r.get("values", {}).get(period, 0.0) or 0.0 for r in rows)

        raw_field_id = mapping["field"]
        field_id, is_deprecated = resolve_field_alias(raw_field_id)
        field_def = self.fields_by_id.get(field_id, {})
        sign_rule = field_def.get("sign", "positive")

        source_labels = [r.get("label_orig", "") for r in rows]
        combined_label = "; ".join(source_labels)

        # Normalize signs: expenses are always stored as positive numbers
        if sign_rule == "expense" and raw_val < 0:
            raw_val = abs(raw_val)
        elif sign_rule == "signed_expense" and raw_val < 0:
            if not any(kw in combined_label.lower() for kw in ("benefit", "credit", "bate", "teruggaaf")):
                raw_val = abs(raw_val)

        scale = float(table.get("scale", 1.0) or 1.0)
        final_value = raw_val * scale

        bboxes = [r["bbox"] for r in rows if r.get("bbox")]

        result = {
            "field": field_id,
            "period": period,
            "value": final_value,
            "unit": field_def.get("unit", "EUR"),
            "scale": scale,
            "currency": table.get("currency", "EUR"),
            "source_document_id": table.get("documentId"),
            "source_page": table.get("page"),
            "source_table_ref": table.get("tableId"),
            "source_rows": mapping["rows"],
            "source_label": combined_label,
            "bboxes": bboxes,
            "method": mapping.get("method", "SYNONYM"),
            "confidence": float(mapping.get("confidence", 1.0)),
            "route": mapping.get("route", "AUTO"),
        }
        if is_deprecated:
            result["deprecated_alias_used"] = raw_field_id
        return result
