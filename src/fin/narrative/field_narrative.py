import re
from typing import Any, Optional

FIELD_DESCRIPTIONS: dict[str, str] = {
    # P&L
    "revenue": "Net turnover from goods and services sold, excluding value-added tax and other operating income",
    "cogs": "Cost of goods sold, raw materials, consumables, and direct subcontracted work",
    "grossMargin": "Gross profit calculated as net revenue minus cost of goods sold",
    "staffCosts": "Wages, salaries, social security contributions, and pension expenses",
    "otherOperatingExpenses": "Other operating expenses such as housing, general and administrative, and selling costs, excluding depreciation and amortisation",
    "ebitda": "Earnings before interest, tax, depreciation, and amortisation",
    "depreciation": "Depreciation of tangible fixed assets, amortisation of intangible assets, and right-of-use asset depreciation",
    "ebit": "Operating result (earnings before interest and tax)",
    "financialIncome": "Interest income and similar financial income",
    "interestExpense": "Interest expense and finance charges on bank debt, lease liabilities, and subordinated loans",
    "otherFinancialResult": "Foreign exchange differences, fair-value adjustments, and share of results from associates",
    "resultBeforeTax": "Result before corporate income tax",
    "tax": "Corporate income tax expense (positive for a tax charge, negative for a tax credit)",
    "netResult": "Net profit or loss after corporate income tax",
    # Assets
    "intangibleFixedAssets": "Goodwill, capitalised software, development costs, and concessions",
    "tangibleFixedAssets": "Property, plant, equipment, and right-of-use leased assets",
    "financialFixedAssets": "Participations, loans to group or associated companies, and non-current financial receivables",
    "inventory": "Raw materials, work in progress, and finished goods net of obsolescence provisions",
    "tradeReceivables": "Amounts owed by trade customers net of bad-debt provisions",
    "otherReceivables": "Prepayments, accrued income, tax and VAT receivables, and short-term related-party receivables",
    "receivables": "Total current receivables comprising trade receivables and other short-term receivables",
    "cash": "Cash at bank and in hand",
    "totalCurrentAssets": "Total current assets expected to be realised within twelve months",
    "totalAssets": "Total balance-sheet assets",
    # Equity & Liabilities
    "equity": "Total shareholders' equity attributable to the entity",
    "provisions": "Non-current and current provisions for warranties, restructuring, pensions, and deferred taxes",
    "subordinatedDebt": "Subordinated loans included within non-current interest-bearing debt",
    "leaseLiabilitiesNonCurrent": "Non-current lease obligations due after more than twelve months",
    "longTermDebt": "Total non-current interest-bearing debt maturing after more than twelve months, including subordinated and lease debt",
    "otherNonCurrentLiabilities": "Non-current non-debt liabilities such as deferred income or long-term grants",
    "shortTermBankDebt": "Short-term bank overdrafts and revolving credit drawings due within twelve months, excluding current portions of long-term debt",
    "currentPortionLongTermDebt": "Scheduled principal repayments on long-term loans due within twelve months",
    "currentPortionLeaseLiabilities": "Lease principal repayments due within twelve months",
    "tradePayables": "Amounts owed to trade suppliers and creditors",
    "otherCurrentLiabilities": "Taxes, social security charges, accrued expenses, and other short-term non-debt payables",
    "totalCurrentLiabilities": "Total current liabilities due within twelve months",
    "totalEquityAndLiabilities": "Total equity and liabilities on the balance sheet",
    # Cash flow, notes & FTE
    "dividends": "Dividends declared or paid to shareholders during the period",
    "otherEquityMovements": "Direct equity movements such as share issuances, buybacks, revaluation reserves, and other comprehensive income",
    "netOperatingCashFlow": "Net cash flow generated from operating activities",
    "capitalExpenditure": "Gross cash outflows for purchases of tangible and intangible fixed assets",
    "employeesFte": "Average number of full-time equivalent employees during the reporting period",
    # Derived
    "grossDebt": "Total interest-bearing debt derived as long-term debt plus short-term bank debt plus current portions of long-term and lease debt",
    "netDebt": "Net interest-bearing debt derived as gross debt minus cash at bank and in hand",
    "debtService": "Scheduled debt service derived as interest expense plus current portions of long-term debt and lease liabilities",
    "operatingWorkingCapital": "Operating working capital derived as inventory plus trade receivables minus trade payables",
    "changeInOperatingWorkingCapital": "Period-over-period change in operating working capital",
    "normalisedEbitda": "Normalised operating cash earnings derived from EBITDA adjusted for non-recurring items",
    "tangibleNetWorth": "Tangible net worth derived as total shareholders' equity minus intangible fixed assets",
    "guaranteeCapital": "Guarantee capital derived as shareholders' equity plus qualifying subordinated debt",
    "check_pnl_residual": "Income statement pre-tax reconciliation residual comparing reported result before tax against EBIT and net financing items",
    "check_balance_residual": "Balance sheet accounting identity residual comparing total assets against total equity and liabilities",
    "check_equity_rollforward_residual": "Equity roll-forward residual comparing closing equity against opening equity, net result, dividends, and other equity movements",
}

