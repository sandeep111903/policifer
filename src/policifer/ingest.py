from pathlib import Path

# from pydantic import BaseModel, Field
# from chromadb import PersistentClient
# from tqdm import tqdm
# from litellm import completion
# from multiprocessing import Pool
# from tenacity import retry, wait_exponential
from docling.document_converter import DocumentConverter

# from openai import OpenAI
from dotenv import load_dotenv

load_dotenv(override=True)

MODEL = "openai/gpt-4.1-nano"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DB_NAME = PROJECT_ROOT / "policifer_db"
POLICY_BASEPATH = PROJECT_ROOT / "policies"
print(POLICY_BASEPATH)

source = POLICY_BASEPATH / "TEST-CRP-001_Credit-Risk-Policy.pdf"
print(source)
output_markdown_path = POLICY_BASEPATH / "TEST-CRP-001_Credit-Risk-Policy.md"

markdown = ""

try:
    converter = DocumentConverter()
    result = converter.convert(source)
    markdown = result.document.export_to_markdown()
except Exception as exc:
    print(f"Docling conversion failed: {exc}\nThere is no going back. Fuck around more")
    # pdf_document = PdfDocument(source)
    # markdown_parts = []
    # for page_index in range(len(pdf_document)):
    #     textpage = pdf_document[page_index].get_textpage()
    #     text = textpage.get_text_range().strip()
    #     markdown_parts.append(f"## Page {page_index + 1}\n{text}")
    # markdown = "\n\n".join(markdown_parts)
else:

    if len(markdown) > 0:
        output_markdown_path.write_text(markdown, encoding="utf-8")
        print(f"Markdown written to: {output_markdown_path}")
    else:
        print("No markdown content generated.")

