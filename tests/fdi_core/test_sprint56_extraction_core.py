"""Sprint 5.6 Real-Numbers Extraction Core & Hardening Test Suite (G-01, G-02, G-03, G-04, G-09, G-17, G-18)."""

from __future__ import annotations

import base64
import hashlib
import io
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from infra.modal.docling_parser_app import build_parser_fastapi_app
from src.fdi_core.adapters.kie_dmn_adapter import LocalReferenceDmnAdapter
from src.fdi_core.adapters.memory_case_repo import InMemoryCaseRuntimeRepository
from src.fdi_core.adapters.presigned_storage import InMemoryPresignedStorageAdapter
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.extraction.doc_metadata import (
    classify_confidence_band,
    classify_doc_class,
    decide_source_precedence,
    tier_for_assurance,
)
from src.fdi_core.extraction.pdf_table_parser import LocalPdfFinancialParserAdapter
from src.fdi_core.extraction.scale_period import (
    apply_scale,
    detect_period_days,
    detect_scale_and_currency,
    normalize_period,
    parse_numeric_cell,
    sort_periods_chronologically,
)
from src.fdi_core.extraction.synonym_matcher import CanonicalSynonymMatcher
from src.fdi_core.main import create_app
from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    EmbeddingResult,
    LLMInvocationResult,
)
from src.fdi_core.ports.case_ports import FieldProvenanceMeta, PeriodFinancialState
from src.fdi_core.runtime import build_memory_container
from src.fdi_core.security.auth import ActorPrincipal
from src.fdi_core.security.validators import validate_egress_url
from src.fdi_core.workflows.activities import (
    ColdStartCoordinator,
    IngestionActivities,
    IngestionWorkflowInput,
)


def _make_pdf_bytes(page_lines: list[list[tuple[float, float, str]]]) -> bytes:
    """Create a genuine multi-page PDF with real positioned text coordinates (no external reportlab needed)."""
    writer = PdfWriter()
    for lines in page_lines:
        page = writer.add_blank_page(width=595, height=842)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        cmds: list[str] = ["BT", "/F1 10 Tf"]
        for x, y, txt in lines:
            safe = txt.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            cmds.append(f"1 0 0 1 {x:.1f} {y:.1f} Tm ({safe}) Tj")
        cmds.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(cmds).encode("latin-1", errors="replace"))
        stream_ref = writer._add_object(stream)
        page[NameObject("/Contents")] = stream_ref
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_g02_scale_currency_nl_en_de_numbers_and_period_normalization() -> None:
    scale_nl, ccy_nl = detect_scale_and_currency("Winst-en-verliesrekening (bedragen x EUR 1.000)")
    assert scale_nl == Decimal(1000) and ccy_nl == "EUR"

    scale_uk, ccy_uk = detect_scale_and_currency("Consolidated Income Statement (£'000)")
    assert scale_uk == Decimal(1000) and ccy_uk == "GBP"

    scale_de, ccy_de = detect_scale_and_currency("Gewinn- und Verlustrechnung (in TEUR)")
    assert scale_de == Decimal(1000) and ccy_de == "EUR"

    # Dutch EU formatting + bracketed negatives + exact Decimal scaling
    assert parse_numeric_cell("1.234,50", language="nl") == Decimal("1234.50")
    assert parse_numeric_cell("(9.870)", language="nl") == Decimal(-9870)
    assert parse_numeric_cell("1,234.50", language="en") == Decimal("1234.50")
    assert parse_numeric_cell("—", language="nl") == Decimal(0)
    assert parse_numeric_cell("n/a", language="nl") is None
    assert apply_scale(Decimal("1234.50"), "1000") == Decimal("1234500.00")

    # Period normalization, chronological sorting & real periodDays (leap year + interim)
    assert normalize_period("31-12-2024") == "2024"
    assert normalize_period("H1 2025") == "H1-2025"
    assert sort_periods_chronologically(["2025", "2023", "2024-H1", "2024"]) == ["2023", "2024-H1", "2024", "2025"]
    assert detect_period_days("", "2024") == 366  # leap year!
    assert detect_period_days("", "2025") == 365
    assert detect_period_days("6 months ended 30 June 2025", "2025-H1") == 182


