from pathlib import Path
from src.fin.preprocess.detect import DocumentDetector
from src.fin.preprocess.page_finder import StatementPageFinder

detector = DocumentDetector()
finder = StatementPageFinder(use_lite_llm=False)  # fast screen first

files = [
    Path("data/fin/raw/greenchoice_2024.pdf"),
    Path("data/fin/raw/alfen_trading_update_2025.pdf")
]

for p in files:
    print(f"\n=================== Inspecting {p.name} ===================")
    if not p.exists():
        print("File does not exist!")
        continue
    meta = detector.analyze_pdf(p)
    print(f"Page Count: {meta['page_count']}, Language: {meta['language']}, Text Layer: {meta['has_text_layer']}")
    print(f"Sample: {meta['sample_text_preview'][:200]}...")
    
    pages = finder.find_statement_pages(p, language=meta['language'])
    matched = [pno for pno, d in pages.items() if d['page_type'] != 'OTHER']
    print(f"Candidate statement pages ({len(matched)}):")
    for pno in matched:
        print(f"  Page {pno}: {pages[pno]['page_type']} (conf={pages[pno]['confidence']}, num_ratio={pages[pno]['numeric_ratio']})")
