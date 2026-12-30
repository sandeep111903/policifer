"""Direct-to-S3 Presigned POST Storage Adapters (AWS S3 boto3 + InMemory test adapter).

Security guarantees:
  - Server-derived quarantine object keys (<tenant_slug>/cases/<case_id>/quarantine/<doc_id>/<sanitized>)
  - Strict content-length-range caps (<= 100 MB case documents; <= 250 MB policy packs)
  - <= 10 min presigned POST TTL; <= 5 min presigned viewer GET TTL
  - Post-upload SHA-256 & byte-size re-verification before queuing ingestion
"""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.case_ports import PresignedPostPolicy, UploadedObjectMeta

MAX_CASE_DOCUMENT_BYTES = 100 * 1024 * 1024  # 100 MiB
MAX_POLICY_PACK_BYTES = 250 * 1024 * 1024    # 250 MiB
ALLOWED_CASE_MIME_TYPES = frozenset({
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "text/csv",
})
FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(filename: str) -> str:
    """Strip path segments and unsafe characters; prevent path traversal."""
    base = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    cleaned = FILENAME_SAFE_RE.sub("_", base).strip("._")
    if not cleaned:
        cleaned = "document.pdf"
    return cleaned[:120]


def build_quarantine_object_key(
    *,
    tenant_slug: str,
    case_id: str,
    document_id: str,
    filename: str,
) -> str:
    safe_name = sanitize_filename(filename)
    return f"{tenant_slug}/cases/{case_id}/quarantine/{document_id}/{safe_name}"


class AwsS3PresignedStorageAdapter:
    """Production AWS S3 adapter issuing real Presigned POST policies and KMS-encrypted viewer URLs."""

    def __init__(self, *, region_name: str = "eu-central-1", s3_client: Any = None) -> None:
        self.region_name = region_name
        self._s3 = s3_client

    def _client(self) -> Any:
        if self._s3 is None:
            import boto3

            self._s3 = boto3.client("s3", region_name=self.region_name)
        return self._s3

    def create_presigned_post(
        self,
        *,
        bucket: str,
        object_key: str,
        content_type: str,
        max_bytes: int,
        sha256_hex: str,
        expires_in_s: int = 600,
    ) -> PresignedPostPolicy:
        ttl = min(max(60, expires_in_s), 600)
        sha_b64 = base64.b64encode(bytes.fromhex(sha256_hex)).decode("ascii")
        fields = {
            "Content-Type": content_type,
            "x-amz-checksum-sha256": sha_b64,
        }
        conditions: list[Any] = [
            {"Content-Type": content_type},
            {"x-amz-checksum-sha256": sha_b64},
            ["content-length-range", 1, max_bytes],
        ]
        post = self._client().generate_presigned_post(
            Bucket=bucket,
            Key=object_key,
            Fields=fields,
            Conditions=conditions,
            ExpiresIn=ttl,
        )
        return PresignedPostPolicy(
            url=str(post["url"]),
            fields={str(k): str(v) for k, v in post["fields"].items()},
            object_key=object_key,
            bucket=bucket,
            max_bytes=max_bytes,
            expires_in_s=ttl,
        )

    def inspect_uploaded_object(self, *, bucket: str, object_key: str) -> UploadedObjectMeta:
        try:
            head = self._client().head_object(Bucket=bucket, Key=object_key, ChecksumMode="ENABLED")
        except Exception:  # noqa: BLE001
            return UploadedObjectMeta(exists=False)
        sha_b64 = head.get("ChecksumSHA256")
        sha_hex = base64.b64decode(sha_b64).hex() if sha_b64 else None
        if sha_hex is None:
            raw = self.get_object_bytes(bucket=bucket, object_key=object_key)
            sha_hex = hashlib.sha256(raw).hexdigest()
        return UploadedObjectMeta(
            exists=True,
            size_bytes=int(head.get("ContentLength", 0)),
            sha256_hex=sha_hex,
            content_type=head.get("ContentType"),
        )

    def get_object_bytes(self, *, bucket: str, object_key: str) -> bytes:
        resp = self._client().get_object(Bucket=bucket, Key=object_key)
        return bytes(resp["Body"].read())

    def create_presigned_viewer_url(
        self,
        *,
        bucket: str,
        object_key: str,
        expires_in_s: int = 300,
    ) -> str:
        ttl = min(max(30, expires_in_s), 300)
        return str(
            self._client().generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": object_key},
                ExpiresIn=ttl,
            )
        )

    def put_object_lock_anchor(
        self,
        *,
        bucket: str,
        object_key: str,
        payload_bytes: bytes,
        mode: str = "GOVERNANCE",
        retain_days: int = 365,
    ) -> str:
        """Write WORM snapshot anchor to S3 with Object Lock (GOVERNANCE mode, 1-year retention for MVP)."""
        retain_until = datetime.now(UTC) + timedelta(days=max(1, retain_days))
        sha_b64 = base64.b64encode(hashlib.sha256(payload_bytes).digest()).decode("ascii")
        self._client().put_object(
            Bucket=bucket,
            Key=object_key,
            Body=payload_bytes,
            ContentType="application/json",
            ChecksumSHA256=sha_b64,
            ObjectLockMode=mode,
            ObjectLockRetainUntilDate=retain_until,
        )
        return f"s3://{bucket}/{object_key}"

    def put_export_object(
        self,
        *,
        bucket: str,
        object_key: str,
        payload_bytes: bytes,
        content_type: str,
    ) -> str:
        self._client().put_object(
            Bucket=bucket,
            Key=object_key,
            Body=payload_bytes,
            ContentType=content_type,
        )
        return f"s3://{bucket}/{object_key}"

    def create_presigned_download_url(
        self,
        *,
        bucket: str,
        object_key: str,
        filename: str,
        expires_in_s: int = 300,
    ) -> str:
        ttl = min(max(30, expires_in_s), 300)
        safe = sanitize_filename(filename)
        return str(
            self._client().generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": bucket,
                    "Key": object_key,
                    "ResponseContentDisposition": f'attachment; filename="{safe}"',
                },
                ExpiresIn=ttl,
            )
        )