def test_g03_synonym_prematcher_and_canonical_id_guard() -> None:
    matcher = CanonicalSynonymMatcher()
    rows = [
        {"row_ref": "r1", "label": "Netto-omzet (zie toelichting 4)", "statement": "INCOME_STATEMENT"},
        {"row_ref": "r2", "label": "Liquide middelen", "statement": "BALANCE_SHEET"},
        {"row_ref": "r3", "label": "Umsatzerlöse", "statement": "INCOME_STATEMENT"},
        {"row_ref": "r4", "label": "Exotic Custom Bank Line Item", "statement": "INCOME_STATEMENT"},
    ]
    matched, unmatched = matcher.pre_match_rows(rows)
    by_ref = {m.row_ref: m for m in matched}
    assert by_ref["r1"].field_id == "revenue" and by_ref["r1"].note_refs == ("4",)
    assert by_ref["r2"].field_id == "cash"
    assert by_ref["r3"].field_id == "revenue"
    assert [u["row_ref"] for u in unmatched] == ["r4"]
    assert matcher.is_valid_canonical_field("revenue") is True
    assert matcher.is_valid_canonical_field("hallucinatedMetricXYZ") is False


def test_g01_real_pdf_parser_extracts_real_bboxes_and_modal_asgi_matches_contract() -> None:
    nl_pdf = _make_pdf_bytes([
        [
            (48.0, 790.0, "Winst-en-verliesrekening (bedragen x EUR 1.000)"),
            (48.0, 760.0, "Omschrijving"),
            (320.0, 760.0, "2025"),
            (420.0, 760.0, "2024"),
            (48.0, 725.0, "Netto-omzet"),
            (320.0, 725.0, "12.500"),
            (420.0, 725.0, "11.000"),
            (48.0, 695.0, "Kostprijs van de omzet"),
            (320.0, 695.0, "(7.500)"),
            (420.0, 695.0, "(6.800)"),
            (48.0, 665.0, "Bedrijfsresultaat"),
            (320.0, 665.0, "2.100"),
            (420.0, 665.0, "1.800"),
        ],
    ])
    parser = LocalPdfFinancialParserAdapter()
    cfg = AiEndpointConfig("t1", "PARSER", "LOCAL_PYPDF", "https://local.test", "pypdf", "k")
    ast = parser.parse_document(cfg, document_bytes=nl_pdf, mime_type="application/pdf", filename="jaarrekening_2025.pdf")
    assert ast.page_count == 1
    assert ast.language == "nl"
    assert ast.pages[0].has_text_layer is True
    assert len(ast.tables) == 1
    tbl = ast.tables[0]
    assert tbl.currency == "EUR" and tbl.scale == "1000"
    assert set(tbl.periods) == {"2025", "2024"}
    rev_row = next(r for r in tbl.rows if "Netto-omzet" in r.label_orig)
    assert rev_row.bbox is not None
    # Verify real PDF coordinates (not fabricated x0=40, y0=80+idx*10!)
    assert 40.0 < rev_row.bbox.x0 < 60.0
    assert 715.0 <= rev_row.bbox.y0 <= 735.0
    assert parse_numeric_cell(rev_row.period_values["2025"], language="nl") == Decimal(12500)

    # Also verify deployable Modal ASGI `/health` + `/parse` endpoint contract
    m_client = TestClient(build_parser_fastapi_app())
    assert m_client.get("/health").status_code == 200
    r_parse = m_client.post(
        "/parse",
        json={
            "filename": "jaarrekening_2025.pdf",
            "mime_type": "application/pdf",
            "content_b64": base64.b64encode(nl_pdf).decode("ascii"),
        },
    )
    assert r_parse.status_code == 200
    body = r_parse.json()
    assert body["page_count"] == 1
    assert body["language"] == "nl"
    assert len(body["tables"]) == 1
    assert body["tables"][0]["scale"] == "1000"


