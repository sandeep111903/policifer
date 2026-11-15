"""
run_synthetic_dataset.py

Simulates the exact Pega FDI S3 Repository + Job Polling workflow for synthetic test datasets:
1. Unzips or reads a synthetic dataset directory (`HC-TD-xxxx`) containing `/documents` and `answer_key.json`.
2. Uploads each attachment to `s3://policifer-rag-processing-dev/tenants/<tenant_id>/documents/fin_docs/`
   using Pega's naming convention: `<case_id>_<stem>_<timestamp>.<ext>`.
3. Calls `POST /v1/jobs` with the exact `s3_key` and `file_name`.
4. Polls `GET /v1/jobs/{job_id}` every 5 seconds until `COMPLETED` or `FAILED`.
5. Compares extracted financials, ratios, and document classifications against `answer_key.json`
   and writes a scorecard to `data/fin/eval/<dataset_id>_report.json`.
"""

import argparse
import json
import os
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import boto3
import httpx
from dotenv import load_dotenv

load_dotenv()

DEFAULT_API_URL = os.environ.get(
    "FIN_API_URL", "https://sandeep-111903--fin-api-fastapi-app.modal.run"
)
DEFAULT_BUCKET = os.environ.get("S3_PROCESSING_BUCKET", "policifer-rag-processing-dev")


