from pathlib import Path
from pypdf import PdfReader

# Inspect Alfen
reader_alfen = PdfReader("data/fin/raw/alfen_trading_update_2025.pdf")
print(f"Alfen has {len(reader_alfen.pages)} pages")
for i, page in enumerate(reader_alfen.pages):
    txt = page.extract_text() or ""
    lines = [l.strip() for l in txt.split("\n") if l.strip()]
    first_few = " | ".join(lines[:4])
    print(f"Page {i+1}: ({len(txt)} chars) -> {first_few[:120]}")

print("\n--- Greenchoice Pages 108 - 114 ---")
reader_gc = PdfReader("data/fin/raw/greenchoice_2024.pdf")
for pno in range(108, 114):
    txt = reader_gc.pages[pno - 1].extract_text() or ""
    print(f"\n=== GC PAGE {pno} ===")
    print(txt[:800])
