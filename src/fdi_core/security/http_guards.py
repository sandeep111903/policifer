"""Reusable HTTP Concurrency (`If-Match`) and Opaque Cursor Pagination Helpers."""

from __future__ import annotations

import base64
import json

from src.fdi_core.errors import FdiProblemError


def parse_if_match_version(if_match: str | None) -> int | None:
    """Parse an HTTP `If-Match` header such as `"3"` or `W/"3"` into an integer `row_version`."""
    if if_match is None or not if_match.strip():
        return None
    raw = if_match.strip()
    if raw.startswith("W/"):
        raw = raw[2:].strip()
    raw = raw.strip('"').strip()
    try:
        val = int(raw)
    except ValueError as exc:
        raise FdiProblemError(
            status=400,
            error_code="INVALID_IF_MATCH",
            title="Invalid If-Match Header",
            detail="If-Match header must specify a quoted integer row_version ETag.",
        ) from exc
    if val < 1:
        raise FdiProblemError(
            status=400,
            error_code="INVALID_IF_MATCH",
            title="Invalid If-Match Header",
            detail="If-Match row_version must be a positive integer.",
        )
    return val


def require_if_match_version(if_match: str | None, current_row_version: int) -> None:
    """Enforce optimistic concurrency: 428 if missing, 412 if stale."""
    expected = parse_if_match_version(if_match)
    if expected is None:
        raise FdiProblemError(
            status=428,
            error_code="PRECONDITION_REQUIRED",
            title="Precondition Required",
            detail="An If-Match header carrying the latest ETag row_version is required for this update.",
        )
    if expected != current_row_version:
        raise FdiProblemError(
            status=412,
            error_code="PRECONDITION_FAILED",
            title="Precondition Failed",
            detail="Resource version does not match If-Match ETag; reload and retry.",
        )


def encode_cursor(offset: int) -> str:
    payload = json.dumps({"o": max(0, offset)}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    if cursor is None or not cursor.strip():
        return 0
    padded = cursor.strip() + ("=" * ((4 - len(cursor.strip()) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        obj = json.loads(raw.decode("utf-8"))
        offset = int(obj["o"])
        if offset < 0:
            raise ValueError("negative offset")
        return offset
    except Exception as exc:
        raise FdiProblemError(
            status=400,
            error_code="INVALID_CURSOR",
            title="Invalid Pagination Cursor",
            detail="Pagination cursor is malformed or expired.",
        ) from exc


def paginate_items[T](items: list[T], *, limit: int = 50, cursor: str | None = None) -> tuple[list[T], str | None]:
    """Slice a list with opaque base64url cursor pagination (`limit <= 200`)."""
    safe_limit = min(max(1, limit), 200)
    offset = decode_cursor(cursor)
    page = items[offset : offset + safe_limit]
    next_cursor = encode_cursor(offset + safe_limit) if (offset + safe_limit) < len(items) else None
    return page, next_cursor
