"""cleanup_s3_modal.py — Delete duplicate/old S3 files via Modal"""
import re
import modal
from collections import defaultdict

app = modal.App("policifer-s3-cleanup")
image = modal.Image.debian_slim(python_version="3.12").pip_install("boto3>=1.34.0")

@app.function(image=image, secrets=[modal.Secret.from_name("aws-s3-credentials")], timeout=300)
def cleanup_s3(dry_run: bool = False):
    import boto3, os, re
    from collections import defaultdict

    s3 = boto3.client("s3", region_name="eu-north-1",
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"])

    BUCKET = "policifer-rag-processing-dev"
    PREFIX = "tenants/default/documents/policy_v1/v1.0/docling/"
    paginator = s3.get_paginator("list_objects_v2")
    all_keys = []
    for page in paginator.paginate(Bucket=BUCKET, Prefix=PREFIX):
        all_keys.extend(obj["Key"] for obj in page.get("Contents", []))
    print(f"Total S3 files: {len(all_keys)}")

    pattern = re.compile(r"(\d+)_policy_v1_1\.0_(\d+)_(\d+)\.json$")
    parsed = []
    for key in all_keys:
        m = pattern.match(key.split("/")[-1])
        if m:
            parsed.append({"key": key, "pipeline_id": int(m.group(1)), "start": int(m.group(2)), "end": int(m.group(3))})

    def is_batch5(f):
        return ((f["start"] - 1) % 5 == 0 and f["end"] - f["start"] == 4) or (f["start"] == 136 and f["end"] == 138)

    by_range = defaultdict(list)
    others = []
    for f in parsed:
        if is_batch5(f): by_range[(f["start"], f["end"])].append(f)
        else: others.append(f)

    to_keep, to_delete = set(), set()
    for (s, e), files in sorted(by_range.items()):
        files.sort(key=lambda x: x["pipeline_id"], reverse=True)
        to_keep.add(files[0]["key"])
        for f in files[1:]: to_delete.add(f["key"])
    for f in others: to_delete.add(f["key"])

    print(f"Keep {len(to_keep)}, delete {len(to_delete)}")
    if not dry_run:
        for key in sorted(to_delete): s3.delete_object(Bucket=BUCKET, Key=key)
        remaining = []
        for page in paginator.paginate(Bucket=BUCKET, Prefix=PREFIX):
            remaining.extend(obj["Key"] for obj in page.get("Contents", []))
        print(f"Remaining: {len(remaining)} files")
        for k in sorted(remaining): print(f"  {k.split('/')[-1]}")
    return {"kept": len(to_keep), "deleted": len(to_delete)}

@app.local_entrypoint()
def main(dry_run: bool = False):
    result = cleanup_s3.remote(dry_run=dry_run)
    print(f"Result: {result}")
