import logging
from src.fin.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

class BriefGenerator:
    def __init__(self):
        self.gateway = LLMGateway()
        self.prompt = open("prompts/fin/brief-v1.0.txt", encoding="utf-8").read()

    def generate_brief(self, section_type: str, section_text: str, page_start: int, page_end: int) -> dict:
        """
        Generates a concise section brief with cited key statements and risks.
        """
        messages = [
            {"role": "system", "content": self.prompt},
            {
                "role": "user",
                "content": f"Section: {section_type} (Pages {page_start}-{page_end})\n\nContent:\n{section_text[:4000]}"
            },
        ]
        schema = {
            "type": "object",
            "required": ["summary", "key_statements", "risks"],
            "properties": {
                "summary": {"type": "string"},
                "key_statements": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["statement", "page"],
                        "properties": {
                            "statement": {"type": "string"},
                            "page": {"type": "integer"}
                        }
                    }
                },
                "risks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["risk", "page"],
                        "properties": {
                            "risk": {"type": "string"},
                            "page": {"type": "integer"}
                        }
                    }
                }
            }
        }
        try:
            parsed, _, _ = self.gateway.complete_structured("section_brief", messages, schema=schema)
            return parsed
        except Exception as e:
            logger.error(f"Failed to generate brief for {section_type}: {e}")
            return {
                "summary": f"Section {section_type} summary unavailable.",
                "key_statements": [],
                "risks": [],
            }
