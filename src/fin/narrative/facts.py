import logging
from src.fin.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

class FactExtractor:
    def __init__(self):
        self.gateway = LLMGateway()
        self.prompt = open("prompts/fin/facts-v1.0.txt", encoding="utf-8").read()

    def extract_qualitative_facts(self, audit_and_directors_text: str) -> dict:
        """
        Extracts structured qualitative facts (going concern, audit opinion, outlook, etc.)
        with verbatim quotes and page references.
        """
        messages = [
            {"role": "system", "content": self.prompt},
            {
                "role": "user",
                "content": f"Financial Report Excerpt:\n\n{audit_and_directors_text[:6000]}"
            },
        ]
        schema = {
            "type": "object",
            "required": ["goingConcern", "auditOpinion", "outlook", "subsequentEvents", "majorCustomerDependency"],
            "properties": {
                "goingConcern": {
                    "type": "object",
                    "required": ["flag"],
                    "properties": {
                        "flag": {"type": "boolean"},
                        "quote": {"type": "string"},
                        "page": {"type": "integer"}
                    }
                },
                "auditOpinion": {
                    "type": "object",
                    "required": ["opinion"],
                    "properties": {
                        "opinion": {"type": "string"},
                        "quote": {"type": "string"},
                        "page": {"type": "integer"}
                    }
                },
                "outlook": {
                    "type": "object",
                    "properties": {
                        "summary": {"type": "string"},
                        "quote": {"type": "string"},
                        "page": {"type": "integer"}
                    }
                },
                "subsequentEvents": {
                    "type": "object",
                    "properties": {
                        "summary": {"type": "string"},
                        "quote": {"type": "string"},
                        "page": {"type": "integer"}
                    }
                },
                "majorCustomerDependency": {
                    "type": "object",
                    "required": ["dependency_found"],
                    "properties": {
                        "dependency_found": {"type": "boolean"},
                        "quote": {"type": "string"},
                        "page": {"type": "integer"}
                    }
                }
            }
        }
        try:
            parsed, _, _ = self.gateway.complete_structured("extract_facts", messages, schema=schema)
            return parsed
        except Exception as e:
            logger.error(f"Failed to extract qualitative facts: {e}")
            return {}
