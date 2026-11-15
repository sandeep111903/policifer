def build_schema(field_ids: list[str], row_ids: list[str]) -> dict:
    """
    Builds strict JSON schema constraining LLM outputs to valid field enums and row ID enums.
    Guarantees that the LLM physically cannot output hallucinated row IDs or invalid fields.
    """
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["mappings", "notFound", "unmappedRows"],
        "properties": {
            "mappings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["field", "rows", "confidence", "reason"],
                    "properties": {
                        "field": {"type": "string", "enum": field_ids},
                        "rows": {
                            "type": "array",
                            "items": {"type": "string", "enum": row_ids},
                            "minItems": 1
                        },
                        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                        "reason": {"type": "string"}
                    }
                }
            },
            "notFound": {
                "type": "array",
                "items": {"type": "string", "enum": field_ids}
            },
            "unmappedRows": {
                "type": "array",
                "items": {"type": "string", "enum": row_ids}
            }
        }
    }
