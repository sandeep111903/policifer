import logging
from pathlib import Path
import yaml

logger = logging.getLogger(__name__)

class SynonymMatcher:
    def __init__(
        self,
        country: str = "nl",
        gaap: str = "dutchgaap",
        use_lite_llm: bool = True,
        tenant_id: str = "default",
        document_category: str | None = None,
        use_db_registry: bool = True,
    ):
        self.country = country.lower()
        self.gaap = gaap.lower()
        self.use_lite_llm = use_lite_llm
        self.tenant_id = tenant_id
        self.document_category = document_category
        self.use_db_registry = use_db_registry
        self.definitions_map: dict[str, str] = {}
        self.synonyms_map = self._load_synonyms()

    def _load_synonyms(self) -> dict[str, list[str]]:
        if self.use_db_registry:
            try:
                from src.fin.mapping.registry import CanonicalFieldRegistry
                syns, defs = CanonicalFieldRegistry().get_synonyms_and_definitions(
                    country=self.country,
                    tenant_id=self.tenant_id,
                    document_category=self.document_category,
                )
                if syns:
                    self.definitions_map = defs
                    return syns
            except Exception as e:
                logger.debug(f"CanonicalFieldRegistry synonym load fallback to YAML: {e}")

        pack_name = f"{self.country}_{self.gaap}.yaml"
        pack_path = Path(f"config/fin/synonyms/{pack_name}")
        if not pack_path.exists():
            pack_path = Path("config/fin/synonyms/en_ifrs.yaml")

        with open(pack_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
            return data.get("synonyms", {})

    def match_row(self, norm_label: str) -> tuple[str | None, float]:
        """
        Performs deterministic exact match of normalized label against synonym pack.
        Returns: (field_id, confidence) or (None, 0.0)
        """
        clean = norm_label.strip().lower()
        for field_id, synonym_list in self.synonyms_map.items():
            for syn in synonym_list:
                if clean == syn.strip().lower():
                    return field_id, 1.0
        return None, 0.0

    def match_row_with_slm(self, norm_label: str, candidate_fields: list[str] = None) -> tuple[str | None, float]:
        """
        Uses multilingual Lite LLM to semantically match non-exact labels against candidate canonical fields.
        """
        from src.fin.llm.gateway import LLMGateway
        gateway = LLMGateway()
        candidates = candidate_fields or list(self.synonyms_map.keys())
        candidate_lines = [
            f"- {fid}: {self.definitions_map[fid]}" if self.definitions_map.get(fid) else f"- {fid}"
            for fid in candidates
        ]

        prompt = open("prompts/fin/semantic-match-v1.0.txt", encoding="utf-8").read()
        messages = [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": (
                    f"Label to match: '{norm_label}'\n"
                    f"Candidate canonical fields:\n" + "\n".join(candidate_lines)
                ),
            },
        ]
        schema = {
            "type": "object",
            "required": ["matched", "field_id", "confidence"],
            "properties": {
                "matched": {"type": "boolean"},
                "field_id": {"type": "string", "enum": candidates},
                "confidence": {"type": "number"},
                "reason": {"type": "string"}
            }
        }
        try:
            parsed, _, _ = gateway.complete_structured("semantic_match", messages, schema=schema)
            if parsed.get("matched") and parsed.get("field_id"):
                return parsed["field_id"], float(parsed.get("confidence", 0.90))
        except Exception as e:
            logger.debug(f"Lite LLM semantic match skipped: {e}")
        return None, 0.0

    def match_table_rows(self, rows: list[dict], candidate_fields: list[str] = None) -> tuple[list[dict], list[dict]]:
        """
        Splits table rows into locked synonym matches and unmatched rows.
        Combines exact O(1) dictionary matching with Lite LLM semantic matching.
        """
        locked = []
        unmatched = []

        for r in rows:
            if r.get("is_subtotal"):
                unmatched.append(r)
                continue

            # 1. Exact dictionary match first
            field_id, conf = self.match_row(r["norm_label"])
            method = "SYNONYM"

            # 2. If not found and Lite LLM is enabled, attempt SLM semantic match
            if not field_id and self.use_lite_llm:
                field_id, conf = self.match_row_with_slm(r["norm_label"], candidate_fields)
                method = "SLM_SYNONYM"

            if field_id:
                locked.append({
                    "field": field_id,
                    "rows": [r["id"]],
                    "confidence": conf,
                    "reason": f"Matched '{r['norm_label']}' via {method}",
                    "method": method,
                })
            else:
                unmatched.append(r)

        return locked, unmatched
