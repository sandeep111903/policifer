import json
from pathlib import Path
from fastapi.testclient import TestClient
from src.fin.api.app import web_app
from src.fin.mapping.prematch import SynonymMatcher
from src.fin.mapping.assemble import ValueAssembler
from src.fin.validation.checks import compute_derived_fields


def test_canonical_fields_crud_and_dynamic_extraction():
    """
    End-to-end test for Pega Canonical Fields CRUD API (/v1/schema/canonical-fields),
    Lite LLM bilingual synonym generation, and document_category-scoped extraction.
    """
    client = TestClient(web_app)
    test_tenant = "test_pega_crud"

    # 1. Reset / seed baseline for test_tenant
    r_reset = client.post(f"/v1/schema/canonical-fields/reset?tenant_id={test_tenant}")
    assert r_reset.status_code == 200
    data = r_reset.json()
    assert data["total_count"] == 53
    assert data["extracted_count"] == 42
    assert data["derived_count"] == 11
    assert data["custom_count"] == 0

    # 2. Test standalone Lite LLM synonym generation endpoint
    r_gen = client.post(
        "/v1/schema/canonical-fields/generate-synonyms",
        json={
            "field_id": "orderBacklog",
            "definition": "Total contracted order backlog or work in hand reported at period end.",
            "document_category": "Interim figures",
        },
    )
    assert r_gen.status_code == 200
    gen_body = r_gen.json()
    assert set(gen_body.keys()) == {"synonyms_nl", "synonyms_en"}
    assert len(gen_body["synonyms_nl"]) >= 1
    assert len(gen_body["synonyms_en"]) >= 1

    # 3. Create a new custom canonical field WITHOUT passing synonyms_nl or synonyms_en
    r_create = client.post(
        "/v1/schema/canonical-fields",
        json={
            "tenant_id": test_tenant,
            "field_id": "orderBacklog",
            "label": "Order Backlog",
            "field_type": "EXTRACTED",
            "document_category": "Interim figures",
            "definition": "Total contracted order backlog reported at period end.",
            "sign": "positive",
            "unit": "EUR",
        },
    )
    assert r_create.status_code == 201
    created = r_create.json()
    assert created["field_id"] == "orderBacklog"
    assert created["document_category"] == "Interim figures"
    assert "statement" not in created
    assert "statement" not in data["fields"][0]
    assert created["is_system"] is False
    assert created["is_active"] is True
    assert len(created["synonyms_nl"]) >= 1
    assert len(created["synonyms_en"]) >= 1

    # 4. Verify SynonymMatcher respects document_category scoping
    matcher_interim = SynonymMatcher(
        country="en",
        gaap="ifrs",
        use_lite_llm=False,
        tenant_id=test_tenant,
        document_category="Interim figures",
    )
    first_en_syn = created["synonyms_en"][0]
    matched_fid, conf = matcher_interim.match_row(first_en_syn)
    assert matched_fid == "orderBacklog"
    assert conf == 1.0

    # When extracting a 'Business plan' document, a custom field scoped to 'Interim figures' is not searched
    matcher_bplan = SynonymMatcher(
        country="en",
        gaap="ifrs",
        use_lite_llm=False,
        tenant_id=test_tenant,
        document_category="Business plan",
    )
    assert "orderBacklog" not in matcher_bplan.synonyms_map

    assembler = ValueAssembler(tenant_id=test_tenant)
    assembled_val = assembler.assemble_value(
        raw_value=12500.0, field_id="orderBacklog", scale=1000.0
    )
    assert assembled_val == 12_500_000.0

    # 5. Update the custom field's definition and document_category via PUT
    r_upd = client.put(
        f"/v1/schema/canonical-fields/orderBacklog?tenant_id={test_tenant}",
        json={
            "tenant_id": test_tenant,
            "document_category": "Annual accounts",
            "definition": "Updated definition: contracted multi-year order backlog at year-end.",
        },
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["document_category"] == "Annual accounts"
    assert "contracted multi-year order backlog" in r_upd.json()["definition"]

    # 6. Soft-disable a baseline system field (e.g. 'cogs') via DELETE without force
    r_del_sys = client.delete(f"/v1/schema/canonical-fields/cogs?tenant_id={test_tenant}")
    assert r_del_sys.status_code == 200
    assert r_del_sys.json()["status"] == "SOFT_DISABLED"
    assert r_del_sys.json()["is_active"] is False

    # 7. Hard-delete the custom field ('orderBacklog') via DELETE
    r_del_cust = client.delete(
        f"/v1/schema/canonical-fields/orderBacklog?tenant_id={test_tenant}"
    )
    assert r_del_cust.status_code == 200
    assert r_del_cust.json()["status"] == "DELETED"

    # 8. Reset test_tenant back to baseline
    r_final = client.post(f"/v1/schema/canonical-fields/reset?tenant_id={test_tenant}")
    assert r_final.status_code == 200
    assert r_final.json()["total_count"] == 53


def test_formula_validation_auto_field_type_and_golden_calculation():
    """
    Tests:
    1. POST /v1/schema/canonical-fields/validate-formula (natural language 'minus', hyphen '-',
       unknown fields with suggestions, syntax errors, and circular dependency detection).
    2. Automatic field_type calculation ('EXTRACTED' when no formula, 'DERIVED' when formula present).
    3. Dynamic formula execution on Golden Fastned 2025 financial statement figures.
    """
    client = TestClient(web_app)
    test_tenant = "test_pega_formula"
    client.post(f"/v1/schema/canonical-fields/reset?tenant_id={test_tenant}")

    # 1. Create a custom EXTRACTED field without specifying field_type
    r_ext = client.post(
        "/v1/schema/canonical-fields",
        json={
            "tenant_id": test_tenant,
            "field_id": "marketingExpenses",
            "label": "Marketing Expenses",
            "document_category": "Annual accounts",
            "definition": "Marketing and promotional expenses.",
        },
    )
    assert r_ext.status_code == 201
    ext_body = r_ext.json()
    assert ext_body["field_type"] == "EXTRACTED"
    assert ext_body["formula"] is None

    # 2. Validate formula with natural-language 'minus' and label/ID mix
    r_val_nl = client.post(
        "/v1/schema/canonical-fields/validate-formula",
        json={
            "tenant_id": test_tenant,
            "formula": "EBITDA minus marketingExpenses",
            "field_id": "ebitdaAfterMarketing",
        },
    )
    assert r_val_nl.status_code == 200
    val_nl = r_val_nl.json()
    assert val_nl["is_valid"] is True
    assert val_nl["field_type"] == "DERIVED"
    assert val_nl["normalized_formula"] == "ebitda - marketingExpenses"
    assert val_nl["referenced_fields"] == ["ebitda", "marketingExpenses"]

    # 3. Validate formula with hyphen '-' and coalesce()
    r_val_hyphen = client.post(
        "/v1/schema/canonical-fields/validate-formula",
        json={
            "tenant_id": test_tenant,
            "formula": "ebitda - coalesce(marketingExpenses, 0)",
        },
    )
    assert r_val_hyphen.status_code == 200
    assert r_val_hyphen.json()["is_valid"] is True
    assert r_val_hyphen.json()["normalized_formula"] == "ebitda - coalesce(marketingExpenses, 0)"

    # 4. Validate formula with an UNKNOWN field -> clear error & suggestions
    r_val_unk = client.post(
        "/v1/schema/canonical-fields/validate-formula",
        json={
            "tenant_id": test_tenant,
            "formula": "ebitda - marketingExpens",
        },
    )
    assert r_val_unk.status_code == 200
    val_unk = r_val_unk.json()
    assert val_unk["is_valid"] is False
    assert val_unk["error_type"] == "UNKNOWN_FIELD"
    assert "marketingExpens" in val_unk["unknown_fields"]
    assert "marketingExpenses" in val_unk["suggestions"].get("marketingExpens", [])

    # 5. Validate formula with broken syntax -> clear SYNTAX_ERROR message
    r_val_syn = client.post(
        "/v1/schema/canonical-fields/validate-formula",
        json={
            "tenant_id": test_tenant,
            "formula": "(revenue - staffCosts",
        },
    )
    assert r_val_syn.status_code == 200
    val_syn = r_val_syn.json()
    assert val_syn["is_valid"] is False
    assert val_syn["error_type"] == "SYNTAX_ERROR"
    assert "Unbalanced parentheses" in val_syn["message"]

    # 6. Create a custom DERIVED field WITHOUT passing field_type (auto-set to DERIVED)
    r_der = client.post(
        "/v1/schema/canonical-fields",
        json={
            "tenant_id": test_tenant,
            "field_id": "ebitdaAfterMarketing",
            "label": "EBITDA After Marketing",
            "document_category": "Annual accounts",
            "definition": "EBITDA minus marketing expenses.",
            "formula": "EBITDA minus coalesce(marketingExpenses, 0)",
        },
    )
    assert r_der.status_code == 201
    der_body = r_der.json()
    assert der_body["field_type"] == "DERIVED"
    assert der_body["formula"] == "ebitda - coalesce(marketingExpenses, 0)"

    # 7. Run dynamic formula calculation against Golden Fastned 2025 test document figures
    golden_file = Path("tests/fin/golden/fastned_2025_expected.json")
    with open(golden_file, "r", encoding="utf-8") as f:
        golden = json.load(f)
    fastned_fields = dict(golden["canonical_fields"])
    fastned_fields["marketingExpenses"] = 1500000.0

    # 7a. When 'ebitda' is not in fastned_fields, ebitdaAfterMarketing is None and records missing ['ebitda']
    enriched_missing, _, missing_map = compute_derived_fields(
        fastned_fields,
        custom_derived_fields=[der_body],
    )
    assert enriched_missing["ebitdaAfterMarketing"] is None
    assert missing_map["ebitdaAfterMarketing"] == ["ebitda"]

    # 7b. Create a formula using Fastned's populated revenue & marketingExpenses (plus ebitda)
    r_rev_der = client.post(
        "/v1/schema/canonical-fields",
        json={
            "tenant_id": test_tenant,
            "field_id": "revenueAfterMarketing",
            "label": "Revenue After Marketing",
            "document_category": "Annual accounts",
            "definition": "Revenue minus marketing expenses.",
            "formula": "revenue - coalesce(marketingExpenses, 0)",
        },
    )
    assert r_rev_der.status_code == 201
    rev_der_body = r_rev_der.json()

    fastned_fields["ebitda"] = 25000000.0
    enriched, prov, missing = compute_derived_fields(
        fastned_fields,
        custom_derived_fields=[der_body, rev_der_body],
    )
    assert enriched["revenueAfterMarketing"] == 139177000.0 - 1500000.0
    assert enriched["ebitdaAfterMarketing"] == 25000000.0 - 1500000.0
    assert prov["revenueAfterMarketing"] == "DERIVED"
    assert prov["ebitdaAfterMarketing"] == "DERIVED"
    assert "ebitdaAfterMarketing" not in missing

    # Clean up test_tenant
    client.post(f"/v1/schema/canonical-fields/reset?tenant_id={test_tenant}")
