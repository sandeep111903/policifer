import re
import logging
from pathlib import Path
from pypdf import PdfReader

logger = logging.getLogger(__name__)

KEYWORDS = {
    "BALANCE_SHEET": {
        "nl": [r"\bbalans\s+per\b", r"\bbalans\b.*?\bactiva\b", r"\bactiva\b.*?\bpassiva\b", r"\bvlottende\s+activa\b"],
        "en": [r"\bbalance\s+sheet\b", r"\bstatement\s+of\s+financial\s+position\b", r"\bconsolidated\s+balance\s+sheet\b"],
    },
    "INCOME_STATEMENT": {
        "nl": [r"\bwinst-?\s*en\s*-?verliesrekening\b", r"\bresultatenrekening\b", r"\bstaat\s+van\s+baten\s+en\s+lasten\b", r"\bbedrijfsopbrengsten\b"],
        "en": [r"\bincome\s+statement\b", r"\bstatement\s+of\s+profit\s+or\s+loss\b", r"\bstatement\s+of\s+comprehensive\s+income\b", r"\bprofit\s+and\s+loss\b"],
    },
    "CASH_FLOW": {
        "nl": [r"\bkasstroomoverzicht\b", r"\bgeconsolideerd\s+kasstroomoverzicht\b"],
        "en": [r"\bcash\s+flow\s+statement\b", r"\bstatement\s+of\s+cash\s+flows\b"],
    },
    "AUDITOR_REPORT": {
        "nl": [r"\bcontroleverklaring\b", r"\bonafhankelijke\s+accountant\b"],
        "en": [r"\bindependent\s+auditor'?s\s+report\b", r"\breport\s+of\s+the\s+independent\s+auditor\b"],
    },
    "DIRECTORS_REPORT": {
        "nl": [r"\bbestuursverslag\b", r"\bverslag\s+van\s+het\s+bestuur\b", r"\bdirectieverslag\b"],
        "en": [r"\bdirectors'?\s+report\b", r"\bmanagement\s+report\b", r"\bstrategic\s+report\b"],
    },
    "NOTES": {
        "nl": [r"\btoelichting\s+op\s+de\s+jaarrekening\b", r"\btoelichting\s+op\s+de\s+balans\b", r"\bgrondslagen\s+voor\s+financile\b"],
        "en": [r"\bnotes\s+to\s+the\s+financial\s+statements\b", r"\bnotes\s+to\s+the\s+consolidated\b", r"\bsignificant\s+accounting\s+policies\b"],
    },
}

