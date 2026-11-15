"""
table_extractor.py

Extracts financial tables, rows, and canonical field values from PDF statement pages.
Stores structured tables in fin.fin_tables, fin.fin_table_rows, and fin.field_values.
"""

import json
import logging
import re
from pathlib import Path
from typing import Any, Optional
import psycopg
from psycopg.rows import dict_row

from src.fin.extraction.scale_period import ScalePeriodExtractor, normalize_period, parse_numeric_cell
from src.fin.mapping.preprocess import LabelPreprocessor
from src.fin.mapping.prematch import SynonymMatcher
from src.fin.mapping.assemble import ValueAssembler

logger = logging.getLogger(__name__)

NUM_TOKEN_REGEX = r"(?:-?\d[\d\.,]*|-|—|–|\(\d[\d\.,]*\))"

class FinancialTableExtractor:
    def __init__(
        self,
        db_url: str,
        country: str = "nl",
        gaap: str = "dutchgaap",
        use_lite_llm: bool = True,
        tenant_id: str = "default",
        document_category: Optional[str] = None,
    ):
        self.db_url = db_url
        self.country = country
        self.gaap = gaap
        self.use_lite_llm = use_lite_llm
        self.tenant_id = tenant_id
        self.document_category = document_category
        self.scale_extractor = ScalePeriodExtractor()
        self.label_prep = LabelPreprocessor()
        self.matcher = SynonymMatcher(
            country=country,
            gaap=gaap,
            use_lite_llm=use_lite_llm,
            tenant_id=tenant_id,
            document_category=document_category,
        )
        self.assembler = ValueAssembler(tenant_id=tenant_id)

    def extract_from_document(
        self,
        document_id: str,
        pdf_path: Path,
        statement_pages: dict[int, dict],
        language: str = "nl",
        case_id: Optional[str] = None,
    ) -> list[dict]:
        """
        Scans all candidate statement pages/sheets, extracts tables, matches canonical rows,
        and persists into fin.fin_tables, fin.fin_table_rows, and fin.field_values.
        Supports PDF (.pdf), Excel (.xlsx/.xls), and CSV (.csv).
        Skips statement-table extraction for narrative Supporting documents (e.g. email threads, transcripts).
        Returns list of extracted field values.
        """
        suffix = pdf_path.suffix.lower()

        # Supporting narrative documents (email threads, meeting transcripts, waivers) skip statement extraction
        if self.document_category == "Supporting document" and suffix in (".pdf", ".eml", ".msg", ".txt"):
            logger.info(
                f"Skipping statement-table extraction for narrative supporting document '{pdf_path.name}'"
            )
            return []

        if suffix in (".xlsx", ".xls"):
            return self._extract_from_xlsx(
                document_id=document_id,
                xlsx_path=pdf_path,
                language=language,
                case_id=case_id,
            )

        if suffix == ".csv":
            return self._extract_from_csv(
                document_id=document_id,
                csv_path=pdf_path,
                language=language,
            )

        if suffix in (".eml", ".msg", ".txt"):
            return []

        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        all_extracted_values = []

        # Sort pages
        sorted_pnos = sorted(statement_pages.keys())

        # Identify candidate pages: either flagged statement pages or pages containing tables
        target_pages = []
        for pno in sorted_pnos:
            st_type = statement_pages[pno].get("page_type", "OTHER")
            if st_type in ("BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW", "NOTES"):
                target_pages.append((pno, st_type))

        # If few or no statement pages found (e.g. trading update / press release), scan all pages
        if len(target_pages) < 2:
            for p_idx, page in enumerate(reader.pages):
                pno = p_idx + 1
                txt = (page.extract_text() or "").lower()
                if any(kw in txt for kw in ("revenue", "omzet", "ebitda", "gross margin", "brutomarge", "inventories", "voorraden")):
                    if not any(tp[0] == pno for tp in target_pages):
                        target_pages.append((pno, "INCOME_STATEMENT" if "revenue" in txt or "omzet" in txt else "BALANCE_SHEET"))

        table_idx = 1
        for pno, st_type in target_pages:
            if pno > len(reader.pages):
                continue

            page_text = reader.pages[pno - 1].extract_text() or ""
            if len(page_text.strip()) < 50:
                continue

            table_ref = f"T{table_idx:02d}"
            extracted = self._extract_page_table(
                document_id=document_id,
                page_no=pno,
                page_text=page_text,
                statement_type=st_type,
                table_ref=table_ref,
                language=language
            )
            if extracted:
                all_extracted_values.extend(extracted)
                table_idx += 1


        return all_extracted_values

    def _extract_page_table(
        self,
        document_id: str,
        page_no: int,
        page_text: str,
        statement_type: str,
        table_ref: str,
        language: str = "nl"
    ) -> list[dict]:
        """
        Parses a single statement page and persists table and field values.
        """
        lines = [l.strip() for l in page_text.split("\n") if l.strip()]
        if not lines:
            return []

        # 1. Detect Scale & Currency
        header_sample = "\n".join(lines[:12])
        scale = self.scale_extractor.detect_scale(header_sample, use_slm=False)
        currency = "EUR"

        # 2. Detect Periods
        detected_periods = []
        header_line_idx = -1
        for idx, l in enumerate(lines[:12]):
            # Years e.g. 2025, 2024, 31-12-2024, 2024 FY
            matches = re.findall(r"\b(?:31-12-)?(202\d)\b", l)
            if len(matches) >= 2:
                detected_periods = [normalize_period(m) for m in matches]
                header_line_idx = idx
                break
            elif len(matches) == 1 and not detected_periods:
                detected_periods = [normalize_period(matches[0])]
                header_line_idx = idx

        if not detected_periods:
            detected_periods = ["2025", "2024"] if "2025" in header_sample else ["2024", "2023"]

        # Ensure max 2 primary comparison periods (current, prior)
        periods = detected_periods[:2]

        # 3. Merge multi-line labels and parse rows
        parsed_rows = []
        pending_label_part = ""

        row_pattern_2vals = re.compile(rf"^(.*?)\s+({NUM_TOKEN_REGEX})\s+({NUM_TOKEN_REGEX})\s*$")
        row_pattern_1val = re.compile(rf"^(.*?)\s+({NUM_TOKEN_REGEX})\s*$")

        for l in lines[header_line_idx + 1:]:
            # Try 2 values first
            m2 = row_pattern_2vals.match(l)
            if m2:
                raw_label, v1_str, v2_str = m2.groups()
                full_label = f"{pending_label_part} {raw_label}".strip() if pending_label_part else raw_label
                pending_label_part = ""

                val1 = parse_numeric_cell(v1_str, language=language)
                val2 = parse_numeric_cell(v2_str, language=language)

                norm_l, orig_l, notes = self.label_prep.clean_label(full_label)
                if not norm_l or len(norm_l) < 2:
                    continue

                parsed_rows.append({
                    "orig_label": orig_l,
                    "norm_label": norm_l,
                    "note_ref": notes[0] if notes else None,
                    "values": {periods[0]: val1, periods[1]: val2} if len(periods) >= 2 else {periods[0]: val1}
                })
                continue

            # Try 1 value
            m1 = row_pattern_1val.match(l)
            if m1:
                raw_label, v1_str = m1.groups()
                full_label = f"{pending_label_part} {raw_label}".strip() if pending_label_part else raw_label
                pending_label_part = ""

                val1 = parse_numeric_cell(v1_str, language=language)
                norm_l, orig_l, notes = self.label_prep.clean_label(full_label)
                if not norm_l or len(norm_l) < 2:
                    continue

                parsed_rows.append({
                    "orig_label": orig_l,
                    "norm_label": norm_l,
                    "note_ref": notes[0] if notes else None,
                    "values": {periods[0]: val1}
                })
                continue

            # If no numbers, it might be a multi-line label prefix
            if len(l) > 3 and not re.search(r"\b(?:pagina|page|jaarverslag|blz)\b", l.lower()):
                pending_label_part = f"{pending_label_part} {l}".strip()

        if not parsed_rows:
            return []

        # 4. Save Table to fin.fin_tables
        valid_statement_types = {"BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW", "NOTES_TABLE", "OTHER"}
        db_statement_type = "NOTES_TABLE" if statement_type == "NOTES" else statement_type
        if db_statement_type not in valid_statement_types:
            db_statement_type = "OTHER"

        table_id = None
        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO fin.fin_tables (
                        document_id, table_ref, statement_type, pages, scale, currency, periods
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (document_id, table_ref)
                    DO UPDATE SET scale = EXCLUDED.scale, periods = EXCLUDED.periods
                    RETURNING id::text
                    """,
                    (document_id, table_ref, db_statement_type, [page_no], scale, currency, periods),
                )
                table_id = cur.fetchone()["id"]

                # 5. Process Rows & Match Fields
                extracted_values = []
                for r_idx, r in enumerate(parsed_rows):
                    row_ref = f"R{r_idx + 1:02d}"
                    is_sub = self.label_prep.detect_subtotal(r["norm_label"], r["values"])

                    cur.execute(
                        """
                        INSERT INTO fin.fin_table_rows (
                            table_id, row_ref, label_orig, label_norm, is_subtotal, note_ref, values
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (table_id, row_ref)
                        DO UPDATE SET values = EXCLUDED.values, label_norm = EXCLUDED.label_norm
                        RETURNING id::text
                        """,
                        (table_id, row_ref, r["orig_label"], r["norm_label"], is_sub, r["note_ref"], json.dumps(r["values"])),
                    )
                    row_db_id = cur.fetchone()["id"]

                    # Field Matching: Try exact dictionary
                    field_id, conf = self.matcher.match_row(r["norm_label"])
                    method = "SYNONYM"

                    # If not matched and Lite LLM enabled, check SLM
                    if not field_id and self.use_lite_llm and not is_sub:
                        field_id, conf = self.matcher.match_row_with_slm(r["norm_label"])
                        if field_id:
                            method = "LLM"

                    if field_id:
                        from src.fin.mapping.assemble import resolve_field_alias
                        field_id, _ = resolve_field_alias(field_id)
                        if field_id == "netDebt":
                            field_id = "netDebt.reported_value"
                        field_attrs = {}
                        if field_id == "ebitda":
                            field_attrs["ebitda_source"] = "REPORTED"

                        for period_val, raw_num in r["values"].items():
                            if raw_num is not None:
                                assembled_val = self.assembler.assemble_value(
                                    raw_value=raw_num,
                                    field_id=field_id,
                                    statement_type=statement_type,
                                    scale=scale,
                                )

                                cur.execute(
                                    """
                                    INSERT INTO fin.field_values (
                                        document_id, field_id, period, value, unit, scale,
                                        currency, source_page, source_table_ref, source_rows,
                                        source_label, confidence, method, attributes
                                    )
                                    VALUES (%s, %s, %s, %s, 'EUR', %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                                    ON CONFLICT (document_id, field_id, period)
                                    DO UPDATE SET
                                        value = EXCLUDED.value,
                                        scale = EXCLUDED.scale,
                                        confidence = EXCLUDED.confidence,
                                        method = EXCLUDED.method,
                                        attributes = EXCLUDED.attributes
                                    """,
                                    (
                                        document_id,
                                        field_id,
                                        period_val,
                                        assembled_val,
                                        scale,
                                        currency,
                                        page_no,
                                        table_ref,
                                        [row_ref],
                                        r["orig_label"],
                                        conf,
                                        method,
                                        json.dumps(field_attrs),
                                    ),
                                )
                                extracted_values.append({
                                    "field_id": field_id,
                                    "period": period_val,
                                    "value": assembled_val,
                                    "page": page_no,
                                    "method": method,
                                    "label": r["orig_label"],
                                })

                conn.commit()

        return extracted_values

    def _extract_from_xlsx(
        self,
        document_id: str,
        xlsx_path: Path,
        language: str = "nl",
        case_id: Optional[str] = None,
    ) -> list[dict]:
        """
        Extracts financial statement rows or supporting schedule case inputs (DebtorAgeingList, DebtSchedule)
        from an Excel (.xlsx) workbook.
        """
        import openpyxl

        wb = openpyxl.load_workbook(str(xlsx_path), data_only=True)
        fname_norm = re.sub(r"([a-z])([A-Z])", r"\1 \2", xlsx_path.stem).lower()
        all_extracted: list[dict] = []

        # G5: Supporting schedule extraction (DebtorAgeingList / DebtSchedule)
        if any(k in fname_norm for k in ("debtor ageing", "debtor aging", "ageing list", "aging list", "debiteuren")):
            extracted = self._extract_debtor_ageing_xlsx(document_id, wb, xlsx_path.name, case_id)
            wb.close()
            return extracted

        if any(k in fname_norm for k in ("debt schedule", "lease schedule", "repayment schedule", "leningoverzicht")):
            extracted = self._extract_debt_schedule_xlsx(document_id, wb, xlsx_path.name, case_id)
            wb.close()
            return extracted

        # Financial Statement / Interim / Forecast XLSX sheets
        for s_idx, sheet_name in enumerate(wb.sheetnames):
            ws = wb[sheet_name]
            rows_raw = list(ws.iter_rows(values_only=True))
            if not rows_raw:
                continue

            # Convert sheet rows into text lines compatible with _extract_page_table
            # Also detect sheet-level period & scenario (e.g. "FY2026_BC", "Interim 2027")
            sheet_year_match = re.search(r"(202\d)", sheet_name)
            sheet_scenario_match = re.search(r"_(BC|MC|BE|WC)\b", sheet_name, re.IGNORECASE)
            sheet_period = normalize_period(sheet_year_match.group(1)) if sheet_year_match else None
            sheet_scenario = sheet_scenario_match.group(1).upper() if sheet_scenario_match else None

            text_lines: list[str] = []
            if sheet_period:
                text_lines.append(f"{sheet_name} {sheet_period}")

            for row in rows_raw:
                cells = [str(c).strip() for c in row if c is not None and str(c).strip() != ""]
                if not cells:
                    continue
                # Format numbers cleanly (avoid scientific notation for floats)
                formatted_cells = []
                for c in row:
                    if c is None or str(c).strip() == "":
                        continue
                    if isinstance(c, (int, float)) and not isinstance(c, bool):
                        if float(c).is_integer():
                            formatted_cells.append(str(int(round(float(c)))))
                        else:
                            formatted_cells.append(f"{float(c):.2f}")
                    else:
                        formatted_cells.append(str(c).strip())
                if formatted_cells:
                    text_lines.append("  ".join(formatted_cells))

            page_text = "\n".join(text_lines)
            st_type = "BALANCE_SHEET" if "balans" in page_text.lower() or "balance sheet" in page_text.lower() else "INCOME_STATEMENT"
            extracted = self._extract_page_table(
                document_id=document_id,
                page_no=s_idx + 1,
                page_text=page_text,
                statement_type=st_type,
                table_ref=f"X{s_idx + 1:02d}",
                language=language,
            )
            if sheet_scenario and extracted:
                for item in extracted:
                    item["scenario"] = sheet_scenario
            all_extracted.extend(extracted)

        wb.close()
        return all_extracted

    def _extract_debtor_ageing_xlsx(
        self,
        document_id: str,
        wb: Any,
        file_name: str,
        case_id: Optional[str] = None,
    ) -> list[dict]:
        """
        G5: Parses a DebtorAgeingList XLSX sheet to extract debtorBookTotal and largestDebtorExposure
        and persists them to fin.field_values and fin.case_inputs.
        """
        ws = wb[wb.sheetnames[0]]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []

        header_idx = 0
        out_col = -1
        for r_i, row in enumerate(rows[:10]):
            for c_i, val in enumerate(row):
                s = str(val or "").strip().lower()
                if s in ("outstanding", "total", "openstaand", "bedrag", "amount", "balance"):
                    header_idx = r_i
                    out_col = c_i
                    break
            if out_col >= 0:
                break

        exposures: list[float] = []
        for row in rows[header_idx + 1:]:
            if not row:
                continue
            label0 = str(row[0] or "").strip().lower()
            if any(t in label0 for t in ("total", "totaal", "sum", "synthetic test data")):
                continue
            target_val = row[out_col] if (0 <= out_col < len(row)) else None
            if isinstance(target_val, (int, float)) and not isinstance(target_val, bool):
                exposures.append(float(target_val))
            elif target_val is not None:
                parsed = parse_numeric_cell(str(target_val))
                if parsed is not None:
                    exposures.append(float(parsed))

        if not exposures:
            return []

        total_book = round(sum(exposures), 2)
        largest_debtor = round(max(exposures), 2)
        year_m = re.search(r"(202\d)", file_name)
        period = normalize_period(year_m.group(1)) if year_m else "2025"

        extracted = []
        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                for fid, val, lbl in (
                    ("debtorBookTotal", total_book, "Debtor Book Total (Ageing List)"),
                    ("largestDebtorExposure", largest_debtor, "Largest Single Debtor Exposure"),
                ):
                    cur.execute(
                        """
                        INSERT INTO fin.field_values (
                            document_id, field_id, period, value, unit, scale,
                            currency, source_page, source_table_ref, source_rows,
                            source_label, confidence, method, attributes
                        )
                        VALUES (%s, %s, %s, %s, 'EUR', 1, 'EUR', 1, 'AGEING', %s, %s, 0.98, 'SYNONYM', '{}'::jsonb)
                        ON CONFLICT (document_id, field_id, period)
                        DO UPDATE SET value = EXCLUDED.value, confidence = EXCLUDED.confidence
                        """,
                        (document_id, fid, period, val, ["R01"], lbl),
                    )
                    extracted.append({"field_id": fid, "period": period, "value": val, "page": 1, "method": "SYNONYM", "label": lbl})

                if case_id:
                    cur.execute(
                        """
                        INSERT INTO fin.case_inputs (tenant_id, case_id, period, inputs, context_overrides, updated_at)
                        VALUES (%s, %s, %s, %s::jsonb, '{}'::jsonb, NOW())
                        ON CONFLICT (tenant_id, case_id, period)
                        DO UPDATE SET inputs = COALESCE(fin.case_inputs.inputs, '{}'::jsonb) || EXCLUDED.inputs,
                                      updated_at = NOW()
                        """,
                        (
                            self.tenant_id,
                            case_id,
                            period,
                            json.dumps({"debtorBookTotal": total_book, "largestDebtorExposure": largest_debtor}),
                        ),
                    )
                conn.commit()
        return extracted

    def _extract_debt_schedule_xlsx(
        self,
        document_id: str,
        wb: Any,
        file_name: str,
        case_id: Optional[str] = None,
    ) -> list[dict]:
        """
        G5: Parses a DebtSchedule XLSX sheet to extract facilities and next-12-month repayments.
        """
        ws = wb[wb.sheetnames[0]]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []

        header_idx = 0
        col_map: dict[str, int] = {}
        for r_i, row in enumerate(rows[:10]):
            for c_i, val in enumerate(row):
                s = str(val or "").strip().lower()
                if "facility" in s or "type" in s:
                    col_map["type"] = c_i
                    header_idx = r_i
                elif "outstanding" in s or "amount" in s or "balance" in s:
                    col_map["amount"] = c_i
                elif "rate" in s or "interest" in s:
                    col_map["rate"] = c_i
                elif "12m" in s or "next 12" in s or "current portion" in s or "repayment" in s:
                    col_map["repayment_12m"] = c_i
            if col_map:
                break

        facilities = []
        total_st_repay = 0.0
        total_lease_repay = 0.0

        for row in rows[header_idx + 1:]:
            if not row:
                continue
            first_cell = str(row[0] or "").strip().lower()
            if not first_cell or any(t in first_cell for t in ("total", "totaal", "synthetic test data")):
                continue
            ftype = str(row[col_map.get("type", 0)] or "TERM_LOAN").strip().upper()
            amt_raw = row[col_map["amount"]] if "amount" in col_map and col_map["amount"] < len(row) else None
            amt = float(amt_raw) if isinstance(amt_raw, (int, float)) else (parse_numeric_cell(str(amt_raw or "")) or 0.0)
            rep_raw = row[col_map["repayment_12m"]] if "repayment_12m" in col_map and col_map["repayment_12m"] < len(row) else None
            rep = float(rep_raw) if isinstance(rep_raw, (int, float)) else (parse_numeric_cell(str(rep_raw or "")) or 0.0)

            if amt > 0:
                facilities.append({"type": ftype, "amount": amt})
            if rep > 0:
                if "LEASE" in ftype:
                    total_lease_repay += rep
                else:
                    total_st_repay += rep

        year_m = re.search(r"(202\d)", file_name)
        period = normalize_period(year_m.group(1)) if year_m else "2025"
        extracted = []

        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                for fid, val, lbl in (
                    ("currentPortionLongTermDebt", total_st_repay, "Next 12M Term Debt Repayments (Debt Schedule)"),
                    ("currentPortionLeaseLiabilities", total_lease_repay, "Next 12M Lease Repayments (Debt Schedule)"),
                ):
                    if val > 0:
                        cur.execute(
                            """
                            INSERT INTO fin.field_values (
                                document_id, field_id, period, value, unit, scale,
                                currency, source_page, source_table_ref, source_rows,
                                source_label, confidence, method, attributes
                            )
                            VALUES (%s, %s, %s, %s, 'EUR', 1, 'EUR', 1, 'DEBT_SCHED', %s, %s, 0.96, 'SYNONYM', '{}'::jsonb)
                            ON CONFLICT (document_id, field_id, period)
                            DO UPDATE SET value = EXCLUDED.value, confidence = EXCLUDED.confidence
                            """,
                            (document_id, fid, period, val, ["R01"], lbl),
                        )
                        extracted.append({"field_id": fid, "period": period, "value": val, "page": 1, "method": "SYNONYM", "label": lbl})

                if case_id and facilities:
                    cur.execute(
                        """
                        INSERT INTO fin.case_inputs (tenant_id, case_id, period, inputs, context_overrides, updated_at)
                        VALUES (%s, %s, 'CASE', %s::jsonb, '{}'::jsonb, NOW())
                        ON CONFLICT (tenant_id, case_id, period)
                        DO UPDATE SET inputs = COALESCE(fin.case_inputs.inputs, '{}'::jsonb) || EXCLUDED.inputs,
                                      updated_at = NOW()
                        """,
                        (self.tenant_id, case_id, json.dumps({"facilities": facilities})),
                    )
                conn.commit()
        return extracted

    def _extract_from_csv(
        self,
        document_id: str,
        csv_path: Path,
        language: str = "nl",
    ) -> list[dict]:
        """
        Parses a CSV file (either a financial statement CSV or a BankTransactionData CSV).
        """
        import csv

        raw_text = csv_path.read_text(encoding="utf-8", errors="ignore")
        reader = list(csv.reader(raw_text.splitlines()))
        if not reader:
            return []

        header = [c.strip().lower() for c in reader[0]]
        # Check if this is BankTransactionData (date, amount, currency, counterparty, description, balance)
        if "balance" in header and ("amount" in header or "bedrag" in header):
            bal_idx = header.index("balance")
            date_idx = header.index("date") if "date" in header else 0
            last_balance = None
            last_year = None
            for row in reversed(reader[1:]):
                if len(row) > bal_idx and row[bal_idx].strip():
                    val = parse_numeric_cell(row[bal_idx].strip(), language="en")
                    if val is not None:
                        last_balance = float(val)
                        if len(row) > date_idx:
                            ym = re.search(r"(202\d)", row[date_idx])
                            if ym:
                                last_year = ym.group(1)
                        break
            if last_balance is not None and last_balance >= 0:
                period = normalize_period(last_year or "2025")
                with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO fin.field_values (
                                document_id, field_id, period, value, unit, scale,
                                currency, source_page, source_table_ref, source_rows,
                                source_label, confidence, method, attributes
                            )
                            VALUES (%s, 'cash', %s, %s, 'EUR', 1, 'EUR', 1, 'CSV_TX', %s, 'Closing Bank Balance (CSV)', 0.90, 'SYNONYM', '{}'::jsonb)
                            ON CONFLICT (document_id, field_id, period)
                            DO UPDATE SET value = EXCLUDED.value
                            """,
                            (document_id, period, last_balance, ["R_END"]),
                        )
                        conn.commit()
                return [{"field_id": "cash", "period": period, "value": last_balance, "page": 1, "method": "SYNONYM", "label": "Closing Bank Balance (CSV)"}]
            return []

        # Otherwise treat as tabular statement CSV
        lines = ["  ".join(c.strip() for c in row if c.strip()) for row in reader if any(c.strip() for c in row)]
        return self._extract_page_table(
            document_id=document_id,
            page_no=1,
            page_text="\n".join(lines),
            statement_type="INCOME_STATEMENT",
            table_ref="CSV01",
            language=language,
        )
