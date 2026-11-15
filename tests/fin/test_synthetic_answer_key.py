"""
test_synthetic_answer_key.py

Tests the HyperCred FDI <-> Policifer integration enhancements:
1. G2 & G3: Document classification across all 13 synthetic test data generator categories + EmailThread
   into the 7 Policifer categories (including 'Supporting document').
2. G1 & G5: Extension-aware S3 key resolution and XLSX / CSV / EML / PDF document analysis & table extraction
   (InterimFigures.xlsx, FinancialForecast.xlsx, DebtorAgeingList.xlsx, DebtSchedule.xlsx, BankTransactionData.csv, EmailThread).
3. Answer-key evaluation harness (`evaluate_against_answer_key`).
4. Specialist inline field override endpoint (`PUT /v1/cases/{case_id}/fields/override`) and multi-period spread (`GET /v1/cases/{case_id}/spread`).
"""

from pathlib import Path
import openpyxl
import pytest
from fastapi.testclient import TestClient

from src.fin.api.app import web_app
from src.fin.preprocess.detect import DocumentDetector, classify_document_category
from src.fin.preprocess.page_finder import StatementPageFinder
from scripts.fin.run_synthetic_dataset import evaluate_against_answer_key

client = TestClient(web_app)


@pytest.mark.parametrize(
    "file_name,expected_category",
    [
        ("C-24003_HC-TD-0001_AnnualAccountsFinal_2025_SolarNovaHoldingBV_1794250000.pdf", "Annual accounts"),
        ("C-24003_HC-TD-0001_AnnualAccountsDraft_2026_SolarNovaBV_1794250000.pdf", "Annual accounts"),
        ("C-24003_HC-TD-0001_AuditorReport_2024_SolarNovaBV_1794250000.pdf", "Annual accounts"),
        ("C-24003_HC-TD-0001_InterimFigures_2027_SolarNovaBV_1794250000.xlsx", "Interim figures"),
        ("C-24003_HC-TD-0001_LatestEstimate_2027_SolarNovaBV_1794250000.pdf", "Latest estimate"),
        ("C-24003_HC-TD-0001_FinancialForecast_BC_SolarNovaBV_1794250000.xlsx", "FinancialForecast"),
        ("C-24003_HC-TD-0001_BusinessPlan_2027_SolarNovaBV_1794250000.pdf", "Business plan"),
        ("C-24003_HC-TD-0001_BankTransactionData_2027_SolarNovaBV_1794250000.csv", "Transaction data"),
        ("C-24003_HC-TD-0001_MeetingTranscript_2027_SolarNovaBV_1794250000.pdf", "Supporting document"),
        ("C-24003_HC-TD-0001_DebtSchedule_2027_SolarNovaBV_1794250000.xlsx", "Supporting document"),
        ("C-24003_HC-TD-0001_DebtorAgeingList_2027_SolarNovaBV_1794250000.xlsx", "Supporting document"),
        ("C-24003_HC-TD-0001_WaiverEvidence_2026_SolarNovaBV_1794250000.pdf", "Supporting document"),
        ("C-24003_HC-TD-0001_EmailThread_2027_SolarNovaBV_1794250000.pdf", "Supporting document"),
        ("C-24003_HC-TD-0001_OtherSupporting_Brochure_1794250000.pdf", "Supporting document"),
    ],
)
def test_generator_document_categories_classification(file_name: str, expected_category: str):
    _, doc_cat, _ = classify_document_category(file_name)
    assert doc_cat == expected_category


def test_email_headers_in_pdf_text_classified_as_supporting():
    sample_email_text = """
    From: cfo@solarnova.nl
    To: specialist@neobank.nl
    Subject: Clarification on FY2026 inventory write-down
    Dear Specialist, please find our explanation regarding the obsolete solar panel stock.
    """
    _, doc_cat, _ = classify_document_category("C-24003_Customer_Attachment_1794250000.pdf", sample_email_text)
    assert doc_cat == "Supporting document"


