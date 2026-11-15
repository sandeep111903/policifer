import yaml
import pytest
from src.fin.mapping.preprocess import LabelPreprocessor
from src.fin.mapping.prematch import SynonymMatcher
from src.fin.mapping.assemble import ValueAssembler

def test_label_cleaning_and_note_extraction():
    preprocessor = LabelPreprocessor()
    norm, orig, notes = preprocessor.clean_label("4. Lonen en salarissen (12)")
    assert norm == "lonen en salarissen"
    assert orig == "4. Lonen en salarissen (12)"
    assert "12" in notes

    norm_nl, _, notes_nl = preprocessor.clean_label("Langlopende schulden (zie toelichting 15)")
    assert norm_nl == "langlopende schulden"
    assert "15" in notes_nl

def test_deterministic_synonym_matching():
    matcher = SynonymMatcher(country="nl", gaap="dutchgaap")
    field, conf = matcher.match_row("netto-omzet")
    assert field == "revenue"
    assert conf == 1.0

    field, conf = matcher.match_row("kostprijs van de omzet")
    assert field == "cogs"
    assert conf == 1.0

    field, conf = matcher.match_row("liquide middelen")
    assert field == "cash"
    assert conf == 1.0

def test_value_assembly_with_scale_and_sign():
    with open("config/fin/canonical_fields.yaml", "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    assembler = ValueAssembler(cfg)
    mapping = {
        "field": "staffCosts",
        "rows": ["R01", "R02"],
        "confidence": 1.0,
        "method": "SYNONYM",
    }
    table = {
        "documentId": "doc-test-1",
        "page": 14,
        "tableId": "T01",
        "scale": 1000.0,
        "currency": "EUR",
        "rows": [
            {"id": "R01", "label_orig": "Lonen en salarissen", "values": {"2025": -5000.0}, "bbox": [10, 10, 100, 20]},
            {"id": "R02", "label_orig": "Sociale lasten", "values": {"2025": -1000.0}, "bbox": [10, 20, 100, 30]},
        ]
    }

    res = assembler.assemble(mapping, table, "2025")
    assert res["field"] == "staffCosts"
    # Sign convention: staff costs is an expense, normalized to positive
    assert res["value"] == 6_000_000.0
    assert res["scale"] == 1000.0
    assert len(res["bboxes"]) == 2