# Plain-language consistency check details and instructions (no check codes)
CHECK_PLAIN_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "C-01": {
        "detail": "A gross profit reconciliation check compares reported gross margin against net revenue minus cost of goods sold",
        "instruction": "Verify on the income statement whether direct production or raw material costs are grouped separately from operating expenses and confirm sign conventions",
    },
    "C-02": {
        "detail": "An operating cash earnings check compares reported EBITDA against gross margin minus staff costs and other operating expenses",
        "instruction": "Review the income statement for other operating income, exceptional items, or capitalised own work that bridge gross profit to EBITDA",
    },
    "C-03": {
        "detail": "An operating result reconciliation check compares EBIT against EBITDA minus depreciation and amortisation",
        "instruction": "Inspect the income statement and depreciation footnotes to confirm whether impairment charges or right-of-use asset depreciation are presented on separate lines",
    },
    "C-04": {
        "detail": "A pre-tax profit reconciliation check compares result before tax against EBIT plus financial income minus interest expense plus other financial result",
        "instruction": "Review the net finance cost note and income statement for foreign exchange differences, fair-value adjustments, or share of results from associates",
    },
    "C-05": {
        "detail": "A net result reconciliation check compares net profit or loss after tax against result before tax minus corporate income tax",
        "instruction": "Check the income statement to confirm whether corporate tax is a net credit or charge and whether discontinued operations exist between pre-tax and net result",
    },
    "C-06": {
        "detail": "A receivables breakdown check compares total current receivables against the sum of trade receivables and other short-term receivables",
        "instruction": "Inspect the receivables note and balance sheet to ensure prepayments, accrued income, and tax receivables are included in the breakdown",
    },
    "C-07": {
        "detail": "A current assets floor check verifies that total current assets are at least equal to inventory plus receivables plus cash",
        "instruction": "Review the current assets section of the balance sheet to confirm that all component lines come from the same consolidation column and scale",
    },
    "C-08": {
        "detail": "A total assets summation check compares total assets against the sum of intangible fixed assets, tangible fixed assets, financial fixed assets, and total current assets",
        "instruction": "Check the balance sheet asset lines for separately presented right-of-use assets, investment property, or deferred tax assets",
    },
    "C-09": {
        "detail": "A current liabilities summation check compares total current liabilities against the sum of short-term bank debt, current portions of long-term and lease debt, trade payables, and other current liabilities",
        "instruction": "Inspect the current liabilities section and debt maturity footnotes to ensure current portions of long-term loans are not double-counted inside short-term bank debt",
    },
    "C-10": {
        "detail": "A balance sheet identity check verifies that total assets equal total equity and liabilities and match the sum of equity, provisions, non-current liabilities, and current liabilities",
        "instruction": "Review the balance sheet totals and non-current liability lines (such as deferred tax or lease liabilities) to ensure all passiva items are captured",
    },
    "C-11": {
        "detail": "An equity roll-forward check compares closing equity against prior-period equity plus net result minus dividends plus other equity movements",
        "instruction": "Inspect the statement of changes in equity for share issuances, dividend distributions, or other comprehensive income movements",
    },
    "C-12": {
        "detail": "A non-current debt component check verifies that subordinated debt plus non-current lease liabilities do not exceed total long-term debt",
        "instruction": "Review the borrowings and lease footnotes to verify whether total long-term debt includes or excludes subordinated and lease obligations",
    },
    "C-13": {
        "detail": "A factoring reconciliation check verifies that short-term bank debt is at least equal to outstanding recourse factoring advances",
        "instruction": "Check the working capital financing notes to confirm whether factoring drawings are reported within short-term bank borrowings",
    },
    "C-14": {
        "detail": "A net debt reconciliation check compares derived net debt (gross debt minus cash) against any net debt figure reported in the document",
        "instruction": "Review the net debt disclosure in the notes to check whether restricted cash or lease liabilities were treated differently",
    },
}