class StatementPageFinder:
    def __init__(self, use_lite_llm: bool = True):
        self.use_lite_llm = use_lite_llm

    def classify_with_lite_llm(self, page_no: int, text: str) -> dict:
        """
        Uses multilingual Lite LLM to classify page type with high semantic precision.
        """
        from src.fin.llm.gateway import LLMGateway
        gateway = LLMGateway()
        prompt = open("prompts/fin/classify-page-v1.0.txt", encoding="utf-8").read()
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Page {page_no} Excerpt:\n{text[:1200]}"},
        ]
        schema = {
            "type": "object",
            "required": ["page_type", "confidence"],
            "properties": {
                "page_type": {
                    "type": "string",
                    "enum": [
                        "BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW", "NOTES",
                        "AUDITOR_REPORT", "DIRECTORS_REPORT", "NARRATIVE", "OTHER"
                    ]
                },
                "confidence": {"type": "number"},
                "reason": {"type": "string"}
            }
        }
        try:
            parsed, _, _ = gateway.complete_structured("classify_page", messages, schema=schema)
            return parsed
        except Exception as e:
            logger.debug(f"Lite LLM page classifier skipped/fallback for page {page_no}: {e}")
            return {"page_type": "OTHER", "confidence": 0.5}

    def find_statement_pages(self, pdf_path: Path, language: str = "nl") -> dict[int, dict]:
        """
        Scans all pages/sheets in the document and categorizes primary statement pages.
        Supports PDF (.pdf), Excel (.xlsx/.xls), CSV (.csv), and text/email (.eml/.txt).
        Returns: {page_number: {"page_type": ..., "confidence": ..., "is_statement_page": bool}}
        """
        suffix = pdf_path.suffix.lower()
        lang_key = language.lower() if language.lower() in ("nl", "en") else "nl"

        if suffix in (".xlsx", ".xls"):
            results = {}
            try:
                import openpyxl
                wb = openpyxl.load_workbook(str(pdf_path), data_only=True, read_only=True)
                for idx, sheet_name in enumerate(wb.sheetnames):
                    pno = idx + 1
                    ws = wb[sheet_name]
                    lines = [sheet_name]
                    for r_i, row in enumerate(ws.iter_rows(values_only=True)):
                        if r_i >= 50:
                            break
                        row_txt = " ".join(str(c) for c in row if c is not None).strip()
                        if row_txt:
                            lines.append(row_txt)
                    text = "\n".join(lines).lower()
                    ptype = "INCOME_STATEMENT"
                    if any(k in text for k in ("balance sheet", "balans", "total assets", "totaal activa", "equity", "eigen vermogen")):
                        ptype = "BALANCE_SHEET"
                    elif any(k in text for k in ("debtor", "debiteur", "ageing", "aging", "lender", "facility", "repayment")):
                        ptype = "NOTES"
                    results[pno] = {
                        "page_no": pno,
                        "page_type": ptype,
                        "confidence": 0.95,
                        "numeric_ratio": 0.35,
                        "is_statement_page": True,
                    }
                wb.close()
            except Exception as e:
                logger.warning(f"Failed to scan XLSX sheets for {pdf_path.name}: {e}")
                results[1] = {"page_no": 1, "page_type": "OTHER", "confidence": 0.5, "numeric_ratio": 0.0, "is_statement_page": False}
            return results

        if suffix == ".csv":
            return {
                1: {
                    "page_no": 1,
                    "page_type": "NOTES",
                    "confidence": 0.9,
                    "numeric_ratio": 0.4,
                    "is_statement_page": True,
                }
            }

        if suffix in (".eml", ".msg", ".txt"):
            return {
                1: {
                    "page_no": 1,
                    "page_type": "NARRATIVE",
                    "confidence": 0.95,
                    "numeric_ratio": 0.05,
                    "is_statement_page": False,
                }
            }

        reader = PdfReader(str(pdf_path))
        results = {}

        for page_idx, page in enumerate(reader.pages):
            page_no = page_idx + 1
            raw_text = page.extract_text() or ""
            text = raw_text.lower()

            matched_type = "OTHER"
            matched_score = 0.0

            # Count numbers vs letters
            digits = len(re.findall(r"\d", text))
            total_chars = max(len(text), 1)
            numeric_ratio = digits / total_chars

            # Fast screening
            for ptype, lang_dict in KEYWORDS.items():
                patterns = lang_dict.get(lang_key, [])
                for pattern in patterns:
                    if re.search(pattern, text):
                        score = 0.85 + (0.1 if numeric_ratio > 0.08 else 0.0)
                        if score > matched_score:
                            matched_score = score
                            matched_type = ptype

            # Confirm candidate statement pages or high-density table pages with Lite LLM
            if self.use_lite_llm and ((matched_type != "OTHER" and numeric_ratio > 0.05) or numeric_ratio > 0.25):
                llm_res = self.classify_with_lite_llm(page_no, raw_text)
                if llm_res.get("page_type") and llm_res.get("page_type") != "OTHER":
                    matched_type = llm_res["page_type"]
                    matched_score = float(llm_res.get("confidence", 0.95))

            is_statement = matched_type in ("BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW", "NOTES")

            results[page_no] = {
                "page_no": page_no,
                "page_type": matched_type,
                "confidence": round(matched_score if matched_score > 0 else 0.5, 2),
                "numeric_ratio": round(numeric_ratio, 3),
                "is_statement_page": is_statement,
            }

        return results