def test_analyze_xlsx_csv_and_email_files(tmp_path: Path):
    detector = DocumentDetector()
    page_finder = StatementPageFinder(use_lite_llm=False)

    # 1. Create a synthetic InterimFigures XLSX
    xlsx_path = tmp_path / "HC-TD-0001_InterimFigures_2026_SolarNovaBV.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Interim 2026"
    ws.append(["SolarNova BV - Interim Figures (in EUR)", "2026", "2025"])
    ws.append(["Netto-omzet", 56000000, 88000000])
    ws.append(["Inkoopwaarde van de omzet", 50700000, 77880000])
    ws.append(["Brutomarge", 5300000, 10120000])
    wb.save(str(xlsx_path))

    meta_xlsx = detector.analyze_pdf(xlsx_path)
    assert meta_xlsx["document_category"] == "Interim figures"
    assert meta_xlsx["page_count"] == 1
    assert meta_xlsx["has_text_layer"] is True
    assert meta_xlsx["language"] == "nl"

    pages_xlsx = page_finder.find_statement_pages(xlsx_path, language="nl")
    assert 1 in pages_xlsx
    assert pages_xlsx[1]["is_statement_page"] is True

    # 2. Create a synthetic BankTransactionData CSV
    csv_path = tmp_path / "HC-TD-0001_BankTransactionData_2026_SolarNovaBV.csv"
    csv_path.write_text(
        "date,amount,currency,counterparty,description,balance\n"
        "2026-12-30,125000.00,EUR,Installer NL BV,Invoice 9001,420000.00\n",
        encoding="utf-8",
    )
    meta_csv = detector.analyze_pdf(csv_path)
    assert meta_csv["document_category"] == "Transaction data"
    assert meta_csv["page_count"] == 1

    # 3. Create an AnnualAccountsDraft file and verify G4 draft hint
    draft_txt = tmp_path / "HC-TD-0001_AnnualAccountsDraft_2026_SolarNovaBV.txt"
    draft_txt.write_text("Concept jaarrekening 2026 SolarNova BV - Unaudited draft", encoding="utf-8")
    meta_draft = detector.analyze_pdf(draft_txt)
    assert meta_draft["document_category"] == "Annual accounts"
    assert meta_draft["is_draft"] is True
    assert meta_draft["assurance_type_hint"] == "NONE"


def test_answer_key_evaluation_harness():
    answer_key = {
        "dataset_id": "HC-TD-0002",
        "documents": [
            {"file": "HC-TD-0002_AnnualAccountsFinal_2025.pdf", "policifer_category": "Annual accounts"},
            {"file": "HC-TD-0002_InterimFigures_2026.xlsx", "policifer_category": "Interim figures"},
        ],
        "fields": [
            {"fieldId": "revenue", "period": "2025", "value_true": 94000000.0},
            {"fieldId": "ebitda", "period": "2025", "value_true": 6110000.0},
        ],
        "expected_ratios": [
            {"ratioId": "CURRENT_RATIO", "period": "2025", "value": 1.45, "status": "OK"},
        ],
    }
    doc_summaries = [
        {"file_name": "C-100_HC-TD-0002_AnnualAccountsFinal_2025_123.pdf", "document_category": "Annual accounts"},
        {"file_name": "C-100_HC-TD-0002_InterimFigures_2026_123.xlsx", "document_category": "Interim figures"},
    ]
    financials_by_period = {
        "2025": {
            "fields": [
                {"field_id": "revenue", "value": 94000000.0},
                {"field_id": "ebitda", "value": 6110000.0},
            ]
        }
    }
    ratios_by_period = {
        "2025": {
            "ratios": [
                {"ratio_id": "CURRENT_RATIO", "value": 1.45, "status": "OK"},
            ]
        }
    }
    scorecard = evaluate_against_answer_key(answer_key, doc_summaries, financials_by_period, ratios_by_period)
    assert scorecard["classification_accuracy"] == 1.0
    assert scorecard["field_accuracy"] == 1.0