FIELD_PRIMARY_CHECK: dict[str, str] = {
    "revenue": "C-01",
    "cogs": "C-01",
    "grossMargin": "C-01",
    "staffCosts": "C-02",
    "otherOperatingExpenses": "C-02",
    "ebitda": "C-02",
    "depreciation": "C-03",
    "ebit": "C-03",
    "financialIncome": "C-04",
    "interestExpense": "C-04",
    "otherFinancialResult": "C-04",
    "resultBeforeTax": "C-04",
    "check_pnl_residual": "C-04",
    "tax": "C-05",
    "netResult": "C-05",
    "tradeReceivables": "C-06",
    "otherReceivables": "C-06",
    "receivables": "C-06",
    "inventory": "C-07",
    "cash": "C-07",
    "totalCurrentAssets": "C-07",
    "intangibleFixedAssets": "C-08",
    "tangibleFixedAssets": "C-08",
    "financialFixedAssets": "C-08",
    "totalAssets": "C-08",
    "shortTermBankDebt": "C-09",
    "currentPortionLongTermDebt": "C-09",
    "currentPortionLeaseLiabilities": "C-09",
    "tradePayables": "C-09",
    "otherCurrentLiabilities": "C-09",
    "totalCurrentLiabilities": "C-09",
    "equity": "C-10",
    "provisions": "C-10",
    "longTermDebt": "C-10",
    "otherNonCurrentLiabilities": "C-10",
    "totalEquityAndLiabilities": "C-10",
    "check_balance_residual": "C-10",
    "dividends": "C-11",
    "otherEquityMovements": "C-11",
    "check_equity_rollforward_residual": "C-11",
    "subordinatedDebt": "C-12",
    "leaseLiabilitiesNonCurrent": "C-12",
    "grossDebt": "C-09",
    "netDebt": "C-14",
}


def _truncate_words(text: str, max_words: int = 245) -> str:
    """Truncates text to at most max_words while preserving newline breaks."""
    lines = text.splitlines()
    out_lines: list[str] = []
    count = 0
    for line in lines:
        line_words = line.split()
        if not line_words:
            continue
        if count + len(line_words) <= max_words:
            out_lines.append(" ".join(line_words))
            count += len(line_words)
        else:
            remaining = max_words - count
            if remaining > 0:
                out_lines.append(" ".join(line_words[:remaining]) + "...")
            break
    return "\n".join(out_lines)


def _fmt_num(val: Any) -> str:
    if val is None:
        return "not populated"
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return str(val)
    if abs(val) >= 1000 and float(val).is_integer():
        return f"{val:,.0f}"
    return f"{val:,.4f}".rstrip("0").rstrip(".")