def evaluate_against_answer_key(
    answer_key: dict[str, Any],
    doc_summaries: list[dict[str, Any]],
    financials_by_period: dict[str, dict[str, Any]],
    ratios_by_period: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """
    Compares Policifer extraction and ratio outputs against `answer_key.json`.
    """
    # 1. Classification scorecard
    expected_docs = answer_key.get("documents", [])
    doc_matches = []
    for edoc in expected_docs:
        fname = edoc.get("file", "")
        fstem = Path(fname).stem.lower()
        expected_cat = edoc.get("policifer_category") or edoc.get("category")
        actual_doc = next(
            (
                d
                for d in doc_summaries
                if fname.lower() in (d.get("file_name") or "").lower()
                or (fstem and fstem in (d.get("file_name") or "").lower())
            ),
            None,
        )
        actual_cat = actual_doc.get("document_category") if actual_doc else None
        doc_matches.append(
            {
                "file": fname,
                "expected_category": expected_cat,
                "actual_category": actual_cat,
                "matched": expected_cat == actual_cat if expected_cat else bool(actual_cat),
            }
        )

    # 2. Field extraction accuracy (0.5% tolerance)
    expected_fields = answer_key.get("fields", [])
    field_results = []
    for ef in expected_fields:
        fid = ef["fieldId"]
        period = str(ef["period"])
        val_true = ef.get("value_true")
        fin_p = financials_by_period.get(period, {})
        actual_item = next(
            (f for f in fin_p.get("fields", []) if f.get("field_id") == fid),
            None,
        )
        val_actual = actual_item.get("value") if actual_item else None
        matched = False
        rel_err = None
        if val_true is None and val_actual is None:
            matched = True
        elif val_true is not None and val_actual is not None:
            denom = max(abs(float(val_true)), 1.0)
            rel_err = abs(float(val_actual) - float(val_true)) / denom
            matched = rel_err <= 0.005

        field_results.append(
            {
                "field_id": fid,
                "period": period,
                "value_true": val_true,
                "value_actual": val_actual,
                "relative_error": round(rel_err, 6) if rel_err is not None else None,
                "matched": matched,
            }
        )

    # 3. Ratios accuracy
    expected_ratios = answer_key.get("expected_ratios", [])
    ratio_results = []
    for er in expected_ratios:
        rid = er["ratioId"]
        period = str(er["period"])
        rat_p = ratios_by_period.get(period, {})
        actual_r = next(
            (r for r in rat_p.get("ratios", []) if r.get("ratio_id") == rid),
            None,
        )
        ratio_results.append(
            {
                "ratio_id": rid,
                "period": period,
                "expected_status": er.get("status"),
                "actual_status": actual_r.get("status") if actual_r else None,
                "expected_value": er.get("value"),
                "actual_value": actual_r.get("value") if actual_r else None,
            }
        )

    total_fields = max(len(field_results), 1)
    matched_fields = sum(1 for f in field_results if f["matched"])
    total_docs = max(len(doc_matches), 1)
    matched_docs = sum(1 for d in doc_matches if d["matched"])

    return {
        "dataset_id": answer_key.get("dataset_id", "UNKNOWN"),
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "classification_accuracy": round(matched_docs / total_docs, 4),
        "field_accuracy": round(matched_fields / total_fields, 4),
        "documents": doc_matches,
        "fields": field_results,
        "ratios": ratio_results,
    }


def run_dataset(
    dataset_path: Path,
    case_id: Optional[str] = None,
    tenant_id: str = "default",
    api_url: str = DEFAULT_API_URL,
    bucket: str = DEFAULT_BUCKET,
    poll_interval_s: float = 5.0,
) -> dict[str, Any]:
    work_dir = dataset_path
    if dataset_path.suffix.lower() == ".zip":
        extract_dir = Path("data/fin/eval/unzipped") / dataset_path.stem
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dataset_path, "r") as zf:
            zf.extractall(extract_dir)
        work_dir = extract_dir

    answer_key_path = work_dir / "answer_key.json"
    answer_key = json.loads(answer_key_path.read_text(encoding="utf-8")) if answer_key_path.exists() else {}
    dataset_id = answer_key.get("dataset_id", work_dir.name)
    effective_case_id = case_id or f"C-{dataset_id}"

    docs_dir = work_dir / "documents"
    if not docs_dir.exists():
        docs_dir = work_dir

    s3 = boto3.client("s3", region_name=os.environ.get("AWS_DEFAULT_REGION", "eu-north-1"))
    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    prefix = f"tenants/{tenant_id}/documents/fin_docs"

    job_ids: list[str] = []
    with httpx.Client(base_url=api_url, timeout=60.0) as client:
        for file_path in sorted(docs_dir.iterdir()):
            if not file_path.is_file() or file_path.name in ("answer_key.json", "manifest.json", "README.md"):
                continue
            pega_file_name = f"{effective_case_id}_{file_path.stem}_{ts}{file_path.suffix}"
            s3_key = f"{prefix}/{pega_file_name}"
            s3.upload_file(str(file_path), bucket, s3_key)

            resp = client.post(
                "/v1/jobs",
                json={
                    "tenant_id": tenant_id,
                    "case_id": effective_case_id,
                    "file_name": pega_file_name,
                    "s3_bucket": bucket,
                    "s3_key": s3_key,
                },
            )
            resp.raise_for_status()
            job_ids.append(resp.json()["job_id"])

        # Poll every 5 seconds
        pending = set(job_ids)
        while pending:
            for jid in list(pending):
                jresp = client.get(f"/v1/jobs/{jid}").json()
                if jresp.get("status") in ("COMPLETED", "FAILED"):
                    pending.remove(jid)
            if pending:
                time.sleep(poll_interval_s)

        docs_resp = client.get(f"/v1/cases/{effective_case_id}/documents", params={"tenant_id": tenant_id}).json()
        doc_summaries = docs_resp.get("documents", []) if isinstance(docs_resp, dict) else docs_resp

        periods = sorted({p for d in doc_summaries for p in d.get("periods", [])} or {"2024", "2025", "2026"})
        financials_by_period = {}
        ratios_by_period = {}
        for p in periods:
            financials_by_period[p] = client.get(
                f"/v1/cases/{effective_case_id}/financials",
                params={"tenant_id": tenant_id, "period": p},
            ).json()
            ratios_by_period[p] = client.get(
                f"/v1/cases/{effective_case_id}/ratios",
                params={"tenant_id": tenant_id, "period": p},
            ).json()

    report = evaluate_against_answer_key(answer_key, doc_summaries, financials_by_period, ratios_by_period)
    out_dir = Path("data/fin/eval")
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / f"{dataset_id}_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run and evaluate a HyperCred FDI synthetic dataset.")
    parser.add_argument("--dataset", required=True, type=Path, help="Path to HC-TD-xxxx.zip or folder")
    parser.add_argument("--case-id", default=None, help="Optional Pega Case ID")
    parser.add_argument("--tenant-id", default="default", help="Tenant ID (default: 'default')")
    args = parser.parse_args()
    res = run_dataset(args.dataset, case_id=args.case_id, tenant_id=args.tenant_id)
    print(json.dumps(res, indent=2))
