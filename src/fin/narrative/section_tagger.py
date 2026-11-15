import logging
from pathlib import Path
import yaml
from src.fin.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

class SectionTagger:
    def __init__(self, language: str = "nl"):
        self.language = language.lower() if language.lower() in ("nl", "en") else "nl"
        self.synonyms = self._load_synonyms()
        self.llm_gateway = LLMGateway()

    def _load_synonyms(self) -> dict[str, list[str]]:
        path = Path(f"config/fin/section_synonyms/{self.language}.yaml")
        if not path.exists():
            path = Path("config/fin/section_synonyms/nl.yaml")
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
            return data.get("sections", {})

    def tag_heading(self, heading_text: str) -> str:
        """
        Tags a heading using synonym dictionary first, falling back to LLM gateway.
        """
        clean = heading_text.strip().lower()
        for section_type, keywords in self.synonyms.items():
            for kw in keywords:
                if kw in clean:
                    return section_type

        # LLM fallback
        try:
            prompt = open("prompts/fin/section-tag-v1.0.txt", encoding="utf-8").read()
            messages = [
                {"role": "system", "content": prompt},
                {"role": "user", "content": f"Heading: {heading_text}"},
            ]
            schema = {
                "type": "object",
                "required": ["section_type", "confidence"],
                "properties": {
                    "section_type": {
                        "type": "string",
                        "enum": [
                            "DIRECTORS_REPORT", "OUTLOOK", "ACCOUNTING_POLICIES", "NOTE",
                            "SUBSEQUENT_EVENTS", "GOING_CONCERN", "AUDITOR_REPORT", "OFF_BALANCE", "OTHER"
                        ]
                    },
                    "confidence": {"type": "number"},
                    "reason": {"type": "string"}
                }
            }
            parsed, _, _ = self.llm_gateway.complete_structured("tag_section", messages, schema=schema)
            return parsed.get("section_type", "OTHER")
        except Exception as e:
            logger.warning(f"LLM section tagger fallback failed: {e}")
            return "OTHER"