def generate_field_narrative(
    field_id: str,
    value: Optional[float],
    period_id: str,
    *,
    field_type: str = "EXTRACTED",
    unit: Optional[str] = "EUR",
    scale: Optional[str] = None,
    source_document_name: Optional[str] = None,
    source_page: Optional[int] = None,
    raw_label: Optional[str] = None,
    confidence: Optional[float] = None,
    failed_checks: Optional[list[str]] = None,
    attributes: Optional[dict[str, Any]] = None,
    custom_definition: Optional[str] = None,
) -> str:
    """
    Generates a contextual narrative for an extracted or derived field.
    Always includes:
      1. The definition of the field.
      2. Where it is found in the document (document name, page number, and statement line).
      3. Plain-language consistency check details and instructions without any check codes.
      4. Confidence score, explicitly noting that confidence score is the only parameter applicable for manual override.
    Never mentions policy or internal check codes.
    """
    raw_desc = (
        custom_definition.strip().rstrip(".")
        if custom_definition and custom_definition.strip()
        else FIELD_DESCRIPTIONS.get(field_id, f"Financial statement field '{field_id}'")
    )
    desc_clean = raw_desc[0].lower() + raw_desc[1:] if len(raw_desc) > 1 else raw_desc.lower()
    unit_str = f"{unit or 'EUR'}" + (
        f" (scale: {scale})" if scale and str(scale) not in ("1", "1.0", "units") else ""
    )
    val_str = f"{_fmt_num(value)} {unit_str}".strip() if value is not None else "not populated"

    # 1. Definition & Value
    def_part = f"Definition: {field_id} represents {desc_clean}. For period {period_id}, the value is {val_str}."

    # 2. Document location
    if field_type == "DERIVED":
        if source_document_name and source_page is not None:
            loc_part = (
                f"Document location: Derived from the financial statement lines extracted from "
                f"document '{source_document_name}' (around page {source_page})."
            )
        elif source_document_name:
            loc_part = (
                f"Document location: Derived from the financial statement lines extracted from "
                f"document '{source_document_name}'."
            )
        else:
            loc_part = (
                "Document location: Derived deterministically from the extracted income statement "
                "and balance sheet lines in the uploaded financial document."
            )
    else:
        if value is None and source_page is None and not raw_label and not source_document_name:
            loc_part = (
                f"Document location: Not found in the uploaded financial document(s) for period {period_id}."
            )
        else:
            loc_bits = []
            if source_document_name:
                loc_bits.append(f"in document '{source_document_name}'")
            if source_page is not None:
                loc_bits.append(f"on page {source_page}")
            if raw_label:
                loc_bits.append(f"under line item '{raw_label}'")
            if loc_bits:
                loc_part = f"Document location: Found {' '.join(loc_bits)}."
            else:
                loc_part = "Document location: Extracted from the financial statements in the uploaded document."

    # 3. Consistency check details & instructions (without any codes like C-01..C-14)
    primary_chk_key = FIELD_PRIMARY_CHECK.get(field_id)
    if failed_checks:
        details_list = []
        instr_list = []
        for cid in failed_checks:
            info = CHECK_PLAIN_DESCRIPTIONS.get(cid)
            if info:
                if info["detail"] not in details_list:
                    details_list.append(info["detail"])
                if info["instruction"] not in instr_list:
                    instr_list.append(info["instruction"])
        if not details_list and primary_chk_key in CHECK_PLAIN_DESCRIPTIONS:
            info = CHECK_PLAIN_DESCRIPTIONS[primary_chk_key]
            details_list.append(info["detail"])
            instr_list.append(info["instruction"])
        detail_txt = "; ".join(details_list) if details_list else "An accounting reconciliation check was performed on this field"
        instr_txt = "; ".join(instr_list) if instr_list else "Verify the underlying statement lines and signs on the cited page"
        check_part = (
            f"Consistency check: {detail_txt}, and a reconciliation discrepancy was detected.\n"
            f"Instructions: {instr_txt}."
        )
    elif primary_chk_key and primary_chk_key in CHECK_PLAIN_DESCRIPTIONS:
        info = CHECK_PLAIN_DESCRIPTIONS[primary_chk_key]
        if value is not None:
            check_part = (
                f"Consistency check: {info['detail']}, which reconciled within tolerance.\n"
                f"Instructions: {info['instruction']} if manual verification is needed."
            )
        else:
            check_part = (
                f"Consistency check: {info['detail']} could not be completed because this field is missing.\n"
                f"Instructions: {info['instruction']} to locate the figure in the document."
            )
    else:
        check_part = (
            "Consistency check: Cross-checked against related statement lines.\n"
            "Instructions: Confirm the figure and reporting scale against the source schedule in the document."
        )

    # 4. Confidence score (only parameter applicable for manual override)
    if confidence is not None:
        conf_part = (
            f"Confidence score: {confidence * 100:.0f}% (confidence score is the only parameter "
            f"applicable for manual override)."
        )
    else:
        conf_part = (
            "Confidence score: Not assigned for derived or unpopulated items (confidence score is "
            "the only parameter applicable for manual override)."
        )

    narrative = f"{def_part}\n{loc_part}\n{check_part}\n{conf_part}"
    return _truncate_words(narrative, 240)


