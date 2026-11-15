import pytest
from src.fin.extraction.scale_period import ScalePeriodExtractor

def test_scale_detection():
    extractor = ScalePeriodExtractor()
    assert extractor.detect_scale("Balans per 31 december (x € 1.000)") == 1000.0
    assert extractor.detect_scale("Bedragen in duizenden euro's") == 1000.0
    assert extractor.detect_scale("Consolidated financial statements (in millions of euros)") == 1_000_000.0
    assert extractor.detect_scale("Winst-en-verliesrekening in EUR mln") == 1_000_000.0
    assert extractor.detect_scale("Alle bedragen in euro") == 1.0

def test_period_parsing():
    extractor = ScalePeriodExtractor()
    headers = ["Activa", "31-12-2025", "31-12-2024"]
    periods = extractor.parse_periods(headers)
    assert "2025" in periods
    assert "2024" in periods

def test_numeric_cell_parsing_dutch():
    extractor = ScalePeriodExtractor()
    assert extractor.parse_numeric_cell("9.870", language="nl") == 9870.0
    assert extractor.parse_numeric_cell("(9.870)", language="nl") == -9870.0
    assert extractor.parse_numeric_cell("-1.500", language="nl") == -1500.0
    assert extractor.parse_numeric_cell("12.345,67", language="nl") == 12345.67
    assert extractor.parse_numeric_cell("—", language="nl") == 0.0

def test_numeric_cell_parsing_english():
    extractor = ScalePeriodExtractor()
    assert extractor.parse_numeric_cell("9,870", language="en") == 9870.0
    assert extractor.parse_numeric_cell("(9,870)", language="en") == -9870.0
    assert extractor.parse_numeric_cell("12,345.67", language="en") == 12345.67
    assert extractor.parse_numeric_cell("-", language="en") == 0.0