def test_g01_vlm_scanned_fallback_g03_llm_guard_g09_precedence_and_g17_unmapped_residuals() -> None:
    repo = InMemoryCaseRuntimeRepository()
    storage = InMemoryPresignedStorageAdapter()
    tid = "tenant-s56"
    cp = repo.create_counterparty(tid, {"legal_name": "ScanCorp B.V.", "country_code": "NL", "portfolio_id": "sme"})
    case = repo.create_case(tid, {"counterparty_id": cp.counterparty_id, "requested_periods": ["2025"]}, created_by="fs-1")

    # 1. Scanned image-only PDF (empty text layer!) -> must invoke VLM fallback!
    scanned_pdf = _make_pdf_bytes([[]])
    doc1, _ = repo.create_or_reuse_document_intent(
        tid,
        tenant_slug="s56",
        case=case,
        original_file_name="scanned_draft_2025.pdf",
        size_bytes=len(scanned_pdf),
        sha256=hashlib.sha256(scanned_pdf).hexdigest(),
        mime_type="application/pdf",
        doc_category="CAT1_STATUTORY_ACCOUNTS",
        scenario="ACTUAL",
        doc_class="STATUTORY_ANNUAL",
        assurance_type="DRAFT",
    )
    storage.simulate_client_upload(bucket="bkt", object_key=doc1.storage_object_key, data=scanned_pdf)
    job1 = repo.create_job(tid, job_type="CASE_DOCUMENT", case_id=case.case_id, document_id=doc1.document_id, temporal_workflow_id="w1", correlation_id="c1", created_by="fs-1")

    vlm_called = {"count": 0}
    llm_rows_seen: list[str] = []

    class _MockVlm:
        def probe_health(self, config: AiEndpointConfig, **kw: Any) -> float:
            return 5.0

        def extract_scanned_page(self, config: AiEndpointConfig, **kw: Any) -> LLMInvocationResult:
            vlm_called["count"] += 1
            return LLMInvocationResult(
                task="vlm_table_ocr",
                model_id="qwen-vl",
                prompt_version=1,
                prompt_sha256="b" * 64,
                parsed_json={
                    "statement_type": "INCOME_STATEMENT",
                    "currency": "EUR",
                    "scale": "1000",
                    "periods": ["2025"],
                    "rows": [
                        {"label_orig": "Netto-omzet", "period_values": {"2025": "500"}},
                        {"label_orig": "Exotic Unmatched Royalty", "period_values": {"2025": "40"}},
                        {"label_orig": "Unmapped Footnote Sundries", "period_values": {"2025": "12"}},
                    ],
                },
            )

    class _MockLlm:
        def probe_health(self, config: AiEndpointConfig, **kw: Any) -> float:
            return 5.0

        def invoke_structured(self, config: AiEndpointConfig, *, task: str, user_payload: dict[str, Any], **kw: Any) -> LLMInvocationResult:
            if task == "canonical_row_mapping":
                for r in user_payload["rows"]:
                    llm_rows_seen.append(r["label"])
                return LLMInvocationResult(
                    task=task,
                    model_id="llm",
                    prompt_version=1,
                    prompt_sha256="c" * 64,
                    parsed_json={
                        "mappings": [
                            # Hallucinated non-canonical field MUST be rejected!
                            {"row_ref": user_payload["rows"][0]["row_ref"], "field_id": "inventedFakeField", "confidence": 0.91},
                        ]
                    },
                )
            return LLMInvocationResult(task=task, model_id="llm", prompt_version=1, prompt_sha256="d" * 64, parsed_json={"narrative": "Neutral summary."})

    class _MockEmb:
        def probe_health(self, config: AiEndpointConfig, **kw: Any) -> float:
            return 5.0

        def embed_texts(self, config: AiEndpointConfig, *, texts: list[str], **kw: Any) -> EmbeddingResult:
            return EmbeddingResult(model_id="bge", dimensions=1024, vectors=tuple((0.0,) * 1024 for _ in texts), elapsed_ms=1.0)

    acts = IngestionActivities(
        case_repo=repo,
        storage=storage,
        parser=LocalPdfFinancialParserAdapter(),
        llm=_MockLlm(),
        vlm=_MockVlm(),
        embedder=_MockEmb(),
        dmn_engine=LocalReferenceDmnAdapter(),
        cold_start=ColdStartCoordinator(),
        endpoint_resolver=lambda t_id, role: AiEndpointConfig(t_id, role, "MODAL_HTTPS", "https://api.example.com", "m", "k"),
        bucket_resolver=lambda _t: "bkt",
    )
    wf1 = IngestionWorkflowInput(tid, case.case_id, doc1.document_id, job1.job_id, "c1")
    parsed = acts.parse_document_activity(wf1)
    assert vlm_called["count"] == 1
    assert parsed.table_count == 1

    mapped = acts.map_and_extract_activity(wf1)
    assert mapped.periods_detected == ["2025"]
    # Synonym pre-match handled "Netto-omzet" so LLM NEVER saw it!
    assert "Netto-omzet" not in llm_rows_seen
    assert "Exotic Unmatched Royalty" in llm_rows_seen

    ext = repo.get_extracted_periods(tid, case.case_id)["2025"]
    # Scale x1000 applied accurately -> 500 * 1000 = 500000!
    assert Decimal(ext["extracted_fields"]["revenue"]) == Decimal(500000)
    # Hallucinated LLM field ID rejected!
    assert "inventedFakeField" not in ext["extracted_fields"]
    # Unmapped residual captured! (40*1000 + 12*1000 = 52000)
    assert Decimal(ext["unmapped_residuals"]["INCOME_STATEMENT"]) == Decimal(52000)

    # G-09: Verify 5-tier assurance precedence & doc_class helper directly
    assert classify_doc_class("audited_annual_report_2025.pdf") == "ANNUAL_REPORT"
    assert tier_for_assurance("AUDITED") == 1
    assert tier_for_assurance("DRAFT") == 4
    assert decide_source_precedence(existing_tier=4, incoming_tier=1, is_override_locked=False) == "CLEAN_UPGRADE"
    assert decide_source_precedence(existing_tier=4, incoming_tier=1, is_override_locked=True) == "HIGHER_TRUST_PROMPT"
    assert decide_source_precedence(existing_tier=1, incoming_tier=4, is_override_locked=True) == "HOLD_EXISTING"
    assert decide_source_precedence(existing_tier=2, incoming_tier=2, is_override_locked=False) == "CONFLICT_CARD"


