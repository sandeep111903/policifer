import re
from pathlib import Path
from pypdf import PdfReader
from src.fin.extraction.scale_period import ScalePeriodExtractor, normalize_period, parse_numeric_cell
from src.fin.mapping.preprocess import LabelPreprocessor
from src.fin.mapping.prematch import SynonymMatcher

extractor = ScalePeriodExtractor()
prep = LabelPreprocessor()
matcher = SynonymMatcher("nl", "dutchgaap")

def parse_page_table(page_text: str, default_period: str = "2024"):
    lines = [l.strip() for l in page_text.split("\n") if l.strip()]
    
    # 1. Detect periods in header
    periods = []
    header_line_idx = -1
    for idx, l in enumerate(lines[:10]):
        # Look for years / dates like 31-12-2024, 2024, 2025
        matches = re.findall(r"\b(?:31-12-)?(202\d)\b", l)
        if len(matches) >= 2:
            periods = [normalize_period(m) for m in matches]
            header_line_idx = idx
            break
        elif len(matches) == 1 and not periods:
            periods = [normalize_period(matches[0])]
            header_line_idx = idx

    print(f"Detected periods: {periods}")
    
    # 2. Parse data rows
    rows = []
    # Pattern to match 1, 2, or more numbers at end of line:
    # e.g. "Immateriële vaste activa 1 76.001.711 64.091.724"
    # or "Obligatieleningen 15 - 135.000"
    num_token = r"(?:-?\d[\d\.,]*|-|\(\d[\d\.,]*\))"
    row_pattern = re.compile(rf"^(.*?)\s+({num_token})\s+({num_token})\s*$")
    
    for l in lines[header_line_idx+1:]:
        m = row_pattern.match(l)
        if m:
            label_raw, val1_str, val2_str = m.groups()
            v1 = parse_numeric_cell(val1_str)
            v2 = parse_numeric_cell(val2_str)
            
            # Clean label
            norm_label, orig_label, notes = prep.clean_label(label_raw)
            # Match field
            field_id, conf = matcher.match_row(norm_label)
            
            rows.append({
                "raw": l,
                "label": norm_label,
                "orig_label": orig_label,
                "notes": notes,
                "field_id": field_id,
                "v1": v1,
                "v2": v2
            })
    return periods, rows

reader = PdfReader("data/fin/raw/greenchoice_2024.pdf")
print("=== GC PAGE 109 (Activa) ===")
p109_periods, p109_rows = parse_page_table(reader.pages[108].extract_text())
for r in p109_rows:
    print(f"[{r['field_id'] or '---':<22}] {r['label']:<40} -> {r['v1']} | {r['v2']}")

print("\n=== GC PAGE 110 (Passiva) ===")
p110_periods, p110_rows = parse_page_table(reader.pages[109].extract_text())
for r in p110_rows:
    print(f"[{r['field_id'] or '---':<22}] {r['label']:<40} -> {r['v1']} | {r['v2']}")

print("\n=== GC PAGE 111 (P&L) ===")
p111_periods, p111_rows = parse_page_table(reader.pages[110].extract_text())
for r in p111_rows:
    print(f"[{r['field_id'] or '---':<22}] {r['label']:<40} -> {r['v1']} | {r['v2']}")