def test_specialist_field_override_and_multi_period_spread():
    case_id = "TEST-FDI-OVERRIDE-01"
    resp = client.put(
        f"/v1/cases/{case_id}/fields/override",
        json={
            "tenant_id": "default",
            "updated_by": "specialist@neobank.nl",
            "approval_status": "APPROVED",
            "overrides": [
                {
                    "period": "2025",
                    "field_id": "revenue",
                    "value": 12500000.0,
                    "unit": "EUR",
                    "scale": 1.0,
                    "override_reason_code": "FOOTNOTE_RESTATEMENT",
                    "comment": "Restated per Note 4",
                },
                {
                    "period": "2025",
                    "field_id": "ebitda",
                    "value": 2500000.0,
                    "unit": "EUR",
                    "scale": 1.0,
                    "override_reason_code": "CUSTOMER_CLARIFICATION",
                    "comment": "Confirmed via CFO email thread",
                },
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "OVERRIDDEN"
    assert body["applied_count"] == 2

    spread_resp = client.get(
        f"/v1/cases/{case_id}/spread",
        params={"tenant_id": "default", "periods": "2024,2025"},
    )
    assert spread_resp.status_code == 200
    sdata = spread_resp.json()
    assert "2025" in sdata["spread"]
    fields_2025 = {f["field_id"]: f for f in sdata["spread"]["2025"]["financials"]["fields"]}
    assert fields_2025["revenue"]["value"] == 12500000.0
    assert fields_2025["revenue"]["confidence"] == 1.0
    assert fields_2025["ebitda"]["value"] == 2500000.0


@pytest.mark.parametrize("dataset_id", ["HC-TD-0001", "HC-TD-0002", "HC-TD-0007"])
def test_generated_synthetic_datasets_match_answer_key_categories(dataset_id: str):
    import json

    ds_dir = Path("tests/fin/synthetic") / dataset_id
    assert ds_dir.exists(), f"Synthetic dataset {dataset_id} not found at {ds_dir}"
    answer_key = json.loads((ds_dir / "answer_key.json").read_text(encoding="utf-8"))
    detector = DocumentDetector()

    doc_summaries = []
    for doc_entry in answer_key["documents"]:
        fpath = ds_dir / "documents" / doc_entry["file"]
        assert fpath.exists(), f"Missing generated document {fpath}"
        meta = detector.analyze_pdf(fpath)
        doc_summaries.append(
            {
                "file_name": f"C-99001_{fpath.stem}_20261110210000{fpath.suffix}",
                "document_category": meta["document_category"],
            }
        )

    scorecard = evaluate_against_answer_key(answer_key, doc_summaries, {}, {})
    assert scorecard["classification_accuracy"] == 1.0


def test_download_from_s3_preserves_matched_extension_when_local_path_has_no_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from botocore.exceptions import ClientError

    detector = DocumentDetector()
    matched_key = "tenants/default/documents/fin_docs/F-3020_HC-TD-0007_InterimFigures_2026_DeltaGridSystemsBV_20261113120923.xlsx"

    class FakeS3:
        def list_objects_v2(self, Bucket: str, Prefix: str):
            return {"Contents": [{"Key": matched_key}]}

        def download_file(self, Bucket: str, Key: str, Filename: str):
            if Key != matched_key:
                raise ClientError({"Error": {"Code": "404"}}, "GetObject")
            Path(Filename).write_bytes(b"PK\x03\x04fake-xlsx-content")

    monkeypatch.setattr(detector, "_get_s3", lambda: FakeS3())

    extensionless_path = tmp_path / "HC-TD-0007_InterimFigures_2026_DeltaGridSystemsBV"
    resolved_local, resolved_uri = detector.download_from_s3(
        local_path=extensionless_path,
        tenant_id="default",
        case_id="F-3020",
        bucket="policifer-rag-processing-dev",
        s3_key=None,
    )

    assert resolved_local.suffix == ".xlsx"
    assert resolved_local.exists()
    assert not extensionless_path.exists()
    assert resolved_uri == f"s3://policifer-rag-processing-dev/{matched_key}"