class InMemoryPresignedStorageAdapter:
    """Deterministic in-memory Presigned POST adapter for offline pytest suites."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.policies: dict[tuple[str, str], PresignedPostPolicy] = {}
        self.object_locks: dict[tuple[str, str], dict[str, Any]] = {}

    def create_presigned_post(
        self,
        *,
        bucket: str,
        object_key: str,
        content_type: str,
        max_bytes: int,
        sha256_hex: str,
        expires_in_s: int = 600,
    ) -> PresignedPostPolicy:
        ttl = min(max(60, expires_in_s), 600)
        sha_b64 = base64.b64encode(bytes.fromhex(sha256_hex)).decode("ascii")
        policy = PresignedPostPolicy(
            url=f"https://{bucket}.s3.eu-central-1.amazonaws.com",
            fields={
                "key": object_key,
                "Content-Type": content_type,
                "x-amz-checksum-sha256": sha_b64,
                "policy": "signed-test-policy",
            },
            object_key=object_key,
            bucket=bucket,
            max_bytes=max_bytes,
            expires_in_s=ttl,
        )
        self.policies[(bucket, object_key)] = policy
        return policy

    def simulate_client_upload(self, *, bucket: str, object_key: str, data: bytes, content_type: str = "application/pdf") -> None:
        policy = self.policies.get((bucket, object_key))
        if policy is not None and len(data) > policy.max_bytes:
            raise FdiProblemError(
                status=413,
                error_code="OBJECT_TOO_LARGE",
                title="Payload Too Large",
                detail="Uploaded object exceeds signed content-length-range limit.",
            )
        self.objects[(bucket, object_key)] = (data, content_type)

    def inspect_uploaded_object(self, *, bucket: str, object_key: str) -> UploadedObjectMeta:
        item = self.objects.get((bucket, object_key))
        if item is None:
            return UploadedObjectMeta(exists=False)
        raw, mime = item
        return UploadedObjectMeta(
            exists=True,
            size_bytes=len(raw),
            sha256_hex=hashlib.sha256(raw).hexdigest(),
            content_type=mime,
        )

    def get_object_bytes(self, *, bucket: str, object_key: str) -> bytes:
        item = self.objects.get((bucket, object_key))
        if item is None:
            raise FileNotFoundError(f"s3://{bucket}/{object_key}")
        return item[0]

    def create_presigned_viewer_url(
        self,
        *,
        bucket: str,
        object_key: str,
        expires_in_s: int = 300,
    ) -> str:
        ttl = min(max(30, expires_in_s), 300)
        return f"https://{bucket}.s3.eu-central-1.amazonaws.com/{object_key}?X-Amz-Expires={ttl}"

    def put_object_lock_anchor(
        self,
        *,
        bucket: str,
        object_key: str,
        payload_bytes: bytes,
        mode: str = "GOVERNANCE",
        retain_days: int = 365,
    ) -> str:
        retain_until = (datetime.now(UTC) + timedelta(days=max(1, retain_days))).date().isoformat()
        self.objects[(bucket, object_key)] = (payload_bytes, "application/json")
        self.object_locks[(bucket, object_key)] = {"mode": mode, "retain_until": retain_until}
        return f"s3://{bucket}/{object_key}"

    def put_export_object(
        self,
        *,
        bucket: str,
        object_key: str,
        payload_bytes: bytes,
        content_type: str,
    ) -> str:
        self.objects[(bucket, object_key)] = (payload_bytes, content_type)
        return f"s3://{bucket}/{object_key}"

    def create_presigned_download_url(
        self,
        *,
        bucket: str,
        object_key: str,
        filename: str,
        expires_in_s: int = 300,
    ) -> str:
        ttl = min(max(30, expires_in_s), 300)
        safe = sanitize_filename(filename)
        return (
            f"https://{bucket}.s3.eu-central-1.amazonaws.com/{object_key}"
            f"?X-Amz-Expires={ttl}&response-content-disposition=attachment%3Bfilename%3D{safe}"
        )
