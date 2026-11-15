import gc
import os
from pathlib import Path

import torch
from docling.datamodel.accelerator_options import (
    AcceleratorDevice,
    AcceleratorOptions,
)
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import (
    PdfPipelineOptions,
    RapidOcrOptions,
    TableFormerMode,
)
from docling.document_converter import DocumentConverter, PdfFormatOption
from huggingface_hub import login
from pypdf import PdfReader

# ── Environment flag ─────────────────────────────────────────────
# Set USE_COLAB=true in your environment (or .env) when running in
# Google Colab.  Defaults to local mode.
USE_COLAB = os.getenv("USE_COLAB", "false").lower() == "true"

if USE_COLAB:
    from google.colab import drive, userdata  # type: ignore[import-not-found]

print("CUDA available:", torch.cuda.is_available())
print("GPU:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU")
BATCH_SIZE = 5
VERSION = 1.63

# ── Paths ────────────────────────────────────────────────────────
if USE_COLAB:
    drive.mount("/content/drive")
    base_dir = Path("/content/drive/MyDrive/Policy")
    hf_token = userdata.get("HF_TOKEN")
else:
    PROJECT_ROOT = Path(__file__).resolve().parents[2]
    base_dir = PROJECT_ROOT / "policies"
    hf_token = os.getenv("HF_TOKEN")

if hf_token:
    login(hf_token, add_to_git_credential=True)
else:
    print("Warning: HF_TOKEN not set — skipping HuggingFace login.")

policy = base_dir / "Policy_v1.63.pdf"
output_path = base_dir / f"{VERSION}"
output_markdown_path = base_dir / "Policy_Markdown.md"

def get_page_count(file_path: Path) -> int:
    reader = PdfReader(file_path, strict=False)
    return len(reader.pages)

def page_batches(total_pages: int, batch_size: int = 5):
    for start in range(1, total_pages + 1, batch_size):
        end = min(start + batch_size - 1, total_pages)
        yield (start, end)

opts = PdfPipelineOptions()
opts.accelerator_options = AcceleratorOptions(
    device=AcceleratorDevice.CUDA,
    num_threads=6,
)
opts.do_ocr = True
opts.ocr_options = RapidOcrOptions() #low memory ocr
opts.do_table_structure = True
opts.table_structure_options.mode = TableFormerMode.ACCURATE  # for merged cells
opts.table_structure_options.do_cell_matching = True
opts.images_scale = 2.0# 1× DPI = readable
# opts.generate_page_images=True           # full-page bitmaps
opts.generate_picture_images = True       # individual figures/charts
# opts.do_picture_classification = True       # (figure vs chart vs logo)
# opts.do_picture_description = True
# opts.picture_description_options = granite_picture_description
# opts.picture_description_options.prompt = IMAGE_DESCRIPTION_PROMPT
opts.do_formula_enrichment = True

def parse_in_batches(document_path: Path, output_folder: Path, batch_size: int = BATCH_SIZE):
    try:
        total_pages = get_page_count(document_path)
        print(f"File found: total pages are {total_pages}")
        converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}
        )
        
        output_folder.mkdir(parents=True, exist_ok=True)
        
        for start, end in page_batches(total_pages, batch_size):
            print (f"Parsing pages {start} - {end} now")
            doc = converter.convert(document_path, page_range=(start,end)).document
            output_file_path = output_folder / f"policy_v{VERSION}pages_{start}_{end}.json"
            result = doc.save_as_json(output_file_path)
            del result
            gc.collect()
            torch.cuda.empty_cache()
            print(f"JSON written to: {output_file_path}")
    except Exception as exc:
        print(f"Docling conversion failed: {exc}\nThere is no going back. Fuck around more")

def main():
    len_policy_document = get_page_count(policy)
    print(f"Total pages in policy document: {len_policy_document}")
    parse_in_batches(policy, output_path, BATCH_SIZE)

if __name__ == "__main__":
    main()