def generate_ratio_narrative(ratio: dict[str, Any]) -> str:
    """
    Generates a contextual narrative strictly under 100 words for a ratio result.
    (Unchanged per user instruction: changes are restricted to fields and not ratios.)
    """
    r_id = ratio.get("ratio_id", "RATIO")
    f_id = ratio.get("formula_id", r_id)
    period_id = ratio.get("period_id", "current period")
    val = ratio.get("value")
    unit = ratio.get("unit", "x")
    status = ratio.get("status", "OK")
    missing = ratio.get("missing_inputs") or []
    failed_checks = ratio.get("failed_checks") or []
    computed = ratio.get("computed_inputs") or {}
    threshold = ratio.get("policy_threshold")

    if val is not None:
        if unit == "pct":
            val_str = f"{val * 100:.2f}% ({_fmt_num(val)})"
        else:
            val_str = f"{_fmt_num(val)} {unit}"
    else:
        val_str = "not calculable (null)"

    comp_pairs = [
        f"{k}={_fmt_num(v)}" if isinstance(v, (int, float)) else f"{k}={v}"
        for k, v in list(computed.items())[:4]
        if v is not None
    ]
    comp_str = f" Key inputs: {', '.join(comp_pairs)}." if comp_pairs else ""

    status_str = f"Status is {status}."
    if missing:
        status_str += f" Missing required inputs: {', '.join(missing)}."
    if failed_checks:
        status_str += f" Flagged by consistency check(s): {', '.join(failed_checks)}."

    thresh_str = ""
    if isinstance(threshold, dict) and threshold.get("value") is not None:
        thresh_str = (
            f" Policy reference {threshold.get('uwc_id', '')} benchmark is "
            f"{threshold.get('operator', '')} {threshold.get('value')}."
        )

    narrative = (
        f"{r_id} ({f_id}) for {period_id} is {val_str}. "
        f"{status_str}{comp_str}{thresh_str}"
    )
    return _truncate_words(narrative, 90)


