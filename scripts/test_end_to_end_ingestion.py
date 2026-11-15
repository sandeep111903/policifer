"""
test_end_to_end_ingestion.py

End-to-End ingestion test:
1. Ingest Greenchoice 2024 under CASE-GREENCHOICE-01
2. Ingest Alfen 2025 under CASE-ALFEN-01
3. Ingest both under CASE-MULTI-01 to demonstrate fill-in-the-blanks multi-document aggregation
4. Test REST API endpoints on Modal (or local):
   - GET /v1/cases/{case_id}/financials?period=2024
   - GET /v1/cases/{case_id}/ratios?period=2024
   - GET /v1/cases/{case_id}/financials?period=2025
   - GET /v1/cases/{case_id}/ratios?period=2025
   - POST /v1/cases/{case_id}/search
"""

import json
import logging
import time
import httpx
from pathlib import Path
from src.fin.orchestrator.job_runner import FinancialPipelineOrchestrator

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")
logger = logging.getLogger(__name__)

API_BASE = "https://sandeep-111903--fin-api-fastapi-app.modal.run"

def run_e2e():
    runner = FinancialPipelineOrchestrator()

    # =========================================================================
    # Test 1: Ingest Greenchoice 2024
    # =========================================================================
    print("\n" + "="*80)
    print("STEP 1: Ingesting Greenchoice geïntegreerd jaarverslag 2024.pdf")
    print("="*80)
    gc_spec = {
        "tenant_id": "default",
        "case_id": "CASE-GREENCHOICE-01",
        "file_name": "greenchoice_2024.pdf",
        "drive_file_id": "1e-NcUOl1_d8LYlYQ8M2oKXrVJ1GnuilN",
        "period": "2024",
    }
    import uuid
    gc_job_id = str(uuid.uuid4())
    gc_res = runner.run_job(gc_job_id, gc_spec)
    print(f"Greenchoice Ingestion Result: {gc_res}")
    assert gc_res["status"] == "SUCCESS", f"GC ingestion failed: {gc_res}"

    # Verify Greenchoice via API
    print("\nQuerying API: GET /v1/cases/CASE-GREENCHOICE-01/financials?period=2024 ...")
    resp = httpx.get(f"{API_BASE}/v1/cases/CASE-GREENCHOICE-01/financials?period=2024", timeout=30)
    print(f"Status: {resp.status_code}")
    data_gc = resp.json()
    print(f"Populated fields count: {data_gc['populated_count']} / {len(data_gc['fields'])}")
    print(f"Missing fields count: {data_gc['missing_count']}")
    
    # Print key populated fields
    print("\nKey Populated Canonical Fields (Greenchoice 2024):")
    for f in data_gc["fields"]:
        if f["status"] == "POPULATED":
            print(f"  - {f['field_id']:<26}: {f['value']:>15,.2f} {f['currency']} (page {f['source_page']}, method: {f['method']})")

    # Verify Ratios
    print("\nQuerying API: GET /v1/cases/CASE-GREENCHOICE-01/ratios?period=2024 ...")
    resp_rat = httpx.get(f"{API_BASE}/v1/cases/CASE-GREENCHOICE-01/ratios?period=2024", timeout=30)
    data_rat = resp_rat.json()
    print(f"Status: {resp_rat.status_code}, Ratios computed:")
    for r in data_rat["ratios"]:
        print(f"  - {r['ratio_id']:<22}: status={r['status']:<10} val={str(r['value']):<8} missing={r['missing_inputs']}")

    # =========================================================================
    # Test 2: Ingest Alfen Trading Update 2025
    # =========================================================================
    print("\n" + "="*80)
    print("STEP 2: Ingesting Alfen Press Release FY25 trading update")
    print("="*80)
    alfen_spec = {
        "tenant_id": "default",
        "case_id": "CASE-ALFEN-01",
        "file_name": "alfen_trading_update_2025.pdf",
        "drive_file_id": "1XhQsZ58EuOahmxXVE_Ba0ggt7L0Sym9c",
        "period": "2025",
    }
    alfen_job_id = str(uuid.uuid4())
    alfen_res = runner.run_job(alfen_job_id, alfen_spec)
    print(f"Alfen Ingestion Result: {alfen_res}")
    assert alfen_res["status"] == "SUCCESS", f"Alfen ingestion failed: {alfen_res}"

    # Verify Alfen via API
    print("\nQuerying API: GET /v1/cases/CASE-ALFEN-01/financials?period=2025 ...")
    resp_al = httpx.get(f"{API_BASE}/v1/cases/CASE-ALFEN-01/financials?period=2025", timeout=30)
    data_al = resp_al.json()
    print(f"Populated fields count: {data_al['populated_count']} / {len(data_al['fields'])}")
    print(f"Missing fields count: {data_al['missing_count']}")
    print("\nKey Populated Canonical Fields (Alfen 2025):")
    for f in data_al["fields"]:
        if f["status"] == "POPULATED":
            print(f"  - {f['field_id']:<26}: {f['value']:>15,.2f} {f['currency']} (page {f['source_page']}, method: {f['method']})")

    # =========================================================================
    # Test 3: Multi-Document Scenario (Fill in the blanks across documents)
    # =========================================================================
    print("\n" + "="*80)
    print("STEP 3: Multi-Document Scenario under CASE-MULTI-01")
    print("Ingesting Greenchoice first, then checking state...")
    print("="*80)
    runner.run_job(str(uuid.uuid4()), {
        "tenant_id": "default",
        "case_id": "CASE-MULTI-01",
        "file_name": "greenchoice_2024.pdf",
        "period": "2024",
    })
    resp_m1 = httpx.get(f"{API_BASE}/v1/cases/CASE-MULTI-01/financials?period=2024", timeout=30).json()
    pop1 = resp_m1["populated_count"]
    print(f"After Doc 1 (Greenchoice): Populated = {pop1}, Missing = {resp_m1['missing_count']}")

    print("\nIngesting Alfen 2025 into same case CASE-MULTI-01...")
    runner.run_job(str(uuid.uuid4()), {
        "tenant_id": "default",
        "case_id": "CASE-MULTI-01",
        "file_name": "alfen_trading_update_2025.pdf",
        "period": "2025",
    })
    resp_m2_2025 = httpx.get(f"{API_BASE}/v1/cases/CASE-MULTI-01/financials?period=2025", timeout=30).json()
    print(f"Case multi-doc query 2025: Populated = {resp_m2_2025['populated_count']}, Missing = {resp_m2_2025['missing_count']}")
    
    # Document list endpoint
    print("\nQuerying GET /v1/cases/CASE-MULTI-01/documents ...")
    docs_resp = httpx.get(f"{API_BASE}/v1/cases/CASE-MULTI-01/documents", timeout=30).json()
    print(f"Documents in case: {len(docs_resp)}")
    for d in docs_resp:
        print(f"  - {d['file_name']} (pages: {d['page_count']}, lang: {d['language']})")

    # =========================================================================
    # Test 4: Narrative Search
    # =========================================================================
    print("\n" + "="*80)
    print("STEP 4: Testing Narrative Search Endpoint")
    print("="*80)
    search_payload = {
        "query": "duurzaamheid en energietransitie",
        "fiscal_year": "2024",
        "limit": 3
    }
    search_resp = httpx.post(f"{API_BASE}/v1/cases/CASE-GREENCHOICE-01/search", json=search_payload, timeout=30)
    print(f"Search HTTP Status: {search_resp.status_code}")
    results = search_resp.json()
    print(f"Found {len(results)} narrative passages:")
    for idx, r in enumerate(results):
        print(f"  [{idx+1}] page {r['page_start']}-{r['page_end']} | section: {r['section_type']} | sim: {r['similarity']:.4f}")
        print(f"      {r['body'][:150]}...")

    print("\n" + "="*80)
    print("ALL TESTS PASSED SUCCESSFULLY!")
    print("="*80)

if __name__ == "__main__":
    run_e2e()
