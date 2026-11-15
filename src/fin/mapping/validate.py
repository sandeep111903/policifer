import logging
from typing import Any

logger = logging.getLogger(__name__)

class MappingValidator:
    def __init__(self, canonical_fields_cfg: dict):
        self.fields_by_id = {f["id"]: f for f in canonical_fields_cfg.get("fields", [])}

    def validate_mappings(
        self,
        raw_mappings: list[dict],
        table_rows: list[dict],
        statement_type: str,
        locked_synonym_mappings: list[dict] = None,
    ) -> tuple[list[dict], list[dict], list[str]]:
        """
        Validates LLM mapping output according to strict accounting rules.
        Returns: (accepted_mappings, review_mappings, rejected_conflicts)
        """
        valid_row_ids = {r["id"] for r in table_rows}
        subtotal_row_ids = {r["id"] for r in table_rows if r.get("is_subtotal")}
        accepted = []
        review = []
        conflicts = []

        # Start with locked synonym matches
        locked_row_to_field = {}
        if locked_synonym_mappings:
            for m in locked_synonym_mappings:
                accepted.append(m)
                for r_id in m["rows"]:
                    locked_row_to_field[r_id] = m["field"]

        row_usage_count = {}
        row_to_mapping = {}

        # Track rows already used by locked synonyms
        for r_id, f_id in locked_row_to_field.items():
            row_usage_count[r_id] = 1

        for m in raw_mappings:
            field_id = m.get("field")
            rows = m.get("rows", [])
            conf = m.get("confidence", 0.0)
            reason = m.get("reason", "")

            field_def = self.fields_by_id.get(field_id)
            if not field_def:
                conflicts.append(f"Field '{field_id}' unknown.")
                continue

            # Rule 5: Check statement type
            expected_statement = field_def.get("statement")
            if expected_statement and expected_statement != statement_type:
                conflicts.append(f"Field '{field_id}' belongs to {expected_statement}, not {statement_type}.")
                continue

            # Rule 1: Check row IDs exist in table
            invalid_rows = [r for r in rows if r not in valid_row_ids]
            if invalid_rows:
                conflicts.append(f"Row IDs {invalid_rows} not found in table.")
                continue

            # Rule 7: Check locked synonym override
            overridden_locked = [r for r in rows if r in locked_row_to_field]
            if overridden_locked:
                conflicts.append(f"Attempted to override locked synonym for rows {overridden_locked}.")
                continue

            # Rule 4: Check multiRow constraint
            multi_row = field_def.get("multiRow", True)
            if not multi_row and len(rows) > 1:
                review.append({**m, "route": "REVIEW_REQUIRED", "review_reason": f"Field '{field_id}' has multiRow=false but mapped {len(rows)} rows."})
                continue

            # Rule 3: Check subtotal combined with non-subtotals
            has_subtotal = any(r in subtotal_row_ids for r in rows)
            has_non_subtotal = any(r not in subtotal_row_ids for r in rows)
            if has_subtotal and has_non_subtotal:
                review.append({**m, "route": "REVIEW_REQUIRED", "review_reason": "Combined subtotal with child rows."})
                continue

            # Track duplicate row usage (Rule 2)
            has_collision = False
            for r_id in rows:
                row_usage_count[r_id] = row_usage_count.get(r_id, 0) + 1
                if row_usage_count[r_id] > 1:
                    has_collision = True

            if has_collision:
                review.append({**m, "route": "REVIEW_REQUIRED", "review_reason": "Row used in multiple fields."})
            else:
                accepted.append({**m, "route": "AUTO", "method": "LLM"})

        return accepted, review, conflicts
