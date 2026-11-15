import re
from pathlib import Path
from pypdf import PdfReader
from src.fin.extraction.scale_period import ScalePeriodExtractor, normalize_period, parse_numeric_cell
from src.fin.mapping.preprocess import LabelPreprocessor
from src.fin.mapping.prematch import SynonymMatcher

extractor = ScalePeriodExtractor()
prep = LabelPreprocessor()
matcher = SynonymMatcher("en", "ifrs")

reader = PdfReader("data/fin/raw/alfen_trading_update_2025.pdf")

print("=== ALFEN PAGE 1 (Highlights) ===")
# Highlights Table 1
txt1 = reader.pages[0].extract_text()
for l in txt1.split("\n"):
    # look for lines with numeric patterns
    # e.g. "Revenue 435.6 224.1 211.5 487.6"
    # or "Adjusted gross margin 122.5"
    norm_l, orig_l, notes = prep.clean_label(l)
    tokens = l.split()
    if len(tokens) >= 2:
        field_id, conf = matcher.match_row(norm_l)
        if field_id:
            print(f"Matched row: [{field_id}] -> {l}")
        else:
            # Check if any token matches
            for i in range(1, len(tokens)):
                prefix = " ".join(tokens[:i])
                n_pref, _, _ = prep.clean_label(prefix)
                f_id, _ = matcher.match_row(n_pref)
                if f_id:
                    print(f"Prefix matched: [{f_id}] -> label='{prefix}', rest='{' '.join(tokens[i:])}'")
                    break

print("\n=== ALFEN PAGE 4 (Table 2: Adjustments) ===")
txt4 = reader.pages[3].extract_text()
for l in txt4.split("\n"):
    tokens = l.split()
    for i in range(1, len(tokens)):
        prefix = " ".join(tokens[:i])
        n_pref, _, _ = prep.clean_label(prefix)
        f_id, _ = matcher.match_row(n_pref)
        if f_id:
            print(f"Matched: [{f_id}] -> label='{prefix}', values='{' '.join(tokens[i:])}'")
            break

print("\n=== ALFEN PAGE 5 (Table 3: Working Capital) ===")
txt5 = reader.pages[4].extract_text()
for l in txt5.split("\n"):
    tokens = l.split()
    for i in range(1, len(tokens)):
        prefix = " ".join(tokens[:i])
        n_pref, _, _ = prep.clean_label(prefix)
        f_id, _ = matcher.match_row(n_pref)
        if f_id:
            print(f"Matched: [{f_id}] -> label='{prefix}', values='{' '.join(tokens[i:])}'")
            break