def test_g04_low_confidence_cell_blocks_snapshot_freeze_and_g18_dns_ssrf_and_zero_retention() -> None:
    assert classify_confidence_band(0.62) == ("TIER1_LOW", "BLOCK_FREEZE")
    assert classify_confidence_band(0.78) == ("TIER2_MEDIUM", "ADVISORY_REVIEW")
    assert classify_confidence_band(0.95) == ("TIER3_HIGH", "AUTO_ACCEPTED")

    # G-18: DNS-resolved private IP SSRF rejection
    with pytest.raises(FdiProblemError) as exc_ssrf:
        validate_egress_url(
            "https://evil-rebind.example.com/v1",
            dns_resolver=lambda _host, _port: ["10.0.1.5"],
        )
    assert exc_ssrf.value.error_code == "EGRESS_POLICY_VIOLATION"

    # G-04: Low-confidence (< 0.70) unverified cell blocks snapshot freeze with 409 LOW_CONFIDENCE_FIELDS_UNRESOLVED
    container = build_memory_container()
    actors = {
        "plat_op": ActorPrincipal(sub="p1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="mfa", auth_age_seconds=10),
        "admin": ActorPrincipal(sub="a1", tenant_slug="c56", roles=frozenset({"ADMIN"}), acr="mfa", auth_age_seconds=10),
        "fs1": ActorPrincipal(
            sub="fs1",
            tenant_slug="c56",
            roles=frozenset({"FINANCIAL_SPECIALIST"}),
            allowed_portfolios=frozenset({"sme"}),
            acr="mfa",
            auth_age_seconds=10,
        ),
    }
    container.actor_resolver = lambda req: actors[req.headers["x-test-actor"]]
    client = TestClient(create_app(container))

    r_t = client.post(
        "/fdi-platform/v1/tenants",
        headers={"Host": "platform.api.localhost", "x-test-actor": "plat_op", "Idempotency-Key": str(uuid.uuid4())},
        json={
            "tenant_slug": "c56",
            "legal_name": "Conf Bank",
            "country_code": "NL",
            "data_residency_mode": "SYNTHETIC_MVP",
            "first_admin_email": "admin@c56.nl",
        },
    )
    tid = r_t.json()["tenant_id"]

    # G-18: AI endpoint without zero_retention_attested=True rejected 422
    r_zdr = client.put(
        "/fdi-core/v1/admin/onboarding/ai-endpoints/LLM",
        headers={"Host": "c56.api.localhost", "x-test-actor": "admin", "Idempotency-Key": str(uuid.uuid4())},
        json={
            "provider_type": "MODAL_HTTPS",
            "endpoint_url": "https://fdi.modal.run/llm",
            "model_id": "qwen-2.5",
            "api_key": "secret-key",
            "zero_retention_attested": False,
        },
    )
    assert r_zdr.status_code == 422
    assert r_zdr.json()["error_code"] == "ZERO_RETENTION_REQUIRED"

    container.tenants.save_storage_config(tid, {"repository_name": "fdi-test-bucket", "provider": "S3"})
    for role in ("PARSER", "LLM", "VLM", "EMBEDDING"):
        container.tenants.save_ai_endpoint(
            tid,
            role,
            {"provider_type": "MODAL_HTTPS", "endpoint_url": f"https://fdi.modal.run/{role.lower()}", "model_id": "m", "api_key_secret_ref": "s"},
        )
    container.tenants.save_defaults(tid, {"primary_gaap": "IFRS", "default_currency": "EUR"})
    container.tenants.activate_tenant(tid)
    r_cp = client.post(
        "/fdi-core/v1/counterparties",
        headers={"Host": "c56.api.localhost", "x-test-actor": "fs1", "Idempotency-Key": str(uuid.uuid4())},
        json={"legal_name": "LowConf Co", "country_code": "NL", "portfolio_id": "sme"},
    )
    r_c = client.post(
        "/fdi-core/v1/cases",
        headers={"Host": "c56.api.localhost", "x-test-actor": "fs1", "Idempotency-Key": str(uuid.uuid4())},
        json={"counterparty_id": r_cp.json()["counterparty_id"], "requested_periods": ["2025"]},
    )
    cid = r_c.json()["case_id"]
    container.cases.save_period_financials(
        tid,
        cid,
        [
            PeriodFinancialState(
                period_label="2025",
                scenario="ACTUAL",
                currency="EUR",
                scale="1",
                extracted_fields={"revenue": "100000"},
                field_bboxes={},
                derived_fields={},
                ratios={},
                validation_report={"checks": [], "tier1_blockers": []},
                dmn_model_name="neutral-health-ifrs",
                dmn_xml_sha256="a" * 64,
                field_provenance={
                    "revenue": FieldProvenanceMeta(confidence=0.55, confidence_band="TIER1_LOW"),
                },
            )
        ],
    )
    c_rec = container.cases.get_case(tid, cid)
    assert c_rec is not None
    r_frz = client.post(
        f"/fdi-core/v1/cases/{cid}/snapshots/freeze",
        headers={"Host": "c56.api.localhost", "x-test-actor": "fs1", "Idempotency-Key": str(uuid.uuid4()), "If-Match": f'"{c_rec.row_version}"'},
        json={"signoff_note": "Attempt freeze with unreviewed red-band cell"},
    )
    assert r_frz.status_code == 409
    assert r_frz.json()["error_code"] == "LOW_CONFIDENCE_FIELDS_UNRESOLVED"
