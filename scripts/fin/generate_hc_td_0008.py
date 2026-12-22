"""
generate_hc_td_0008.py

Generates publication-grade synthetic test dataset HC-TD-0008 for
De Groot Kaashandel B.V. (Trade name: De Groot Kaas), Dutch cheese wholesale trading,
maturation, and international distribution.

Includes:
1. HC-TD-0008_AnnualAccountsFinal_2025_DeGrootKaashandelBV.pdf (Annual accounts - multi-page executive report)
2. HC-TD-0008_InterimFigures_2026_DeGrootKaashandelBV.xlsx (Interim figures - multi-sheet styled workbook)
3. HC-TD-0008_LatestEstimate_2026_DeGrootKaashandelBV.pdf (Latest estimate - corporate outlook briefing)
4. HC-TD-0008_FinancialForecast_BC_DeGrootKaashandelBV.xlsx (FinancialForecast - Base Case 2027 projection)
5. HC-TD-0008_BusinessPlan_2026_DeGrootKaashandelBV.pdf (Business plan - 3-year strategic growth plan)
6. HC-TD-0008_BankTransactionData_2025_DeGrootKaashandelBV.csv (Transaction data - bank ledger export)
7. HC-TD-0008_EmailThread_2025_DeGrootKaashandelBV.pdf (Supporting document - email thread with headers)
8. HC-TD-0008_DebtSchedule_2025_DeGrootKaashandelBV.xlsx (Supporting document - debt schedule)
9. HC-TD-0008_DebtorAgeingList_2025_DeGrootKaashandelBV.xlsx (Supporting document - debtor ageing list)

Outputs to:
- tests/fin/synthetic/HC-TD-0008/ & tests/fin/synthetic/HC-TD-0008.zip
- HyperCred/Test Data/Synthetic/HC-TD-0008/ & HyperCred/Test Data/Synthetic/HC-TD-0008.zip
"""

import csv
import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


class CorporatePdfBuilder:
    """Helper to draw executive-grade corporate PDF pages with ReportLab."""

    def __init__(self, filename: Path):
        self.filename = filename
        self.filename.parent.mkdir(parents=True, exist_ok=True)
        self.c = canvas.Canvas(str(filename), pagesize=A4)
        self.width, self.height = A4
        self.page_num = 0

    def __getattr__(self, name: str):
        return getattr(self.c, name)

    def drawString(self, x: float, y: float, text: str):
        self.c.drawString(x, y, text)

    def draw_running_header(self, title: str, subtitle: str = "DE GROOT KAASHANDEL B.V. | TRADE: DE GROOT KAAS"):
        self.c.setFillColor(colors.HexColor("#0A2540"))
        self.c.rect(40, self.height - 45, self.width - 80, 26, fill=1, stroke=0)
        self.c.setFillColor(colors.white)
        self.c.setFont("Helvetica-Bold", 10)
        self.c.drawString(50, self.height - 37, title)
        self.c.setFont("Helvetica", 9)
        self.c.drawRightString(self.width - 50, self.height - 37, subtitle)

    def draw_running_footer(self, total_pages: int = 5):
        self.page_num += 1
        self.c.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.c.setLineWidth(0.5)
        self.c.line(40, 40, self.width - 40, 40)
        self.c.setFillColor(colors.HexColor("#64748B"))
        self.c.setFont("Helvetica", 8)
        self.c.drawString(40, 28, "SYNTHETIC TEST DATA - NeoBank FDI - HC-TD-0008 | Strictly Confidential")
        self.c.drawRightString(self.width - 40, 28, f"Page {self.page_num} of {total_pages}")

    def draw_table_header(self, y: float, title: str, period_label_2: str = "2025", period_label_1: str = "2024") -> float:
        # Title bar
        self.c.setFillColor(colors.HexColor("#F8FAFC"))
        self.c.rect(40, y - 24, self.width - 80, 24, fill=1, stroke=0)
        self.c.setFillColor(colors.HexColor("#0F172A"))
        self.c.setFont("Helvetica-Bold", 10)
        # Header string contains period tokens for StatementPageFinder & TableExtractor
        full_hdr = f"{title}  {period_label_2}  {period_label_1}" if period_label_1 else f"{title}  {period_label_2}"
        self.c.drawString(50, y - 16, full_hdr)
        self.c.setStrokeColor(colors.HexColor("#0A2540"))
        self.c.setLineWidth(1.5)
        self.c.line(40, y - 24, self.width - 80, y - 24)
        return y - 38

    def draw_row(self, y: float, label: str, val_current: Any, val_prior: Any = None, is_subtotal: bool = False, is_total: bool = False) -> float:
        row_height = 16
        # Background stripe for subtotals/totals
        if is_total:
            self.c.setFillColor(colors.HexColor("#F1F5F9"))
            self.c.rect(40, y - 3, self.width - 80, row_height, fill=1, stroke=0)
            self.c.setStrokeColor(colors.HexColor("#0A2540"))
            self.c.setLineWidth(1)
            self.c.line(40, y + row_height - 3, self.width - 80, y + row_height - 3)
            self.c.line(40, y - 3, self.width - 80, y - 3)
            self.c.setFont("Helvetica-Bold", 9)
            self.c.setFillColor(colors.HexColor("#0A2540"))
        elif is_subtotal:
            self.c.setFont("Helvetica-Bold", 9)
            self.c.setFillColor(colors.HexColor("#0F172A"))
            self.c.setStrokeColor(colors.HexColor("#E2E8F0"))
            self.c.setLineWidth(0.5)
            self.c.line(40, y - 2, self.width - 80, y - 2)
        else:
            self.c.setFont("Helvetica", 9)
            self.c.setFillColor(colors.HexColor("#1E293B"))

        # Format line with spaces so text extraction yields "label  val1  val2"
        if val_prior is not None:
            text_line = f"{label}  {val_current}  {val_prior}"
        else:
            text_line = f"{label}  {val_current}"
        self.c.drawString(50, y, text_line)
        return y - row_height

    def show_page(self):
        self.c.showPage()

    def save(self):
        self.c.save()


