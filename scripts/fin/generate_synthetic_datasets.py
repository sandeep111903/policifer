"""
generate_synthetic_datasets.py

Generates synthetic test datasets (HC-TD-0001, HC-TD-0002, HC-TD-0007) aligned with
docs/fin/test_data/FDI-Synthetic-Test-Data-Generator-Prompt.md (NeoBank FDI, Schema v2.0).
Outputs each dataset to:
  - tests/fin/synthetic/<dataset_id>/
  - tests/fin/synthetic/<dataset_id>.zip
"""

import csv
import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl


def _escape_pdf_text(s: str) -> str:
    return (
        s.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .encode("latin-1", errors="replace")
        .decode("latin-1")
    )


def write_simple_pdf(pdf_path: Path, pages_lines: list[list[str]]) -> None:
    """
    Writes a valid, multi-page PDF-1.4 file with an embedded Helvetica text layer
    readable by pypdf.PdfReader without external C dependencies.
    """
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    # 1: Catalog, 2: Pages placeholder, 3: Font
    add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
    add_obj(b"")  # placeholder for Pages
    font_obj_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_obj_ids: list[int] = []
    for lines in pages_lines:
        stream_cmds = ["BT", "/F1 10 Tf", "50 780 Td", "14 TL"]
        for line in lines:
            stream_cmds.append(f"({_escape_pdf_text(line)}) Tj T*")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1")
        content_id = add_obj(
            b"<< /Length " + str(len(stream_bytes)).encode("ascii") + b" >>\nstream\n" + stream_bytes + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 {font_obj_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode("ascii")
        )
        page_obj_ids.append(page_id)

    kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects[1] = f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_ids)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for idx, obj_bytes in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(obj_bytes)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    pdf_path.write_bytes(bytes(out))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def generate_dataset(
    dataset_id: str,
    company_name: str,
    difficulty: str,
    rev_2025: int,
    rev_2024: int,
    cogs_2025: int,
    cogs_2024: int,
    staff_2025: int,
    staff_2024: int,
    opex_2025: int,
    opex_2024: int,
    depr_2025: int,
    depr_2024: int,
    interest_2025: int,
    interest_2024: int,
    tax_2025: int,
    tax_2024: int,
    include_supporting: bool = True,
) -> Path:
    base_dir = Path("tests/fin/synthetic") / dataset_id
    docs_dir = base_dir / "documents"
    docs_dir.mkdir(parents=True, exist_ok=True)

    gm_2025 = rev_2025 - cogs_2025
    gm_2024 = rev_2024 - cogs_2024
    ebitda_2025 = gm_2025 - staff_2025 - opex_2025
    ebitda_2024 = gm_2024 - staff_2024 - opex_2024
    ebit_2025 = ebitda_2025 - depr_2025
    ebit_2024 = ebitda_2024 - depr_2024
    ebt_2025 = ebit_2025 - interest_2025
    ebt_2024 = ebit_2024 - interest_2024
    net_2025 = ebt_2025 - tax_2025
    net_2024 = ebt_2024 - tax_2024

    # Balance sheet figures (balanced: Assets == Equity + Liabilities)
    tangible_2025, tangible_2024 = 4500000, 4800000
    inventory_2025, inventory_2024 = 6200000, 5800000
    tr_rec_2025, tr_rec_2024 = 5100000, 4900000
    cash_2025, cash_2024 = 1200000, 1500000
    curr_assets_2025 = inventory_2025 + tr_rec_2025 + cash_2025
    curr_assets_2024 = inventory_2024 + tr_rec_2024 + cash_2024
    tot_assets_2025 = tangible_2025 + curr_assets_2025
    tot_assets_2024 = tangible_2024 + curr_assets_2024

    equity_2025, equity_2024 = 6000000, 5500000
    lt_debt_2025, lt_debt_2024 = 4000000, 4500000
    st_bank_2025, st_bank_2024 = 2500000, 2200000
    cp_ltd_2025, cp_ltd_2024 = 500000, 500000
    tr_pay_2025 = tot_assets_2025 - equity_2025 - lt_debt_2025 - st_bank_2025 - cp_ltd_2025
    tr_pay_2024 = tot_assets_2024 - equity_2024 - lt_debt_2024 - st_bank_2024 - cp_ltd_2024
    curr_liab_2025 = st_bank_2025 + cp_ltd_2025 + tr_pay_2025
    curr_liab_2024 = st_bank_2024 + cp_ltd_2024 + tr_pay_2024

    entity_slug = company_name.replace(" ", "")
    footer = f"SYNTHETIC TEST DATA - NeoBank FDI - {dataset_id}"

    # 1. AnnualAccountsFinal PDF (in EUR)
    aa_name = f"{dataset_id}_AnnualAccountsFinal_2025_{entity_slug}.pdf"
    aa_path = docs_dir / aa_name
    write_simple_pdf(
        aa_path,
        [
            [
                f"{company_name} - Geconsolideerde Jaarrekening 2025",
                "Bestuursverslag (Directors Report)",
                f"{company_name} operates in the Dutch SME commercial segment banking with NeoBank.",
                "During 2025 management focused on working capital discipline and margin stability.",
                footer,
            ],
            [
                f"Winst- en verliesrekening (Income Statement in EUR)  2025  2024",
                f"Netto-omzet  {rev_2025}  {rev_2024}",
                f"Inkoopwaarde van de omzet  {cogs_2025}  {cogs_2024}",
                f"Brutomarge  {gm_2025}  {gm_2024}",
                f"Lonen en salarissen  {staff_2025}  {staff_2024}",
                f"Overige bedrijfskosten  {opex_2025}  {opex_2024}",
                f"EBITDA  {ebitda_2025}  {ebitda_2024}",
                f"Afschrijvingen  {depr_2025}  {depr_2024}",
                f"Bedrijfsresultaat (EBIT)  {ebit_2025}  {ebit_2024}",
                f"Rentelasten  {interest_2025}  {interest_2024}",
                f"Resultaat voor belastingen  {ebt_2025}  {ebt_2024}",
                f"Belastingen  {tax_2025}  {tax_2024}",
                f"Nettoresultaat  {net_2025}  {net_2024}",
                footer,
            ],
            [
                f"Balans per 31 december (Balance Sheet in EUR)  2025  2024",
                f"Materiele vaste activa  {tangible_2025}  {tangible_2024}",
                f"Voorraden  {inventory_2025}  {inventory_2024}",
                f"Handelsdebiteuren  {tr_rec_2025}  {tr_rec_2024}",
                f"Liquide middelen  {cash_2025}  {cash_2024}",
                f"Totaal vlottende activa  {curr_assets_2025}  {curr_assets_2024}",
                f"Totaal activa  {tot_assets_2025}  {tot_assets_2024}",
                f"Eigen vermogen  {equity_2025}  {equity_2024}",
                f"Langlopende schulden  {lt_debt_2025}  {lt_debt_2024}",
                f"Schulden aan kredietinstellingen  {st_bank_2025}  {st_bank_2024}",
                f"Aflossingsverplichtingen  {cp_ltd_2025}  {cp_ltd_2024}",
                f"Crediteuren  {tr_pay_2025}  {tr_pay_2024}",
                f"Totaal kortlopende schulden  {curr_liab_2025}  {curr_liab_2024}",
                f"Totaal passiva  {tot_assets_2025}  {tot_assets_2024}",
                footer,
            ],
        ],
    )

    # 2. InterimFigures XLSX (2026)
    if_name = f"{dataset_id}_InterimFigures_2026_{entity_slug}.xlsx"
    if_path = docs_dir / if_name
    wb_if = openpyxl.Workbook()
    ws_if = wb_if.active
    ws_if.title = "Interim 2026"
    rev_2026 = int(round(rev_2025 * 1.05))
    cogs_2026 = int(round(cogs_2025 * 1.04))
    gm_2026 = rev_2026 - cogs_2026
    staff_2026 = int(round(staff_2025 * 1.02))
    opex_2026 = int(round(opex_2025 * 1.02))
    ebitda_2026 = gm_2026 - staff_2026 - opex_2026
    ws_if.append([f"{company_name} - Interim Figures (in EUR)", "2026", "2025"])
    ws_if.append(["Netto-omzet", rev_2026, rev_2025])
    ws_if.append(["Inkoopwaarde van de omzet", cogs_2026, cogs_2025])
    ws_if.append(["Brutomarge", gm_2026, gm_2025])
    ws_if.append(["Lonen en salarissen", staff_2026, staff_2025])
    ws_if.append(["Overige bedrijfskosten", opex_2026, opex_2025])
    ws_if.append(["EBITDA", ebitda_2026, ebitda_2025])
    ws_if.append([footer, "", ""])
    wb_if.save(str(if_path))

    # 3. LatestEstimate PDF (2026)
    le_name = f"{dataset_id}_LatestEstimate_2026_{entity_slug}.pdf"
    le_path = docs_dir / le_name
    write_simple_pdf(
        le_path,
        [
            [
                f"{company_name} - Latest Estimate Full Year 2026 (in EUR)  2026",
                f"Netto-omzet  {rev_2026}",
                f"Brutomarge  {gm_2026}",
                f"EBITDA  {ebitda_2026}",
                footer,
            ]
        ],
    )

    # 4. FinancialForecast XLSX (2027 BC)
    ff_name = f"{dataset_id}_FinancialForecast_BC_{entity_slug}.xlsx"
    ff_path = docs_dir / ff_name
    wb_ff = openpyxl.Workbook()
    ws_ff = wb_ff.active
    ws_ff.title = "FY2027_BC"
    rev_2027 = int(round(rev_2026 * 1.08))
    ebitda_2027 = int(round(ebitda_2026 * 1.12))
    ws_ff.append([f"{company_name} - Financial Forecast Base Case (in EUR)", "2027"])
    ws_ff.append(["Netto-omzet", rev_2027])
    ws_ff.append(["EBITDA", ebitda_2027])
    ws_ff.append([footer, ""])
    wb_ff.save(str(ff_path))

    # 5. BusinessPlan PDF
    bp_name = f"{dataset_id}_BusinessPlan_2026_{entity_slug}.pdf"
    bp_path = docs_dir / bp_name
    write_simple_pdf(
        bp_path,
        [
            [
                f"{company_name} - Strategic Business & Turnaround Plan 2026-2028",
                "1. Executive Summary and Market Strategy",
                f"{company_name} supplies sustainable energy equipment across the Benelux region.",
                "Management has locked in supplier rebates improving gross margin by 120 bps.",
                "Working capital inventory days are targeted to reduce from 110 days to 75 days.",
                footer,
            ]
        ],
    )

    # 6. BankTransactionData CSV
    tx_name = f"{dataset_id}_BankTransactionData_2025_{entity_slug}.csv"
    tx_path = docs_dir / tx_name
    with open(tx_path, "w", newline="", encoding="utf-8") as cf:
        writer = csv.writer(cf)
        writer.writerow(["date", "amount", "currency", "counterparty", "description", "balance"])
        writer.writerow(["2025-11-15", "450000.00", "EUR", "ZonInstallatie NL BV", "Factuur 2025-881", "1150000.00"])
        writer.writerow(["2025-12-31", "50000.00", "EUR", "GridPartner BV", "Factuur 2025-912", str(cash_2025)])

    documents_meta = [
        {"file": aa_name, "category": "AnnualAccountsFinal", "policifer_category": "Annual accounts", "fiscalYear": "2025", "format": "DIGITAL_PDF"},
        {"file": if_name, "category": "InterimFigures", "policifer_category": "Interim figures", "fiscalYear": "2026", "format": "XLSX"},
        {"file": le_name, "category": "LatestEstimate", "policifer_category": "Latest estimate", "fiscalYear": "2026", "format": "DIGITAL_PDF"},
        {"file": ff_name, "category": "FinancialForecast", "policifer_category": "FinancialForecast", "fiscalYear": "2027", "format": "XLSX"},
        {"file": bp_name, "category": "BusinessPlan", "policifer_category": "Business plan", "fiscalYear": "2026", "format": "DIGITAL_PDF"},
        {"file": tx_name, "category": "BankTransactionData", "policifer_category": "Transaction data", "fiscalYear": "2025", "format": "CSV"},
    ]

    if include_supporting:
        # 7. DebtorAgeingList XLSX
        da_name = f"{dataset_id}_DebtorAgeingList_2025_{entity_slug}.xlsx"
        da_path = docs_dir / da_name
        wb_da = openpyxl.Workbook()
        ws_da = wb_da.active
        ws_da.title = "Debtor Ageing"
        ws_da.append(["debtor_id", "name", "country", "outstanding", "insured"])
        ws_da.append(["D-001", "ZonInstallatie NL BV", "NL", 918000, "YES"])
        ws_da.append(["D-002", "EcoHome BE NV", "BE", 2182000, "YES"])
        ws_da.append(["D-003", "NordicSolar AB", "SE", 2000000, "YES"])
        wb_da.save(str(da_path))

        # 8. DebtSchedule XLSX
        ds_name = f"{dataset_id}_DebtSchedule_2025_{entity_slug}.xlsx"
        ds_path = docs_dir / ds_name
        wb_ds = openpyxl.Workbook()
        ws_ds = wb_ds.active
        ws_ds.title = "Debt Schedule"
        ws_ds.append(["lender", "facility_type", "outstanding", "rate_pct", "next_12m_repayment"])
        ws_ds.append(["NeoBank", "TERM_LOAN", lt_debt_2025, 5.8, cp_ltd_2025])
        wb_ds.save(str(ds_path))

        # 9. EmailThread PDF
        em_name = f"{dataset_id}_EmailThread_2025_{entity_slug}.pdf"
        em_path = docs_dir / em_name
        write_simple_pdf(
            em_path,
            [
                [
                    "From: cfo@solarnova.nl",
                    "To: credit.specialist@neobank.nl",
                    f"Subject: Clarification on {company_name} FY2025 Figures",
                    "Dear NeoBank Credit Specialist,",
                    "We confirm that all FY2025 inventory write-downs have been completed and",
                    "next-12-month term loan repayments remain EUR 500,000 per the debt schedule.",
                    footer,
                ]
            ],
        )
        documents_meta.extend(
            [
                {"file": da_name, "category": "DebtorAgeingList", "policifer_category": "Supporting document", "fiscalYear": "2025", "format": "XLSX"},
                {"file": ds_name, "category": "DebtSchedule", "policifer_category": "Supporting document", "fiscalYear": "2025", "format": "XLSX"},
                {"file": em_name, "category": "EmailThread", "policifer_category": "Supporting document", "fiscalYear": "2025", "format": "DIGITAL_PDF"},
            ]
        )

    dscr_2025 = round(ebitda_2025 / (interest_2025 + cp_ltd_2025), 4)
    curr_ratio_2025 = round(curr_assets_2025 / curr_liab_2025, 4)
    solvency_2025 = round(equity_2025 / tot_assets_2025, 4)

    answer_key: dict[str, Any] = {
        "dataset_id": dataset_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "schema_version": "2.0",
        "company_name": company_name,
        "difficulty": difficulty,
        "documents": documents_meta,
        "fields": [
            {"fieldId": "revenue", "period": "2025", "value_true": float(rev_2025), "file": aa_name, "page": 2},
            {"fieldId": "cogs", "period": "2025", "value_true": float(cogs_2025), "file": aa_name, "page": 2},
            {"fieldId": "grossMargin", "period": "2025", "value_true": float(gm_2025), "file": aa_name, "page": 2},
            {"fieldId": "staffCosts", "period": "2025", "value_true": float(staff_2025), "file": aa_name, "page": 2},
            {"fieldId": "otherOperatingExpenses", "period": "2025", "value_true": float(opex_2025), "file": aa_name, "page": 2},
            {"fieldId": "ebitda", "period": "2025", "value_true": float(ebitda_2025), "file": aa_name, "page": 2},
            {"fieldId": "depreciation", "period": "2025", "value_true": float(depr_2025), "file": aa_name, "page": 2},
            {"fieldId": "ebit", "period": "2025", "value_true": float(ebit_2025), "file": aa_name, "page": 2},
            {"fieldId": "interestExpense", "period": "2025", "value_true": float(interest_2025), "file": aa_name, "page": 2},
            {"fieldId": "netResult", "period": "2025", "value_true": float(net_2025), "file": aa_name, "page": 2},
            {"fieldId": "totalAssets", "period": "2025", "value_true": float(tot_assets_2025), "file": aa_name, "page": 3},
            {"fieldId": "equity", "period": "2025", "value_true": float(equity_2025), "file": aa_name, "page": 3},
            {"fieldId": "totalCurrentAssets", "period": "2025", "value_true": float(curr_assets_2025), "file": aa_name, "page": 3},
            {"fieldId": "totalCurrentLiabilities", "period": "2025", "value_true": float(curr_liab_2025), "file": aa_name, "page": 3},
            {"fieldId": "revenue", "period": "2026", "value_true": float(rev_2026), "file": if_name, "page": 1},
            {"fieldId": "ebitda", "period": "2026", "value_true": float(ebitda_2026), "file": if_name, "page": 1},
        ],
        "expected_checks": [
            {"checkId": "C-01", "period": "2025", "expected_result": "PASS", "residual": 0.0},
        ],
        "expected_ratios": [
            {"ratioId": "DSCR", "period": "2025", "value": dscr_2025, "status": "OK"},
            {"ratioId": "CURRENT_RATIO", "period": "2025", "value": curr_ratio_2025, "status": "OK"},
            {"ratioId": "EQUITY_RATIO", "period": "2025", "value": solvency_2025, "status": "OK"},
        ],
    }

    (base_dir / "answer_key.json").write_text(json.dumps(answer_key, indent=2), encoding="utf-8")

    manifest = {
        "dataset_id": dataset_id,
        "company_name": company_name,
        "difficulty": difficulty,
        "files": [
            {"file": p.name, "sha256": _sha256(p), "size_bytes": p.stat().st_size}
            for p in sorted(docs_dir.iterdir())
            if p.is_file()
        ],
    }
    (base_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (base_dir / "README.md").write_text(
        f"# {dataset_id} — {company_name} (NeoBank FDI Synthetic Dataset)\n\n"
        f"- **Difficulty**: {difficulty}\n"
        f"- **Documents**: {len(documents_meta)} files across all 7 Policifer categories\n"
        f"- **2025 Revenue**: EUR {rev_2025:,.0f} | **2025 EBITDA**: EUR {ebitda_2025:,.0f}\n",
        encoding="utf-8",
    )

    zip_path = Path("tests/fin/synthetic") / f"{dataset_id}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in base_dir.rglob("*"):
            if p.is_file():
                zf.write(p, p.relative_to(base_dir))

    return zip_path


def generate_all_default_sets() -> list[Path]:
    z1 = generate_dataset(
        dataset_id="HC-TD-0001",
        company_name="SolarNova BV",
        difficulty="MEDIUM",
        rev_2025=56000000,
        rev_2024=88000000,
        cogs_2025=50700000,
        cogs_2024=77880000,
        staff_2025=1960000,
        staff_2024=3080000,
        opex_2025=1400000,
        opex_2024=2200000,
        depr_2025=675000,
        depr_2024=720000,
        interest_2025=525000,
        interest_2024=500000,
        tax_2025=190000,
        tax_2024=1190000,
        include_supporting=True,
    )
    z2 = generate_dataset(
        dataset_id="HC-TD-0002",
        company_name="Zonneklaar BV",
        difficulty="EASY",
        rev_2025=24000000,
        rev_2024=21000000,
        cogs_2025=16800000,
        cogs_2024=14700000,
        staff_2025=2800000,
        staff_2024=2500000,
        opex_2025=1200000,
        opex_2024=1100000,
        depr_2025=500000,
        depr_2024=480000,
        interest_2025=300000,
        interest_2024=290000,
        tax_2025=600000,
        tax_2024=480000,
        include_supporting=True,
    )
    z7 = generate_dataset(
        dataset_id="HC-TD-0007",
        company_name="DeltaGrid Systems BV",
        difficulty="EASY",
        rev_2025=32000000,
        rev_2024=28500000,
        cogs_2025=22400000,
        cogs_2024=20000000,
        staff_2025=3500000,
        staff_2024=3200000,
        opex_2025=1500000,
        opex_2024=1400000,
        depr_2025=600000,
        depr_2024=550000,
        interest_2025=280000,
        interest_2024=270000,
        tax_2025=950000,
        tax_2024=790000,
        include_supporting=False,
    )
    return [z1, z2, z7]


if __name__ == "__main__":
    paths = generate_all_default_sets()
    for p in paths:
        print(f"Generated: {p} ({p.stat().st_size} bytes)")