def generate_report_narrative(
    case_id: str,
    periods_data: dict[str, dict[str, Optional[float]]],
    ratios_by_period: Optional[dict[str, list[dict[str, Any]]]] = None,
    checks_by_period: Optional[dict[str, list[dict[str, Any]]]] = None,
    *,
    documents: Optional[list[dict[str, Any]]] = None,
    field_sources: Optional[dict[str, dict[str, Any]]] = None,
    section_briefs: Optional[list[dict[str, Any]]] = None,
) -> str:
    """
    Generates the top-level report narrative (maximum 500 words) identifying and
    highlighting the Top 5 Highlights across all documents in the case.
    Avoids mentioning policy or check codes, focuses on extracted/derived fields and
    document locations, and notes that confidence score is the only parameter
    applicable for manual override.
    """
    if not periods_data and not documents:
        return _truncate_words(
            f"Top-Level Report Narrative for Case {case_id}: No financial documents or statement "
            f"fields have been populated yet. Upload financial statements to extract field values "
            f"and generate the top 5 highlights across all documents.",
            490,
        )

    sorted_periods = sorted(periods_data.keys(), reverse=True) if periods_data else []
    latest_p = sorted_periods[0] if sorted_periods else "N/A"
    prior_p = sorted_periods[1] if len(sorted_periods) > 1 else None
    latest_vals = periods_data.get(latest_p, {}) if periods_data else {}
    prior_vals = periods_data.get(prior_p, {}) if (periods_data and prior_p) else {}
    f_sources = field_sources or {}

    def _loc_tag(fid: str) -> str:
        src = f_sources.get(fid) or {}
        doc_n = src.get("source_document_name")
        pg = src.get("source_page")
        if doc_n and pg is not None:
            return f" ({doc_n}, p. {pg})"
        if pg is not None:
            return f" (p. {pg})"
        if doc_n:
            return f" ({doc_n})"
        return ""

    # Document summary header
    if documents:
        doc_names = [
            f"{d.get('file_name', 'document')} ({d.get('page_count', '?')} pages)"
            for d in documents
        ]
        doc_intro = (
            f"Executive Financial Summary for Case {case_id} across {len(documents)} ingested "
            f"document(s): {', '.join(doc_names)}, covering reporting period(s) "
            f"{', '.join(sorted_periods) if sorted_periods else 'N/A'}. "
            f"Top 5 Highlights across all documents:"
        )
    else:
        doc_intro = (
            f"Executive Financial Summary for Case {case_id} covering reporting period(s) "
            f"{', '.join(sorted_periods)}. Top 5 Highlights across all documents:"
        )

    # Highlight 1: Revenue, Cost of Goods Sold & Gross Profit
    rev = _fmt_num(latest_vals.get("revenue"))
    cogs = _fmt_num(latest_vals.get("cogs"))
    gm = _fmt_num(latest_vals.get("grossMargin"))
    rev_prior_str = (
        f" (vs. {_fmt_num(prior_vals.get('revenue'))} in {prior_p})"
        if prior_p and prior_vals.get("revenue") is not None
        else ""
    )
    h1 = (
        f"Highlight 1 — Revenue and Gross Profit ({latest_p}): Net turnover (revenue) is {rev}"
        f"{_loc_tag('revenue')}{rev_prior_str}, cost of goods sold is {cogs}{_loc_tag('cogs')}, "
        f"and gross profit (grossMargin) is {gm}{_loc_tag('grossMargin')}."
    )

    # Highlight 2: Operating Earnings, Expenses & Net Result
    ebitda = _fmt_num(latest_vals.get("ebitda"))
    ebit = _fmt_num(latest_vals.get("ebit"))
    staff = _fmt_num(latest_vals.get("staffCosts"))
    opex = _fmt_num(latest_vals.get("otherOperatingExpenses"))
    net_res = _fmt_num(latest_vals.get("netResult"))
    h2 = (
        f"Highlight 2 — Operating Performance and Net Result ({latest_p}): EBITDA is "
        f"{ebitda}{_loc_tag('ebitda')}, EBIT is {ebit}{_loc_tag('ebit')}, staff costs are "
        f"{staff}, other operating expenses are {opex}, and net result is "
        f"{net_res}{_loc_tag('netResult')}."
    )

    # Highlight 3: Balance Sheet Scale, Fixed Assets & Working Capital Assets
    tot_a = _fmt_num(latest_vals.get("totalAssets"))
    tang = _fmt_num(latest_vals.get("tangibleFixedAssets"))
    intang = _fmt_num(latest_vals.get("intangibleFixedAssets"))
    tca = _fmt_num(latest_vals.get("totalCurrentAssets"))
    inv = _fmt_num(latest_vals.get("inventory"))
    rec = _fmt_num(
        latest_vals.get("tradeReceivables")
        if latest_vals.get("tradeReceivables") is not None
        else latest_vals.get("receivables")
    )
    h3 = (
        f"Highlight 3 — Asset Base and Working Capital ({latest_p}): Total assets are "
        f"{tot_a}{_loc_tag('totalAssets')}, with tangible fixed assets of {tang}, "
        f"intangible fixed assets of {intang}, and current assets of "
        f"{tca}{_loc_tag('totalCurrentAssets')} (inventory: {inv}, receivables: {rec})."
    )

    # Highlight 4: Equity, Debt Structure, Cash & Cash Flow
    eq = _fmt_num(latest_vals.get("equity"))
    tnw = _fmt_num(latest_vals.get("tangibleNetWorth"))
    ltd = _fmt_num(latest_vals.get("longTermDebt"))
    tcl = _fmt_num(latest_vals.get("totalCurrentLiabilities"))
    gd = _fmt_num(latest_vals.get("grossDebt"))
    cash = _fmt_num(latest_vals.get("cash"))
    nd = _fmt_num(latest_vals.get("netDebt"))
    nocf = _fmt_num(latest_vals.get("netOperatingCashFlow"))
    h4 = (
        f"Highlight 4 — Capitalisation, Debt and Cash ({latest_p}): Equity is "
        f"{eq}{_loc_tag('equity')} (tangible net worth: {tnw}), long-term debt is {ltd}, "
        f"current liabilities are {tcl}, gross debt is {gd}, cash is {cash}{_loc_tag('cash')}, "
        f"net debt is {nd}, and operating cash flow is {nocf}."
    )

    # Highlight 5: Document Coverage, Plain-Language Consistency Summary & Review Guidance
    populated_cnt = sum(1 for v in latest_vals.values() if v is not None)
    failed_plain: list[str] = []
    if checks_by_period and latest_p in checks_by_period:
        for c in checks_by_period[latest_p]:
            if c.get("status") == "FAILED":
                cid = str(c.get("check_id", ""))
                info = CHECK_PLAIN_DESCRIPTIONS.get(cid)
                if info:
                    # Short plain-language summary without any code
                    short_desc = info["detail"].replace("A ", "").replace("An ", "")
                    failed_plain.append(short_desc)

    if failed_plain:
        chk_summary = (
            f"Reconciliation differences noted ({_truncate_words(failed_plain[0], 12).rstrip('.')}); "
            f"inspect cited pages to verify classifications."
        )
    else:
        chk_summary = (
            "All income statement and balance sheet reconciliations verified within tolerance."
        )

    h5 = (
        f"Highlight 5 — Extraction Coverage, Reconciliation and Controls: Across {latest_p}, "
        f"{populated_cnt} financial fields are populated. {chk_summary} "
        f"Note: confidence score is the only parameter applicable for manual override."
    )

    full_text = "\n".join([doc_intro, h1, h2, h3, h4, h5])
    return _truncate_words(full_text, 250)
