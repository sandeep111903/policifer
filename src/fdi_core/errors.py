"""RFC 9457 Problem Details (application/problem+json) error contract."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse


class FdiProblemError(Exception):
    """Structured domain/security error rendered strictly as RFC 9457 Problem Details."""

    def __init__(
        self,
        *,
        status: int,
        error_code: str,
        title: str,
        detail: str,
        headers: dict[str, str] | None = None,
        retry_after_seconds: int | None = None,
        extensions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.error_code = error_code
        self.title = title
        self.detail = detail
        self.headers = dict(headers or {})
        self.retry_after_seconds = retry_after_seconds
        self.extensions = dict(extensions or {})
        if retry_after_seconds is not None:
            self.headers["Retry-After"] = str(retry_after_seconds)


async def fdi_problem_handler(request: Request, exc: FdiProblemError) -> JSONResponse:
    correlation_id = getattr(request.state, "correlation_id", "unknown")
    payload: dict[str, Any] = {
        "type": f"https://fdi.internal/errors/{exc.error_code.lower().replace('_', '-')}",
        "title": exc.title,
        "status": exc.status,
        "detail": exc.detail,
        "instance": str(request.url.path),
        "error_code": exc.error_code,
        "correlation_id": correlation_id,
    }
    if exc.retry_after_seconds is not None:
        payload["retry_after_seconds"] = exc.retry_after_seconds
    for ext_k, ext_v in exc.extensions.items():
        if ext_k not in payload:
            payload[ext_k] = ext_v
    headers = {"X-Correlation-ID": correlation_id, **exc.headers}
    return JSONResponse(
        status_code=exc.status,
        content=payload,
        media_type="application/problem+json",
        headers=headers,
    )


def map_worm_db_error(exc: Exception) -> FdiProblemError:
    """Translate PostgreSQL SQLSTATE 55000 WORM immutability trigger errors into RFC 9457 `WORM_IMMUTABLE`."""
    if "WORM_IMMUTABILITY_VIOLATION" in str(exc) or getattr(exc, "sqlstate", None) == "55000":
        return FdiProblemError(
            status=409,
            error_code="WORM_IMMUTABLE",
            title="Immutable WORM Record",
            detail="Audit logs and verified snapshots are write-once immutable records and cannot be modified or deleted.",
        )
    return FdiProblemError(
        status=500,
        error_code="INTERNAL_ERROR",
        title="Internal Server Error",
        detail="Database operation failed.",
    )