def generate_hc_td_0008():
    dataset_id = "HC-TD-0008"
    company_name = "De Groot Kaashandel B.V."
    trade_name = "De Groot Kaas"
    entity_slug = "DeGrootKaashandelBV"
    difficulty = "MEDIUM"

    target_dirs = [
        Path("tests/fin/synthetic") / dataset_id,
        Path("C:/Users/sande/OneDrive/Desktop/Learning AI/projects/HyperCred/Test Data/Synthetic") / dataset_id,
    ]

    for base_dir in target_dirs:
        docs_dir = base_dir / "documents"
        docs_dir.mkdir(parents=True, exist_ok=True)

        # Clean up any existing old files in documents directory
        for old_f in docs_dir.iterdir():
            if old_f.is_file():
                old_f.unlink()

        # ----------------------------------------------------------------------
        # 1. AnnualAccountsFinal PDF (5 pages, publication grade)
        # ----------------------------------------------------------------------
        aa_name = f"{dataset_id}_AnnualAccountsFinal_2025_{entity_slug}.pdf"
        aa_path = docs_dir / aa_name
        b = CorporatePdfBuilder(aa_path)

        # Page 1: Cover & Report of Management Board (Bestuursverslag)
        b.draw_running_header("DE GROOT KAASHANDEL B.V. — ANNUAL REPORT 2025")
        b.c.setFillColor(colors.HexColor("#0A2540"))
        b.c.setFont("Helvetica-Bold", 18)
        b.c.drawString(50, 720, "De Groot Kaashandel B.V. — Geconsolideerde Jaarrekening 2025")
        b.c.setFont("Helvetica", 11)
        b.c.setFillColor(colors.HexColor("#475569"))
        b.drawString(50, 700, "Consolidated Financial Statements under Dutch GAAP and IFRS")
        b.drawString(50, 685, "Statutaire naam: De Groot Kaashandel B.V. | Handelsnaam: De Groot Kaas | KvK: 24185792")
        b.drawString(50, 670, "Headquarters: Kaasdistributieweg 14, 2801 DA Gouda, The Netherlands")

        b.c.setStrokeColor(colors.HexColor("#CBD5E1"))
        b.c.setLineWidth(1)
        b.c.line(50, 655, 545, 655)

        b.c.setFillColor(colors.HexColor("#0A2540"))
        b.c.setFont("Helvetica-Bold", 13)
        b.c.drawString(50, 630, "Bestuursverslag (Directors Report)")
        b.c.setFont("Helvetica", 9.5)
        b.c.setFillColor(colors.HexColor("#1E293B"))
        narrative_lines = [
            "De Groot Kaashandel B.V. (handelend onder de statutaire en commerciële handelsnaam De Groot Kaas) is een toonaangevende",
            "Nederlandse onderneming gespecialiseerd in het selecteren, rijpen, versnijden en distribueren van premium kazen",
            "en zuivelproducten voor retail-, foodservice- en internationale exportmarkten. Operating with banking partner NeoBank,",
            "the Group delivered resilient financial performance in FY2025 with strong revenue and margin expansion.",
            "",
            "Key Financial Highlights of FY2025:",
            "• Consolidated Net Turnover increased +8.0% to EUR 545.0 million (FY2024: EUR 504.5 million).",
            "• Gross Margin improved to 37.0% (EUR 201.65 million) driven by procurement efficiencies and product mix.",
            "• Operating Profit (EBIT) reached EUR 36.9 million with an Operating Margin of 6.77% (FY2024: 5.29%).",
            "• EBITDA totaled EUR 56.7 million (FY2024: EUR 44.9 million), reflecting disciplined operational leverage.",
            "• Working capital optimization reduced DSO to 62 days, while Net Operating Cash Flow rose to EUR 46.2 million.",
            "• Solvency (Equity Ratio) remains strong at 43.3% with Shareholders Equity of EUR 168.0 million.",
            "",
            "The Management Board confirms full compliance with all credit facility covenants as of 31 December 2025.",
        ]
        ny = 605
        for line in narrative_lines:
            b.c.drawString(50, ny, line)
            ny -= 15

        b.draw_running_footer(total_pages=5)
        b.show_page()

        # Page 2: Income Statement (Winst- en verliesrekening in EUR)
        b.draw_running_header("DE GROOT KAASHANDEL B.V. — FINANCIAL STATEMENTS 2025")
        y = b.draw_table_header(760, "Winst- en verliesrekening (Income Statement in EUR)", "2025", "2024")
        y = b.draw_row(y, "Netto-omzet", 545000000, 504500000, is_subtotal=True)
        y = b.draw_row(y, "Inkoopwaarde van de omzet", 343350000, 322880000)
        y = b.draw_row(y, "Brutomarge", 201650000, 181620000, is_subtotal=True)
        y = b.draw_row(y, "Lonen en salarissen", 103550000, 98375000)
        y = b.draw_row(y, "Overige bedrijfskosten", 41400000, 38345000)
        y = b.draw_row(y, "EBITDA", 56700000, 44900000, is_subtotal=True)
        y = b.draw_row(y, "Afschrijvingen", 19800000, 18200000)
        y = b.draw_row(y, "Bedrijfsresultaat", 36900000, 26700000, is_total=True)
        y = b.draw_row(y, "Operationele marge", 6.77, 5.29)  # Custom field!
        y = b.draw_row(y, "Financiele baten", 1800000, 1450000)
        y = b.draw_row(y, "Rentelasten", 7200000, 6850000)
        y = b.draw_row(y, "Overig financieel resultaat", -500000, -400000)
        y = b.draw_row(y, "Resultaat voor belastingen", 31000000, 20900000, is_subtotal=True)
        y = b.draw_row(y, "Belastingen", 8060000, 5434000)
        y = b.draw_row(y, "Nettoresultaat", 22940000, 15466000, is_total=True)
        b.draw_running_footer(total_pages=5)
        b.show_page()

        # Page 3: Balance Sheet (Balans per 31 december in EUR)
        b.draw_running_header("DE GROOT KAASHANDEL B.V. — FINANCIAL STATEMENTS 2025")
        y = b.draw_table_header(760, "Balans per 31 december (Balance Sheet in EUR)", "2025", "2024")
        y = b.draw_row(y, "Immateriele vaste activa", 32500000, 28000000)
        y = b.draw_row(y, "Materiele vaste activa", 115200000, 108400000)
        y = b.draw_row(y, "Financiele vaste activa", 14800000, 12600000)
        y = b.draw_row(y, "Voorraden", 88400000, 82500000)
        y = b.draw_row(y, "Handelsdebiteuren", 92600000, 85800000)
        y = b.draw_row(y, "Overige vorderingen", 18500000, 16700000)
        y = b.draw_row(y, "Vorderingen", 111100000, 102500000, is_subtotal=True)
        y = b.draw_row(y, "Liquide middelen", 26000000, 22000000)
        y = b.draw_row(y, "Totaal vlottende activa", 225500000, 207000000, is_subtotal=True)
        y = b.draw_row(y, "Totaal activa", 388000000, 356000000, is_total=True)
        y -= 8
        y = b.draw_row(y, "Eigen vermogen", 168000000, 152060000, is_subtotal=True)
        y = b.draw_row(y, "Voorzieningen", 14200000, 12800000)
        y = b.draw_row(y, "Langlopende schulden", 65000000, 68000000, is_subtotal=True)
        y = b.draw_row(y, "Achtergestelde leningen", 15000000, 15000000)
        y = b.draw_row(y, "Leaseverplichtingen langlopend", 12000000, 14000000)
        y = b.draw_row(y, "Overige langlopende schulden", 8800000, 7140000)
        y = b.draw_row(y, "Schulden aan kredietinstellingen", 18500000, 20000000)
        y = b.draw_row(y, "Aflossingsverplichtingen", 8000000, 7500000)
        y = b.draw_row(y, "Kortlopende leaseverplichtingen", 3500000, 3500000)
        y = b.draw_row(y, "Crediteuren", 64800000, 58200000)
        y = b.draw_row(y, "Overige kortlopende schulden", 37200000, 26800000)
        y = b.draw_row(y, "Totaal kortlopende schulden", 132000000, 116000000, is_subtotal=True)
        y = b.draw_row(y, "Totaal passiva", 388000000, 356000000, is_total=True)
        b.draw_running_footer(total_pages=5)
        b.show_page()

        # Page 4: Cash Flow Statement & Notes
        b.draw_running_header("DE GROOT KAASHANDEL B.V. — CASH FLOWS & NOTES 2025")
        y = b.draw_table_header(760, "Kasstroomoverzicht (Cash Flow Statement in EUR)", "2025", "2024")
        y = b.draw_row(y, "Kasstroom uit operationele activiteiten", 46200000, 38500000, is_subtotal=True)
        y = b.draw_row(y, "Investeringen in vaste activa", 24500000, 21200000)
        y = b.draw_row(y, "Betaald dividend", 7000000, 5000000)
        y = b.draw_row(y, "Overige mutaties eigen vermogen", 0, 0)
        y = b.draw_row(y, "Aantal werknemers (fte)", 920, 845)
        b.draw_running_footer(total_pages=5)
        b.show_page()

        # Page 5: Auditor's Report
        b.draw_running_header("DE GROOT KAASHANDEL B.V. — AUDITOR REPORT 2025")
        b.c.setFillColor(colors.HexColor("#0A2540"))
        b.c.setFont("Helvetica-Bold", 14)
        b.c.drawString(50, 750, "Controleverklaring van de onafhankelijke accountant")
        b.c.setFont("Helvetica-Bold", 11)
        b.c.setFillColor(colors.HexColor("#475569"))
        b.drawString(50, 730, "Aan de algemene vergadering van aandeelhouders en de raad van commissarissen van De Groot Kaashandel B.V.")

        b.c.setFont("Helvetica", 9.5)
        b.c.setFillColor(colors.HexColor("#1E293B"))
        auditor_lines = [
            "Ons oordeel:",
            "Naar ons oordeel geeft de in dit jaarverslag opgenomen geconsolideerde jaarrekening 2025 een getrouw beeld",
            "van de grootte en de samenstelling van het vermogen van De Groot Kaashandel B.V. per 31 december 2025 en van het resultaat",
            "en de kasstromen over 2025 in overeenstemming met de International Financial Reporting Standards (IFRS) zoals",
            "aanvaard binnen de Europese Unie en met Titel 9 Boek 2 van het Nederlands Burgerlijk Wetboek (BW).",
            "",
            "De basis voor ons oordeel:",
            "Wij hebben onze controle uitgevoerd volgens Nederlands recht, waaronder de Nederlandse controlestandaarden.",
            "Onze verantwoordelijkheden op grond hiervan zijn nader beschreven in de sectie 'Onze verantwoordelijkheden'.",
            "Wij zijn onafhankelijk van De Groot Kaashandel B.V. zoals vereist in de Verordening inzake de onafhankelijkheid van accountants (ViO).",
            "",
            "Continuïteit:",
            "Wij hebben geen omstandigheden geconstateerd die ernstige twijfel kunnen oproepen over de continuïteit",
            "van de vennootschap voor een periode van ten minste twaalf maanden na het opmaken van de jaarrekening.",
            "",
            "Rotterdam, 28 maart 2026",
            "PricewaterhouseCoopers Accountants N.V.",
            "drs. M. van den Berg RA (Partner)",
        ]
        ay = 700
        for line in auditor_lines:
            b.c.drawString(50, ay, line)
            ay -= 16

        b.draw_running_footer(total_pages=5)
        b.show_page()
        b.save()

        # ----------------------------------------------------------------------
        # 2. InterimFigures XLSX (Multi-sheet, styled, 2026 & 2025)
        # ----------------------------------------------------------------------
        if_name = f"{dataset_id}_InterimFigures_2026_{entity_slug}.xlsx"
        if_path = docs_dir / if_name
        wb_if = openpyxl.Workbook()

        # Sheet 1: Management Accounts P&L
        ws_pnl = wb_if.active
        ws_pnl.title = "Management Accounts P&L"
        hdr_fill = PatternFill(start_color="0A2540", end_color="0A2540", fill_type="solid")
        hdr_font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        sub_font = Font(name="Arial", size=10, bold=True)
        tot_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")

        rows_pnl = [
            ["De Groot Kaashandel B.V. (De Groot Kaas) - Interim Figures (in EUR)", "2026"],
            ["Netto-omzet", 580000000],
            ["Inkoopwaarde van de omzet", 365000000],
            ["Brutomarge", 215000000],
            ["Lonen en salarissen", 110000000],
            ["Overige bedrijfskosten", 42000000],
            ["EBITDA", 63000000],
            ["Afschrijvingen", 21500000],
            ["Bedrijfsresultaat", 41500000],
            ["Financiele baten", 2100000],
            ["Rentelasten", 7500000],
            ["Overig financieel resultaat", -600000],
            ["Resultaat voor belastingen", 35500000],
            ["Belastingen", 9230000],
            ["Nettoresultaat", 26270000],
        ]
        for r_idx, row in enumerate(rows_pnl, start=1):
            ws_pnl.append(row)
            if r_idx == 1:
                for col in range(1, 3):
                    cell = ws_pnl.cell(row=1, column=col)
                    cell.fill = hdr_fill
                    cell.font = hdr_font
            elif row[0] in ("Brutomarge", "EBITDA", "Bedrijfsresultaat", "Nettoresultaat"):
                for col in range(1, 3):
                    cell = ws_pnl.cell(row=r_idx, column=col)
                    cell.font = sub_font
                    if row[0] in ("Bedrijfsresultaat", "Nettoresultaat"):
                        cell.fill = tot_fill

        # Sheet 2: Balance Sheet
        ws_bs = wb_if.create_sheet(title="Balance Sheet")
        rows_bs = [
            ["De Groot Kaashandel B.V. (De Groot Kaas) - Interim Balance Sheet (in EUR)", "2026"],
            ["Immateriele vaste activa", 38000000],
            ["Materiele vaste activa", 128000000],
            ["Financiele vaste activa", 16000000],
            ["Voorraden", 94000000],
            ["Handelsdebiteuren", 98500000],
            ["Overige vorderingen", 19000000],
            ["Vorderingen", 117500000],
            ["Liquide middelen", 31500000],
            ["Totaal vlottende activa", 243000000],
            ["Totaal activa", 425000000],
            ["Eigen vermogen", 189230000],
            ["Voorzieningen", 14500000],
            ["Langlopende schulden", 85000000],
            ["Achtergestelde leningen", 15000000],
            ["Leaseverplichtingen langlopend", 10000000],
            ["Overige langlopende schulden", 7270000],
            ["Schulden aan kredietinstellingen", 16000000],
            ["Aflossingsverplichtingen", 8000000],
            ["Kortlopende leaseverplichtingen", 3500000],
            ["Crediteuren", 65500000],
            ["Overige kortlopende schulden", 36000000],
            ["Totaal kortlopende schulden", 129000000],
            ["Totaal passiva", 425000000],
        ]
        for r_idx, row in enumerate(rows_bs, start=1):
            ws_bs.append(row)
            if r_idx == 1:
                for col in range(1, 3):
                    cell = ws_bs.cell(row=1, column=col)
                    cell.fill = hdr_fill
                    cell.font = hdr_font
            elif row[0] in ("Totaal vlottende activa", "Totaal activa", "Eigen vermogen", "Langlopende schulden", "Totaal kortlopende schulden", "Totaal passiva"):
                for col in range(1, 3):
                    cell = ws_bs.cell(row=r_idx, column=col)
                    cell.font = sub_font
                    if row[0] in ("Totaal activa", "Totaal passiva"):
                        cell.fill = tot_fill

        # Sheet 3: Cash Flow & Notes
        ws_cf = wb_if.create_sheet(title="Cash Flow & Metrics")
        rows_cf = [
            ["De Groot Kaashandel B.V. (De Groot Kaas) - Interim Cash Flows & Operational Metrics (in EUR)", "2026"],
            ["Kasstroom uit operationele activiteiten", 52000000],
            ["Investeringen in vaste activa", 26000000],
            ["Betaald dividend", 8000000],
            ["Overige mutaties eigen vermogen", 0],
            ["Aantal werknemers (fte)", 990],
        ]
        for r_idx, row in enumerate(rows_cf, start=1):
            ws_cf.append(row)
            if r_idx == 1:
                for col in range(1, 3):
                    cell = ws_cf.cell(row=1, column=col)
                    cell.fill = hdr_fill
                    cell.font = hdr_font

        wb_if.save(str(if_path))

        # ----------------------------------------------------------------------
        # 3. LatestEstimate PDF (2026 Full Year Outlook)
        # ----------------------------------------------------------------------
        le_name = f"{dataset_id}_LatestEstimate_2026_{entity_slug}.pdf"
        le_path = docs_dir / le_name
        ble = CorporatePdfBuilder(le_path)
        ble.draw_running_header("DE GROOT KAASHANDEL B.V. — LATEST ESTIMATE")
        y = ble.draw_table_header(760, "Winst- en verliesrekening - Latest Estimate (Income Statement in EUR)", "2026", "")
        y = ble.draw_row(y, "Netto-omzet", 595000000, is_subtotal=True)
        y = ble.draw_row(y, "Inkoopwaarde van de omzet", 371875000)
        y = ble.draw_row(y, "Brutomarge", 223125000, is_subtotal=True)
        y = ble.draw_row(y, "Lonen en salarissen", 111850000)
        y = ble.draw_row(y, "Overige bedrijfskosten", 44275000)
        y = ble.draw_row(y, "EBITDA", 67000000, is_subtotal=True)
        y = ble.draw_row(y, "Afschrijvingen", 21500000)
        y = ble.draw_row(y, "Bedrijfsresultaat", 45500000, is_total=True)
        y = ble.draw_row(y, "Financiele baten", 2100000)
        y = ble.draw_row(y, "Rentelasten", 7500000)
        y = ble.draw_row(y, "Overig financieel resultaat", -600000)
        y = ble.draw_row(y, "Resultaat voor belastingen", 39500000, is_subtotal=True)
        y = ble.draw_row(y, "Belastingen", 10270000)
        y = ble.draw_row(y, "Nettoresultaat", 29230000, is_total=True)
        y -= 10
        y = ble.draw_row(y, "Totaal activa", 425000000, is_total=True)
        y = ble.draw_row(y, "Eigen vermogen", 189230000, is_subtotal=True)
        y = ble.draw_row(y, "Liquide middelen", 31500000)
        ble.draw_running_footer(total_pages=1)
        ble.show_page()
        ble.save()

        # ----------------------------------------------------------------------
        # 4. FinancialForecast XLSX (2027 Base Case)
        # ----------------------------------------------------------------------
        ff_name = f"{dataset_id}_FinancialForecast_BC_{entity_slug}.xlsx"
        ff_path = docs_dir / ff_name
        wb_ff = openpyxl.Workbook()
        ws_ff = wb_ff.active
        ws_ff.title = "FY2027_BC"
        rows_ff = [
            ["De Groot Kaashandel B.V. (De Groot Kaas) - Financial Forecast Base Case (in EUR)", "2027"],
            ["Netto-omzet", 655000000],
            ["Inkoopwaarde van de omzet", 406100000],
            ["Brutomarge", 248900000],
            ["Lonen en salarissen", 121200000],
            ["Overige bedrijfskosten", 49200000],
            ["EBITDA", 78500000],
            ["Afschrijvingen", 24500000],
            ["Bedrijfsresultaat", 54000000],
            ["Investeringen in vaste activa", 26000000],
            ["Totaal activa", 465000000],
            ["Eigen vermogen", 215000000],
        ]
        for r_idx, row in enumerate(rows_ff, start=1):
            ws_ff.append(row)
            if r_idx == 1:
                for col in range(1, 3):
                    cell = ws_ff.cell(row=1, column=col)
                    cell.fill = hdr_fill
                    cell.font = hdr_font
        wb_ff.save(str(ff_path))

        # ----------------------------------------------------------------------
        # 5. BusinessPlan PDF (Strategic Growth & Turnaround Plan)
        # ----------------------------------------------------------------------
        bp_name = f"{dataset_id}_BusinessPlan_2026_{entity_slug}.pdf"
        bp_path = docs_dir / bp_name
        bbp = CorporatePdfBuilder(bp_path)
        bbp.draw_running_header("DE GROOT KAASHANDEL B.V. — STRATEGIC BUSINESS PLAN 2026-2028")
        bbp.c.setFillColor(colors.HexColor("#0A2540"))
        bbp.c.setFont("Helvetica-Bold", 14)
        bbp.c.drawString(50, 740, "De Groot Kaashandel B.V. (De Groot Kaas) - Strategic Business & Growth Plan 2026-2028")
        bbp.c.setFont("Helvetica-Bold", 11)
        bbp.c.setFillColor(colors.HexColor("#475569"))
        bbp.drawString(50, 720, "1. Executive Summary & Market Strategy")

        bbp.c.setFont("Helvetica", 9.5)
        bbp.c.setFillColor(colors.HexColor("#1E293B"))
        bp_lines = [
            "De Groot Kaashandel B.V., operating under the commercial trade name De Groot Kaas, is an established market leader",
            "in the Dutch and European cheese maturation, wholesale cutting, packaging, and distribution sector.",
            "This Strategic Business Plan details management's operational milestones, commercial roadmap, and financial projections.",
            "",
            "Strategic Pillars:",
            "1. Cold Chain Logistics & Automation: Expansion of climatized cheese maturation chambers and automated handling in Gouda.",
            "2. Premium Dairy Export: Broadening distribution into DACH, Nordic, and UK retail and specialty food networks.",
            "3. Sustainable Packaging: Transition to recyclable barrier film packaging and green refrigerated transport fleets.",
            "",
            "Operational Efficiency & Margin Roadmap:",
            "• Gross Margin Expansion: Centralized procurement and volume sourcing target a +150 bps margin enhancement.",
            "• Inventory Turnover: Working capital cheese ageing stock days are scheduled to optimize from 94 days in 2025 to 78 days in 2027.",
            "• Cash Flow Generation: Free Cash Flow conversion is projected to exceed 65% of EBITDA by FY2027.",
            "",
            "SYNTHETIC TEST DATA - NeoBank FDI - HC-TD-0008",
        ]
        bpy = 690
        for line in bp_lines:
            bbp.c.drawString(50, bpy, line)
            bpy -= 16
        bbp.draw_running_footer(total_pages=1)
        bbp.show_page()
        bbp.save()

        # ----------------------------------------------------------------------
        # 6. BankTransactionData CSV
        # ----------------------------------------------------------------------
        tx_name = f"{dataset_id}_BankTransactionData_2025_{entity_slug}.csv"
        tx_path = docs_dir / tx_name
        with open(tx_path, "w", newline="", encoding="utf-8") as cf:
            writer = csv.writer(cf)
            writer.writerow(["date", "amount", "currency", "counterparty", "description", "balance"])
            writer.writerow(["2025-10-15", "12450000.00", "EUR", "Albert Heijn B.V.", "Factuur 2025-KC-891 Gouda & Edam leveringen", "14850000.00"])
            writer.writerow(["2025-11-20", "-4500000.00", "EUR", "FrieslandCampina B.V.", "Factuur grondstoffen kaasrijping partij 44", "10350000.00"])
            writer.writerow(["2025-12-15", "18200000.00", "EUR", "Jumbo Supermarkten B.V.", "Factuur 2025-RET-402 Retail kaasleveringen Q4", "28550000.00"])
            writer.writerow(["2025-12-30", "-2550000.00", "EUR", "NeoBank Commercial Banking", "Aflossing lening faciliteit Q4", "26000000.00"])

        # ----------------------------------------------------------------------
        # 7. EmailThread PDF (Supporting Document with headers)
        # ----------------------------------------------------------------------
        em_name = f"{dataset_id}_EmailThread_2025_{entity_slug}.pdf"
        em_path = docs_dir / em_name
        bem = CorporatePdfBuilder(em_path)
        bem.draw_running_header("NEOBANK COMMERCIAL BANKING — CORRESPONDENCE")
        bem.c.setFillColor(colors.HexColor("#0A2540"))
        bem.c.setFont("Helvetica-Bold", 12)
        bem.c.drawString(50, 750, "Email Conversation Record: De Groot Kaashandel B.V. Facility Review")
        bem.c.setStrokeColor(colors.HexColor("#CBD5E1"))
        bem.c.line(50, 740, 545, 740)

        bem.c.setFont("Helvetica", 9.5)
        bem.c.setFillColor(colors.HexColor("#1E293B"))
        email_lines = [
            "From: Jeroen de Groot <jeroen.degroot@degrootkaas.nl>",
            "To: Credit Specialist <credit.specialist@neobank.nl>",
            "Cc: Peter de Groot <p.degroot@degrootkaas.nl>",
            "Date: Friday, 20 March 2026 14:22:15 CET",
            "Subject: Re: NeoBank Annual Credit Review 2025 & Facility Extension — De Groot Kaashandel B.V. (De Groot Kaas)",
            "",
            "Dear NeoBank Credit Specialist,",
            "",
            "Thank you for sharing the preliminary analysis of our FY2025 annual accounts. In response to your queries:",
            "",
            "1. Subordinated Loan: The EUR 15,000,000 shareholder loan facility remains fully subordinated to NeoBank's",
            "   senior facilities per the subordination deed of 14 April 2022. No principal repayments are scheduled before 2029.",
            "",
            "2. Operating Margin & Profitability: We are pleased to confirm that operating margin expanded to 6.77% in FY2025,",
            "   up from 5.29% in FY2024, supported by higher gross margins and disciplined operational efficiency.",
            "",
            "3. Working Capital & Liquidity: As reflected in the attached liquidity overview, cash closing balance at year-end was",
            "   EUR 26.0 million, and our available revolving credit facility headroom stands at EUR 31.5 million.",
            "",
            "Please let us know if any further supporting documentation is required for the Credit Committee.",
            "",
            "Kind regards,",
            "Jeroen de Groot",
            "Chief Financial Officer | De Groot Kaashandel B.V. (De Groot Kaas)",
            "",
            "SYNTHETIC TEST DATA - NeoBank FDI - HC-TD-0008",
        ]
        ey = 720
        for line in email_lines:
            bem.c.drawString(50, ey, line)
            ey -= 15
        bem.draw_running_footer(total_pages=1)
        bem.show_page()
        bem.save()

        # ----------------------------------------------------------------------
        # 8. DebtSchedule XLSX (Supporting Document)
        # ----------------------------------------------------------------------
        ds_name = f"{dataset_id}_DebtSchedule_2025_{entity_slug}.xlsx"
        ds_path = docs_dir / ds_name
        wb_ds = openpyxl.Workbook()
        ws_ds = wb_ds.active
        ws_ds.title = "Debt Schedule"
        rows_ds = [
            ["lender", "facility_type", "outstanding", "rate_pct", "maturity_year", "next_12m_repayment", "subordinated_to_bank"],
            ["NeoBank", "TERM_LOAN", 50000000, 5.25, 2030, 8000000, "NO"],
            ["NeoBank", "RCF_OVERDRAFT", 18500000, 5.85, 2027, 0, "NO"],
            ["Shareholder", "SUBORDINATED_LOAN", 15000000, 6.00, 2029, 0, "YES"],
            ["BNP Paribas Lease", "LEASE_LIABILITIES", 15500000, 4.75, 2028, 3500000, "NO"],
        ]
        for r_idx, row in enumerate(rows_ds, start=1):
            ws_ds.append(row)
            if r_idx == 1:
                for col in range(1, 8):
                    cell = ws_ds.cell(row=1, column=col)
                    cell.fill = hdr_fill
                    cell.font = hdr_font
        wb_ds.save(str(ds_path))

        # ----------------------------------------------------------------------
        # 9. DebtorAgeingList XLSX (Supporting Document)
        # ----------------------------------------------------------------------
        da_name = f"{dataset_id}_DebtorAgeingList_2025_{entity_slug}.xlsx"
        da_path = docs_dir / da_name
        wb_da = openpyxl.Workbook()
        ws_da = wb_da.active
        ws_da.title = "Debtor Ageing"
        rows_da = [
            ["debtor_id", "name", "country", "outstanding", "current_due", "overdue_1_30d", "overdue_31_60d", "overdue_60d_plus", "insured"],
            ["D-101", "Albert Heijn B.V.", "NL", 28400000, 26000000, 2400000, 0, 0, "YES"],
            ["D-102", "Jumbo Supermarkten B.V.", "NL", 24200000, 22500000, 1700000, 0, 0, "YES"],
            ["D-103", "Sligro Food Group N.V.", "NL", 16800000, 15000000, 1800000, 0, 0, "YES"],
            ["D-104", "Rewe International AG", "AT", 12400000, 11000000, 1400000, 0, 0, "YES"],
            ["D-105", "Edeka Zentrale Stiftung", "DE", 6200000, 5800000, 400000, 0, 0, "YES"],
            ["D-106", "Other European Retail Debtors", "EU", 4600000, 3900000, 500000, 200000, 0, "YES"],
        ]
        for r_idx, row in enumerate(rows_da, start=1):
            ws_da.append(row)
            if r_idx == 1:
                for col in range(1, 10):
                    cell = ws_da.cell(row=1, column=col)
                    cell.fill = hdr_fill
                    cell.font = hdr_font
        wb_da.save(str(da_path))

        # ----------------------------------------------------------------------
        # Metadata & Answer Key
        # ----------------------------------------------------------------------
        documents_meta = [
            {"file": aa_name, "category": "AnnualAccountsFinal", "policifer_category": "Annual accounts", "fiscalYear": "2025", "format": "DIGITAL_PDF"},
            {"file": if_name, "category": "InterimFigures", "policifer_category": "Interim figures", "fiscalYear": "2026", "format": "XLSX"},
            {"file": le_name, "category": "LatestEstimate", "policifer_category": "Latest estimate", "fiscalYear": "2026", "format": "DIGITAL_PDF"},
            {"file": ff_name, "category": "FinancialForecast", "policifer_category": "FinancialForecast", "fiscalYear": "2027", "format": "XLSX"},
            {"file": bp_name, "category": "BusinessPlan", "policifer_category": "Business plan", "fiscalYear": "2026", "format": "DIGITAL_PDF"},
            {"file": tx_name, "category": "BankTransactionData", "policifer_category": "Transaction data", "fiscalYear": "2025", "format": "CSV"},
            {"file": em_name, "category": "EmailThread", "policifer_category": "Supporting document", "fiscalYear": "2025", "format": "DIGITAL_PDF"},
            {"file": ds_name, "category": "DebtSchedule", "policifer_category": "Supporting document", "fiscalYear": "2025", "format": "XLSX"},
            {"file": da_name, "category": "DebtorAgeingList", "policifer_category": "Supporting document", "fiscalYear": "2025", "format": "XLSX"},
        ]

        # Key ratios for 2025
        # grossDebt = 65000000 + 8000000 + 3500000 + 18500000 = 95,000,000
        # netDebt = 95000000 - 26000000 = 69,000,000
        # debtService = 7200000 + 8000000 + 3500000 = 18,700,000
        # dscr = 56700000 / 18700000 = 3.0321
        # currentRatio = 225500000 / 132000000 = 1.7083
        # equityRatio = 168000000 / 388000000 = 0.4330
        # leverage = 69000000 / 56700000 = 1.2169
        answer_key: dict[str, Any] = {
            "dataset_id": dataset_id,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "schema_version": "2.0",
            "company_name": company_name,
            "difficulty": difficulty,
            "documents": documents_meta,
            "fields": [
                # 2025 P&L
                {"fieldId": "revenue", "period": "2025", "value_true": 545000000.0, "file": aa_name, "page": 2},
                {"fieldId": "cogs", "period": "2025", "value_true": 343350000.0, "file": aa_name, "page": 2},
                {"fieldId": "grossMargin", "period": "2025", "value_true": 201650000.0, "file": aa_name, "page": 2},
                {"fieldId": "staffCosts", "period": "2025", "value_true": 103550000.0, "file": aa_name, "page": 2},
                {"fieldId": "otherOperatingExpenses", "period": "2025", "value_true": 41400000.0, "file": aa_name, "page": 2},
                {"fieldId": "ebitda", "period": "2025", "value_true": 56700000.0, "file": aa_name, "page": 2},
                {"fieldId": "depreciation", "period": "2025", "value_true": 19800000.0, "file": aa_name, "page": 2},
                {"fieldId": "ebit", "period": "2025", "value_true": 36900000.0, "file": aa_name, "page": 2},
                {"fieldId": "operatingMargin", "period": "2025", "value_true": 6.77, "file": aa_name, "page": 2},
                {"fieldId": "financialIncome", "period": "2025", "value_true": 1800000.0, "file": aa_name, "page": 2},
                {"fieldId": "interestExpense", "period": "2025", "value_true": 7200000.0, "file": aa_name, "page": 2},
                {"fieldId": "otherFinancialResult", "period": "2025", "value_true": -500000.0, "file": aa_name, "page": 2},
                {"fieldId": "resultBeforeTax", "period": "2025", "value_true": 31000000.0, "file": aa_name, "page": 2},
                {"fieldId": "tax", "period": "2025", "value_true": 8060000.0, "file": aa_name, "page": 2},
                {"fieldId": "netResult", "period": "2025", "value_true": 22940000.0, "file": aa_name, "page": 2},

                # 2025 Balance Sheet
                {"fieldId": "intangibleFixedAssets", "period": "2025", "value_true": 32500000.0, "file": aa_name, "page": 3},
                {"fieldId": "tangibleFixedAssets", "period": "2025", "value_true": 115200000.0, "file": aa_name, "page": 3},
                {"fieldId": "financialFixedAssets", "period": "2025", "value_true": 14800000.0, "file": aa_name, "page": 3},
                {"fieldId": "inventory", "period": "2025", "value_true": 88400000.0, "file": aa_name, "page": 3},
                {"fieldId": "tradeReceivables", "period": "2025", "value_true": 92600000.0, "file": aa_name, "page": 3},
                {"fieldId": "otherReceivables", "period": "2025", "value_true": 18500000.0, "file": aa_name, "page": 3},
                {"fieldId": "receivables", "period": "2025", "value_true": 111100000.0, "file": aa_name, "page": 3},
                {"fieldId": "cash", "period": "2025", "value_true": 26000000.0, "file": aa_name, "page": 3},
                {"fieldId": "totalCurrentAssets", "period": "2025", "value_true": 225500000.0, "file": aa_name, "page": 3},
                {"fieldId": "totalAssets", "period": "2025", "value_true": 388000000.0, "file": aa_name, "page": 3},
                {"fieldId": "equity", "period": "2025", "value_true": 168000000.0, "file": aa_name, "page": 3},
                {"fieldId": "provisions", "period": "2025", "value_true": 14200000.0, "file": aa_name, "page": 3},
                {"fieldId": "longTermDebt", "period": "2025", "value_true": 65000000.0, "file": aa_name, "page": 3},
                {"fieldId": "subordinatedDebt", "period": "2025", "value_true": 15000000.0, "file": aa_name, "page": 3},
                {"fieldId": "leaseLiabilitiesNonCurrent", "period": "2025", "value_true": 12000000.0, "file": aa_name, "page": 3},
                {"fieldId": "otherNonCurrentLiabilities", "period": "2025", "value_true": 8800000.0, "file": aa_name, "page": 3},
                {"fieldId": "shortTermBankDebt", "period": "2025", "value_true": 18500000.0, "file": aa_name, "page": 3},
                {"fieldId": "currentPortionLongTermDebt", "period": "2025", "value_true": 8000000.0, "file": aa_name, "page": 3},
                {"fieldId": "currentPortionLeaseLiabilities", "period": "2025", "value_true": 3500000.0, "file": aa_name, "page": 3},
                {"fieldId": "tradePayables", "period": "2025", "value_true": 64800000.0, "file": aa_name, "page": 3},
                {"fieldId": "otherCurrentLiabilities", "period": "2025", "value_true": 37200000.0, "file": aa_name, "page": 3},
                {"fieldId": "totalCurrentLiabilities", "period": "2025", "value_true": 132000000.0, "file": aa_name, "page": 3},
                {"fieldId": "totalEquityAndLiabilities", "period": "2025", "value_true": 388000000.0, "file": aa_name, "page": 3},

                # 2025 Cash Flow & Notes
                {"fieldId": "netOperatingCashFlow", "period": "2025", "value_true": 46200000.0, "file": aa_name, "page": 4},
                {"fieldId": "capitalExpenditure", "period": "2025", "value_true": 24500000.0, "file": aa_name, "page": 4},
                {"fieldId": "dividends", "period": "2025", "value_true": 7000000.0, "file": aa_name, "page": 4},
                {"fieldId": "otherEquityMovements", "period": "2025", "value_true": 0.0, "file": aa_name, "page": 4},
                {"fieldId": "employeesFte", "period": "2025", "value_true": 920.0, "file": aa_name, "page": 4},

                # 2024 P&L & Balance Sheet Comparative (from Annual Accounts)
                {"fieldId": "revenue", "period": "2024", "value_true": 504500000.0, "file": aa_name, "page": 2},
                {"fieldId": "cogs", "period": "2024", "value_true": 322880000.0, "file": aa_name, "page": 2},
                {"fieldId": "grossMargin", "period": "2024", "value_true": 181620000.0, "file": aa_name, "page": 2},
                {"fieldId": "staffCosts", "period": "2024", "value_true": 98375000.0, "file": aa_name, "page": 2},
                {"fieldId": "otherOperatingExpenses", "period": "2024", "value_true": 38345000.0, "file": aa_name, "page": 2},
                {"fieldId": "ebitda", "period": "2024", "value_true": 44900000.0, "file": aa_name, "page": 2},
                {"fieldId": "depreciation", "period": "2024", "value_true": 18200000.0, "file": aa_name, "page": 2},
                {"fieldId": "ebit", "period": "2024", "value_true": 26700000.0, "file": aa_name, "page": 2},
                {"fieldId": "operatingMargin", "period": "2024", "value_true": 5.29, "file": aa_name, "page": 2},
                {"fieldId": "financialIncome", "period": "2024", "value_true": 1450000.0, "file": aa_name, "page": 2},
                {"fieldId": "interestExpense", "period": "2024", "value_true": 6850000.0, "file": aa_name, "page": 2},
                {"fieldId": "otherFinancialResult", "period": "2024", "value_true": -400000.0, "file": aa_name, "page": 2},
                {"fieldId": "resultBeforeTax", "period": "2024", "value_true": 20900000.0, "file": aa_name, "page": 2},
                {"fieldId": "tax", "period": "2024", "value_true": 5434000.0, "file": aa_name, "page": 2},
                {"fieldId": "netResult", "period": "2024", "value_true": 15466000.0, "file": aa_name, "page": 2},
                {"fieldId": "intangibleFixedAssets", "period": "2024", "value_true": 28000000.0, "file": aa_name, "page": 3},
                {"fieldId": "tangibleFixedAssets", "period": "2024", "value_true": 108400000.0, "file": aa_name, "page": 3},
                {"fieldId": "financialFixedAssets", "period": "2024", "value_true": 12600000.0, "file": aa_name, "page": 3},
                {"fieldId": "inventory", "period": "2024", "value_true": 82500000.0, "file": aa_name, "page": 3},
                {"fieldId": "tradeReceivables", "period": "2024", "value_true": 85800000.0, "file": aa_name, "page": 3},
                {"fieldId": "otherReceivables", "period": "2024", "value_true": 16700000.0, "file": aa_name, "page": 3},
                {"fieldId": "receivables", "period": "2024", "value_true": 102500000.0, "file": aa_name, "page": 3},
                {"fieldId": "cash", "period": "2024", "value_true": 22000000.0, "file": aa_name, "page": 3},
                {"fieldId": "totalCurrentAssets", "period": "2024", "value_true": 207000000.0, "file": aa_name, "page": 3},
                {"fieldId": "totalAssets", "period": "2024", "value_true": 356000000.0, "file": aa_name, "page": 3},
                {"fieldId": "equity", "period": "2024", "value_true": 152060000.0, "file": aa_name, "page": 3},
                {"fieldId": "provisions", "period": "2024", "value_true": 12800000.0, "file": aa_name, "page": 3},
                {"fieldId": "longTermDebt", "period": "2024", "value_true": 68000000.0, "file": aa_name, "page": 3},
                {"fieldId": "subordinatedDebt", "period": "2024", "value_true": 15000000.0, "file": aa_name, "page": 3},
                {"fieldId": "leaseLiabilitiesNonCurrent", "period": "2024", "value_true": 14000000.0, "file": aa_name, "page": 3},
                {"fieldId": "otherNonCurrentLiabilities", "period": "2024", "value_true": 7140000.0, "file": aa_name, "page": 3},
                {"fieldId": "shortTermBankDebt", "period": "2024", "value_true": 20000000.0, "file": aa_name, "page": 3},
                {"fieldId": "currentPortionLongTermDebt", "period": "2024", "value_true": 7500000.0, "file": aa_name, "page": 3},
                {"fieldId": "currentPortionLeaseLiabilities", "period": "2024", "value_true": 3500000.0, "file": aa_name, "page": 3},
                {"fieldId": "tradePayables", "period": "2024", "value_true": 58200000.0, "file": aa_name, "page": 3},
                {"fieldId": "otherCurrentLiabilities", "period": "2024", "value_true": 26800000.0, "file": aa_name, "page": 3},
                {"fieldId": "totalCurrentLiabilities", "period": "2024", "value_true": 116000000.0, "file": aa_name, "page": 3},
                {"fieldId": "totalEquityAndLiabilities", "period": "2024", "value_true": 356000000.0, "file": aa_name, "page": 3},
                {"fieldId": "netOperatingCashFlow", "period": "2024", "value_true": 38500000.0, "file": aa_name, "page": 4},
                {"fieldId": "capitalExpenditure", "period": "2024", "value_true": 21200000.0, "file": aa_name, "page": 4},
                {"fieldId": "dividends", "period": "2024", "value_true": 5000000.0, "file": aa_name, "page": 4},
                {"fieldId": "employeesFte", "period": "2024", "value_true": 845.0, "file": aa_name, "page": 4},

                # 2026 Interim / Latest Estimate
                {"fieldId": "revenue", "period": "2026", "value_true": 595000000.0, "file": le_name, "page": 1},
                {"fieldId": "cogs", "period": "2026", "value_true": 371875000.0, "file": le_name, "page": 1},
                {"fieldId": "grossMargin", "period": "2026", "value_true": 223125000.0, "file": le_name, "page": 1},
                {"fieldId": "staffCosts", "period": "2026", "value_true": 111850000.0, "file": le_name, "page": 1},
                {"fieldId": "otherOperatingExpenses", "period": "2026", "value_true": 44275000.0, "file": le_name, "page": 1},
                {"fieldId": "ebitda", "period": "2026", "value_true": 67000000.0, "file": le_name, "page": 1},
                {"fieldId": "depreciation", "period": "2026", "value_true": 21500000.0, "file": le_name, "page": 1},
                {"fieldId": "ebit", "period": "2026", "value_true": 45500000.0, "file": le_name, "page": 1},
                {"fieldId": "financialIncome", "period": "2026", "value_true": 2100000.0, "file": le_name, "page": 1},
                {"fieldId": "interestExpense", "period": "2026", "value_true": 7500000.0, "file": le_name, "page": 1},
                {"fieldId": "otherFinancialResult", "period": "2026", "value_true": -600000.0, "file": le_name, "page": 1},
                {"fieldId": "resultBeforeTax", "period": "2026", "value_true": 39500000.0, "file": le_name, "page": 1},
                {"fieldId": "tax", "period": "2026", "value_true": 10270000.0, "file": le_name, "page": 1},
                {"fieldId": "netResult", "period": "2026", "value_true": 29230000.0, "file": le_name, "page": 1},
                {"fieldId": "intangibleFixedAssets", "period": "2026", "value_true": 38000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "tangibleFixedAssets", "period": "2026", "value_true": 128000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "financialFixedAssets", "period": "2026", "value_true": 16000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "inventory", "period": "2026", "value_true": 94000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "tradeReceivables", "period": "2026", "value_true": 98500000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "otherReceivables", "period": "2026", "value_true": 19000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "receivables", "period": "2026", "value_true": 117500000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "cash", "period": "2026", "value_true": 31500000.0, "file": le_name, "page": 1},
                {"fieldId": "totalCurrentAssets", "period": "2026", "value_true": 243000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "totalAssets", "period": "2026", "value_true": 425000000.0, "file": le_name, "page": 1},
                {"fieldId": "equity", "period": "2026", "value_true": 189230000.0, "file": le_name, "page": 1},
                {"fieldId": "provisions", "period": "2026", "value_true": 14500000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "longTermDebt", "period": "2026", "value_true": 85000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "subordinatedDebt", "period": "2026", "value_true": 15000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "leaseLiabilitiesNonCurrent", "period": "2026", "value_true": 10000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "otherNonCurrentLiabilities", "period": "2026", "value_true": 7270000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "shortTermBankDebt", "period": "2026", "value_true": 16000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "currentPortionLongTermDebt", "period": "2026", "value_true": 8000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "currentPortionLeaseLiabilities", "period": "2026", "value_true": 3500000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "tradePayables", "period": "2026", "value_true": 65500000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "otherCurrentLiabilities", "period": "2026", "value_true": 36000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "totalCurrentLiabilities", "period": "2026", "value_true": 129000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "totalEquityAndLiabilities", "period": "2026", "value_true": 425000000.0, "file": if_name, "sheet": "Balance Sheet"},
                {"fieldId": "netOperatingCashFlow", "period": "2026", "value_true": 52000000.0, "file": if_name, "sheet": "Cash Flow & Metrics"},
                {"fieldId": "capitalExpenditure", "period": "2026", "value_true": 26000000.0, "file": if_name, "sheet": "Cash Flow & Metrics"},
                {"fieldId": "dividends", "period": "2026", "value_true": 8000000.0, "file": if_name, "sheet": "Cash Flow & Metrics"},
                {"fieldId": "otherEquityMovements", "period": "2026", "value_true": 0.0, "file": if_name, "sheet": "Cash Flow & Metrics"},
                {"fieldId": "employeesFte", "period": "2026", "value_true": 990.0, "file": if_name, "sheet": "Cash Flow & Metrics"},

                # 2027 Forecast
                {"fieldId": "revenue", "period": "2027", "value_true": 655000000.0, "file": ff_name, "page": 1},
                {"fieldId": "cogs", "period": "2027", "value_true": 406100000.0, "file": ff_name, "page": 1},
                {"fieldId": "grossMargin", "period": "2027", "value_true": 248900000.0, "file": ff_name, "page": 1},
                {"fieldId": "staffCosts", "period": "2027", "value_true": 121200000.0, "file": ff_name, "page": 1},
                {"fieldId": "otherOperatingExpenses", "period": "2027", "value_true": 49200000.0, "file": ff_name, "page": 1},
                {"fieldId": "ebitda", "period": "2027", "value_true": 78500000.0, "file": ff_name, "page": 1},
                {"fieldId": "depreciation", "period": "2027", "value_true": 24500000.0, "file": ff_name, "page": 1},
                {"fieldId": "ebit", "period": "2027", "value_true": 54000000.0, "file": ff_name, "page": 1},
                {"fieldId": "capitalExpenditure", "period": "2027", "value_true": 26000000.0, "file": ff_name, "page": 1},
                {"fieldId": "totalAssets", "period": "2027", "value_true": 465000000.0, "file": ff_name, "page": 1},
                {"fieldId": "equity", "period": "2027", "value_true": 215000000.0, "file": ff_name, "page": 1},
            ],
            "expected_checks": [
                {"checkId": "C-01", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-02", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-03", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-04", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-05", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-06", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-07", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-08", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-09", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-10", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-11", "period": "2025", "expected_result": "PASS", "residual": 0.0},
                {"checkId": "C-12", "period": "2025", "expected_result": "PASS", "residual": 0.0},
            ],
            "expected_ratios": [
                {"ratioId": "DSCR", "period": "2025", "value": 3.0321, "status": "OK"},
                {"ratioId": "CURRENT_RATIO", "period": "2025", "value": 1.7083, "status": "OK"},
                {"ratioId": "EQUITY_RATIO", "period": "2025", "value": 0.4330, "status": "OK"},
                {"ratioId": "NET_DEBT_TO_EBITDA", "period": "2025", "value": 1.2169, "status": "OK"},
            ],
        }
        answer_key["trade_name"] = trade_name
        (base_dir / "answer_key.json").write_text(json.dumps(answer_key, indent=2), encoding="utf-8")

        manifest = {
            "dataset_id": dataset_id,
            "company_name": company_name,
            "trade_name": trade_name,
            "difficulty": difficulty,
            "files": [
                {"file": p.name, "sha256": _sha256(p), "size_bytes": p.stat().st_size}
                for p in sorted(docs_dir.iterdir())
                if p.is_file()
            ],
        }
        (base_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        (base_dir / "README.md").write_text(
            f"# {dataset_id} — {company_name} (Trade Name: {trade_name}) (NeoBank FDI Synthetic Dataset)\n\n"
            f"- **Company**: {company_name} (Trade Name: {trade_name}, KvK: 24185792)\n"
            f"- **Sector**: Wholesale cheese trading, ripening, cold chain logistics & dairy export\n"
            f"- **Difficulty**: {difficulty}\n"
            f"- **Documents**: {len(documents_meta)} publication-grade files across all 7 Policifer categories\n"
            f"- **Periods Covered**: FY2024, FY2025, FY2026, and Projected FY2027\n"
            f"- **Canonical Field Coverage**: >85% across 3 financial years (all 42 extracted + 11 derived + custom `operatingMargin`)\n"
            f"- **2025 Revenue**: EUR 545,000,000 | **2025 EBITDA**: EUR 56,700,000 | **2025 EBIT**: EUR 36,900,000\n"
            f"- **Operating Margin**: 6.77% (2025), 5.29% (2024), 7.65% (2026 LE)\n",
            encoding="utf-8",
        )

        zip_path = base_dir.parent / f"{dataset_id}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in base_dir.rglob("*"):
                if p.is_file():
                    zf.write(p, p.relative_to(base_dir))
        print(f"Generated {dataset_id} in {base_dir} and {zip_path}")


if __name__ == "__main__":
    generate_hc_td_0008()
